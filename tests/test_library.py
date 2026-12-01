from types import SimpleNamespace

import pytest

from app import library
from app.ingestion import Chunk


def test_library_upload_search_and_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "ROOT", tmp_path / "biblioteca")
    extracted = SimpleNamespace(
        sha256="hash", total_pages=2, warnings=[],
        chunks=[Chunk("Rabc-P0002-T01", "Rabc", "lei.pdf", "página 2 · trecho 1",
                      "O contrato de prestação de serviços exige pagamento comprovado.")],
    )
    monkeypatch.setattr(library, "ingest_file", lambda *args: extracted)
    record = library.add_document("legislacao", "../lei.pdf", b"pdf",
                                  source_url="https://example.org/lei", territory="Brasil")
    folder = library.ROOT / "legislacao" / record["id"]
    assert (folder / "original.pdf").read_bytes() == b"pdf"
    assert (folder / "index.json").exists()
    assert record["name"] == "lei.pdf"
    hits = library.search("pagamento contrato")
    assert hits and hits[0]["document_id"] == record["id"]
    assert hits[0]["location"].startswith("página 2")
    assert library.delete_document("legislacao", record["id"])
    assert not folder.exists()


def test_library_rejects_invalid_category_and_url(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="Categoria"):
        library.add_document("../outside", "lei.txt", b"texto")
    with pytest.raises(ValueError, match="URL"):
        library.add_document("legislacao", "lei.txt", b"texto", source_url="http://example.org")



def test_library_does_not_compare_vectors_from_different_embedding_models(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "ROOT", tmp_path / "biblioteca")
    extracted = SimpleNamespace(
        sha256="hash", total_pages=1, warnings=[],
        chunks=[Chunk("Rabc-T01", "Rabc", "contrato.txt", "trecho 1",
                      "O prazo contratual é de trinta dias.")],
    )
    monkeypatch.setattr(library, "ingest_file", lambda *args: extracted)
    monkeypatch.setattr(library, "_embed_texts", lambda texts, query=False: [[1.0, 0.0] for _ in texts])
    monkeypatch.setattr(library, "_embedding_model", lambda: "provider:model-a")
    record = library.add_document("outros", "contrato.txt", b"texto")
    assert record["embedding_model"] == "provider:model-a"

    # Query model B has the same dimension but a different vector space.
    monkeypatch.setattr(library, "_embedding_model", lambda: "provider:model-b")
    hits = library.search("prazo contratual")
    assert hits and hits[0]["document_id"] == record["id"]
    # The lexical hit survives; incompatible vectors are not scored against one another.
    assert hits[0]["score"] == 2
