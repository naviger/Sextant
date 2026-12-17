from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.database import db_client, get_db
from app.core.security import User, get_current_active_user
from app.main import app


def test_catalog_visibility_and_driver_citation_reuse(monkeypatch):
    token = uuid4().hex
    driver_id = f"driver-{token}"
    drivers = db_client.get_collection("drivers")
    drivers.insert({"_key": driver_id, "planning_cycle_id": token})
    user = User(id=f"owner-{token}", username="owner", email="owner@example.test", roles=["admin"])
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db_client.db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    client = TestClient(app)
    catalog = "/api/v1/research/sources"
    citations = f"/api/v1/planning-cycles/{token}/drivers/{driver_id}/citations"
    source_ids = []
    citation_id = None

    def add_source(visibility):
        response = client.post(catalog, json={
            "title": f"Report {token}",
            "url": f"https://example.test/{token}",
            "visibility": visibility,
        })
        assert response.status_code == 200, response.text
        return response.json()["id"]

    try:
        assert client.post(catalog, json={"title": "Invalid", "url": "javascript:alert(1)"}).status_code == 422
        assert client.post(catalog, json={
            "title": "Credentials", "url": "https://name:password@example.test",
        }).status_code == 422
        private = add_source("private")
        source_ids.append(private)
        shared = add_source("shared")
        source_ids.append(shared)
        assert add_source("shared") == shared
        response = client.get(catalog, params={"q": token})
        assert {item["id"] for item in response.json()} == {private, shared}
        assert all("url" not in item for item in response.json())
        assert client.post(citations, json={"source_id": private}).status_code == 404
        response = client.post(citations, json={"source_id": shared, "locator": "Page 2", "note": "Baseline data"})
        assert response.status_code == 200, response.text
        citation = response.json()
        citation_id = citation["id"]
        assert client.post(citations, json={
            "source_id": shared, "locator": "Page 2", "note": "Baseline data",
        }).json() == citation
        assert client.get(citations).json() == [citation]
        assert client.get(citations.replace(token, "wrong-cycle", 1)).status_code == 404

        user = User(id=f"reader-{token}", username="reader", email="reader@example.test")
        assert [item["id"] for item in client.get(catalog, params={"q": token}).json()] == [shared]
        browse_ids = {item["id"] for item in client.get(catalog).json()}
        assert shared in browse_ids
        assert private not in browse_ids
        assert client.get(catalog, params={"q": token, "shared_only": True}).json() == [
            {"id": shared, "title": f"Report {token}", "visibility": "shared",
             "archived": False, "can_archive": False},
        ]
        assert client.get(f"{catalog}/{private}/url").status_code == 404
        response = client.get(f"{catalog}/{shared}/url")
        assert response.json() == {"url": f"https://example.test/{token}"}
        assert response.headers["Cache-Control"] == "no-store"
        assert client.get(citations).status_code == 403
    finally:
        if citation_id:
            db_client.get_collection("research_citations").delete(citation_id)
        for source_id in source_ids:
            db_client.get_collection("research_sources").delete(source_id)
        drivers.delete(driver_id)


def test_source_archive_hides_discovery_and_preserves_authorized_links(monkeypatch):
    token = uuid4().hex
    owner = User(id=f"owner-{token}", username="owner", email="owner@example.test", roles=["admin"])
    user = owner
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db_client.db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    client = TestClient(app)
    root = "/api/v1/research"
    url = f"https://example.test/archive-{token}"
    source = client.post(f"{root}/sources", json={
        "title": f"Shared archive fixture {token}", "url": url, "visibility": "shared",
    }).json()["id"]
    driver = f"driver-{token}"
    db_client.get_collection("drivers").insert({"_key": driver, "planning_cycle_id": token})
    citations = f"/api/v1/planning-cycles/{token}/drivers/{driver}/citations"
    saved = client.post(citations, json={"source_id": source, "locator": "Section 1"})
    assert saved.status_code == 200, saved.text
    archive = f"{root}/sources/{source}/archive"
    user = User(id=f"reader-{token}", username="reader", email="reader@example.test")
    assert client.put(archive).status_code == 403
    user = owner
    assert client.put(archive).json()["archived"] is True
    assert client.get(f"{root}/sources", params={"q": token}).json() == []
    archived, = client.get(f"{root}/sources", params={"q": token, "archived": True}).json()
    assert archived["id"] == source and archived["archived"]
    assert client.get(citations).json() == [saved.json()]
    assert client.get(f"{root}/sources/{source}/url").json() == {"url": url}
    workspace = client.post(f"{root}/workspaces", json={"title": "Archive fixture"}).json()["id"]
    assert client.put(f"{root}/workspaces/{workspace}/attachments", json={
        "source_id": source, "excerpt": "Historical evidence.",
    }).status_code == 409
    user = User(id=f"reader-{token}", username="reader", email="reader@example.test")
    assert client.get(f"{root}/sources", params={"q": token, "archived": True}).json() == []


def test_workspace_uses_catalog_evidence_and_protects_user_context(monkeypatch):
    from app.services import strategy_proposals

    monkeypatch.setattr(strategy_proposals, "extract_proposals", lambda *_, **__: [])
    from app.routes.research_workspaces import Analysis
    from app.services import research_ai, research_models, source_reader

    token = uuid4().hex
    user = User(id=f"researcher-{token}", username="researcher", email="researcher@example.test")
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db_client.db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    client = TestClient(app)
    root = "/api/v1/research/workspaces"
    created = client.post(root, json={"title": "Market conditions"})
    assert created.status_code == 201, created.text
    workspace_id = created.json()["id"]
    path = f"{root}/{workspace_id}"
    source_id = None
    try:
        assert client.post(f"{path}/analysis").status_code == 422
        source = client.post("/api/v1/research/sources", json={
            "title": "Market baseline", "url": f"https://example.test/{token}",
        }).json()
        source_id = source["id"]
        excerpt = "Demand grew in the enterprise segment but contracted among small businesses."
        def read(url):
            assert url == f"https://example.test/{token}"
            return excerpt

        monkeypatch.setattr(source_reader, "read_source", read)
        attached = client.put(f"{path}/attachments", json={"source_id": source_id})
        assert attached.status_code == 200
        assert attached.json()["excerpt"] == excerpt
        assert attached.json()["locator"] == "Web page"
        assert attached.json()["read_error"] is None
        assert client.put(f"{path}/context", json={"motivations": "Understand segment concentration."}).status_code == 200

        def generate(schema, instruction, context, model, output_schema=None):
            assert schema is Analysis
            assert context["motivations"] == "Understand segment concentration."
            assert context["evidence"][1]["excerpt"] == excerpt
            assert output_schema["$defs"]["CitedText"]["properties"]["evidence"]["items"]["enum"] == [1]
            return "fixture-model", Analysis(
                findings=[{"text": "Enterprise demand grew.", "evidence": [1]}],
                questions=[{"text": "How much concentration is acceptable?", "evidence": [1]}],
            )

        monkeypatch.setattr(research_models, "installed_models", lambda: [
            research_models.InstalledModel(name=research_models.read_policy(db_client.db).default),
        ])
        monkeypatch.setattr(research_ai, "generate", generate)
        response = client.post(f"{path}/analysis")
        assert response.status_code == 200, response.text
        assert response.json()["sources"]["1"]["excerpt"] == excerpt
        assert response.json()["sources"]["1"]["locator"] == "Web page, passage 1"
        assert client.get(path).json()["analysis"] == response.json()

        monkeypatch.setattr(research_ai, "generate", lambda *_: ("fixture-model", Analysis(
            findings=[{"text": "Invented citation", "evidence": [2]}],
            questions=[{"text": "Unsupported question?", "evidence": [2]}],
        )))
        assert client.post(f"{path}/analysis").status_code == 502
        assert client.get(path).json()["analysis"] == response.json()

        user = User(id=f"other-{token}", username="other", email="other@example.test")
        assert client.get(root).json() == []
        assert client.get(path).status_code == 404
        assert client.post(f"{path}/analysis").status_code == 404
        assert client.get(f"/api/v1/research/sources/{source_id}/url").status_code == 404
    finally:
        if source_id:
            from app.routes.research import _key
            db_client.get_collection("research_attachments").delete(_key(workspace_id, source_id, "personal", f"researcher-{token}"), ignore_missing=True)
            db_client.get_collection("research_sources").delete(source_id)
        db_client.get_collection("research_workspaces").delete(workspace_id)


def test_workspace_access_and_explicit_sharing(monkeypatch):
    from app.services import strategy_proposals

    monkeypatch.setattr(strategy_proposals, "extract_proposals", lambda *_, **__: [])
    from app.core.config import settings
    from app.routes.research_workspaces import Analysis
    from app.services import research_ai, research_models

    token = uuid4().hex
    owner = User(id=f"owner-{token}", username="owner", email="owner@example.test")
    reader = User(id=f"reader-{token}", username="reader", email="reader@example.test")
    user = owner
    monkeypatch.setattr(settings, "KEYCLOAK_DIRECTORY_CLIENT_SECRET", "")
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db_client.db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    monkeypatch.setattr(research_models, "installed_models", lambda: [
        research_models.InstalledModel(name=research_models.read_policy(db_client.db).default),
    ])
    monkeypatch.setattr(research_ai, "generate", lambda *_: ("fixture", Analysis(
        findings=[{"text": "Demand increased.", "evidence": [1]}],
        questions=[{"text": "Which market matters most?", "evidence": [1]}],
    )))
    db_client.get_collection("users").insert({"_key": reader.id, "username": "reader", "display_name": "Fixture Reader"})
    db_client.get_collection("organizations").insert({"_key": token, "name": "Finance"})
    client = TestClient(app)
    root = "/api/v1/research/workspaces"
    path = f"{root}/{client.post(root, json={'title': 'Market outlook'}).json()['id']}"
    workspace_id = path.rsplit("/", 1)[-1]
    subject = f"{path}/access/{reader.id}"
    ids = []

    def create_source(visibility):
        response = client.post("/api/v1/research/sources", json={
            "title": f"{visibility} outlook", "url": f"https://example.test/{token}", "visibility": visibility,
        })
        assert response.status_code == 200
        ids.append(response.json()["id"])
        return ids[-1]

    try:
        assert client.put(f"{path}/organization", json={"organization_id": token}).status_code == 200
        private = create_source("private")
        shared = create_source("shared")
        assert client.put(f"{path}/context", json={"motivations": "Private strategic concerns"}).status_code == 200
        note = client.post(f"{path}/entries", json={"kind": "note", "text": "Secret thought"}).json()["id"]
        prompt = client.post(f"{path}/entries", json={"kind": "prompt", "text": "Which segment grew?"}).json()["id"]
        response = client.post(f"{path}/entries", json={"kind": "response", "text": "Private response"})
        assert response.status_code == 201
        assert client.put(f"{path}/entries/{prompt}/share").status_code == 200
        assert client.put(f"{path}/attachments", json={"source_id": private, "excerpt": "Private evidence"}).status_code == 200
        assert client.put(f"{path}/attachments", json={
            "source_id": private, "audience": "workspace", "excerpt": "Private evidence",
        }).status_code == 404
        assert client.put(f"{path}/attachments", json={
            "source_id": shared, "audience": "workspace", "excerpt": "Demand increased.",
        }).status_code == 200

        user = reader.model_copy(update={"organization_id": token})
        assert client.get(root).json() == []
        assert client.get(path).status_code == 404
        user = owner
        directory = client.get(f"{path}/directory", params={"ids": reader.id})
        assert directory.json()[0]["id"] == reader.id
        assert client.put(subject, json={"role": "viewer"}).status_code == 200

        user = reader
        assert client.get(root).json() == [{"id": workspace_id, "title": "Market outlook"}]
        view = client.get(path).json()
        assert view["role"] == "viewer"
        assert view["motivations"] == ""
        assert [item["source_id"] for item in view["attachments"]] == [shared]
        assert [entry["id"] for entry in client.get(f"{path}/entries").json()] == [prompt]
        assert client.put(f"{path}/entries/{note}/share").status_code == 403
        assert client.put(f"{path}/attachments", json={
            "source_id": shared, "audience": "workspace", "excerpt": "Viewer change",
        }).status_code == 403
        assert client.get(f"{path}/access").status_code == 403
        assert client.put(f"{path}/context", json={"motivations": "Reader's own concern"}).status_code == 200
        assert client.post(f"{path}/analysis").status_code == 200
        assert client.get(path).json()["analysis"] is not None

        user = owner
        assert client.get(path).json()["motivations"] == "Private strategic concerns"
        assert client.get(path).json()["analysis"] is None
        assert client.delete(f"{path}/entries/{prompt}/share").status_code == 200
        assert client.delete(f"{path}/attachments/{shared}/share").status_code == 200
        user = reader
        assert client.get(f"{path}/entries").json() == []
        assert client.get(path).json()["analysis"] is None
        assert client.get(f"{path}/conversation").json() == []
        assert client.get(f"{path}/directory", params={"ids": owner.id}).status_code == 403

        user = owner
        assert client.put(subject, json={"excluded": True, "reason": "Conflict of interest"}).status_code == 200
        assert client.put(subject, json={"role": "contributor"}).status_code == 200
        user = reader
        assert client.get(root).json() == []
        assert client.get(path).status_code == 404
        assert client.get(f"{path}/entries").status_code == 404
        assert client.post(f"{path}/analysis").status_code == 404
        assert client.get(f"/api/v1/research/sources/{shared}/url").status_code == 200

        user = owner
        assert client.put(subject, json={"excluded": False}).status_code == 200
        user = reader
        assert client.get(path).json()["role"] == "contributor"
        assert client.get(path).json()["motivations"] == "Reader's own concern"
        user = owner
        assert client.put(subject, json={"role": None}).status_code == 200
        user = reader
        assert client.get(path).status_code == 404
    finally:
        from app.routes.research import _key
        for collection in ("research_attachments", "research_entries", "research_workspace_access"):
            for row in db_client.get_collection(collection).find({"workspace_id": workspace_id}):
                db_client.get_collection(collection).delete(row["_key"])
        db_client.get_collection("research_personal_context").delete(_key(workspace_id, reader.id), ignore_missing=True)
        for source_id in ids:
            db_client.get_collection("research_sources").delete(source_id)
        db_client.get_collection("research_workspaces").delete(workspace_id)
        db_client.get_collection("users").delete(reader.id)
        db_client.get_collection("organizations").delete(token)


def test_admin_model_policy_controls_research_model_selection(monkeypatch):
    from app.services import strategy_proposals

    monkeypatch.setattr(strategy_proposals, "extract_proposals", lambda *_, **__: [])
    from app.routes.research_workspaces import Analysis, SearchPlan
    from app.services import research_ai, research_models

    db = db_client.db
    policy_store = db_client.get_collection(research_models.COLLECTION)
    original = policy_store.get(research_models.POLICY_KEY)
    subject = uuid4().hex
    user = User(id=subject, username="researcher", email="researcher@example.test", roles=["strategy_admin"])
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    installed = [research_models.InstalledModel(name=name) for name in ("embedding", "local-quality", "local-small")]
    monkeypatch.setattr(research_models, "installed_models", lambda: installed)

    def verify_model(name):
        if name == "embedding":
            from fastapi import HTTPException
            raise HTTPException(422, "Not a generation model")

    monkeypatch.setattr(research_models, "check_completion_model", verify_model)
    requests = []

    def generate(schema, instruction, context, model, output_schema=None):
        requests.append(model)
        if schema is SearchPlan:
            return model, SearchPlan(query="Verified query")
        assert context["request"] == "What does the evidence support?"
        return model, Analysis(
            findings=[{"text": "Evidence supports the finding.", "evidence": [1]}],
            questions=[{"text": "What should we investigate next?", "evidence": [1]}],
        )

    monkeypatch.setattr(research_ai, "generate", generate)
    client = TestClient(app)
    settings_path = "/api/v1/administration/research-models"
    options = "/api/v1/research/models"
    workspace_id = None
    source_id = None
    try:
        assert client.get(settings_path).status_code == 403
        assert client.put(settings_path, json={"enabled": ["local-small"], "default": "local-small"}).status_code == 403
        user = user.model_copy(update={"roles": ["admin"]})
        assert client.get(settings_path).status_code == 200
        for enabled, default in (
            (["local-small"], "local-quality"),
            (["missing"], "missing"),
            (["embedding"], "embedding"),
        ):
            assert client.put(settings_path, json={"enabled": enabled, "default": default}).status_code == 422
        policy = {"enabled": ["local-small", "local-quality"], "default": "local-quality"}
        assert client.put(settings_path, json=policy).json() == policy
        assert client.get(settings_path).json()["policy"] == policy

        user = user.model_copy(update={"roles": []})
        assert client.get(options).json() == {
            "default": "local-quality",
            "models": [{"name": "local-quality", "size": 0}, {"name": "local-small", "size": 0}],
        }
        workspace_id = client.post("/api/v1/research/workspaces", json={"title": "Model test"}).json()["id"]
        path = f"/api/v1/research/workspaces/{workspace_id}"
        source_id = client.post("/api/v1/research/sources", json={
            "title": "Model evidence", "url": f"https://example.test/{subject}",
        }).json()["id"]
        assert client.put(path + "/attachments", json={"source_id": source_id, "excerpt": "Reference evidence."}).status_code == 200
        analysis = client.post(path + "/analysis", json={
            "model": "local-small", "prompt": "What does the evidence support?",
        })
        assert analysis.status_code == 200
        assert analysis.json()["model"] == "local-small"
        assert analysis.json()["prompt"] == "What does the evidence support?"
        assert client.get(path).json()["analysis"]["model"] == "local-small"
        assert client.get(path + "/conversation").json() == [{"kind": "prompt", "run": analysis.json() | {"reference_offset": 0}}]
        assert client.post(path + "/search-plan", json={"query": "Market share"}).json()["model"] == "local-quality"
        assert client.post(path + "/analysis", json={"model": "embedding"}).status_code == 403
        installed[:] = [research_models.InstalledModel(name="local-small")]
        assert client.get(options).json()["default"] is None
        assert client.post(path + "/search-plan", json={"query": "Market share"}).status_code == 409
        assert requests == ["local-small", "local-quality"]
    finally:
        from app.routes.research import _key
        if source_id:
            db_client.get_collection("research_attachments").delete(_key(workspace_id, source_id, "personal", subject), ignore_missing=True)
            db_client.get_collection("research_sources").delete(source_id)
        if workspace_id:
            db_client.get_collection("research_workspaces").delete(workspace_id)
        if original:
            policy_store.insert(original, overwrite_mode="replace")
        else:
            policy_store.delete(research_models.POLICY_KEY, ignore_missing=True)


def test_research_search_schedule_runs_only_for_current_authorized_owner(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from fastapi import HTTPException
    from app.routes.research import _key
    from app.services import publication_analysis, research_ai, research_schedule

    db = db_client.db
    user = User(id=uuid4().hex, username="scheduler", email="scheduler@example.test")
    owner = user
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    calls = []
    failing = False
    results = [{"title": "Battery storage", "url": "https://doi.org/10.1000/schedule", "excerpt": "", "locator": "Abstract"}]

    def search(query):
        calls.append(query)
        if failing:
            raise HTTPException(502, "Crossref unavailable")
        return results

    monkeypatch.setattr(research_ai, "search_publications", search)
    monkeypatch.setattr(publication_analysis, "analyze", lambda _db, _query, publications, _model: {
        "results": publications, "synthesis": [{"text": "Scheduled synthesis", "sources": [1]}],
    })
    client = TestClient(app)
    root = "/api/v1/research/workspaces"
    workspace = client.post(root, json={"title": "Recurring research"}).json()["id"]
    path = f"{root}/{workspace}"
    schedule_id = None
    try:
        start = datetime.now(timezone.utc) + timedelta(minutes=1)
        payload = {"run_id": uuid4().hex, "cadence": "daily", "start_at": start.isoformat(), "timezone": "America/New_York"}
        assert client.post(path + "/schedules", json=payload).status_code == 404
        assert client.get(path + "/search-runs/latest").json() is None
        run_response = client.post(path + "/search-runs", json={"query": "Battery storage"})
        assert run_response.status_code == 201
        run = run_response.json()
        assert client.get(path + "/search-runs/latest").json() == run
        payload["run_id"] = run["id"]
        response = client.post(path + "/schedules", json=payload)
        assert response.status_code == 201, response.text
        schedule_id = response.json()["id"]
        assert client.post(path + "/schedules", json=payload).status_code == 409
        assert not research_schedule.run_due(db, now=start - timedelta(seconds=5))
        assert research_schedule.run_due(db, now=start)
        assert not research_schedule.run_due(db, now=start)
        [saved] = client.get(path + "/schedules").json()
        assert saved["status"] == "succeeded"
        assert saved["results"] == results
        assert saved["synthesis"] == [{"text": "Scheduled synthesis", "sources": [1]}]
        assert saved["query"] == "Battery storage"
        next_run = datetime.fromisoformat(saved["next_run"])
        assert next_run > start

        failing = True
        assert research_schedule.run_due(db, now=next_run)
        [failed] = client.get(path + "/schedules").json()
        assert failed["status"] == "failed"
        assert failed["results"] == results
        assert datetime.fromisoformat(failed["next_run"]) > next_run
        schedule_path = f"{path}/schedules/{schedule_id}"
        assert client.put(schedule_path, json={"enabled": False}).json()["status"] == "paused"
        assert not research_schedule.run_due(db, now=next_run + timedelta(days=3))
        assert client.put(schedule_path, json={"enabled": True}).json()["status"] == "scheduled"

        # Even another current workspace member cannot read or change a personal schedule.
        user = User(id=uuid4().hex, username="viewer", email="viewer@example.test")
        access = db_client.get_collection("research_workspace_access")
        access.insert({"_key": _key(workspace, user.id), "workspace_id": workspace, "subject_id": user.id, "role": "viewer"})
        assert client.get(path + "/schedules").json() == []
        assert client.get(path + "/search-runs/latest").json() is None
        assert client.put(schedule_path, json={"enabled": False}).status_code == 404
        assert client.post(path + "/schedules", json=payload).status_code == 404

        # Move the schedule to the viewer for this fixture, then revoke their workspace grant.
        db_client.get_collection(research_schedule.SCHEDULES).update({"_key": schedule_id, "owner_id": user.id})
        access.update({"_key": _key(workspace, user.id), "excluded": True})
        before = len(calls)
        assert research_schedule.run_due(db, now=next_run + timedelta(days=3))
        assert len(calls) == before
        assert not db_client.get_collection(research_schedule.SCHEDULES).get(schedule_id)["enabled"]
        user = owner
    finally:
        for coll in (research_schedule.SCHEDULES, research_schedule.RUNS, "research_workspace_access"):
            collection = db_client.get_collection(coll)
            for row in collection.find({"workspace_id": workspace}):
                collection.delete(row["_key"])
        db_client.get_collection("research_workspaces").delete(workspace)


def test_schedule_retains_wall_clock_time_across_daylight_saving():
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    from app.services.research_schedule import next_after

    local = ZoneInfo("America/New_York")
    anchor = datetime(2026, 3, 7, 9, tzinfo=local)
    schedule = {"start_at": anchor.timestamp(), "timezone": "America/New_York", "cadence": "daily"}
    next_run = next_after(schedule, anchor.astimezone(timezone.utc))
    assert next_run == datetime(2026, 3, 8, 13, tzinfo=timezone.utc)
    assert next_run.astimezone(local).hour == 9


def test_search_conversation_cites_only_readable_sources_and_is_private(monkeypatch):
    from app.services import publication_analysis, research_ai, research_models, research_schedule, source_reader
    from app.routes.research import _key

    user = User(id=uuid4().hex, username="researcher", email="researcher@example.test")
    author = user
    db = db_client.db
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    monkeypatch.setattr(research_models, "resolve_model", lambda db, model: model)
    monkeypatch.setattr(research_ai, "search_publications", lambda _: [
        {"title": "Battery demand data", "url": "https://doi.org/10.1000/evidence",
         "excerpt": "Demand rose in three markets.", "locator": "Abstract", "year": 2025,
         "publisher": "Example Press", "publication_type": "journal-article"},
        {"title": "Battery market commentary", "url": "https://doi.org/10.1000/metadata",
         "excerpt": "", "locator": "Abstract"},
    ])

    def blocked(_url):
        raise source_reader.SourceReadError("Publisher page is inaccessible")

    monkeypatch.setattr(source_reader, "read_source", blocked)

    def generate(schema, _instruction, context, model, formatted):
        assert schema is publication_analysis.Assessment
        assert context["query"] == "Battery demand"
        assert formatted["$defs"]["Finding"]["properties"]["sources"]["items"]["enum"] == [1]
        data = schema(
            findings=[
                {"text": "Demand rose in three markets.", "sources": [1]},
                {"text": "This is unsupported.", "sources": [2]},
            ],
            ratings=[
                {"source": 1, "relevance": 5, "impact": 4},
                {"source": 2, "relevance": 2, "impact": 5},
            ],
        )
        return model, data

    monkeypatch.setattr(research_ai, "generate", generate)
    client = TestClient(app)
    root = "/api/v1/research/workspaces"
    workspace = client.post(root, json={"title": "Publication conversation"}).json()["id"]
    path = f"{root}/{workspace}"
    try:
        response = client.post(path + "/search-runs", json={"query": "Battery demand", "model": "local-model"})
        assert response.status_code == 201, response.text
        run = response.json()
        assert run["model"] == "local-model"
        assert run["synthesis"] == [{"text": "Demand rose in three markets.", "sources": [1]}]
        first, second = run["results"]
        assert first["scores"] == {"relevance": 5, "impact": 4, "trustworthiness": 4}
        assert second["scores"]["impact"] is None
        assert second["scores"]["relevance"] == 2
        assert client.get(path + "/conversation").json() == [{"kind": "search", "run": run | {"reference_offset": 0}}]

        user = User(id=uuid4().hex, username="viewer", email="viewer@example.test")
        db_client.get_collection("research_workspace_access").insert({
            "_key": _key(workspace, user.id), "workspace_id": workspace, "subject_id": user.id, "role": "viewer",
        })
        assert client.get(path + "/conversation").json() == []
        user = author
        from fastapi import HTTPException
        def unavailable(*_):
            raise HTTPException(503, "Ollama unavailable")
        monkeypatch.setattr(research_ai, "generate", unavailable)
        fallback = client.post(path + "/search-runs", json={"query": "Battery demand", "model": "local-model"}).json()
        assert fallback["analysis_error"] and len(fallback["results"]) == 2
        assert fallback["results"][0]["scores"]["trustworthiness"] == 4
        assert len(client.get(path + "/conversation").json()) == 2
    finally:
        for coll in (research_schedule.RUNS, "research_workspace_access"):
            collection = db_client.get_collection(coll)
            for row in collection.find({"workspace_id": workspace}):
                collection.delete(row["_key"])
        db_client.get_collection("research_workspaces").delete(workspace)


def test_unified_composer_routes_public_search_and_keeps_uploaded_evidence_private(monkeypatch):
    from app.services import strategy_proposals

    monkeypatch.setattr(strategy_proposals, "extract_proposals", lambda *_, **__: [])
    from app.routes.research import _key
    from app.services import research_ai, research_models

    user = User(id=uuid4().hex, username="researcher", email="researcher@example.test")
    owner = user
    db = db_client.db
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    monkeypatch.setattr(research_models, "resolve_model", lambda _db, model: model)
    monkeypatch.setattr(research_ai, "optimize_search", lambda *_: "")
    queries = []

    def search(query, alternatives=None, *, widen=True):
        if widen:
            queries.append(query)
        return []

    def generate(schema, _instruction, context, model, _schema):
        assert any("Private baseline" in item["excerpt"] for item in context["evidence"].values())
        return model, schema(findings=[{"text": "The document contains a baseline.", "evidence": [1]}], questions=[])

    monkeypatch.setattr(research_ai, "search_publications", search)
    monkeypatch.setattr(research_ai, "generate", generate)
    client = TestClient(app)
    root = "/api/v1/research/workspaces"
    workspace = client.post(root, json={"title": "Composer uploads"}).json()["id"]
    path = f"{root}/{workspace}/conversation"
    try:
        response = client.post(path, data={"prompt": "Find battery storage studies", "model": "local-model"})
        assert response.status_code == 201, response.text
        assert response.json()["run"]["prompt"] == "Find battery storage studies"

        response = client.post(path, data={"prompt": "Summarize this document", "model": "local-model"},
                               files={"files": ("baseline.txt", b"Private baseline", "text/plain")})
        assert response.status_code == 201, response.text
        turn = response.json()
        assert turn["kind"] == "prompt"
        assert turn["run"]["inputs"] == ["baseline.txt"]
        assert turn["run"]["sources"]["1"]["locator"] == "Local document"
        assert queries == ["battery storage studies"]

        followup = client.post(path, data={"prompt": "Explain this in more detail", "model": "local-model"})
        assert followup.status_code == 201, followup.text
        assert followup.json()["kind"] == "prompt"
        assert client.get(path).json()[1] == turn
        assert turn["run"]["submitted_at"] <= turn["run"]["completed_at"]
        assert turn["run"]["reference_offset"] == 0
        assert followup.json()["run"]["reference_offset"] == len(turn["run"]["sources"])

        response = client.post(path, data={"prompt": "Read this", "model": "local-model"},
                               files={"files": ("bad.exe", b"data", "application/octet-stream")})
        assert response.status_code == 422
        assert queries == ["battery storage studies"]

        chats = f"{root}/{workspace}/chats"
        chat = client.post(chats).json()
        chat_id = chat["id"]
        assert chat["title"] == "New chat"
        assert client.get(path, params={"chat_id": chat_id}).json() == []
        isolated_followup = client.post(path, data={
            "prompt": "Summarize this document", "model": "local-model", "chat_id": chat_id,
        })
        assert isolated_followup.status_code == 422
        isolated = client.post(path, data={
            "prompt": "Find offshore wind studies", "model": "local-model", "chat_id": chat_id,
        })
        assert isolated.status_code == 201, isolated.text
        assert client.get(chats).json() == [
            {"id": chat_id, "title": "Offshore wind", "model": "local-model"},
            {"id": "", "title": "Battery storage", "model": "local-model"},
        ]
        assert client.post(path, data={
            "prompt": "Find offshore wind research", "model": "second-model", "chat_id": chat_id,
        }).status_code == 409
        assert client.patch(f"{chats}/{chat_id}/model", json={"model": "second-model"}).json() == {
            "model": "second-model",
        }
        assert client.get(chats).json()[0]["model"] == "second-model"
        assert client.get(chats).json()[1]["model"] == "local-model"
        assert client.get(path, params={"chat_id": chat_id}).json() == [isolated.json()]
        assert len(client.get(path).json()) == 3

        user = User(id=uuid4().hex, username="viewer", email="viewer@example.test")
        db_client.get_collection("research_workspace_access").insert({
            "_key": _key(workspace, user.id), "workspace_id": workspace, "subject_id": user.id, "role": "viewer",
        })
        assert client.get(path).json() == []
        assert client.get(chats).json() == [{"id": "", "title": "New chat"}]
        assert client.patch(f"{chats}/{chat_id}/model", json={"model": "second-model"}).status_code == 404
        assert client.delete(f"{chats}/{chat_id}").status_code == 404
        assert client.get(path, params={"chat_id": chat_id}).status_code == 404
        assert client.post(path, data={
            "prompt": "Find another topic", "model": "local-model", "chat_id": chat_id,
        }).status_code == 404
        user = owner
        assert client.delete(f"{chats}/{chat_id}").status_code == 204
        assert client.get(path, params={"chat_id": chat_id}).status_code == 404
        assert len(client.get(path).json()) == 3
        assert client.delete(f"{chats}/original").status_code == 204
        assert client.get(path).status_code == 404
        assert client.get(chats).json() == []
        assert not list(db.collection("research_prompt_runs").find({"workspace_id": workspace}))
        assert not list(db.collection("research_search_runs").find({"workspace_id": workspace}))
    finally:
        for name in ("research_search_runs", "research_prompt_runs", "research_workspace_access", "research_chats"):
            collection = db_client.get_collection(name)
            for row in collection.find({"workspace_id": workspace}):
                collection.delete(row["_key"])
        from app.routes.research_workspaces import _original_chat_key
        db.collection("research_chats").delete(_original_chat_key(workspace, owner.id), ignore_missing=True)
        db_client.get_collection("research_workspaces").delete(workspace)


def test_composer_summarizes_each_of_three_sources_before_synthesis(monkeypatch):
    from app.routes.research_workspaces import CrossSourceAnalysis, SourceSummary
    from app.services import research_ai, research_models

    user = User(id=uuid4().hex, username="researcher", email="researcher@example.test")
    db = db_client.db
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    monkeypatch.setattr(research_models, "resolve_model", lambda _db, model: model)
    evidence = ["Peak demand fell by 12 percent.", "Maintenance costs increased.", "The baseline had seasonal variation."]

    def generate(schema, _instruction, context, model):
        if schema is SourceSummary:
            return model, SourceSummary(text=context["source"]["excerpt"], rating={"relevance": 5, "impact": 4})
        assert schema is CrossSourceAnalysis
        assert [(item["number"], item["summary"]) for item in context["sources"]] == list(enumerate(evidence, 1))
        return model, CrossSourceAnalysis(
            comparison="Source 1 reports savings, source 2 reports costs, and source 3 qualifies the baseline.",
            implications="Evaluate net savings before expanding.",
            limitations="Control for seasonal variation.",
        )

    monkeypatch.setattr(research_ai, "generate", generate)
    client = TestClient(app)
    root = "/api/v1/research/workspaces"
    workspace = client.post(root, json={"title": "Three sources"}).json()["id"]
    path = f"{root}/{workspace}/conversation"
    request = uuid4().hex
    try:
        result = client.post(path, data={
            "prompt": "Please review and summarize the attached content and provide an analysis.",
            "model": "local-model", "request_id": request,
        }, files=[
            ("files", (f"source-{number}.txt", text.encode(), "text/plain"))
            for number, text in enumerate(evidence, 1)
        ])
        assert result.status_code == 201, result.text
        turn = result.json()
        assert turn["run"]["findings"] == [
            {"text": text, "evidence": [number]} for number, text in enumerate(evidence, 1)
        ]
        assert turn["run"]["cross_source"]["implications"] == "Evaluate net savings before expanding."
        assert [item["scores"] for item in turn["run"]["sources"].values()] == [
            {"relevance": 5, "impact": 4, "trustworthiness": 1}
        ] * 3
        assert client.get(path).json() == [turn]
        assert client.get(f"{root}/{workspace}/progress/{request}").json()["steps"] == [
            "Checking the question and available sources",
            "Reading the attached files and links",
            "Reading and scoring 3 sources",
            "Comparing sources and drawing implications",
            "Saving the answer and citations",
        ]
    finally:
        runs = db.collection("research_prompt_runs")
        for row in runs.find({"workspace_id": workspace}):
            runs.delete(row["_key"])
        db.collection("research_workspaces").delete(workspace)


def test_steel_question_optimizes_search_and_filters_out_off_topic_results(monkeypatch):
    import httpx
    from app.services import research_ai

    prompt = "What global factors are impacting the US Steel industry."

    def generate(schema, _instruction, context, model, **_kwargs):
        assert context == {"research_request": prompt}
        return model, schema(queries=["steel tariffs imports global production capacity"])

    def get(url, *, params, timeout):
        assert params["query.title"] == "Steel"
        assert params["query.bibliographic"] == (
            "United States Steel industry steel tariffs imports global production capacity"
        )
        return httpx.Response(200, request=httpx.Request("GET", url), json={
            "message": {"items": [
                {"DOI": "1", "title": ["Macro Factors and US Industry Portfolios"]},
                {"DOI": "2", "title": ["Steel production in India"]},
                {"DOI": "3", "title": ["U.S. Steel Imports and Tariffs"]},
                {"DOI": "4", "title": ["Global emissions"], "abstract": "<p>Evidence from American steel production</p>"},
            ]}
        })

    monkeypatch.setattr(research_ai, "generate", generate)
    monkeypatch.setattr(research_ai.httpx, "get", get)
    terms = research_ai.optimize_search(prompt, "local-model")
    assert [source["title"] for source in research_ai.search_publications(prompt, terms)] == [
        "Global emissions", "U.S. Steel Imports and Tariffs",
    ]


def test_dated_steel_question_relaxes_retrieval_without_losing_scope(monkeypatch):
    from datetime import datetime

    import httpx
    from app.services import research_ai

    class FixedDate(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 27, tzinfo=tz)

    monkeypatch.setattr(research_ai, "datetime", FixedDate)
    requests = []

    def get(url, *, params, timeout):
        requests.append(params)
        records = [] if "query.title" in params else [
            {"DOI": "1", "title": ["Imports in the United States Steel Industry"],
             "abstract": "A steel import outlook for 2026.", "issued": {"date-parts": [[2025]]}},
            {"DOI": "2", "title": ["Global food prices in 2026"]},
            {"DOI": "3", "title": ["Steel import outlook in India in 2026"]},
            {"DOI": "4", "title": ["Steel mills in Bolivia"], "abstract":
             "A case study of investment costs in Bolivia. The analysis used simulations and international "
             "tax comparisons across many alternative jurisdictions, including the United States and Canada."},
        ]
        return httpx.Response(200, request=httpx.Request("GET", url), json={
            "message": {"items": records},
        })

    monkeypatch.setattr(research_ai.httpx, "get", get)
    results = research_ai.search_publications(
        "What global factors are impacting the US Steel industry in 2026?",
        ["steel imports tariffs in 2026", "energy costs 2026"],
    )
    assert requests[0]["query.title"] == "Steel"
    assert all("2026" not in request["query.bibliographic"] for request in requests)
    assert "from-pub-date:2023-01-01" in requests[0]["filter"]
    assert "query.title" not in requests[-1]
    assert "from-pub-date:2021-01-01" in requests[-1]["filter"]
    assert [(item["title"], item["year"]) for item in results] == [
        ("Imports in the United States Steel Industry", 2025),
    ]


def test_discovery_uses_new_evidence_needs_to_expand_retrieval(monkeypatch):
    from app.services import research_ai

    prompt = "Compare residential heat pump costs with efficiency and performance in cold climates."
    first = {"title": "Heat pump cost survey", "url": "https://doi.org/10.1/cost"}
    off_topic = {"title": "Heat pump patents", "url": "https://doi.org/10.1/patents"}
    second = {"title": "Cold climate heat pump efficiency", "url": "https://doi.org/10.1/efficiency"}

    def review(question, terms, results, model):
        assert question == prompt and results == [off_topic, first]
        return research_ai.DiscoveryReview(
            relevant=[2], gaps=["Cold-climate performance"],
            queries=[prompt, "subzero air source heat pump performance"],
        )

    def retrieve(query, terms, *, widen):
        assert query == prompt and terms == ["subzero air source heat pump performance"]
        assert not widen
        return [second, first]

    monkeypatch.setattr(research_ai, "review_discovery", review)
    monkeypatch.setattr(research_ai, "search_publications", retrieve)
    results, queries, gaps = research_ai.refine_discovery(prompt, prompt, ["heat pump cost"], [off_topic, first], "local-model")
    assert results == [first, second]
    assert [item["url"] for item in results].count(first["url"]) == 1
    assert queries == ["subzero air source heat pump performance"]
    assert gaps == ["Cold-climate performance"]


def test_propose_research_candidate_creates_one_graph_vertex(monkeypatch):
    from app.services import strategy_proposals as strategy

    user = User(id=uuid4().hex, username="researcher", email="researcher@example.test")
    db = db_client.db
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    client = TestClient(app)
    root = "/api/v1/research/workspaces"
    workspace = client.post(root, json={"title": "Proposal verification"}).json()["id"]
    run = uuid4().hex
    db_client.get_collection("research_search_runs").insert({
        "_key": run, "workspace_id": workspace, "owner_id": user.id,
        "results": [{"title": "Wholesale energy costs", "url": "https://doi.org/10.1000/energy",
                     "excerpt": "The wholesale market reported rising tariffs."}],
        "proposals": [{"kind": "driver", "title": "Higher energy costs",
                       "rationale": "The cited evidence identifies energy costs as a driver.",
                       "decision_basis": "The wholesale market reported rising tariffs.", "sources": [1]}],
    })
    path = f"{root}/{workspace}/strategy-proposals"
    proposal_id = None
    try:
        payload = {"run_id": run, "kind": "search", "index": 0}
        response = client.post(path, json=payload)
        assert response.status_code == 200, response.text
        proposal = response.json()["proposal"]
        proposal_id = proposal["id"]
        assert proposal["status"] == "proposed"
        assert client.get(path).json() == [proposal]
        assert client.post(path, json=payload).json() == {"outcome": "existing"}
        assert db.collection(strategy.LINKS).get(proposal_id)["_from"] == f"research_workspaces/{workspace}"
    finally:
        if proposal_id:
            db.collection(strategy.LINKS).delete(proposal_id)
            db.collection(strategy.PROPOSALS).delete(proposal_id)
        db.collection("research_search_runs").delete(run)
        db.collection("research_workspaces").delete(workspace)


def test_research_progress_is_private_and_lists_real_work_in_order(monkeypatch):
    from app.routes.research_workspaces import RESEARCH_PROGRESS, research_progress
    from app.routes.research import _key

    owner = User(id=uuid4().hex, username="owner", email="owner@example.test")
    user = owner
    db = db_client.db
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    client = TestClient(app)
    root = "/api/v1/research/workspaces"
    workspace = client.post(root, json={"title": "Private progress fixture"}).json()["id"]
    request = uuid4().hex
    access = db_client.get_collection("research_workspace_access")
    viewer = User(id=uuid4().hex, username="viewer", email="viewer@example.test")
    grant = _key(workspace, viewer.id)
    access.insert({"_key": grant, "workspace_id": workspace, "subject_id": viewer.id, "role": "viewer"})
    path = f"{root}/{workspace}/progress/{request}"
    try:
        report = research_progress(db, workspace, owner.id, request)
        report("Planning searches")
        report("Reading evidence")
        assert client.get(path).json() == {"steps": ["Planning searches", "Reading evidence"]}
        user = viewer
        assert client.get(path).json() == {"steps": []}
    finally:
        if db.has_collection(RESEARCH_PROGRESS):
            db.collection(RESEARCH_PROGRESS).delete(_key(workspace, owner.id, request), ignore_missing=True)
        access.delete(grant)
        db.collection("research_workspaces").delete(workspace)


def test_strategy_proposals_require_a_distinct_supported_decision_basis():
    from app.services.strategy_proposals import StrategyCandidate, grounded_proposals

    def candidate(kind, title, basis, sources=(1,)):
        return StrategyCandidate(kind=kind, title=title, rationale="Relevant to the decision.",
                                 decision_basis=basis, sources=list(sources))

    candidates = [
        candidate("driver", "Rising electricity rates", "Regional electricity rates rose 11% last year."),
        candidate("initiative", "Rising electricity rates", "Explain the latest regional electricity rate changes."),
        candidate("goal", "Improve operating economics", "Make operating economics better over time."),
        candidate("initiative", "Peak monitoring rollout", "Install peak demand monitors at two pilot sites.", (3,)),
        candidate("question", "What triggered rate increases?", "This is a decision-critical question about costs."),
    ]
    assert [proposal["kind"] for proposal in grounded_proposals(candidates, {1, 2})] == ["driver"]


def test_reference_flag_and_share_are_scoped_to_the_intended_recipients(monkeypatch):
    from types import SimpleNamespace
    from app.routes import research_workspaces as routes

    db = db_client.db
    owner = User(id=uuid4().hex, username="source-owner", email="owner@example.test")
    recipient = User(id=uuid4().hex, username="recipient", email="recipient@example.test")
    outsider = User(id=uuid4().hex, username="outsider", email="outsider@example.test")
    active = owner
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: active)
    monkeypatch.setattr(routes, "_directory", lambda _db, ids: [SimpleNamespace(id=recipient.id)] if ids == [recipient.id] else [])
    client = TestClient(app)
    base = "/api/v1/research"
    workspace = client.post(f"{base}/workspaces", json={"title": "Reference sharing fixture"}).json()["id"]
    run_id = uuid4().hex
    source = {"title": "Reference fixture", "url": "https://doi.org/10.1/reference", "excerpt": "Relevant evidence."}
    runs = db_client.get_collection("research_search_runs")
    runs.insert({"_key": run_id, "owner_id": owner.id, "workspace_id": workspace, "results": [source]})
    endpoint = f"{base}/workspaces/{workspace}/reference-items"
    group_id, organization_id = uuid4().hex, uuid4().hex
    groups = db_client.get_collection("strategic_groups")
    memberships = db_client.get_collection("strategic_group_memberships")
    groups.insert({"_key": group_id, "name": "Research QA", "status": "active"})
    memberships.insert({"_key": group_id, "strategic_group_id": group_id, "organization_id": organization_id})
    monkeypatch.setattr(routes, "scope_roles", lambda _db, user_id:
                        {organization_id: "reviewer"} if user_id in {owner.id, recipient.id} else {})
    reference_ids = []
    saved_source = None
    try:
        payload = {"run_id": run_id, "kind": "search", "number": 1}
        evidence_endpoint = f"{base}/workspaces/{workspace}/reference-evidence"
        assert client.get(f"{base}/workspaces/{workspace}").json()["attachments"] == []
        captured = client.put(evidence_endpoint, json=payload)
        assert captured.status_code == 200, captured.text
        saved_source = captured.json()["attachment"]["source_id"]
        assert captured.json()["outcome"] == "saved"
        assert captured.json()["attachment"]["audience"] == "workspace"
        assert captured.json()["attachment"]["excerpt"] == source["excerpt"]
        assert client.put(evidence_endpoint, json=payload).json()["outcome"] == "existing"
        attachments = client.get(f"{base}/workspaces/{workspace}").json()["attachments"]
        assert [item["source_id"] for item in attachments] == [saved_source]
        for action in [{"audience": "flag"}, {"audience": "user", "recipient": recipient.id}]:
            response = client.post(endpoint, json=payload | action)
            assert response.status_code == 200, response.text
            reference_ids.append(response.json()["id"])
        assert client.get(f"{base}/reference-items").json() == [source | {"audience": "flag", "id": reference_ids[0]}]
        group_share = client.post(endpoint, json=payload | {"audience": "group", "recipient": group_id})
        assert group_share.status_code == 200, group_share.text
        reference_ids.append(group_share.json()["id"])
        assert client.post(endpoint, json=payload | {"audience": "group", "recipient": "outside"}).status_code == 404

        active = recipient
        assert client.put(evidence_endpoint, json=payload).status_code in {403, 404}
        assert {item["audience"] for item in client.get(f"{base}/reference-items").json()} == {"user", "group"}
        assert client.post(endpoint, json=payload | {"audience": "flag"}).status_code == 404
        active = outsider
        assert client.get(f"{base}/reference-items").json() == []
    finally:
        memberships.delete(group_id)
        groups.delete(group_id)
        for item in reference_ids:
            db.collection(routes.REFERENCE_ITEMS).delete(item)
        if saved_source:
            for item in db.collection("research_attachments").find({"workspace_id": workspace}):
                db.collection("research_attachments").delete(item["_key"])
            db.collection("research_sources").delete(saved_source)
        runs.delete(run_id)
        db.collection("research_workspaces").delete(workspace)


def test_extended_synthesis_replaces_short_summary_with_supported_analysis(monkeypatch):
    from app.services import publication_analysis as analysis, research_ai, research_models

    monkeypatch.setattr(research_models, "resolve_model", lambda *_: "fixture")
    monkeypatch.setattr(analysis, "extract_proposals", lambda *_, **__: [])

    def generate(schema, _instruction, context, model, *_args, **_kwargs):
        if schema is analysis.Assessment:
            return model, schema(findings=[{"text": "Short summary.", "sources": [1]}], ratings=[])
        if schema is analysis.AnalysisAudit:
            assert len(context["draft"]) == 4
            return model, schema(corrections=[{
                "section": 1,
                "text": "Peak demand fell in the trial. The timing also coincided with changes in the weather, so a matched comparison at a similar site is needed before expanding to other locations.",
                "sources": [1, 2],
            }])
        assert schema is analysis.DeepSynthesis
        assert context["sources"][1]["number"] == 2
        section = {
            "text": (
                "The trial showed lower peak demand at a time when weather would also have reduced usage. "
                "A comparison against a similar site in the same season would separate the two effects."
            ),
            "sources": [1, 2],
        }
        return model, schema(conclusion=section, mechanism=section, tradeoffs=section, implications=section,
                             questions=[{"text": "How similar were the sites?", "sources": [2]}])

    monkeypatch.setattr(research_ai, "generate", generate)
    sources = [
        {"title": f"Source {number}", "url": f"https://doi.org/10.1000/{number}", "excerpt": "Fixture evidence."}
        for number in (1, 2)
    ]
    result = analysis.analyze(None, "Should we expand the pilot?", sources, "fixture", proposal_fallback=True)
    assert [item["heading"] for item in result["synthesis"]] == [
        "Conclusion", "What explains the findings", "Trade-offs and uncertainty", "What the evidence implies",
    ]
    assert result["synthesis"][0]["text"].startswith("Peak demand fell in the trial.")
    assert result["context_questions"] == [{"text": "How similar were the sites?", "sources": [2]}]


def test_research_synthesis_drops_unfinished_risk_placeholders(monkeypatch):
    from app.services import publication_analysis as analysis, research_ai, research_models

    monkeypatch.setattr(research_models, "resolve_model", lambda *_: "fixture")

    def generate(schema, *_args, **_kwargs):
        return "fixture", schema(findings=[
            {"text": "Digital twins pose risks: [list of risks] [3][8].", "sources": [1]},
            {"text": "Poor calibration can propagate incorrect setpoints into production decisions.", "sources": [1]},
        ], ratings=[])

    monkeypatch.setattr(research_ai, "generate", generate)
    result = analysis.analyze(None, "What are the risks of steel digital twins?", [
        {"title": "Steel digital twins", "url": "https://doi.org/10.1000/twins",
         "excerpt": "Poorly calibrated process simulation can recommend incorrect furnace settings."},
    ], "fixture")
    assert result["synthesis"] == [{
        "text": "Poor calibration can propagate incorrect setpoints into production decisions.", "sources": [1],
    }]
    assert "incomplete finding" in result["analysis_error"]
    assert research_ai.is_complete_analysis("The finding is supported by [3][8].")


def test_discovery_uses_supplied_terms_without_topic_specific_queries(monkeypatch):
    from app.services import research_ai

    searched = []
    monkeypatch.setattr(research_ai, "_crossref_candidates", lambda params: searched.append(params["query.bibliographic"]) or [])
    for question in ("What are the risks of digital twins in steel production?",
                     "What are the risks of digital twins in crop irrigation?"):
        assert research_ai.search_publications(question, ["simulation failure modes"]) == []
    assert searched == ["simulation failure modes", "simulation failure modes"]


def test_risk_citations_require_a_passage_from_the_cited_source(monkeypatch):
    from app.services import publication_analysis as analysis, research_ai

    excerpt = "The solid shell can rupture if it is too thin when leaving the mold."
    risk = {
        "name": "Caster breakout from a thin shell",
        "production_effect": "A breakout could interrupt the casting sequence.",
        "passage": 1,
    }

    def generate(schema, _instruction, _context, model, *_args, **_kwargs):
        return model, schema(risks=[
            risk, risk | {"name": "Invented passage", "passage": 99},
            risk | {"name": "Casting defects", "passage": 2,
                    "production_effect": "Defects could increase when speed exceeds 15 meters per minute."},
        ])

    monkeypatch.setattr(research_ai, "generate", generate)
    assert analysis._verified_risks("What are the casting risks?", [
        {"number": 4, "title": "Casting study", "excerpt": excerpt},
        {"number": 1, "title": "Quality study", "excerpt": "Casting defects increased when the line ran faster."},
    ], "fixture") == [{
        "heading": "Risk · Caster breakout from a thin shell",
        "text": excerpt, "inferred_effect": risk["production_effect"], "sources": [4], "supporting_quote": excerpt,
    }, {
        "heading": "Risk · Casting defects",
        "text": "Casting defects increased when the line ran faster.",
        "sources": [1], "supporting_quote": "Casting defects increased when the line ran faster.",
    }]


def test_risk_followup_reuses_same_chat_evidence_after_an_empty_run(monkeypatch):
    from app.services import publication_analysis, research_ai

    db = db_client.db
    user = User(id=uuid4().hex, username="researcher", email="researcher@example.test")
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)

    def unexpected_search(*_args, **_kwargs):
        raise AssertionError("A contextual follow-up should not search for new publications")

    monkeypatch.setattr(research_ai, "search_publications", unexpected_search)
    monkeypatch.setattr(research_ai, "optimize_search", unexpected_search)

    def analyze(_db, prompt, publications, _model, **_kwargs):
        assert prompt == "Which of these risks affect caster reliability?"
        assert [item["title"] for item in publications] == ["Caster study"]
        return {"results": publications, "synthesis": []}

    monkeypatch.setattr(publication_analysis, "analyze", analyze)
    client = TestClient(app)
    workspace = client.post("/api/v1/research/workspaces", json={"title": "Follow-up fixture"}).json()["id"]
    path = f"/api/v1/research/workspaces/{workspace}"
    chat = client.post(f"{path}/chats").json()["id"]
    runs = db_client.get_collection("research_search_runs")
    try:
        base = {"workspace_id": workspace, "owner_id": user.id, "chat_id": chat, "query": "casting digital twins"}
        runs.insert(base | {"completed_at": "2026-01-01", "results": [
            {"title": "Caster study", "excerpt": "Shell thinning can increase breakout risk.", "number": 1},
        ]})
        runs.insert(base | {"completed_at": "2026-01-02", "results": []})
        response = client.post(f"{path}/conversation", data={
            "chat_id": chat, "model": "fixture", "prompt": "Which of these risks affect caster reliability?",
        })
        assert response.status_code == 201, response.text
        run = response.json()["run"]
        assert run["evidence_only"] and not run.get("planning_note") and not run.get("search_terms")
    finally:
        client.delete(f"{path}/chats/{chat}")
        db.collection("research_workspaces").delete(workspace)


def test_follow_up_keeps_supported_claims_and_strategy_candidates(monkeypatch):
    from app.services import publication_analysis as analysis, research_ai

    quote = "Spray nozzle clogging increases surface temperatures and alters cooling of the continuous caster."
    sources = [
        {"number": 1, "title": "Continuous caster cooling", "excerpt": quote},
        {"number": 2, "title": "Blast furnace charging", "excerpt": "Chute wear changes the burden distribution profile."},
    ]

    def generate(schema, _instruction, context, model, *_args, **_kwargs):
        if schema is analysis.FollowUpAudit:
            assert context["claims"][0]["supporting_quote"] == quote
            return model, schema(supported=[1])
        assert context["previous_turn"]["question"] == "What risks matter in steel production?"
        assert {item["source"] for item in context["passages"]} == {1}
        return model, schema(
            claims=[
                {"text": "Clogged spray nozzles disrupt cooling and leave the strand surface hotter.",
                 "passage": 1, "inference": False},
                {"text": "Clogged nozzles always force the caster to shut down.", "passage": 1, "inference": False},
            ],
            proposals=[
                {"kind": "initiative", "title": "Trial spray-nozzle inspection",
                 "rationale": "Clogging can disrupt strand cooling.",
                 "decision_basis": "Pilot nozzle inspection on a caster cooling zone.", "sources": [1]},
                {"kind": "driver", "title": "Charging variation",
                 "rationale": "Uneven charging changes distribution.",
                 "decision_basis": "Wear changes the burden profile.", "sources": [2]},
            ],
            questions=[{"text": "Which spray zones have the highest clogging frequency?", "sources": [1]}],
        )

    monkeypatch.setattr(research_ai, "generate", generate)
    findings, proposals, questions = analysis._follow_up_answer(
        "Which risks affect caster reliability?", {"question": "What risks matter in steel production?"},
        sources, "fixture", lambda _: None,
    )
    assert len(findings) == 1
    assert findings[0]["text"] != findings[0]["supporting_quote"]
    assert findings[0]["sources"] == [1]
    assert [item["kind"] for item in proposals] == ["initiative"]
    assert len(questions) == 1


def test_workspace_capture_keeps_original_versions_private(monkeypatch):
    token = uuid4().hex
    user = User(id=f"owner-{token}", username="owner", email="owner@example.test")
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db_client.db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    client = TestClient(app)
    root = "/api/v1/research/workspaces"
    workspace = client.post(root, json={"title": "Capture test"}).json()["id"]
    captures = f"{root}/{workspace}/source-captures"

    def upload(content):
        response = client.post(captures, data={"title": "Report"}, files={
            "file": ("report.txt", content, "text/plain"),
        })
        assert response.status_code == 201, response.text
        return response.json()["capture_version"]

    first = upload(b"Initial evidence.")
    first_path = f"{captures}/{first}"
    stored = client.get(first_path).json()
    assert stored["retain_until"] > stored["captured_at"]
    assert upload(b"Initial evidence.") == first
    assert client.get(first_path).json()["retain_until"] == stored["retain_until"]
    assert upload(b"Revised evidence.") != first
    assert client.get(f"{captures}/{first}").json()["text"] == "Initial evidence."
    assert client.get(f"{captures}/{first}", params={"download": True}).content == b"Initial evidence."
    user = User(id=f"reader-{token}", username="reader", email="reader@example.test")
    assert client.get(f"{captures}/{first}").status_code == 404


def test_url_capture_citation_survives_changes_and_retention(monkeypatch):
    from app.services import strategy_proposals

    monkeypatch.setattr(strategy_proposals, "extract_proposals", lambda *_, **__: [])
    from app.routes.research_workspaces import Analysis
    from app.services import research_ai, research_models, source_reader

    token = uuid4().hex
    user = User(id=f"owner-{token}", username="owner", email="owner@example.test")
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db_client.db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    client = TestClient(app)
    root = "/api/v1/research/workspaces"
    workspace = client.post(root, json={"title": "URL capture test"}).json()["id"]
    path = f"{root}/{workspace}"
    url = f"https://example.test/{token}"
    resolved_url = url + "/report"
    upstream = b"# Baseline\nOriginal figure was 42 tonnes.\n# Implications\nReprocess the material."

    def fetch(*args, **kwargs):
        if upstream is None:
            raise source_reader.SourceReadError("The source returned HTTP 404.")
        text = upstream.decode()
        return source_reader.SourceCapture(resolved_url, "text/plain", upstream, text,
                                           source_reader.section_passages(text, "Web page"))

    def generate(schema, *args):
        assert schema is Analysis
        return "fixture", schema(findings=[{"text": "The baseline was 42 tonnes.", "evidence": [1]}], questions=[])

    monkeypatch.setattr(source_reader, "capture_source", fetch)
    monkeypatch.setattr(research_models, "resolve_model", lambda *_: "fixture")
    monkeypatch.setattr(research_ai, "generate", generate)

    def capture():
        response = client.post(f"{path}/source-captures", data={"url": url, "title": "Report"})
        assert response.status_code == 201, response.text
        return response.json()["capture_version"]

    original = capture()
    original_path = f"{path}/source-captures/{original}"
    assert client.delete(original_path).status_code == 409
    response = client.post(f"{path}/conversation", data={"prompt": "Summarize the baseline in the attached source.", "model": "fixture"})
    assert response.status_code == 201, response.text
    run = response.json()["run"]
    citation_path = f'{path}/citations/prompt/{run["id"]}/1'
    cited = run["sources"]["1"]
    assert client.get(citation_path).json()["state"] == "pinned"
    assert cited["capture_version"] == original
    assert cited["locator"] == "Baseline"
    upstream = b"# Revised Baseline\nThe new figure is 55 tonnes."
    revised = capture()
    upstream = b"# Revised Baseline\nThe new figure is 60 tonnes."
    assert revised != capture()
    historical = client.get(citation_path).json()
    assert historical["state"] == "superseded"
    assert historical["capture_version"] == original
    assert historical["locator"] == "Baseline"
    assert "42 tonnes" in historical["excerpt"]
    assert historical["original_url"] == url
    assert historical.pop("findings") == [
        {"text": "The baseline was 42 tonnes.", "references": [1]},
    ]
    assert client.get(f"{path}/citations", params={"q": "42 tonnes"}).json() == [historical]
    assert client.get(f"{path}/citations", params={"q": "55 tonnes"}).json() == []
    from app.routes.administration import _collection
    from app.services.research_passages import PASSAGES
    passage = uuid4().hex
    collection = _collection(db_client.db, PASSAGES)
    collection.insert({"_key": passage, "capture_version": revised})
    revised_path = f"{path}/source-captures/{revised}"
    deadline = client.get(revised_path).json()["retain_until"]
    assert client.delete(revised_path).json() == {"detail": f"This capture is retained until {deadline}."}
    assert collection.has(passage)

    # Age fixture records to test the post-deadline behavior without waiting.
    captures = _collection(db_client.db, "research_source_captures")
    for version in (original, revised):
        captures.update({"_key": version, "captured_at": "2020-01-01T00:00:00+00:00",
                         "retain_until": "2020-12-31T00:00:00+00:00"})
    assert client.delete(original_path).json() == {"detail": "This capture is still attached or cited."}
    # Legacy captures derive their deadline from the original timestamp.
    captures.update({"_key": revised, "retain_until": None}, keep_none=False)
    assert client.get(revised_path).json()["retain_until"] == "2020-12-31T00:00:00+00:00"
    assert client.delete(revised_path).status_code == 204
    assert not collection.has(passage)
    upstream = None
    assert client.post(f"{path}/source-captures", data={"url": url, "title": "Report"}).status_code == 422
    stored = client.get(original_path).json()
    assert stored["original_url"] == url and stored["resolved_url"] == resolved_url
    assert [row["locator"] for row in stored["passages"]] == ["Baseline", "Implications"]
    assert b"42 tonnes" in client.get(original_path, params={"download": True}).content
    assert client.get(citation_path).json()["capture_version"] == original
    assert client.delete(original_path).status_code == 409


def test_shared_capture_revision_preserves_history_until_withdrawal(monkeypatch):
    from app.routes.administration import _collection
    from app.routes.research import _key
    from app.routes.research_workspaces import PROMPT_RUNS, _attach_source, Attachment
    from app.services import source_reader

    token = uuid4().hex
    owner = User(id=f"owner-{token}", username="owner", email="owner@example.test")
    reviewer = User(id=f"reviewer-{token}", username="reviewer", email="reviewer@example.test")
    user = owner
    db = db_client.db
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    client = TestClient(app)
    workspace = client.post("/api/v1/research/workspaces", json={"title": "Shared revision"}).json()["id"]
    endpoint = f"/api/v1/research/workspaces/{workspace}"
    _collection(db, "research_workspace_access").insert({
        "_key": _key(workspace, reviewer.id), "workspace_id": workspace, "subject_id": reviewer.id, "role": "viewer",
    })
    url = f"https://example.test/{token}/record"

    def share(text):
        monkeypatch.setattr(source_reader, "capture_source", lambda *args, **kwargs: source_reader.SourceCapture(
            url, "text/plain", text.encode(), text, source_reader.section_passages(text, "Web page"),
        ))
        response = client.post(f"{endpoint}/source-captures", data={"title": "Study", "url": url, "public": "true"})
        assert response.status_code == 201, response.text
        capture = response.json()
        _attach_source(workspace, Attachment(source_id=capture["source_id"], audience="workspace",
                                             excerpt=text, locator="Section 2"), db, owner, capture["capture_version"])
        return _collection(db, "research_attachments").get(_key(workspace, capture["source_id"], "workspace", ""))

    original = share("Original study reported 42.")
    run_id = uuid4().hex
    _collection(db, PROMPT_RUNS).insert({
        "_key": run_id, "workspace_id": workspace, "owner_id": reviewer.id,
        "sources": {"1": {**original, "title": "Study", "url": url}},
    })
    original_capture = f'{endpoint}/source-captures/{original["capture_version"]}'
    citation = f"{endpoint}/citations/prompt/{run_id}/1"
    user = reviewer
    assert client.get(citation).json()["state"] == "pinned"
    user = owner
    revised = share("Revised study reported 55.")
    assert revised["capture_version"] != original["capture_version"]
    user = reviewer
    assert client.get(citation).json()["state"] == "superseded"
    assert client.get(citation).json()["excerpt"] == "Original study reported 42."
    assert b"reported 42" in client.get(original_capture, params={"download": True}).content
    user = owner
    assert client.delete(f'{endpoint}/attachments/{original["source_id"]}/share').status_code == 200
    share("Revised study reported 55.")
    user = reviewer
    assert client.get(citation).status_code == 404
    assert client.get(original_capture).status_code == 404
    assert client.get(f"{endpoint}/citations").json() == []


def test_lineage_relationships_and_export_follow_visibility(monkeypatch):
    from app.routes.administration import _collection
    from app.routes.research import _key
    from app.routes.research_workspaces import PROMPT_RUNS

    token = uuid4().hex
    owner = User(id=f"owner-{token}", username="owner", email="owner@example.test")
    reviewer = User(id=f"reviewer-{token}", username="reviewer", email="reviewer@example.test")
    user = owner
    db = db_client.db
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    client = TestClient(app)
    root = "/api/v1/research"
    workspace = client.post(f"{root}/workspaces", json={"title": "Citation authorization"}).json()["id"]
    endpoint = f"{root}/workspaces/{workspace}"
    _collection(db, "research_workspace_access").insert({
        "_key": _key(workspace, reviewer.id), "workspace_id": workspace, "subject_id": reviewer.id, "role": "viewer",
    })

    def attach(name, visibility="shared"):
        source = client.post(f"{root}/sources", json={
            "title": name, "url": f"https://example.test/{token}/{name}", "visibility": visibility,
        }).json()["id"]
        response = client.put(f"{endpoint}/attachments", json={
            "source_id": source, "audience": "workspace" if visibility == "shared" else "personal",
            "excerpt": f"{name} sensitive passage", "locator": "Section 1",
        })
        assert response.status_code == 200, response.text
        return source

    direct, repeated, private = attach("Direct"), attach("Repeated"), attach("Private", "private")
    relationships = f"{endpoint}/source-relationships"
    edge = {"source_id": repeated, "related_source_id": direct, "kind": "syndicated_from"}
    stored = client.put(relationships, json=edge)
    assert stored.status_code == 200, stored.text
    assert client.put(relationships, json=edge).json() == stored.json()
    assert client.put(relationships, json=edge | {"source_id": private}).status_code == 404
    attachment = _collection(db, "research_attachments").get(_key(workspace, direct, "workspace", ""))
    run_id = uuid4().hex
    _collection(db, PROMPT_RUNS).insert({
        "_key": run_id, "workspace_id": workspace, "owner_id": reviewer.id,
        "sources": {"1": {"title": "Direct", "source_id": direct, "excerpt": attachment["excerpt"],
                          "audience": "workspace", "evidence_version": attachment["evidence_version"]}},
    })
    citations = f"{endpoint}/citations"
    historical = f"{citations}/prompt/{run_id}/1"
    assert client.get(historical).status_code == 404
    user = reviewer
    assert client.put(relationships, json=edge).status_code in (403, 404)
    assert client.get(relationships).json() == [stored.json()]
    assert client.get(historical).json()["excerpt"] == "Direct sensitive passage"
    assert [item["source_id"] for item in client.get(citations).json()] == [direct]
    user = owner
    revoked = client.delete(f"{endpoint}/attachments/{direct}/share")
    assert revoked.status_code == 200, revoked.text
    user = reviewer
    assert client.get(historical).status_code == 404
    assert client.get(citations, params={"q": "sensitive passage"}).json() == []
    assert client.get(relationships).json() == []


def test_pdf_passages_preserve_physical_page_number():
    from types import SimpleNamespace
    from app.services.source_reader import pdf_passages

    reader = SimpleNamespace(pages=[
        SimpleNamespace(extract_text=lambda: ""),
        SimpleNamespace(extract_text=lambda: "Text on the second page."),
    ])
    assert pdf_passages(reader) == ({"locator": "Page 2", "text": "Text on the second page."},)


def test_source_assessments_private_shared_and_revoked(monkeypatch):
    from app.routes.research import _key
    from app.routes.research_workspaces import PROMPT_RUNS
    from app.routes.administration import _collection

    token = uuid4().hex
    owner = User(id=f"owner-{token}", username="owner", email="owner@example.test")
    reviewer = User(id=f"reviewer-{token}", username="reviewer", email="reviewer@example.test")
    user = owner
    db = db_client.db
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    client = TestClient(app)
    root = "/api/v1/research/workspaces"
    workspace = client.post(root, json={"title": "Assessment test"}).json()["id"]
    endpoint = f"{root}/{workspace}/source-assessments"
    _collection(db, "research_workspace_access").insert({
        "_key": _key(workspace, reviewer.id), "workspace_id": workspace, "subject_id": reviewer.id, "role": "contributor",
    })
    targets = {}
    for person in (owner, reviewer):
        run = uuid4().hex
        _collection(db, PROMPT_RUNS).insert({
            "_key": run, "workspace_id": workspace, "owner_id": person.id,
            "sources": {"1": {"title": "Public research", "url": f"https://example.test/{token}"}},
        })
        targets[person.id] = {"run_id": run, "kind": "prompt", "number": 1}

    def save(usefulness, shared=False):
        response = client.put(endpoint, json=targets[user.id] | {
            "usefulness": usefulness, "relevance": 0.7, "tags": ["forecast"], "rationale": "Scenario data",
            "shared": shared,
        })
        assert response.status_code == 200, response.text

    def read():
        response = client.get(endpoint, params=targets[user.id])
        assert response.status_code == 200, response.text
        return {item["reviewer"]: item for item in response.json()["items"]}

    save(0.8)
    user = reviewer
    assert read() == {}
    save(0.3)
    user = owner
    assert set(read()) == {"owner"}
    save(0.9, shared=True)
    user = reviewer
    assert read()["owner"]["usefulness"] == 0.9
    assert read()["reviewer"]["usefulness"] == 0.3
    user = owner
    save(0.9, shared=False)
    user = reviewer
    assert set(read()) == {"reviewer"}
    _collection(db, "research_workspace_access").update({"_key": _key(workspace, reviewer.id), "excluded": True})
    assert client.get(endpoint, params=targets[reviewer.id]).status_code == 404


def test_hybrid_evidence_uses_authorized_stored_vectors_and_falls_back(monkeypatch):
    from app.routes.administration import _collection
    from app.routes.research import _key
    from app.services import research_passages as index

    token = uuid4().hex
    owner = User(id=f"owner-{token}", username="owner", email="owner@example.test")
    guest = User(id=f"guest-{token}", username="guest", email="guest@example.test")
    user = owner
    db = db_client.db
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    monkeypatch.setattr(index, "embed", lambda texts, _: [[1.0, 0.0] for text in texts])
    client = TestClient(app)
    root = "/api/v1/research"
    workspace = client.post(f"{root}/workspaces", json={"title": "Vector test"}).json()["id"]
    response = client.post(f"{root}/workspaces/{workspace}/source-captures", data={"title": "Nozzle test"}, files={
        "file": ("nozzle.md", b"# Cooling\nSpray nozzles regulate steel strand cooling.", "text/markdown"),
    })
    assert response.status_code == 201, response.text
    version = response.json()["capture_version"]
    index.index_pending(db, version)
    index.index_pending(db, version)
    indexed = list(db.collection(index.PASSAGES).find({"capture_version": version}))
    assert len(indexed) == 1 and indexed[0]["dimension"] == 2
    request = {"query": "temperature regulation", "workspace_id": workspace, "anchor": version}
    for mode in ("graph", "vector", "hybrid"):
        result = client.post(f"{root}/evidence-query", json=request | {"mode": mode})
        assert result.status_code == 200, result.text
        assert result.json()["results"][0]["capture_version"] == version
        assert result.json()["results"][0]["path"][-1]["relationship"] == "contains_passage"
    monkeypatch.setattr(index, "embed", lambda *_: [[1.0, 0.0, 0.0]])
    result = client.post(f"{root}/evidence-query", json=request | {"query": "nozzles"}).json()
    assert result["fallback"] and result["results"][0]["signals"]["cosine"] is None
    new_profile = index.PROFILE + "/next"
    monkeypatch.setattr(index, "PROFILE", new_profile)
    index.index_pending(db, version)
    updated = db.collection(index.PASSAGES).get(indexed[0]["_key"])
    assert updated["dimension"] == 3 and updated["embedding_profile"] == new_profile
    _collection(db, "research_workspace_access").insert({
        "_key": _key(workspace, guest.id), "workspace_id": workspace, "subject_id": guest.id, "role": "viewer",
    })
    user = guest
    result = client.post(f"{root}/evidence-query", json=request)
    assert result.status_code == 200, result.text
    assert result.json()["results"] == []


def test_shared_capture_retrieval_follows_workspace_grant(monkeypatch):
    from app.routes.research import _key
    from app.routes.research_workspaces import PROMPT_RUNS
    from app.routes.administration import _collection
    from app.services import source_reader

    key = uuid4().hex
    owner = User(id=f"owner-{key}", username="owner", email="owner@example.test")
    guest = User(id=f"guest-{key}", username="guest", email="guest@example.test")
    user = owner
    db = db_client.db
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    monkeypatch.setattr(source_reader, "capture_source", lambda url, **_: source_reader.SourceCapture(
        url, "text/plain", b"Caster passage.", "Caster passage.",
    ))
    client = TestClient(app)
    root = "/api/v1/research"
    workspace = client.post(f"{root}/workspaces", json={"title": "Shared capture test"}).json()["id"]
    path = f"{root}/workspaces/{workspace}"
    _collection(db, "research_workspaces").update({"_key": workspace, "organization_id": key})
    row = client.post(f"{path}/source-captures", data={
        "title": "Public caster source", "url": f"https://example.test/{key}", "public": "true",
    }).json()
    version = row["capture_version"]
    run_id = uuid4().hex
    _collection(db, PROMPT_RUNS).insert({
        "_key": run_id, "workspace_id": workspace, "owner_id": owner.id, "sources": {"1": row},
    })
    member = _key(workspace, guest.id)
    _collection(db, "research_workspace_access").insert({
        "_key": member, "workspace_id": workspace, "subject_id": guest.id, "role": "viewer",
    })
    query = {"query": "caster", "organization_id": key, "mode": "graph", "relationship": "has_capture"}
    user = guest
    assert client.post(f"{root}/evidence-query", json=query).json()["results"] == []
    user = owner
    response = client.put(f"{path}/reference-evidence", json={"run_id": run_id, "kind": "prompt", "number": 1})
    assert response.status_code == 200, response.text
    user = guest
    assert client.post(f"{root}/evidence-query", json=query).json()["results"][0]["capture_version"] == version
    assert client.get(f"{path}/source-captures/{version}").status_code == 200
    user = owner
    response = client.delete(f"{path}/attachments/{row['source_id']}/share")
    assert response.status_code == 200, response.text
    user = guest
    assert client.get(f"{path}/source-captures/{version}").status_code == 404
    assert client.post(f"{root}/evidence-query", json=query).json()["results"] == []



def test_plain_prompt_uses_relevant_pinned_evidence_and_unrelated_prompt_searches_web(monkeypatch):
    from app.routes.research_workspaces import Analysis
    from app.services import research_ai, research_models, research_passages, strategy_proposals

    suffix = uuid4().hex
    user = User(id=f"owner-{suffix}", username="owner", email="owner@example.test")
    monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db_client.db)
    monkeypatch.setitem(app.dependency_overrides, get_current_active_user, lambda: user)
    monkeypatch.setattr(research_models, "resolve_model", lambda *_: "fixture")
    def unavailable_embedding(*_):
        raise ValueError("Unavailable")
    monkeypatch.setattr(research_passages, "embed", unavailable_embedding)
    monkeypatch.setattr(research_ai, "optimize_search", lambda *_: [])
    monkeypatch.setattr(research_ai, "search_publications", lambda *_, **__: [])
    def generate(schema, _, context, model, *_args, **_kwargs):
        if schema is strategy_proposals.ProposalExtraction:
            assert [source["number"] for source in context["evidence"]] == [1]
            return model, schema(proposals=[{
                "kind": "initiative", "title": "Trial seed moisture levels",
                "rationale": "Moisture affects germination.",
                "decision_basis": "Start a controlled tray trial to measure germination across moisture levels.",
                "sources": [1],
            }])
        assert schema is Analysis
        assert "seed moisture" in context["evidence"][1]["excerpt"]
        return model, schema(findings=[{"text": "The source reports that seed moisture affects germination.",
                                      "evidence": [1]}], questions=[])
    monkeypatch.setattr(research_ai, "generate", generate)
    client = TestClient(app)
    root = "/api/v1/research/workspaces"
    workspace = client.post(root, json={"title": "Automatic evidence fixture"}).json()["id"]
    path = f"{root}/{workspace}"
    captured = client.post(f"{path}/source-captures", data={"title": "Seed trial"}, files={
        "file": ("trial.md", b"# Results\nHigher seed moisture accelerates germination.", "text/markdown"),
    })
    assert captured.status_code == 201, captured.text
    reply = client.post(f"{path}/conversation", data={"prompt": "Does seed moisture affect germination?", "model": "fixture"})
    assert reply.status_code == 201, reply.text
    turn = reply.json()
    assert turn["kind"] == "prompt"
    assert turn["run"]["sources"]["1"]["capture_version"] == captured.json()["capture_version"]
    assert "Results" in turn["run"]["sources"]["1"]["locator"]
    assert [item["kind"] for item in turn["run"]["proposals"]] == ["initiative"]
    proposal = {"run_id": turn["run"]["id"], "kind": "prompt", "index": 0}
    assert client.post(f"{path}/strategy-proposals", json=proposal).json()["outcome"] == "created"
    assert client.post(f"{path}/strategy-proposals", json=proposal).json()["outcome"] == "existing"
    reply = client.post(f"{path}/conversation", data={"prompt": "What is the price of lithium?", "model": "fixture"})
    assert reply.status_code == 201 and reply.json()["kind"] == "search"
    explicit = client.post(f"{path}/conversation", data={"prompt": "Search for seed moisture studies", "model": "fixture"})
    assert explicit.status_code == 201 and explicit.json()["kind"] == "search"


def test_verified_risk_and_study_answers_extract_proposals_from_cited_evidence(monkeypatch):
    from app.services import publication_analysis as analysis, research_ai, research_models, strategy_proposals

    monkeypatch.setattr(research_models, "resolve_model", lambda *_: "fixture")
    finding = {"text": "Delayed detection allows minor faults to spread.", "sources": [2]}
    monkeypatch.setattr(analysis, "_verified_risks", lambda *_: [finding.copy()])
    monkeypatch.setattr(analysis.study_materials, "timed_table_comparison", lambda *_: [finding.copy()])

    def generate(schema, _instruction, context, model, output_schema, **_kwargs):
        assert schema is strategy_proposals.ProposalExtraction
        assert output_schema["$defs"]["StrategyCandidate"]["properties"]["sources"]["items"]["enum"] == [2]
        assert context["verified_findings"] == [finding]
        assert [source["number"] for source in context["evidence"]] == [2]
        return model, schema(proposals=[
            {"kind": "driver", "title": "Tighter reporting deadlines",
             "rationale": "Delayed detection allows faults to spread.",
             "decision_basis": "New deadlines require earlier detection of operational faults.", "sources": [2]},
            {"kind": "goal", "title": "Measure detection time",
             "rationale": "A baseline shows whether changes help.",
             "decision_basis": "Set a milestone to establish the baseline detection time.", "sources": [2]},
            {"kind": "initiative", "title": "Replace all sensors",
             "rationale": "This source did not contribute to the answer.",
             "decision_basis": "Replace sensors at every site before evaluating alternatives.", "sources": [1]},
        ])

    monkeypatch.setattr(research_ai, "generate", generate)
    sources = [
        {"title": "Uncited source", "excerpt": "A sensor inventory."},
        {"title": "Fault detection trial", "excerpt": "The trial linked delayed detection to fault spread."},
    ]
    risk_run = analysis.analyze(None, "What are the risks?", sources, "fixture", proposal_fallback=True)
    study_sources = [sources[0], sources[1] | {"evidence_level": "supplement"}]
    study_run = analysis.analyze(None, "What changed?", study_sources, "fixture", proposal_fallback=True, previous={})
    for run in (risk_run, study_run):
        assert run["synthesis"] == [finding]
        assert [item["kind"] for item in run["proposals"]] == ["driver", "goal"]
