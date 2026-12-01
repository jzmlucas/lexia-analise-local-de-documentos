"""Grounding and case boundaries for the document intelligence flow."""
from contextlib import contextmanager

from app import intelligence


def test_entities_keep_source_locations_and_names_need_literal_quote(monkeypatch):
    pieces = [{"id": "p1", "location": "página 2", "content":
               "ACME Ltda. contratou Maria Silva por R$ 1.200,00 em 12/03/2026. Processo 1234567-89.2026.8.26.0001."}]
    entities = intelligence._entities(pieces)
    assert {item["type"] for item in entities} == {"valor", "data", "processo"}
    assert all(item["location"] == "página 2" for item in entities)

    class Response:
        entities = [
            intelligence.NamedEntity(type="pessoa", value="Maria Silva", source_id="p1", quote="Maria Silva"),
            intelligence.NamedEntity(type="organizacao", value="Empresa inventada", source_id="p1", quote="ACME Ltda."),
        ]

    monkeypatch.setattr(intelligence.llm, "_request", lambda *args: Response())
    assert [item["value"] for item in intelligence._named_entities(pieces)] == ["Maria Silva"]


def test_answer_discards_unverifiable_claims_and_retains_page(monkeypatch):
    case_id = "a" * 32
    doc_id = "b" * 32
    monkeypatch.setattr(intelligence.storage, "get_case", lambda value: {"id": value})
    monkeypatch.setattr(intelligence, "list_documents", lambda value: [{"id": doc_id,
        "name": "contrato.pdf", "sha256": "hash", "embedding_model": "ollama:nomic-embed-text"}])
    monkeypatch.setattr(intelligence, "embedding_model", lambda: "ollama:nomic-embed-text")
    monkeypatch.setattr(intelligence.library, "search", lambda *args, **kwargs: [])
    monkeypatch.setattr(intelligence, "_retrieve", lambda *args, **kwargs: [{"id": "chunk1",
        "document_id": doc_id, "name": "contrato.pdf", "location": "página 3 · trecho 1",
        "content": "O pagamento ocorrerá em 30 dias.", "score": 0.9}])
    generated = intelligence.GroundedAnswer(findings=[
        intelligence.Finding(text="Pagamento em 30 dias.", sources=[
            intelligence.Source(id="chunk1", quote="pagamento ocorrerá em 30 dias")]),
        intelligence.Finding(text="Pagamento em 2 dias.", sources=[
            intelligence.Source(id="chunk1", quote="pagamento ocorrerá em 2 dias")]),
    ])
    monkeypatch.setattr(intelligence.llm, "_request", lambda *args: generated)

    class Connection:
        def execute(self, *args):
            return None

    @contextmanager
    def connect():
        yield Connection()

    monkeypatch.setattr(intelligence, "_connect", connect)
    result = intelligence.answer(case_id, "Qual o prazo?", [doc_id])
    assert result["rejected_findings"] == 1
    assert len(result["findings"]) == 1
    assert result["findings"][0]["sources"][0]["location"] == "página 3 · trecho 1"


def test_answer_includes_verified_library_reference(monkeypatch):
    case_id, doc_id = "a" * 32, "b" * 32
    monkeypatch.setattr(intelligence.storage, "get_case", lambda value: {"id": value})
    monkeypatch.setattr(intelligence, "list_documents", lambda value: [{"id": doc_id,
        "name": "caso.pdf", "embedding_model": "ollama:nomic-embed-text"}])
    monkeypatch.setattr(intelligence, "embedding_model", lambda: "ollama:nomic-embed-text")
    monkeypatch.setattr(intelligence, "_retrieve", lambda *args, **kwargs: [{"id": "case-1",
        "document_id": doc_id, "name": "caso.pdf", "location": "página 1",
        "content": "Prazo de dez dias.", "score": 0.9}])
    monkeypatch.setattr(intelligence.library, "search", lambda *args, **kwargs: [{
        "chunk_id": "ref-1", "document_id": "c" * 32, "name": "referencia.txt",
        "location": "trecho 1", "excerpt": "Regra geral de quinze dias.",
        "score": 1, "category": "outros"}])
    monkeypatch.setattr(intelligence.llm, "_request", lambda *args: intelligence.GroundedAnswer(
        findings=[intelligence.Finding(text="A referência menciona quinze dias.", sources=[
            intelligence.Source(id="library:ref-1", quote="Regra geral de quinze dias.")])]))

    class Connection:
        def execute(self, *args):
            return None

    @contextmanager
    def connect():
        yield Connection()

    monkeypatch.setattr(intelligence, "_connect", connect)
    result = intelligence.answer(case_id, "Qual o prazo?", [])
    assert result["documents"][0]["id"] == doc_id
    assert result["findings"][0]["sources"][0]["source_type"] == "library"
    assert result["findings"][0]["sources"][0]["category"] == "outros"
    assert result["coverage"]["total_documents"] == 1
    assert result["coverage"]["retrieved_documents"] == 1
    assert result["coverage"]["cited_documents"] == 0
    assert result["coverage"]["library_documents"] == 1
    assert result["coverage"]["without_retrieved_text"] == []
    assert result["coverage"]["without_citation"] == ["caso.pdf"]
    assert result["coverage"]["analysis_scope"] == "focused_retrieval"


def test_office_name_uses_labeled_library_document_not_unrelated_case(monkeypatch):
    case_id = "a" * 32
    docs = [{"id": str(i) * 32, "name": f"0{i}_peca.txt", "chunks": 1,
             "embedding_model": "ollama:nomic-embed-text"} for i in range(1, 7)]
    monkeypatch.setattr(intelligence.storage, "get_case", lambda value: {"id": value})
    monkeypatch.setattr(intelligence, "list_documents", lambda value: docs)
    monkeypatch.setattr(intelligence, "embedding_model", lambda: "ollama:nomic-embed-text")
    monkeypatch.setattr(intelligence, "_retrieve", lambda *args, **kwargs:
        (_ for _ in ()).throw(AssertionError("Case retrieval should not replace library identity")))
    monkeypatch.setattr(intelligence.library, "search", lambda *args, **kwargs: [{
        "chunk_id": "ref-1", "document_id": "f" * 32,
        "name": "Documentacao_Escritorio.docx", "category": "outros",
        "location": "trecho 1", "score": 10,
        "excerpt": "CENÁRIO DE DEMONSTRAÇÃO | IDENTIFICAÇÃO\n"
                   "Escritório fictício | Almeida, Torres & Nogueira Advocacia\n"}])
    # Even an irrelevant negative model answer must not override an explicit label.
    monkeypatch.setattr(intelligence.llm, "_request", lambda *args: intelligence.GroundedAnswer(
        findings=[intelligence.Finding(text="O nome não consta.", sources=[
            intelligence.Source(id="library:ref-1", quote="CENÁRIO DE DEMONSTRAÇÃO")])]))
    class Connection:
        def execute(self, *args):
            return None
    @contextmanager
    def connect():
        yield Connection()
    monkeypatch.setattr(intelligence, "_connect", connect)

    result = intelligence.answer(case_id, "qual o nome desse escritório de advocacia?", [])
    assert result["scope"] == "library"
    assert result["mode"] == "literal"
    assert result["documents"] == []
    assert "Almeida, Torres & Nogueira Advocacia" in result["findings"][0]["text"]
    assert "fictício" in result["findings"][0]["text"]
    assert result["findings"][0]["sources"][0]["source_type"] == "library"
    assert result["coverage"]["total_documents"] == 0


def test_followup_uses_same_case_history_only_as_context(monkeypatch):
    case_id, doc_id = "a" * 32, "b" * 32
    conversation_id = "c" * 8 + "-" + "c" * 4 + "-" + "c" * 4 + "-" + "c" * 4 + "-" + "c" * 12
    monkeypatch.setattr(intelligence.storage, "get_case", lambda value: {"id": value})
    monkeypatch.setattr(intelligence, "list_documents", lambda value: [{"id": doc_id,
        "name": "contrato.pdf", "embedding_model": "ollama:nomic-embed-text"}])
    monkeypatch.setattr(intelligence, "embedding_model", lambda: "ollama:nomic-embed-text")
    searched = []
    monkeypatch.setattr(intelligence, "_retrieve", lambda case, question, ids, **kwargs: searched.append(question) or [{
        "id": "chunk1", "document_id": doc_id, "name": "contrato.pdf",
        "location": "página 1", "content": "O prazo é de trinta dias.", "score": 0.8}])
    monkeypatch.setattr(intelligence.library, "search", lambda *args, **kwargs: [])
    calls = []
    def generate(model, system, prompt, schema):
        calls.append((system, prompt))
        return intelligence.GroundedAnswer(findings=[intelligence.Finding(
            text="O prazo é de trinta dias.", sources=[intelligence.Source(
                id="chunk1", quote="O prazo é de trinta dias.")])])
    monkeypatch.setattr(intelligence.llm, "_request", generate)

    class Connection:
        def execute(self, query, params):
            self.query, self.params = query, params
            return self
        def fetchall(self):
            return [{"question": "Qual o prazo?", "result": {"findings": [{
                "text": "O prazo é de trinta dias."}]}}]

    @contextmanager
    def connect():
        yield Connection()

    monkeypatch.setattr(intelligence, "_connect", connect)
    result = intelligence.answer(case_id, "Explique melhor esse prazo", [], conversation_id=conversation_id)
    assert searched == ["Qual o prazo? Explique melhor esse prazo"]
    assert "Você é a LexIA" in calls[0][0]
    assert "Histórico para referência linguística" in calls[0][1]
    assert result["conversation_id"] == conversation_id
    assert result["coverage"]["cited_documents"] == 1



def test_focused_llm_failure_returns_clearly_labeled_verified_excerpts(monkeypatch):
    case_id, doc_id = "a" * 32, "b" * 32
    document = {"id": doc_id, "name": "contrato.txt",
                "embedding_model": "ollama:nomic-embed-text"}
    source = {"id": "chunk-prazo", "document_id": doc_id, "name": "contrato.txt",
              "location": "trecho 1", "content": "O prazo contratual é de 30 dias.", "score": 0.8}
    monkeypatch.setattr(intelligence.storage, "get_case", lambda value: {"id": value})
    monkeypatch.setattr(intelligence, "list_documents", lambda value: [document])
    monkeypatch.setattr(intelligence, "embedding_model", lambda: "ollama:nomic-embed-text")
    monkeypatch.setattr(intelligence, "_retrieve", lambda *args, **kwargs: [source])
    monkeypatch.setattr(intelligence.library, "search", lambda *args, **kwargs: [])
    monkeypatch.setattr(intelligence.llm, "_request", lambda *args: intelligence.GroundedAnswer())

    class Connection:
        def execute(self, *args): return None

    @contextmanager
    def connect():
        yield Connection()

    monkeypatch.setattr(intelligence, "_connect", connect)
    result = intelligence.answer(case_id, "Qual o prazo?", [doc_id])
    assert result["mode"] == "excerpts"
    assert result["findings"][0]["sources"][0]["quote"] == "O prazo contratual é de 30 dias."


def test_retrieval_does_not_force_irrelevant_documents_into_focused_context(monkeypatch):
    monkeypatch.setattr(intelligence, "embedding_model", lambda: "ollama:nomic-embed-text")
    monkeypatch.setattr(intelligence, "embed", lambda *args, **kwargs: [[0.1, 0.2]])

    class Cursor:
        def __init__(self, rows):
            self.rows = rows
        def fetchall(self):
            return self.rows

    class Connection:
        def execute(self, query, params):
            if "ORDER BY (c.embedding" in query:
                return Cursor([{"id": "a1", "document_id": "a", "score": 0.9}])
            if "websearch_to_tsquery" in query:
                return Cursor([])
            if "ILIKE ANY" in query:
                return Cursor([])
            raise AssertionError(query)

    @contextmanager
    def connect():
        yield Connection()

    monkeypatch.setattr(intelligence, "_connect", connect)
    found = intelligence._retrieve("case", "ABC", ["a", "b", "c"])
    assert [item["document_id"] for item in found] == ["a"]


def test_broad_question_recovers_analysis_from_all_six_documents(monkeypatch):
    case_id = "a" * 32
    docs = [{"id": str(i) * 32, "name": f"0{i}_peca.txt", "chunks": 1,
             "embedding_model": "ollama:nomic-embed-text"} for i in range(1, 7)]
    sources = [{"id": f"source-{i}", "document_id": doc["id"], "name": doc["name"],
                "location": "trecho 1", "content": f"O documento {i} registra o fato {i} do caso.",
                "score": 0.8} for i, doc in enumerate(docs, 1)]
    monkeypatch.setattr(intelligence.storage, "get_case", lambda value: {"id": value})
    monkeypatch.setattr(intelligence, "list_documents", lambda value: docs)
    monkeypatch.setattr(intelligence, "embedding_model", lambda: "ollama:nomic-embed-text")
    monkeypatch.setattr(intelligence, "_load_document_sources", lambda case, doc_id, limit:
        ([next(source for source in sources if source["document_id"] == doc_id)], 1))
    monkeypatch.setattr(intelligence.library, "search", lambda *args, **kwargs: [])
    calls = []
    def generate(model, system, prompt, schema):
        calls.append(prompt)
        if "Analise especificamente" not in prompt:
            return intelligence.GroundedAnswer()
        number = int(prompt.split("Analise especificamente o documento 0")[1][0])
        return intelligence.GroundedAnswer(findings=[intelligence.Finding(
            text=f"A peça {number} registra um fato do caso.",
            sources=[intelligence.Source(id=f"source-{number}",
                quote=f"O documento {number} registra o fato {number} do caso.")])])
    monkeypatch.setattr(intelligence.llm, "_request", generate)
    class Connection:
        def execute(self, *args):
            return None
    @contextmanager
    def connect():
        yield Connection()
    monkeypatch.setattr(intelligence, "_connect", connect)

    result = intelligence.answer(case_id, "Analise todos os documentos", [])
    assert result["mode"] == "analysis"
    assert len(result["findings"]) == 6
    assert result["coverage"]["cited_documents"] == 6
    assert not result["coverage"]["without_citation"]
    assert len(calls) == 6  # cada documento é lido em um lote integral
    assert result["coverage"]["analyzed_chunks"] == 6
    assert result["coverage"]["complete"] is True



def test_full_document_read_processes_every_chunk_in_bounded_batches(monkeypatch):
    case_id, doc_id = "a" * 32, "b" * 32
    document = {"id": doc_id, "name": "contrato.pdf", "chunks": 7,
                "embedding_model": "ollama:nomic-embed-text"}
    sources = [{
        "id": f"chunk-{index}", "document_id": doc_id, "name": "contrato.pdf",
        "location": f"página {index}", "content": f"Cláusula {index}: obrigação documentada.",
        "score": 0.8,
    } for index in range(1, 8)]
    monkeypatch.setattr(intelligence.storage, "get_case", lambda value: {"id": value})
    monkeypatch.setattr(intelligence, "list_documents", lambda value: [document])
    monkeypatch.setattr(intelligence, "embedding_model", lambda: "ollama:nomic-embed-text")
    monkeypatch.setattr(intelligence, "_load_document_sources",
        lambda case, doc, limit: (sources[:limit], len(sources)))
    monkeypatch.setattr(intelligence.library, "search", lambda *args, **kwargs: [])
    monkeypatch.setenv("LEXIA_ANALYSIS_BATCH_CHUNKS", "2")
    calls = []

    def generate(model, system, prompt, schema):
        calls.append(prompt)
        source = next(item for item in sources if f"FONTE_ID: {item['id']}" in prompt)
        return intelligence.GroundedAnswer(findings=[intelligence.Finding(
            title=f"Cláusula {source['location']}",
            text=f"O trecho registra a obrigação da {source['location']}.",
            sources=[intelligence.Source(id=source["id"], quote=source["content"])],
        )])

    monkeypatch.setattr(intelligence.llm, "_request", generate)

    class Connection:
        def execute(self, *args): return None

    @contextmanager
    def connect():
        yield Connection()

    monkeypatch.setattr(intelligence, "_connect", connect)
    result = intelligence.answer(case_id, "Analise o documento", [])
    assert len(calls) == 4
    assert all(any(f"FONTE_ID: chunk-{index}" in prompt for prompt in calls) for index in range(1, 8))
    assert result["coverage"]["total_chunks"] == 7
    assert result["coverage"]["analyzed_chunks"] == 7
    assert result["coverage"]["complete"] is True
    assert result["findings"]



def test_truncated_llm_batch_is_split_and_all_sources_are_processed(monkeypatch):
    sources = [
        {"id": "source-a", "document_id": "doc", "name": "relatorio.pdf",
         "location": "página 1", "content": "O relatório registra o valor de R$ 100,00."},
        {"id": "source-b", "document_id": "doc", "name": "relatorio.pdf",
         "location": "página 2", "content": "O relatório registra a data de 10/03/2026."},
    ]
    calls = []

    def generate(model, system, prompt, schema):
        calls.append(prompt)
        source_ids = [source["id"] for source in sources if f"FONTE_ID: {source['id']}" in prompt]
        if len(source_ids) > 1:
            raise intelligence.llm.LLMTruncated("simulated truncation")
        source = next(item for item in sources if item["id"] == source_ids[0])
        return intelligence.GroundedAnswer(findings=[intelligence.Finding(
            text=f"O documento registra: {source['content']}",
            sources=[intelligence.Source(id=source["id"], quote=source["content"])],
        )])

    monkeypatch.setattr(intelligence.llm, "_request", generate)
    findings, gaps, rejected = intelligence._analyze_sources(
        "test-model", "analysis", "Analise o relatório",
        [{"id": "doc", "name": "relatorio.pdf"}], sources,
    )
    assert len(calls) == 3
    assert {source["source_id"] for item in findings for source in item["sources"]} == {
        "source-a", "source-b"
    }
    assert not gaps
    assert rejected == 0


def test_empty_model_output_is_not_presented_as_single_excerpt(monkeypatch):
    case_id, doc_id = "a" * 32, "b" * 32
    monkeypatch.setattr(intelligence.storage, "get_case", lambda value: {"id": value})
    monkeypatch.setattr(intelligence, "list_documents", lambda value: [{"id": doc_id,
        "name": "peca.txt", "embedding_model": "ollama:nomic-embed-text"}])
    monkeypatch.setattr(intelligence, "embedding_model", lambda: "ollama:nomic-embed-text")
    monkeypatch.setattr(intelligence, "_load_document_sources", lambda case, doc, limit: ([{
        "id": "source", "document_id": doc_id, "name": "peca.txt",
        "location": "trecho 1", "content": "Texto do documento para análise.", "score": 0.8}], 1))
    monkeypatch.setattr(intelligence.library, "search", lambda *args, **kwargs: [])
    monkeypatch.setattr(intelligence.llm, "_request", lambda *args: intelligence.GroundedAnswer())
    class Connection:
        def execute(self, *args):
            return None
    @contextmanager
    def connect():
        yield Connection()
    monkeypatch.setattr(intelligence, "_connect", connect)
    result = intelligence.answer(case_id, "Analise o documento", [])
    assert not result["findings"]
    assert result["coverage"]["complete"] is True
    assert result["document_coverage"][0]["status"] == "analyzed_no_findings"
    assert result["gaps"]


def test_incomplete_six_document_analysis_is_marked_partial(monkeypatch):
    case_id = "a" * 32
    docs = [{"id": str(i) * 32, "name": f"0{i}_peca.txt", "chunks": 1,
             "embedding_model": "ollama:nomic-embed-text"} for i in range(1, 7)]
    first_source = {"id": "source-1", "document_id": docs[0]["id"], "name": docs[0]["name"],
                    "location": "trecho 1", "content": "O documento 1 registra o fato 1 do caso.",
                    "score": 0.8}
    monkeypatch.setattr(intelligence.storage, "get_case", lambda value: {"id": value})
    monkeypatch.setattr(intelligence, "list_documents", lambda value: docs)
    monkeypatch.setattr(intelligence, "embedding_model", lambda: "ollama:nomic-embed-text")

    def load_document(case, doc_id, limit):
        if doc_id != docs[0]["id"]:
            raise RuntimeError("simulated database read failure")
        return [first_source], 1

    monkeypatch.setattr(intelligence, "_load_document_sources", load_document)
    monkeypatch.setattr(intelligence.library, "search", lambda *args, **kwargs: [])
    monkeypatch.setattr(intelligence.llm, "_request", lambda *args: intelligence.GroundedAnswer(
        findings=[intelligence.Finding(
            text="A primeira peça registra um fato.",
            sources=[intelligence.Source(id="source-1",
                quote="O documento 1 registra o fato 1 do caso.")],
        )]
    ))

    class Connection:
        def execute(self, *args):
            return None

    @contextmanager
    def connect():
        yield Connection()

    monkeypatch.setattr(intelligence, "_connect", connect)
    result = intelligence.answer(case_id, "Analise todos os documentos", [])
    assert result["mode"] == "partial"
    assert result["coverage"]["cited_documents"] == 1
    assert len(result["coverage"]["without_analysis"]) == 5
    assert result["coverage"]["complete"] is False
    assert len(result["processing_errors"]) == 5


def test_comparison_rejects_foreign_document(monkeypatch):
    case_id = "a" * 32
    monkeypatch.setattr(intelligence.storage, "get_case", lambda value: {"id": value})
    monkeypatch.setattr(intelligence, "list_documents", lambda value: [{"id": "b" * 32,
        "name": "a.pdf", "embedding_model": "ollama:nomic-embed-text"}])
    try:
        intelligence.answer(case_id, "Compare", ["b" * 32, "c" * 32], compare=True)
    except ValueError as exc:
        assert "Selecione documentos válidos" in str(exc)
    else:
        raise AssertionError("A comparison accepted a document from another case")


def test_extractive_fallback_keeps_each_payment_clause_and_source():
    docs = [{"id": "a", "name": "A.txt"}, {"id": "b", "name": "B.txt"}]
    sources = [
        {"id": "s1", "document_id": "a", "name": "A.txt", "location": "trecho 1",
         "content": "O pagamento ocorrerá em 30 dias. Outras regras.", "score": 0.8},
        {"id": "s2", "document_id": "b", "name": "B.txt", "location": "trecho 2",
         "content": "O pagamento ocorrerá em 15 dias. Outras regras.", "score": 0.7},
    ]
    findings, gaps = intelligence._extractive_findings(sources, docs,
        "Compare as cláusulas de pagamento", True)
    assert not gaps
    assert len(findings) == 2
    assert [item["sources"][0]["location"] for item in findings] == ["trecho 1", "trecho 2"]
    assert all(intelligence._quote_matches(item["sources"][0]["quote"], source["content"])
               for item, source in zip(findings, sources))


def test_retrieval_preserves_literal_hit_outside_semantic_top_twelve(monkeypatch):
    monkeypatch.setattr(intelligence, "embedding_model", lambda: "ollama:nomic-embed-text")
    monkeypatch.setattr(intelligence, "embed", lambda *args, **kwargs: [[0.1, 0.2]])
    semantic = [{"id": f"s{i}", "document_id": "doc", "score": 0.9 - i / 100}
                for i in range(20)]
    literal_hit = {"id": "exact", "document_id": "doc", "score": 0.0}

    class Cursor:
        def __init__(self, rows): self.rows = rows
        def fetchall(self): return self.rows

    class Connection:
        def execute(self, query, params):
            if "ORDER BY (c.embedding" in query:
                return Cursor(semantic)
            if "websearch_to_tsquery" in query:
                return Cursor([])
            if "ILIKE ANY" in query:
                return Cursor([literal_hit])
            raise AssertionError(query)

    @contextmanager
    def connect():
        yield Connection()

    monkeypatch.setattr(intelligence, "_connect", connect)
    found = intelligence._retrieve("case", "Qual o valor ABC-1234?", ["doc"])
    assert "exact" in {item["id"] for item in found}
    assert len(found) <= 12


def test_quote_normalization_tolerates_punctuation_and_unicode():
    source = "Valor: R$ 1.480,00 — entrega em 28/02/2026."
    quote = "valor R$1.480,00 entrega em 28-02-2026"
    assert intelligence._quote_matches(quote, source)
    assert intelligence._canonical_quote(quote, source) == "Valor: R$ 1.480,00 — entrega em 28/02/2026"


def test_one_invalid_citation_does_not_discard_other_valid_citations():
    source_map = {
        "good": {"id": "good", "document_id": "doc-1", "name": "contrato.pdf",
                 "location": "página 2", "content": "O prazo será de 30 dias."},
        "other": {"id": "other", "document_id": "doc-2", "name": "email.eml",
                  "location": "e-mail", "content": "A entrega ocorreu em 10/03/2026."},
    }
    generated = intelligence.GroundedAnswer(findings=[intelligence.Finding(
        title="Prazo e entrega",
        text="O contrato prevê 30 dias e o e-mail registra entrega em 10/03/2026.",
        sources=[
            intelligence.Source(id="good", quote="O prazo será de 30 dias"),
            intelligence.Source(id="other", quote="A entrega ocorreu em 11/03/2026"),
        ],
    )])
    findings, rejected = intelligence._verified_findings(generated, source_map)
    assert len(findings) == 1
    assert len(findings[0]["sources"]) == 1
    assert findings[0]["sources"][0]["quote"] == "O prazo será de 30 dias"
    assert rejected == 1
