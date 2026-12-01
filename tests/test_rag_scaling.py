"""Regression tests for hybrid retrieval and persistent conversation memory."""
import json
from contextlib import contextmanager

from app import intelligence


def test_rrf_rewards_results_present_in_multiple_retrievers():
    vector = [
        {"id": "shared", "document_id": "doc-a", "score": 0.92},
        {"id": "vector-only", "document_id": "doc-a", "score": 0.90},
    ]
    lexical = [
        {"id": "lexical-only", "document_id": "doc-b", "score": 8.0},
        {"id": "shared", "document_id": "doc-a", "score": 4.0},
    ]
    fused = intelligence._rrf_fuse(vector, lexical)
    assert fused[0]["id"] == "shared"
    assert set(fused[0]["retrieval_methods"]) == {"vector", "full_text"}
    assert len({item["id"] for item in fused}) == 3


def test_persistent_memory_is_scoped_to_case_and_conversation(monkeypatch):
    # SQL returns newest first; the memory resolver restores chronological order.
    rows = [
        {"memory": {"question": "E a multa?", "summary": "Multa prevista na cláusula 8.",
                    "topics": ["multa"], "document_ids": ["doc-a"], "evidence_ids": ["chunk-b"]}},
        {"memory": {"question": "Qual o prazo?", "summary": "Prazo citado no contrato.",
                    "topics": ["prazo"], "document_ids": ["doc-a"], "evidence_ids": ["chunk-a"]}},
    ]

    class Connection:
        def execute(self, query, params):
            assert params == ("case-1", "conversation-1")
            assert "case_id=%s AND conversation_id=%s" in query
            return self

        def fetchall(self):
            return rows

    @contextmanager
    def connect():
        yield Connection()

    monkeypatch.setattr(intelligence, "_connect", connect)
    memory = intelligence._persistent_memory("case-1", "conversation-1")
    assert [turn["question"] for turn in memory["turns"]] == ["Qual o prazo?", "E a multa?"]
    assert memory["topics"] == ["multa", "prazo"]
    assert memory["document_ids"] == ["doc-a"]
    assert memory["evidence_ids"] == ["chunk-a", "chunk-b"]


def test_memory_event_persists_only_source_linked_verified_findings():
    statements = []

    class Connection:
        def execute(self, query, params):
            statements.append((query, params))

    result = {
        "id": "answer-1", "case_id": "case-1", "conversation_id": "conversation-1",
        "question": "Qual o prazo contratual?",
        "findings": [{"text": "Prazo de 30 dias.", "sources": [
            {"source_id": "chunk-1", "document_id": "doc-1", "quote": "30 dias"}
        ]}],
    }
    intelligence._persist_memory_event(Connection(), result)
    assert len(statements) == 1
    memory = json.loads(statements[0][1][3])
    assert memory["document_ids"] == ["doc-1"]
    assert memory["evidence_ids"] == ["chunk-1"]
    assert memory["question"] == result["question"]


def test_hnsw_index_is_dimension_aware_and_skips_empty_database():
    statements = []

    class Transaction:
        def __enter__(self):
            return self
        def __exit__(self, exc_type, exc, tb):
            return False

    class Connection:
        def __init__(self, dimensions):
            self.dimensions = dimensions
        def execute(self, query):
            statements.append(query)
            if "SELECT DISTINCT vector_dims" in query:
                return self
            return self
        def fetchall(self):
            return [{"dimension": dim} for dim in self.dimensions]
        def transaction(self):
            return Transaction()

    intelligence._ensure_hnsw_indexes(Connection([768, 1024]))
    indexes = [query for query in statements if query.startswith("CREATE INDEX")]
    assert len(indexes) == 2
    assert "vector(768)" in indexes[0]
    assert "vector(1024)" in indexes[1]
    assert "WHERE vector_dims(embedding) = 768" in indexes[0]

    statements.clear()
    intelligence._ensure_hnsw_indexes(Connection([]))
    assert len(statements) == 1  # only the dimension discovery query


def test_hnsw_dimension_discovery_failure_does_not_break_database_startup():
    class Connection:
        def execute(self, query):
            raise RuntimeError("vector_dims unavailable")
    # The optional accelerator must never make the database/API unavailable.
    intelligence._ensure_hnsw_indexes(Connection())
