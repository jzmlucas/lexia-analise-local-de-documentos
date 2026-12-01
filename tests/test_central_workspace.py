from fastapi.testclient import TestClient

from app import main
from app.agents import choose_extractor
from app.calculations import Calculation, calculate


def test_calculator_uses_decimal_and_rejects_missing_rate():
    result = calculate(Calculation(operation="sum", values=["1.234,50", "2,50"], source_ids=["c1"]))
    assert result["result"] == "1237.00"
    assert result["source_ids"] == ["c1"]
    try:
        calculate(Calculation(operation="simple_interest", values=["100"], periods=12))
    except ValueError:
        pass
    else:
        raise AssertionError("Juros sem taxa precisam falhar")


def test_router_selects_bounded_extractors():
    assert choose_extractor.invoke("prova.pdf") == "pdf_text_with_ocr_fallback"
    assert choose_extractor.invoke("gravacao.m4a") == "transcription"
    assert choose_extractor.invoke("pagamentos.xlsx") == "spreadsheet"


def test_local_api_has_no_browser_login():
    with TestClient(main.app) as client:
        response = client.get("/")
    assert response.status_code == 200
    assert "WWW-Authenticate" not in response.headers


def test_review_invalidates_when_documents_change(monkeypatch):
    case = {"approved_documents": [["a", "hash-1"]]}
    monkeypatch.setattr(main, "_case_or_404", lambda _: case)
    monkeypatch.setattr(main.intelligence, "list_documents", lambda _: [{"id": "a", "sha256": "hash-1"}])
    assert main._approved("case")
    monkeypatch.setattr(main.intelligence, "list_documents", lambda _: [{"id": "a", "sha256": "hash-2"}])
    assert not main._approved("case")
