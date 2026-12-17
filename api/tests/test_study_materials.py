from io import BytesIO
from zipfile import ZipFile

from app.services import study_materials as materials
from app.services.source_reader import SourceCapture


def test_publisher_metadata_drives_full_text_and_supplement(monkeypatch):
    article = "https://journal.example/studies/plant-growth"
    supplement = "https://journal.example/assets/supplement.zip"
    body = b"""<html><main><h1>Methods</h1><p>Seed germination was recorded.</p>
      <h2>Results</h2><p>Greenhouse growth was recorded weekly.</p>
      <a href="/assets/supplement.zip">Supplementary data</a></main></html>"""
    zip_data = BytesIO()
    with ZipFile(zip_data, "w") as archive:
        archive.writestr("results.csv", "condition,seedlings\ncontrol,24\ntreated,42\n")
        archive.writestr("never-run.sh", "exit 99")
    def fetch(url, **_):
        if url == article:
            text = "Greenhouse Methods and Results. " * 150
            return SourceCapture(url, "text/html", body, text,
                                 ({"locator": "Results", "text": "Greenhouse growth was recorded weekly."},))
        assert url == supplement
        return SourceCapture(url, "application/zip", zip_data.getvalue(), "")
    monkeypatch.setattr(materials, "capture_source", fetch)
    results, history = materials.expand("What did the greenhouse experiment report?", [{
        "url": article, "title": "Greenhouse experiment", "excerpt": "Abstract only",
    }])
    data, full = results
    assert data["evidence_level"] == "supplement" and "Row 3\ntreated | 42" in data["excerpt"]
    assert full["evidence_level"] == "full text" and "Results" in full["excerpt"]
    assert [attempt["url"] for attempt in history] == [article, supplement]
    assert all(attempt["readable"] for attempt in history)


def test_publisher_xml_requires_matching_doi():
    payload = b"""<article xmlns:xlink="http://www.w3.org/1999/xlink">
       <article-id pub-id-type="doi">10.1234/example</article-id>
       <sec><title>Results</title><p>Reported values.</p></sec>
       <supplementary-material xlink:href="dataset.xlsx" />
    </article>"""
    sections, links = materials._xml_material(payload, "10.1234/example")
    assert sections[0]["locator"] == "Results"
    assert links == ["dataset.xlsx"]
    import pytest
    with pytest.raises(ValueError, match="did not match"):
        materials._xml_material(payload, "10.1234/unrelated")


def test_workbook_preserves_data_cells_and_requested_year():
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("xl/workbook.xml", """
          <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
                    xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
            <sheets><sheet name="Forecast" r:id="rId1"/></sheets>
          </workbook>""")
        archive.writestr("xl/_rels/workbook.xml.rels", """
          <Relationships><Relationship Id="rId1" Type="test/worksheet" Target="worksheets/sheet1.xml"/></Relationships>""")
        archive.writestr("xl/worksheets/sheet1.xml", """
          <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>
            <row r="1"><c r="B1"><v>2025</v></c><c r="C1"><v>2026</v></c></row>
            <row r="2"><c r="A2" t="inlineStr"><is><t>Conversion efficiency</t></is></c>
              <c r="B2"><v>0.63</v></c><c r="C2"><f>B2*2</f><v>0.72</v></c></row>
          </sheetData></worksheet>""")
    excerpt = materials._workbook(data.getvalue(), "What is the conversion efficiency in 2026?")
    assert "Forecast!C2 · 2026 (C1) · Conversion efficiency = 0.72" in excerpt
    assert "B2*2" not in excerpt and "0.63" not in excerpt


def test_evidence_fallback_keeps_companion_workbooks_together():
    from app.services.publication_analysis import _study_excerpt_fallback

    sources = [
        {"title": "Unrelated temperature field notes", "doi": "other", "number": 1,
         "excerpt": "Temperature measurements.", "evidence_level": "full text"},
        {"title": "Temperature field study", "doi": "one", "number": 2,
         "excerpt": "The methods and observations.", "evidence_level": "full text"},
        {"title": "Temperature simulation", "doi": "one", "number": 3,
         "excerpt": "Sheet1!A1 · 18 degrees", "evidence_level": "supplement"},
        {"title": "Cooling simulation", "doi": "one", "number": 4,
         "excerpt": "Sheet1!A1 · 15 degrees", "evidence_level": "supplement"},
    ]
    assert [item["sources"] for item in _study_excerpt_fallback("What was the temperature?", sources)] == [
        [3], [4], [2],
    ]


def test_compact_study_synthesis_keeps_only_numbers_in_selected_source(monkeypatch):
    from app.services import publication_analysis
    from app.services import research_ai

    rows = [
        {"number": 1, "doi": "paper", "title": "Cooling dataset", "locator": "Sheet!B3",
         "excerpt": "2026 cooling measurements. Run A: 17 °C. Run B: 21 °C.", "evidence_level": "supplement"},
        {"number": 2, "doi": "paper", "title": "Cooling article", "locator": "Results",
         "excerpt": "The test used identical conditions.", "evidence_level": "full text"},
    ]

    def generate(schema, _, context, model, reply_schema, **options):
        assert options["context_tokens"] == 3072
        assert reply_schema["properties"]["claims"]["items"]["properties"]["source"]["enum"] == [2, 1]
        assert 1 in context["passages"]
        return model, schema(claims=[
            {"source": 1, "text": "In 2026, Run A measured 17 °C versus 21 °C for Run B."},
            {"source": 1, "text": "In 2026, Run B measured 25 °C."},
            {"source": 9, "text": "This statement has no source."},
        ])

    monkeypatch.setattr(research_ai, "generate", generate)
    findings = publication_analysis._study_answer("Compare the 2026 cooling runs.", rows, "fixture")
    assert len(findings) == 1
    assert findings[0]["sources"] == [1]
    assert "17 °C" in findings[0]["supporting_quote"]


def test_timed_comparison_uses_same_condition_and_study_hour():
    sources = [
        {"number": 1, "doi": "study", "evidence_level": "full text",
         "excerpt": "At the selected morning hour (08:00), the study compared readings."},
        {"number": 2, "doi": "study", "evidence_level": "supplement", "locator": "Measurements.xlsx",
         "excerpt": "Sheet · C1: Sample A | E1: Sample B\n"
                    "Sheet · B2: HOUR | C2: MORNING | D2: EVENING | E2: MORNING | F2: EVENING\n"
                    "Sheet · B6: 08:00 | C6: 17.25 | D6: 4 | E6: 20 | F6: 2\n"
                    "Sheet · B7: 09:00 | C7: 30 | E7: 16"},
    ]
    claim, = materials.timed_table_comparison("Which sample was lowest at the selected morning hour?", sources)
    assert "Sample A" in claim["text"] and "17.25" in claim["text"]
    assert claim["sources"] == [2]
    assert "B6: 08:00" in claim["supporting_quote"] and "B7:" not in claim["supporting_quote"]
