from types import SimpleNamespace

import httpx

from app.services import user_directory


def test_directory_finds_enabled_keycloak_users_without_a_sextant_profile(monkeypatch):
    records = [
        {"id": "new-user", "username": "new", "enabled": True},
        {"id": "disabled", "username": "old", "enabled": False},
        {"id": "system", "username": "service-account-reader", "enabled": True},
        {"id": "other", "username": "other", "enabled": True},
    ]
    requests = []

    def respond(request):
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(200, json={"access_token": "test-token"})
        assert request.headers["Authorization"] == "Bearer test-token"
        if request.url.path.endswith("/users"):
            assert request.url.params["search"] == "new"
            return httpx.Response(200, json=records)
        return httpx.Response(200, json=next(user for user in records if request.url.path.endswith("/" + user["id"])))

    monkeypatch.setattr(user_directory.settings, "KEYCLOAK_DIRECTORY_CLIENT_SECRET", "fixture")
    monkeypatch.setattr(user_directory, "httpx", SimpleNamespace(
        Client=lambda **options: httpx.Client(transport=httpx.MockTransport(respond), **options),
        HTTPError=httpx.HTTPError,
    ))

    assert user_directory.find_keycloak_users("new", [], {"new-user"}) == records[:1]
    assert user_directory.find_keycloak_users("new", [], None) == [records[0], records[3]]
    assert user_directory.find_keycloak_users("", ["new-user", "other", ".."], None) == [records[0], records[3]]
    assert not any(request.url.path.endswith("/..") for request in requests)
