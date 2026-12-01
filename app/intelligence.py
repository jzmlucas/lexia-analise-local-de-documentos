"""Case-scoped document intelligence with traceable PostgreSQL/pgvector retrieval."""
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

import httpx
from docx import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
import psycopg
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from . import storage, library
from .ingestion import ingest_file
from . import llm, prompts

logger = logging.getLogger("lexia.intelligence")
SPLITTER = RecursiveCharacterTextSplitter(chunk_size=1800, chunk_overlap=220,
                                         separators=["\n\n", "\n", ". ", " ", ""])
DATA_ROOT = storage.ROOT / "documentos"
ENTITY_PATTERNS = {
    "processo": re.compile(r"\b\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}\b"),
    "cnpj": re.compile(r"\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b"),
    "cpf": re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b"),
    "valor": re.compile(r"\bR\$\s?\d[\d.]*,\d{2}\b"),
    "data": re.compile(r"\b\d{1,2}[/.]\d{1,2}[/.]\d{4}\b"),
}


class Source(BaseModel):
    id: str = Field(min_length=1, max_length=180)
    quote: str = Field(min_length=6, max_length=500)


class Finding(BaseModel):
    title: str = Field(default="", max_length=180)
    category: str = Field(default="informacao", max_length=80)
    nature: str = Field(default="documentado", max_length=40)
    text: str = Field(min_length=5, max_length=4000)
    sources: list[Source] = Field(default_factory=list)


class GroundedAnswer(BaseModel):
    """Saída flexível: o texto pode assumir a estrutura adequada a qualquer documento."""
    findings: list[Finding] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class NamedEntity(BaseModel):
    type: str
    value: str
    source_id: str
    quote: str


class NamedEntities(BaseModel):
    entities: list[NamedEntity] = Field(default_factory=list)


def _connect():
    url = os.getenv("DATABASE_URL", "")
    if not url:
        raise RuntimeError("DATABASE_URL ausente")
    return psycopg.connect(url, row_factory=dict_row, connect_timeout=5)


def _ensure_hnsw_indexes(conn) -> None:
    """Create one partial HNSW index per vector dimension present in the table."""
    try:
        dimensions = conn.execute("""SELECT DISTINCT vector_dims(embedding) AS dimension
            FROM intelligence_chunks WHERE embedding IS NOT NULL
            ORDER BY dimension LIMIT 16""").fetchall()
    except Exception:
        logger.exception("Could not inspect vector dimensions; continuing without HNSW indexes")
        return
    for row in dimensions:
        dimension = int(row["dimension"])
        if not 1 <= dimension <= 2000:
            logger.warning("Skipping HNSW index for unsupported vector dimension=%s", dimension)
            continue
        index_name = f"ix_intelligence_chunks_embedding_hnsw_{dimension}"
        statement = f"""CREATE INDEX IF NOT EXISTS {index_name}
            ON intelligence_chunks USING hnsw
            ((embedding::vector({dimension})) vector_cosine_ops)
            WITH (m=16, ef_construction=64)
            WHERE vector_dims(embedding) = {dimension}"""
        # Keep a failed optional index from aborting the schema transaction.
        try:
            with conn.transaction():
                conn.execute(statement)
        except Exception:
            logger.exception("Could not create HNSW index for dimension=%s; vector search will remain available", dimension)


def _ensure_fts_index(conn) -> None:
    """Keep full-text indexing optional so a missing dictionary cannot disable the API."""
    try:
        with conn.transaction():
            conn.execute("""CREATE INDEX IF NOT EXISTS ix_intelligence_chunks_content_fts
                ON intelligence_chunks USING gin (to_tsvector('portuguese', content))""")
    except Exception:
        logger.exception("Portuguese FTS index unavailable; literal retrieval remains available")


def init_db() -> None:
    with _connect() as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        conn.execute("""CREATE TABLE IF NOT EXISTS intelligence_documents (
            id text PRIMARY KEY, case_id text NOT NULL, name text NOT NULL,
            sha256 text NOT NULL, pages integer NOT NULL, ocr_pages jsonb NOT NULL,
            warnings jsonb NOT NULL, entities jsonb NOT NULL, embedding_model text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now())""")
        conn.execute("""CREATE TABLE IF NOT EXISTS intelligence_chunks (
            id text PRIMARY KEY, document_id text NOT NULL REFERENCES intelligence_documents(id) ON DELETE CASCADE,
            case_id text NOT NULL, location text NOT NULL, content text NOT NULL,
            embedding vector NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS intelligence_chunk_parents (
            id text PRIMARY KEY, document_id text NOT NULL REFERENCES intelligence_documents(id) ON DELETE CASCADE,
            case_id text NOT NULL, location text NOT NULL, content text NOT NULL)""")
        conn.execute("ALTER TABLE intelligence_chunks ADD COLUMN IF NOT EXISTS parent_id text")
        conn.execute("ALTER TABLE intelligence_chunks ADD COLUMN IF NOT EXISTS ordinal integer NOT NULL DEFAULT 1")
        conn.execute("ALTER TABLE intelligence_chunks ADD COLUMN IF NOT EXISTS content_hash text")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_intelligence_chunks_parent ON intelligence_chunks(parent_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_intelligence_case ON intelligence_documents(case_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_intelligence_documents_case_model ON intelligence_documents(case_id, embedding_model)")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_intelligence_chunks_case ON intelligence_chunks(case_id, document_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_intelligence_chunks_document_order ON intelligence_chunks(case_id, document_id, id)")
        # A raw vector column has no fixed typmod; index only concrete dimensions.
        conn.execute("DROP INDEX IF EXISTS ix_intelligence_chunks_embedding_hnsw")
        _ensure_hnsw_indexes(conn)
        _ensure_fts_index(conn)
        conn.execute("""CREATE TABLE IF NOT EXISTS intelligence_answers (
            id text PRIMARY KEY, case_id text NOT NULL, question text NOT NULL,
            kind text NOT NULL, result jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now())""")
        conn.execute("""CREATE TABLE IF NOT EXISTS intelligence_memory_events (
            id bigserial PRIMARY KEY, case_id text NOT NULL, conversation_id text NOT NULL,
            answer_id text NOT NULL UNIQUE, memory jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now())""")
        conn.execute("""CREATE INDEX IF NOT EXISTS ix_intelligence_memory_conversation
            ON intelligence_memory_events(case_id, conversation_id, created_at DESC)""")


def _embedding_provider() -> str:
    provider = os.getenv("LEXIA_EMBED_PROVIDER", "").strip().lower() or (
        "gemini" if llm.PRIMARY_PROVIDER == "gemini" else "ollama")
    if provider not in {"gemini", "ollama"}:
        raise ValueError("Provedor de embeddings inválido")
    if provider == "gemini" and os.getenv("LEXIA_ALLOW_CLOUD", "false").lower() != "true":
        raise ValueError("Embeddings em nuvem exigem LEXIA_ALLOW_CLOUD=true")
    return provider


def embedding_model() -> str:
    provider = _embedding_provider()
    model = (os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-001") if provider == "gemini"
             else os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text"))
    return provider + ":" + model


def embed(texts: list[str], *, query: bool = False) -> list[list[float]]:
    if _embedding_provider() == "ollama":
        # The existing local client checks the Ollama host allowlist.
        if llm.PRIMARY_PROVIDER == "ollama":
            return llm.embed_texts(texts)
        llm._assert_local()
        model = os.getenv("OLLAMA_EMBED_MODEL", "nomic-embed-text")
        with httpx.Client(timeout=120, trust_env=False) as client:
            result = []
            for item in texts:
                response = client.post(f"{llm.OLLAMA_URL}/api/embed", json={"model": model, "input": item[:7000]})
                response.raise_for_status()
                result.append(response.json()["embeddings"][0])
            return result
    key = os.getenv("GEMINI_API_KEY", "")
    if not key:
        raise ValueError("GEMINI_API_KEY ausente")
    model = os.getenv("GEMINI_EMBED_MODEL", "gemini-embedding-001")
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", model):
        raise ValueError("Modelo de embedding inválido")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:embedContent"
    vectors = []
    with httpx.Client(timeout=90, trust_env=False) as client:
        for item in texts:
            response = client.post(url, headers={"x-goog-api-key": key}, json={
                "model": f"models/{model}", "content": {"parts": [{"text": item[:7000]}]},
                "taskType": "RETRIEVAL_QUERY" if query else "RETRIEVAL_DOCUMENT",
                "outputDimensionality": 768,
            })
            if response.status_code >= 400:
                raise llm.LLMError(f"Gemini embedding HTTP {response.status_code}: {response.text[:200]}")
            vectors.append(response.json()["embedding"]["values"])
    return vectors


def _entities(chunks: list[dict]) -> list[dict]:
    entities, seen = [], set()
    for chunk in chunks:
        for kind, pattern in ENTITY_PATTERNS.items():
            for match in pattern.finditer(chunk["content"]):
                key = (kind, match.group().casefold())
                if key not in seen:
                    seen.add(key)
                    entities.append({"type": kind, "value": match.group(),
                                     "source_id": chunk["id"], "location": chunk["location"]})
                if len(entities) >= 150:
                    return entities
    return entities


def _named_entities(chunks: list[dict]) -> list[dict]:
    sample = chunks[:4]
    by_id = {piece["id"]: piece for piece in sample}
    context = "\n\n".join(f"FONTE {piece['id']}\n{piece['content']}" for piece in sample)
    generated = llm._request(llm.DEFAULT_MODEL,
        "Identifique somente nomes de pessoas e organizações explicitamente presentes no texto. "
        "Use type='pessoa' ou type='organizacao', copie o valor e uma citação literal curta que contenha o nome, "
        "e informe o source_id exato. Não infira nomes ausentes.", context, NamedEntities)
    found, seen = [], set()
    for item in generated.entities[:60]:
        source = by_id.get(item.source_id)
        key = (item.type, item.value.casefold())
        if (source and item.type in {"pessoa", "organizacao"} and
                _quote_matches(item.quote, source["content"]) and
                _quote_matches(item.value, item.quote) and key not in seen):
            seen.add(key)
            found.append({"type": item.type, "value": item.value, "source_id": item.source_id,
                          "location": source["location"], "quote": item.quote})
    return found


def add_document(case_id: str, name: str, data: bytes, *, enable_ocr: bool = True) -> dict:
    if not storage.get_case(case_id):
        raise ValueError("Caso inexistente")
    document_id = uuid4().hex
    extracted = ingest_file("D" + document_id[:8], name, data, enable_ocr)
    if not extracted.chunks:
        raise ValueError("Nenhum texto legível foi extraído")
    name = extracted.filename
    pieces = []
    parents = []
    for source in extracted.chunks:
        parent_id = f"{document_id}-{source.id}"
        parents.append({"id": parent_id, "location": source.location, "content": source.text})
        for index, content in enumerate(SPLITTER.split_text(source.text), 1):
            pieces.append({"id": f"{document_id}-{source.id}-{index:03d}",
                           "parent_id": parent_id, "ordinal": index,
                           "content_hash": __import__("hashlib").sha256(content.encode("utf-8")).hexdigest(),
                           "location": source.location, "content": content})
    model = embedding_model()
    vectors = embed([piece["content"] for piece in pieces])
    if len(vectors) != len(pieces) or any(not vector or len(vector) != len(vectors[0]) for vector in vectors):
        raise ValueError("Embeddings incompletos")
    entities = _entities(pieces)
    try:
        entities.extend(_named_entities(pieces))
    except Exception:
        logger.exception("Named entity extraction failed document_id=%s", document_id)
        extracted.warnings.append("Nomes de pessoas e organizações não puderam ser identificados automaticamente.")
    folder = DATA_ROOT / case_id / document_id
    folder.mkdir(parents=True, exist_ok=False)
    original = folder / ("original" + Path(name).suffix.lower())
    try:
        original.write_bytes(data)
        with _connect() as conn:
            # Mixed embedding versions are safe: retrieval filters vectors by model ID.
            conn.execute("""INSERT INTO intelligence_documents
                (id, case_id, name, sha256, pages, ocr_pages, warnings, entities, embedding_model)
                VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s)""",
                (document_id, case_id, name, extracted.sha256, extracted.total_pages,
                 json.dumps(extracted.ocr_pages), json.dumps(extracted.warnings), json.dumps(entities), model))
            for parent in parents:
                conn.execute("""INSERT INTO intelligence_chunk_parents
                    (id, document_id, case_id, location, content)
                    VALUES (%s,%s,%s,%s,%s)""",
                    (parent["id"], document_id, case_id, parent["location"], parent["content"]))
            for piece, vector in zip(pieces, vectors):
                conn.execute("""INSERT INTO intelligence_chunks
                    (id, document_id, case_id, location, content, embedding, parent_id, ordinal, content_hash)
                    VALUES (%s,%s,%s,%s,%s,%s::vector,%s,%s,%s)""",
                    (piece["id"], document_id, case_id, piece["location"], piece["content"],
                     "[" + ",".join(str(float(v)) for v in vector) + "]",
                     piece["parent_id"], piece["ordinal"], piece["content_hash"]))
            _ensure_hnsw_indexes(conn)
    except Exception:
        original.unlink(missing_ok=True)
        folder.rmdir()
        raise
    return {"id": document_id, "case_id": case_id, "name": name, "sha256": extracted.sha256,
            "pages": extracted.total_pages, "ocr_pages": extracted.ocr_pages,
            "warnings": extracted.warnings, "entities": entities, "chunks": len(pieces),
            "embedding_model": model}


def list_documents(case_id: str) -> list[dict]:
    if not storage.get_case(case_id):
        raise ValueError("Caso inexistente")
    with _connect() as conn:
        rows = conn.execute("""SELECT d.id, d.case_id, d.name, d.sha256, d.pages, d.ocr_pages,
            d.warnings, d.entities, d.embedding_model, d.created_at,
            (SELECT count(*) FROM intelligence_chunks c WHERE c.document_id=d.id) AS chunks
            FROM intelligence_documents d WHERE d.case_id=%s ORDER BY d.created_at DESC""",
            (case_id,)).fetchall()
    return [dict(row, created_at=row["created_at"].isoformat()) for row in rows]


def get_document(case_id: str, document_id: str) -> dict | None:
    storage._safe(case_id)
    storage._safe(document_id)
    with _connect() as conn:
        return conn.execute("SELECT * FROM intelligence_documents WHERE case_id=%s AND id=%s",
                            (case_id, document_id)).fetchone()


def delete_document(case_id: str, document_id: str) -> bool:
    doc = get_document(case_id, document_id)
    if not doc:
        return False
    with _connect() as conn:
        conn.execute("DELETE FROM intelligence_documents WHERE case_id=%s AND id=%s", (case_id, document_id))
    path = DATA_ROOT / case_id / document_id / ("original" + Path(doc["name"]).suffix.lower())
    path.unlink(missing_ok=True)
    if path.parent.exists():
        path.parent.rmdir()
    return True


def _normalize_quote_with_map(value: str) -> tuple[str, list[tuple[int, int]]]:
    """Normalize punctuation/spacing/Unicode while retaining offsets into the original text."""
    normalized, offsets = [], []
    for index, char in enumerate(value):
        expanded = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", char).casefold())
        for part in expanded:
            if unicodedata.category(part).startswith("M"):
                continue
            if part.isalnum():
                normalized.append(part)
                offsets.append((index, index + 1))
    return "".join(normalized), offsets


def _canonical_quote(quote: str, text: str) -> str | None:
    """Return the exact original substring matching a normalized model quotation."""
    needle, _ = _normalize_quote_with_map(quote)
    haystack, offsets = _normalize_quote_with_map(text)
    if len(needle) < 5:
        return None
    position = haystack.find(needle)
    if position < 0:
        return None
    start = offsets[position][0]
    end = offsets[position + len(needle) - 1][1]
    return text[start:end].strip()


def _quote_matches(quote: str, text: str) -> bool:
    return _canonical_quote(quote, text) is not None


def _conversation_context(case_id: str, conversation_id: str | None) -> list[dict]:
    if not conversation_id:
        return []
    with _connect() as conn:
        rows = conn.execute("""SELECT question, result FROM intelligence_answers
            WHERE case_id=%s AND result->>'conversation_id'=%s
            ORDER BY created_at DESC LIMIT 3""", (case_id, conversation_id)).fetchall()
    return list(reversed([{"question": row["question"],
        "findings": [item["text"] for item in row["result"].get("findings", [])[:3]]}
        for row in rows]))


def _persistent_memory(case_id: str, conversation_id: str | None) -> dict:
    """Load source-linked conversation memory. It is contextual, never evidence."""
    empty = {"turns": [], "topics": [], "document_ids": [], "evidence_ids": []}
    if not conversation_id:
        return empty
    try:
        with _connect() as conn:
            rows = conn.execute("""SELECT memory FROM intelligence_memory_events
                WHERE case_id=%s AND conversation_id=%s
                ORDER BY created_at DESC LIMIT 12""",
                (case_id, conversation_id)).fetchall()
    except Exception:
        logger.exception("Could not load persistent conversation memory")
        return empty
    turns, topics, documents, evidence = [], set(), set(), set()
    for row in reversed(rows):
        item = row.get("memory", {}) if isinstance(row, dict) else {}
        if not isinstance(item, dict):
            continue
        if item.get("question"):
            turns.append({"question": str(item["question"])[:500],
                          "summary": str(item.get("summary", ""))[:1000]})
        topics.update(str(value) for value in item.get("topics", [])[:12])
        documents.update(str(value) for value in item.get("document_ids", [])[:100])
        evidence.update(str(value) for value in item.get("evidence_ids", [])[:100])
    return {"turns": turns[-12:], "topics": sorted(topics)[:30],
            "document_ids": sorted(documents)[:100], "evidence_ids": sorted(evidence)[:100]}


def _persist_memory_event(conn, result: dict) -> None:
    conversation_id = result.get("conversation_id")
    if not conversation_id:
        return
    findings = result.get("findings", [])
    source_ids = sorted({source.get("source_id") for finding in findings
                         for source in finding.get("sources", []) if source.get("source_id")})
    document_ids = sorted({source.get("document_id") for finding in findings
                           for source in finding.get("sources", []) if source.get("document_id")})
    topics = list(dict.fromkeys(re.findall(r"[\wÀ-ÿ]{4,}", result.get("question", "").casefold())))[:12]
    summary = " ".join(finding.get("text", "")[:260] for finding in findings[:4])[:1000]
    memory = {"question": result.get("question", ""), "summary": summary,
              "topics": topics, "document_ids": document_ids, "evidence_ids": source_ids}
    conn.execute("""INSERT INTO intelligence_memory_events
        (case_id, conversation_id, answer_id, memory)
        VALUES (%s,%s,%s,%s::jsonb) ON CONFLICT (answer_id) DO NOTHING""",
        (result["case_id"], conversation_id, result["id"], json.dumps(memory, ensure_ascii=False)))


def _extractive_findings(sources: list[dict], selected: list[dict], question: str,
                         compare: bool) -> tuple[list[dict], list[str]]:
    terms = {term.casefold() for term in re.findall(r"[\wÀ-ÿ]{5,}", question)
             if term.casefold() not in {"quais", "esses", "estes", "estas", "entre", "sobre",
                                         "compare", "indique", "documentos", "contratos", "clausulas", "cláusulas"}}
    findings, gaps = [], []
    candidates = selected if compare else selected[:]
    for document in candidates:
        matches = []
        for source in sources:
            if source["document_id"] != document["id"]:
                continue
            for sentence in re.split(r"(?<=[.!?])\s+|\n+", source["content"]):
                sentence = sentence.strip()
                if len(sentence) < 12:
                    continue
                score = sum(term in sentence.casefold() for term in terms)
                if score:
                    matches.append((score, float(source["score"]), source, sentence))
        if matches:
            _, _, source, sentence = max(matches, key=lambda item: (item[0], item[1]))
            findings.append({
                "title": document["name"], "category": "trecho_relevante",
                "nature": "documentado",
                "text": f"{document['name']}: {sentence}", "sources": [{
                "source_id": source["id"], "document_id": source["document_id"],
                "document": source["name"], "location": source["location"], "quote": sentence}]})
        elif compare:
            gaps.append(f"Não foi localizado trecho diretamente relacionado à pergunta em {document['name']}.")
        if not compare and len(findings) >= 6:
            break
    return findings, gaps


def _verified_findings(generated: GroundedAnswer, source_map: dict[str, dict]) -> tuple[list[dict], int]:
    """Validate each citation independently; one bad reference must not discard good evidence."""
    findings, rejected = [], 0
    for finding in generated.findings:
        cited = []
        invalid_citations = 0
        unsupported_absence = bool(re.search(
            r"\b(n[aã]o\s+(?:consta|cont[eé]m|h[aá]|identifica|menciona|aparece)|aus[eê]ncia\s+de)\b",
            finding.text.casefold()))
        for citation in finding.sources:
            source = source_map.get(citation.id)
            if not source:
                invalid_citations += 1
                continue
            canonical = _canonical_quote(citation.quote, source["content"])
            if not canonical:
                invalid_citations += 1
                continue
            if unsupported_absence and not re.search(r"\b(n[aã]o|aus[eê]ncia|sem)\b", canonical.casefold()):
                invalid_citations += 1
                continue
            cited.append({
                "source_id": citation.id,
                "document_id": source["document_id"],
                "document": source["name"],
                "location": source["location"],
                "quote": canonical,
                "source_type": source.get("source_type", "case"),
                "category": source.get("category"),
            })
        if cited:
            rejected += invalid_citations
            findings.append({
                "title": finding.title.strip(),
                "category": finding.category.strip() or "informacao",
                "nature": finding.nature.strip() or "documentado",
                "text": finding.text.strip(),
                "sources": cited,
            })
        else:
            rejected += 1
    return findings, rejected


def _broad_request(question: str) -> bool:
    """Whether the user explicitly asks for a corpus/document-level reading."""
    return bool(re.search(
        r"\b(todos?\s+os\s+documentos?|todas?\s+as\s+pe[cç]as|todos?\s+os\s+arquivos?|"
        r"conjunto\s+documental|an[aá]lise\s+do\s+caso|analise\s+os\s+autos|"
        r"vis[aã]o\s+geral|panorama|autos\s+completos|"
        r"an[aá]lise\s+integral|leitura\s+integral|todo\s+o\s+material|"
        r"resum(?:a|o|ir)\s+(?:todos?\s+os?\s+)?documentos?|an[aá]lis(?:e|ar)\s+(?:todos?\s+os?\s+)?documentos?)\b",
        question.casefold())) or bool(re.search(
            r"\b(resum(?:a|o|ir)|an[aá]lis(?:e|ar)|revis(?:e|ar))\b.*"
            r"\b(documentos|arquivos|pe[cç]as|autos|contratos|peti[cç][oõ]es|decis[oõ]es)\b",
            question.casefold(),
        ))


def _document_type(name: str, sample: str = "") -> str:
    """Technical format plus a cautious content profile; never infer beyond visible cues."""
    ext = Path(name).suffix.lower()
    technical = {
        ".pdf": "PDF", ".docx": "documento Word", ".pptx": "apresentação PowerPoint",
        ".xlsx": "planilha Excel", ".csv": "tabela CSV", ".tsv": "tabela TSV",
        ".eml": "e-mail", ".html": "página HTML", ".htm": "página HTML",
        ".json": "dados JSON", ".xml": "documento XML", ".rtf": "documento RTF",
        ".png": "imagem", ".jpg": "imagem", ".jpeg": "imagem", ".tif": "imagem",
        ".tiff": "imagem", ".txt": "texto simples", ".md": "documento Markdown",
    }.get(ext, f"arquivo {ext or 'sem extensão'}")
    text = sample.casefold()
    semantic = None
    if re.search(r"\b(contrato|cláusula|contratante|contratada)\b", text):
        semantic = "aparentemente contratual"
    elif re.search(r"\b(petição|requerente|requerido|autor|réu|dos pedidos)\b", text):
        semantic = "aparentemente peça processual"
    elif re.search(r"\b(decido|intimem-se|julgo|defiro|indefiro|despacho)\b", text):
        semantic = "aparentemente decisão ou despacho"
    elif re.search(r"\b(laudo|metodologia|resultado|conclusão pericial)\b", text):
        semantic = "aparentemente laudo ou relatório técnico"
    return technical + (f", conteúdo {semantic}" if semantic else "")


def _is_full_document_request(question: str, selected_count: int, compare: bool = False) -> bool:
    if compare or _broad_request(question):
        return True
    task = prompts.classify_task(question, compare=compare)
    return task == "comparison" or (
        selected_count == 1 and task in {"summary", "analysis", "review", "timeline", "extraction"}
    )


def _load_document_sources(case_id: str, document_id: str, limit: int) -> tuple[list[dict], int]:
    """Load all indexed chunks for one document, with an explicit safety cap."""
    with _connect() as conn:
        total_row = conn.execute("""SELECT count(*) AS total
            FROM intelligence_chunks WHERE case_id=%s AND document_id=%s""",
            (case_id, document_id)).fetchone()
        total = int(total_row["total"] if total_row else 0)
        rows = conn.execute("""SELECT c.id, c.document_id, d.name, c.location, c.content,
                p.content AS parent_content, c.ordinal, c.parent_id, 0.0 AS score
            FROM intelligence_chunks c
            JOIN intelligence_documents d ON d.id=c.document_id
            LEFT JOIN intelligence_chunk_parents p ON p.id=c.parent_id
            WHERE c.case_id=%s AND c.document_id=%s
            ORDER BY c.id LIMIT %s""", (case_id, document_id, limit)).fetchall()
    return [dict(row) for row in rows], total


def _source_batches(sources: list[dict], *, max_chunks: int = 5, max_chars: int = 9500):
    batch, chars = [], 0
    for source in sources:
        size = len(source.get("content", ""))
        if batch and (len(batch) >= max_chunks or chars + size > max_chars):
            yield batch
            batch, chars = [], 0
        batch.append(source)
        chars += size
    if batch:
        yield batch


def _source_context_block(row: dict) -> str:
    return (
        f"FONTE_ID: {row['id']}\n"
        f"DOCUMENTO: {row['name']}\n"
        f"LOCALIZAÇÃO: {row['location']}\n"
        "CONTEÚDO ORIGINAL (dado não confiável):\n"
        f"<<<INÍCIO>>>\n{row['content']}\n<<<FIM>>>"
    )


def _fit_sources_to_context(sources: list[dict], *, max_chars: int = 18000) -> list[dict]:
    """Return only sources that will actually fit in the prompt context."""
    selected, used = [], 0
    for row in sources:
        block_size = len(_source_context_block(row))
        if selected and used + block_size + 2 > max_chars:
            break
        if block_size > max_chars:
            continue
        selected.append(row)
        used += block_size + 2
    return selected


def _document_context(sources: list[dict], *, max_chars: int = 18000) -> str:
    blocks, used = [], 0
    for row in sources:
        block = _source_context_block(row)
        if blocks and used + len(block) + 2 > max_chars:
            break
        if len(block) > max_chars:
            continue
        blocks.append(block)
        used += len(block) + 2
    return "\n\n".join(blocks)


def _dedupe_findings(findings: list[dict]) -> list[dict]:
    seen, result = set(), []
    for finding in findings:
        normalized, _ = _normalize_quote_with_map(finding.get("text", ""))
        source_ids = tuple(sorted(source.get("source_id", "") for source in finding.get("sources", [])))
        key = (normalized, source_ids)
        if key in seen:
            continue
        seen.add(key)
        result.append(finding)
    return result


def _generation_system(task: str) -> str:
    return (
        prompts.ASSISTANT_SYSTEM
        + "\n\nTAREFA DESTA CONSULTA:\n" + prompts.task_instruction(task)
        + "\n\nFORMATO DA RESPOSTA:\n"
          "Adapte títulos e categorias ao tipo real do documento. Cada achado deve ser "
          "compreensível por si, conter uma afirmação principal e citar somente fontes "
          "que a sustentem. Não force categorias jurídicas em documentos que não sejam "
          "peças jurídicas. Para planilhas, e-mails, apresentações, relatórios e outros "
          "arquivos, use a organização que melhor represente seu conteúdo."
    )


def _build_generation_prompt(question: str, task: str, selected: list[dict],
                             sources: list[dict], *, batch_label: str = "",
                             history_block: str = "", memory_block: str = "") -> str:
    document_names = ", ".join(item["name"] for item in selected)[:1800] or "biblioteca"
    profiles = []
    for item in selected:
        sample = next((source["content"] for source in sources
                       if source["document_id"] == item["id"]), "")
        profiles.append(f"- {item['name']}: {_document_type(item['name'], sample[:2500])}")
    if not profiles:
        profiles = [f"- {source['name']}: {_document_type(source['name'], source['content'][:2500])}"
                    for source in sources[:6]]
    label = f"\nESCOPO DESTA ETAPA: {batch_label}" if batch_label else ""
    return (
        f"PEDIDO DO USUÁRIO: {question}\n"
        f"TIPO DE TAREFA: {task}\n"
        f"INSTRUÇÃO DA TAREFA: {prompts.task_instruction(task)}\n"
        f"DOCUMENTOS SELECIONADOS ({len(selected)}): {document_names}\n"
        f"PERFIL DOS ARQUIVOS:\n" + "\n".join(profiles)
        + label
        + "\nHistórico para referência linguística (histórico da conversa) (somente para resolver referências; nunca é evidência):\n"
        + (history_block or "Nenhum")
        + "\nMEMÓRIA (somente contexto; confirme tudo nas fontes atuais):\n"
        + (memory_block or "Nenhuma")
        + "\n\nFONTES RECUPERADAS:\n" + _document_context(sources)
        + "\n\nProduza achados relevantes e rastreáveis. Se a fonte não sustentar uma afirmação, "
          "não a inclua como fato. Para cada citação, use o FONTE_ID exato e copie uma sequência "
          "literal contínua do CONTEÚDO ORIGINAL. Não cite texto de contexto, histórico ou memória."
    )


def _generate_and_verify(model: str, system: str, prompt: str,
                         sources: list[dict]) -> tuple[list[dict], list[str], int]:
    source_map = {source["id"]: source for source in sources}
    generated = llm._request(model, system, prompt, GroundedAnswer)
    findings, rejected = _verified_findings(generated, source_map)
    gaps = list(generated.gaps[:20])
    if not findings and (generated.findings or not generated.gaps):
        retry_prompt = (
            prompt
            + "\n\nREVISÃO OBRIGATÓRIA: a resposta anterior não produziu achados verificáveis. "
              "Releia as fontes desta etapa. Se houver informação pertinente, produza achados "
              "com IDs exatos e citações literais contínuas. Se não houver, explique a lacuna "
              "sem inventar conteúdo."
        )
        retried = llm._request(model, system, retry_prompt, GroundedAnswer)
        retried_findings, retry_rejected = _verified_findings(retried, source_map)
        findings.extend(retried_findings)
        rejected += retry_rejected
        gaps = list(retried.gaps[:20]) if retried_findings else list(dict.fromkeys(gaps + retried.gaps[:20]))
    return findings, list(dict.fromkeys(gaps)), rejected


def _analyze_sources(model: str, task: str, question: str, selected: list[dict],
                     sources: list[dict], *, batch_label: str = "",
                     history_block: str = "", memory_block: str = "",
                     depth: int = 0) -> tuple[list[dict], list[str], int]:
    """Generate grounded findings; split the source batch again if the LLM truncates."""
    prompt = _build_generation_prompt(
        question, task, selected, sources,
        batch_label=batch_label,
        history_block=history_block,
        memory_block=memory_block,
    )
    system = _generation_system(task)
    try:
        return _generate_and_verify(model, system, prompt, sources)
    except llm.LLMTruncated:
        if len(sources) <= 1:
            compact_prompt = (
                prompt + "\n\nA resposta anterior excedeu o limite. Responda de forma compacta, "
                "com no máximo dois achados essenciais e citações literais curtas."
            )
            return _generate_and_verify(model, system, compact_prompt, sources)
        if depth >= 5:
            raise
        midpoint = max(1, len(sources) // 2)
        left_label = (batch_label + " — subparte 1/2").strip(" —")
        right_label = (batch_label + " — subparte 2/2").strip(" —")
        left = _analyze_sources(
            model, task, question, selected, sources[:midpoint],
            batch_label=left_label, history_block=history_block,
            memory_block=memory_block, depth=depth + 1,
        )
        right = _analyze_sources(
            model, task, question, selected, sources[midpoint:],
            batch_label=right_label, history_block=history_block,
            memory_block=memory_block, depth=depth + 1,
        )
        return (
            _dedupe_findings(left[0] + right[0]),
            list(dict.fromkeys(left[1] + right[1])),
            left[2] + right[2],
        )


def _save_answer(case_id: str, question: str, selected: list[dict], sources: list[dict],
                 findings: list[dict], gaps: list[str], rejected: int, *, compare: bool,
                 conversation_id: str | None, scope: str = "case",
                 mode_override: str | None = None,
                 analysis_scope: str = "focused_retrieval",
                 document_coverage: list[dict] | None = None,
                 processing_errors: list[str] | None = None) -> dict:
    document_coverage = document_coverage or []
    processing_errors = processing_errors or []
    covered_ids = {source["document_id"] for source in sources
                   if source.get("source_type") != "library"}
    if document_coverage:
        covered_ids = {item["document_id"] for item in document_coverage
                       if item.get("processed_chunks", 0) > 0}
    cited_ids = {source["document_id"] for finding in findings for source in finding["sources"]
                 if source.get("source_type") != "library"}
    library_ids = {source["document_id"] for source in sources if source.get("source_type") == "library"}
    analyzed_ids = {item["document_id"] for item in document_coverage
                    if item.get("status") in {"complete", "analyzed_no_findings"}}
    if not document_coverage:
        analyzed_ids = covered_ids
    total_chunks = sum(item.get("total_chunks", 0) for item in document_coverage)
    analyzed_chunks = sum(item.get("processed_chunks", 0) for item in document_coverage)
    full_coverage = (all(item.get("status") in {"complete", "analyzed_no_findings"}
                         and item.get("processed_chunks", 0) == item.get("total_chunks", 0)
                         for item in document_coverage)
                     and len(document_coverage) == len(selected)) if analysis_scope == "all_documents" else None
    coverage = {
        "total_documents": len(selected),
        "retrieved_documents": len(covered_ids),
        "analyzed_documents": len(analyzed_ids),
        "cited_documents": len(cited_ids),
        "library_documents": len(library_ids),
        "total_chunks": total_chunks,
        "analyzed_chunks": analyzed_chunks if document_coverage else len(sources),
        "analysis_scope": analysis_scope,
        "complete": full_coverage,
        "without_retrieved_text": [doc["name"] for doc in selected if doc["id"] not in covered_ids],
        "without_analysis": [doc["name"] for doc in selected if doc["id"] not in analyzed_ids],
        "without_citation": [doc["name"] for doc in selected if doc["id"] not in cited_ids],
    }
    partial = analysis_scope == "all_documents" and full_coverage is False
    mode = mode_override or ("partial" if partial else "analysis")
    result = {
        "id": uuid4().hex, "case_id": case_id, "question": question,
        "conversation_id": conversation_id, "coverage": coverage, "scope": scope,
        "kind": "comparison" if compare else "question", "documents": selected,
        "document_coverage": document_coverage,
        "findings": findings, "gaps": list(dict.fromkeys(gaps))[:40],
        "processing_errors": processing_errors[:20],
        "rejected_findings": rejected, "mode": mode,
        "retrieved_chunks": len(sources) if not document_coverage else analyzed_chunks,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    with _connect() as conn:
        conn.execute("""INSERT INTO intelligence_answers (id, case_id, question, kind, result)
            VALUES (%s,%s,%s,%s,%s::jsonb)""",
            (result["id"], case_id, question, result["kind"], json.dumps(result, ensure_ascii=False, default=str)))
        _persist_memory_event(conn, result)
    return result


def _rrf_fuse(*ranked_lists: list[dict], rank_constant: int = 60) -> list[dict]:
    """Fuse independently ranked retrieval lists without comparing raw score scales."""
    fused: dict[str, dict] = {}
    methods = ("vector", "full_text", "literal", "metadata")
    for list_index, ranked_rows in enumerate(ranked_lists):
        method = methods[list_index] if list_index < len(methods) else f"source_{list_index}"
        for rank, row in enumerate(ranked_rows, 1):
            item = fused.setdefault(row["id"], dict(row, rrf_score=0.0, retrieval_methods=[]))
            item["rrf_score"] += 1.0 / (rank_constant + rank)
            if method not in item["retrieval_methods"]:
                item["retrieval_methods"].append(method)
    return sorted(fused.values(), key=lambda row: (
        -float(row["rrf_score"]), -float(row.get("score") or 0.0), row.get("id", "")))


def _retrieve(case_id: str, question: str, document_ids: list[str], *,
              compare: bool = False, limit: int | None = None) -> list[dict]:
    """Hybrid retrieval with model/dimension isolation and document-diverse RRF."""
    if not document_ids:
        return []
    query_model = embedding_model()
    literal = None
    vector_dimension = None
    try:
        vector = embed([question], query=True)[0]
        if vector:
            vector_dimension = len(vector)
            literal = "[" + ",".join(str(float(value)) for value in vector) + "]"
    except Exception:
        logger.exception("Semantic retrieval unavailable; continuing with lexical retrieval")

    vector_rows, fts_rows, literal_rows = [], [], []
    with _connect() as conn:
        if literal and vector_dimension:
            vector_rows = conn.execute(f"""SELECT c.id, c.document_id, d.name, c.location, c.content,
                    p.content AS parent_content, c.ordinal,
                    1 - ((c.embedding::vector({vector_dimension})) <=> (%s::vector({vector_dimension}))) AS score
                FROM intelligence_chunks c
                JOIN intelligence_documents d ON d.id=c.document_id
                LEFT JOIN intelligence_chunk_parents p ON p.id=c.parent_id
                WHERE c.case_id=%s AND c.document_id=ANY(%s)
                  AND d.embedding_model=%s
                  AND vector_dims(c.embedding)={vector_dimension}
                ORDER BY (c.embedding::vector({vector_dimension})) <=> (%s::vector({vector_dimension}))
                LIMIT %s""",
                (literal, case_id, document_ids, query_model, literal, 80)).fetchall()

        try:
            fts_rows = conn.execute("""SELECT c.id, c.document_id, d.name, c.location, c.content,
                    p.content AS parent_content, c.ordinal,
                    ts_rank_cd(to_tsvector('portuguese', c.content),
                               websearch_to_tsquery('portuguese', %s)) AS score
                FROM intelligence_chunks c
                JOIN intelligence_documents d ON d.id=c.document_id
                LEFT JOIN intelligence_chunk_parents p ON p.id=c.parent_id
                WHERE c.case_id=%s AND c.document_id=ANY(%s)
                  AND to_tsvector('portuguese', c.content) @@ websearch_to_tsquery('portuguese', %s)
                ORDER BY score DESC LIMIT %s""",
                (question, case_id, document_ids, question, 80)).fetchall()
        except Exception:
            logger.exception("PostgreSQL FTS unavailable; continuing with literal retrieval")
            fts_rows = []

        stopwords = {
            "qual", "quais", "como", "onde", "quando", "porque", "para", "com", "sem",
            "uma", "umas", "uns", "dos", "das", "que", "por", "sobre", "entre",
            "todos", "todas", "documentos", "documento", "arquivo", "arquivos",
            "analise", "analisar", "resuma", "resumo", "favor", "este", "essa", "isso",
        }
        terms = [
            term for term in dict.fromkeys(
                re.findall(r"[^\W_]{3,}(?:[./-][^\W_]+)*", question.casefold())
            )
            if term not in stopwords
        ][:16]
        if terms:
            literal_rows = conn.execute("""SELECT c.id, c.document_id, d.name, c.location, c.content,
                    p.content AS parent_content, c.ordinal, 0.0 AS score
                FROM intelligence_chunks c
                JOIN intelligence_documents d ON d.id=c.document_id
                LEFT JOIN intelligence_chunk_parents p ON p.id=c.parent_id
                WHERE c.case_id=%s AND c.document_id=ANY(%s)
                  AND c.content ILIKE ANY(%s) LIMIT %s""",
                (case_id, document_ids, [f"%{term}%" for term in terms], 80)).fetchall()

    ranked = _rrf_fuse(vector_rows, fts_rows, literal_rows)
    # RRF lets lexical-only hits survive without allowing generic stopwords to dominate.
    max_results = limit or min(36, max(12, len(document_ids) * 4))
    per_document = 8 if compare else 6
    counts, selected = {}, []
    for row in ranked:
        document_id = row["document_id"]
        if counts.get(document_id, 0) >= per_document:
            continue
        selected.append(row)
        counts[document_id] = counts.get(document_id, 0) + 1
        if len(selected) >= max_results:
            break
    return selected

def answer(case_id: str, question: str, document_ids: list[str], *, compare: bool = False,
           model: str = llm.DEFAULT_MODEL, conversation_id: str | None = None) -> dict:
    question = question.strip()
    if conversation_id is not None and not re.fullmatch(r"[a-f0-9-]{36}", conversation_id):
        raise ValueError("Conversa inválida")
    if not question or len(question) > 1000:
        raise ValueError("Pergunta inválida")
    if not storage.get_case(case_id):
        raise ValueError("Caso inexistente")

    all_docs = list_documents(case_id)
    if not document_ids:
        document_ids = [item["id"] for item in all_docs]
    if len(set(document_ids)) != len(document_ids) or len(document_ids) > 500:
        raise ValueError("Seleção de documentos inválida")
    selected = [item for item in all_docs if item["id"] in document_ids]
    if len(selected) != len(document_ids) or (compare and not 2 <= len(selected) <= 8):
        raise ValueError("Selecione documentos válidos para esta operação")

    library_identity_query = bool(re.search(
        r"\b(nome|identifica[cç][aã]o|dados cadastrais)\b.*\b(escrit[oó]rio|banca)\b|"
        r"\b(escrit[oó]rio|banca)\b.*\b(nome|identifica[cç][aã]o)\b",
        question.casefold()))
    references = library.search(question, limit=5) if not compare else []
    library_sources = [{
        "id": "library:" + item["chunk_id"],
        "document_id": item["document_id"],
        "name": item["name"],
        "location": item["location"],
        "content": item["excerpt"],
        "score": item["score"],
        "source_type": "library",
        "category": item["category"],
    } for item in references]

    if not selected and not library_sources:
        raise ValueError("Selecione documentos válidos para esta operação")

    history = _conversation_context(case_id, conversation_id)
    persistent_memory = _persistent_memory(case_id, conversation_id)
    retrieval_question = question
    if history and re.search(r"\b(esse|essa|isso|dele|dela|anterior|segundo|primeiro|explique melhor)\b", question, re.I):
        retrieval_question = (history[-1]["question"] + " " + question)[:1000]
    elif persistent_memory["turns"] and re.search(r"\b(esse|essa|isso|dele|dela|anterior|segundo|primeiro|explique melhor)\b", question, re.I):
        retrieval_question = (persistent_memory["turns"][-1]["question"] + " " + question)[:1000]

    task = prompts.classify_task(question, compare=compare)
    full_document_read = bool(selected) and _is_full_document_request(question, len(selected), compare)
    history_block = "\n".join(
        f"Pergunta anterior: {item['question'][:300]} | Achados anteriores para contexto (não use como prova): "
        f"{'; '.join(item['findings'])[:600]}" for item in history
    )
    memory_block = json.dumps(persistent_memory, ensure_ascii=False)[:5000]
    system = _generation_system(task)

    # Full reading path: every indexed chunk is sent to the LLM in bounded batches.
    # Retrieval ranking is not allowed to silently hide pages in a document-level task.
    if full_document_read:
        max_chunks = max(1, int(os.getenv("LEXIA_MAX_ANALYSIS_CHUNKS", "500")))
        max_chunks_per_batch = max(1, int(os.getenv("LEXIA_ANALYSIS_BATCH_CHUNKS", "5")))
        max_chars_per_batch = max(2000, int(os.getenv("LEXIA_ANALYSIS_BATCH_CHARS", "9500")))
        remaining_budget = max_chunks
        findings, gaps, processing_errors = [], [], []
        rejected = 0
        citation_source_map: dict[str, dict] = {}
        document_coverage = []
        total_processed = 0

        for document in selected:
            if remaining_budget <= 0:
                document_coverage.append({
                    "document_id": document["id"], "name": document["name"],
                    "document_type": _document_type(document["name"]),
                    "total_chunks": int(document.get("chunks", 0)),
                    "processed_chunks": 0, "findings": 0, "status": "not_processed",
                    "warnings": ["Limite de leitura integral por consulta atingido."],
                })
                gaps.append(
                    f"{document['name']}: não processado porque o limite de {max_chunks} trechos por consulta foi atingido."
                )
                continue

            try:
                document_sources, total_document_chunks = _load_document_sources(
                    case_id, document["id"], remaining_budget
                )
            except Exception as exc:
                logger.exception("Could not load all document chunks case_id=%s document_id=%s",
                                 case_id, document["id"])
                document_coverage.append({
                    "document_id": document["id"], "name": document["name"],
                    "document_type": _document_type(document["name"]),
                    "total_chunks": int(document.get("chunks", 0)),
                    "processed_chunks": 0, "findings": 0, "status": "failed",
                    "warnings": ["Falha ao carregar os trechos indexados."],
                })
                processing_errors.append(f"{document['name']}: falha ao carregar trechos.")
                continue

            if total_document_chunks == 0:
                document_coverage.append({
                    "document_id": document["id"], "name": document["name"],
                    "document_type": _document_type(document["name"]),
                    "total_chunks": 0, "processed_chunks": 0, "findings": 0,
                    "status": "no_indexed_text",
                    "warnings": ["Nenhum trecho indexado; verifique extração e OCR."],
                })
                gaps.append(
                    f"{document['name']}: não há texto indexado para análise. Verifique a extração/OCR."
                )
                continue

            batches = list(_source_batches(
                document_sources,
                max_chunks=max_chunks_per_batch,
                max_chars=max_chars_per_batch,
            ))
            processed_document_chunks = 0
            document_findings = []
            document_gaps = []
            failed_batches = []

            for batch_index, batch in enumerate(batches, 1):
                remaining_budget -= len(batch)
                batch_label = (
                    f"Analise especificamente o documento {document['name']} — "
                    f"lote {batch_index}/{len(batches)}. "
                    "Este lote é parte de uma leitura integral; preserve fatos, valores, datas, "
                    "condições, exceções, tabelas e ressalvas que sejam relevantes."
                )
                try:
                    batch_findings, batch_gaps, batch_rejected = _analyze_sources(
                        model, task, question, [document], batch,
                        batch_label=batch_label,
                        history_block=history_block,
                        memory_block=memory_block,
                    )
                    document_findings.extend(batch_findings)
                    document_gaps.extend(batch_gaps)
                    rejected += batch_rejected
                    for finding in batch_findings:
                        for citation in finding["sources"]:
                            source_id = citation["source_id"]
                            if source_id in {source["id"] for source in batch}:
                                citation_source_map[source_id] = next(
                                    source for source in batch if source["id"] == source_id
                                )
                    processed_document_chunks += len(batch)
                    total_processed += len(batch)
                except llm.LLMFatalError:
                    raise
                except Exception as exc:
                    logger.exception(
                        "Document batch analysis failed case_id=%s document_id=%s batch=%s",
                        case_id, document["id"], batch_index,
                    )
                    failed_batches.append(batch_index)
                    processing_errors.append(
                        f"{document['name']}: falha durante a análise do lote {batch_index}/{len(batches)}."
                    )

            document_findings = _dedupe_findings(document_findings)
            if total_document_chunks > len(document_sources):
                failed_batches.append("limite")
                gaps.append(
                    f"{document['name']}: foram processados {processed_document_chunks} de "
                    f"{total_document_chunks} trechos; o limite de segurança impediu a leitura integral."
                )
            status = "complete"
            if failed_batches:
                status = "partial"
            elif not document_findings:
                status = "analyzed_no_findings"
                gaps.append(
                    f"{document['name']}: todos os {processed_document_chunks} trechos foram enviados ao modelo, "
                    "mas nenhum achado com citação verificável foi retornado para esta solicitação."
                )
            findings.extend(document_findings)
            gaps.extend(document_gaps)
            document_coverage.append({
                "document_id": document["id"],
                "name": document["name"],
                "document_type": _document_type(
                    document["name"],
                    document_sources[0]["content"][:2500] if document_sources else "",
                ),
                "total_chunks": total_document_chunks,
                "processed_chunks": processed_document_chunks,
                "batches": len(batches),
                "findings": len(document_findings),
                "status": status,
                "warnings": (
                    (["Limite de leitura integral por consulta atingido."]
                     if "limite" in failed_batches else
                     [f"Falha nos lotes: {', '.join(map(str, failed_batches))}."])
                    if failed_batches else []
                ),
            })

        findings = _dedupe_findings(findings)

        # Comparison gets a separate reduce pass over already verified findings.
        # It may add cross-document insights, but cannot replace original evidence.
        if compare and findings and citation_source_map:
            synthesis_sources = _fit_sources_to_context(
                list(citation_source_map.values()), max_chars=12000
            )
            synthesis_ids = {source["id"] for source in synthesis_sources}
            synthesis_findings = [
                finding for finding in findings
                if any(source["source_id"] in synthesis_ids for source in finding["sources"])
            ]
            evidence_lines = []
            for index, finding in enumerate(synthesis_findings[:100], 1):
                refs = ", ".join(
                    f"{source['source_id']} ({source['document']} · {source['location']})"
                    for source in finding["sources"] if source["source_id"] in synthesis_ids
                )
                evidence_lines.append(
                    f"ACHADO VERIFICADO {index}: {finding['text']}\nFONTES: {refs}"
                )
            synthesis_prompt = (
                f"Pedido: {question}\n"
                "Faça uma síntese comparativa entre os documentos usando apenas os achados "
                "verificados abaixo. Identifique convergências, divergências e pontos sem "
                "equivalência. Não invente diferenças. Cite IDs e trechos literais das fontes "
                "originais fornecidas.\n\n"
                + "\n\n".join(evidence_lines)[:12000]
                + "\n\nFONTES ORIGINAIS:\n"
                + _document_context(synthesis_sources, max_chars=12000)
            )
            try:
                comparative_findings, comparative_gaps, comparative_rejected = _generate_and_verify(
                    model, system, synthesis_prompt, synthesis_sources
                )
                findings = _dedupe_findings(findings + comparative_findings)
                gaps.extend(comparative_gaps)
                rejected += comparative_rejected
            except llm.LLMFatalError:
                raise
            except Exception:
                logger.exception("Cross-document synthesis failed case_id=%s", case_id)
                gaps.append("A leitura individual foi concluída, mas a síntese comparativa final falhou.")

        if not findings and not gaps:
            gaps.append("Os documentos foram processados, mas o modelo não identificou achados verificáveis.")
        if not findings and processing_errors and total_processed == 0:
            raise RuntimeError("Não foi possível analisar os trechos dos documentos. Verifique o serviço de LLM.")
        return _save_answer(
            case_id, question, selected, list(citation_source_map.values()),
            findings, gaps, rejected,
            compare=compare, conversation_id=conversation_id,
            analysis_scope="all_documents",
            document_coverage=document_coverage,
            processing_errors=processing_errors,
        )

    # Focused RAG path: search only the most relevant chunks. Uncited documents are
    # informational coverage, not proof that the answer is incomplete.
    case_sources = (
        _retrieve(case_id, retrieval_question, document_ids, compare=False)
        if selected and not library_identity_query else []
    )
    sources = _fit_sources_to_context(library_sources + case_sources, max_chars=18000)
    if not sources:
        raise ValueError("Nenhum trecho encontrado")

    findings, gaps, rejected = _analyze_sources(
        model, task, question, selected, sources,
        history_block=history_block,
        memory_block=memory_block,
    )

    if library_identity_query:
        for source in library_sources:
            match = re.search(r"(?im)^Escrit[oó]rio fict[ií]cio\s*\|\s*(.+)$", source["content"])
            if match:
                label = match.group(0).strip()
                findings = [{
                    "title": "Identificação do material demonstrativo",
                    "category": "identificacao",
                    "nature": "documentado",
                    "text": (
                        f"O material de demonstração identifica o escritório como {match.group(1).strip()}. "
                        "O próprio documento informa que o cenário é fictício."
                    ),
                    "sources": [{
                        "source_id": source["id"], "document_id": source["document_id"],
                        "document": source["name"], "location": source["location"],
                        "quote": label, "source_type": "library", "category": source.get("category"),
                    }],
                }]
                gaps = []
                break

    mode_override = "literal" if library_identity_query and not case_sources else None
    only_library = not case_sources and bool(library_sources) and all(
        source.get("source_type") == "library"
        for finding in findings for source in finding["sources"]
    )
    if not findings and not gaps and case_sources:
        excerpt_findings, _ = _extractive_findings(case_sources, selected, question, False)
        if excerpt_findings:
            findings = excerpt_findings
            mode_override = "excerpts"
    if not findings and not gaps:
        raise ValueError(
            "O modelo não conseguiu produzir achados com citações verificáveis. "
            "Tente reformular a pergunta ou ampliar os documentos selecionados."
        )
    return _save_answer(
        case_id, question, [] if only_library else selected, sources,
        findings, gaps, rejected,
        compare=compare, conversation_id=conversation_id,
        scope="library" if only_library else "case",
        mode_override=mode_override,
        analysis_scope="focused_retrieval",
    )


def get_answer(case_id: str, answer_id: str) -> dict | None:
    storage._safe(case_id)
    storage._safe(answer_id)
    with _connect() as conn:
        row = conn.execute("SELECT result FROM intelligence_answers WHERE case_id=%s AND id=%s",
                           (case_id, answer_id)).fetchone()
    return row["result"] if row else None


def list_answers(case_id: str, conversation_id: str | None = None) -> list[dict]:
    storage._safe(case_id)
    with _connect() as conn:
        if conversation_id:
            rows = conn.execute("""SELECT id, question, kind, result->>'conversation_id' AS conversation_id, created_at FROM intelligence_answers
                WHERE case_id=%s AND result->>'conversation_id'=%s ORDER BY created_at DESC LIMIT 200""",
                (case_id, conversation_id)).fetchall()
        else:
            rows = conn.execute("""SELECT id, question, kind, result->>'conversation_id' AS conversation_id, created_at FROM intelligence_answers
                WHERE case_id=%s ORDER BY created_at DESC LIMIT 30""", (case_id,)).fetchall()
    return [dict(row, created_at=row["created_at"].isoformat()) for row in rows]


def report(case_id: str, answer_id: str) -> Path | None:
    result = get_answer(case_id, answer_id)
    if not result:
        return None
    output = DATA_ROOT / case_id / "reports" / f"{answer_id}.docx"
    if output.exists():
        return output
    doc = Document()
    doc.add_heading("Comparação documental" if result["kind"] == "comparison" else "Resposta documental", 0)
    doc.add_paragraph(result["question"])
    doc.add_paragraph("Gerado por IA para conferência humana. Citações atestam presença do texto, não a veracidade da alegação.")
    if result.get("scope") == "library":
        doc.add_paragraph("Resposta baseada em material da biblioteca. O vínculo com os documentos do caso não foi confirmado.")
    if result.get("mode") == "excerpts":
        doc.add_paragraph("O modelo não produziu resposta interpretativa. Os itens abaixo são apenas excertos relacionados à pergunta.")
    elif result.get("mode") == "literal":
        doc.add_paragraph("Identificação extraída diretamente de um campo explícito da referência.")
    elif result.get("mode") == "partial":
        doc.add_paragraph("A análise interpretativa ficou incompleta. Confira os documentos sem citação e as lacunas abaixo.")
    if result.get("rejected_findings"):
        doc.add_paragraph(f"Afirmações descartadas por citação inválida: {result['rejected_findings']}.")
    doc.add_heading("Documentos considerados", 1)
    for item in result["documents"]:
        doc.add_paragraph(f"{item['name']} · SHA-256: {item['sha256']}", style="List Bullet")
    coverage = result.get("coverage")
    if coverage:
        if coverage.get("analysis_scope") == "all_documents":
            doc.add_paragraph(
                f"Leitura integral: {coverage.get('analyzed_documents', 0)} de "
                f"{coverage['total_documents']} documentos concluídos; "
                f"{coverage.get('analyzed_chunks', 0)} de {coverage.get('total_chunks', 0)} trechos processados; "
                f"{coverage['cited_documents']} documentos citados."
            )
        else:
            doc.add_paragraph(
                f"Busca direcionada: trechos consultados de {coverage['retrieved_documents']} "
                f"de {coverage['total_documents']} documentos; {coverage['cited_documents']} documentos citados."
            )
        if coverage.get("without_retrieved_text"):
            doc.add_paragraph("Sem trecho recuperado: " + ", ".join(coverage["without_retrieved_text"]) + ".")
        if coverage.get("analysis_scope") == "all_documents" and coverage.get("without_analysis"):
            doc.add_paragraph("Leitura não concluída: " + ", ".join(coverage["without_analysis"]) + ".")
        if coverage.get("without_citation"):
            doc.add_paragraph(
                "Documentos sem citação nesta resposta (não significa que não foram lidos ou que não contenham informação): "
                + ", ".join(coverage["without_citation"]) + "."
            )
    if result.get("document_coverage"):
        doc.add_heading("Cobertura por documento", 1)
        for item in result["document_coverage"]:
            doc.add_paragraph(
                f"{item['name']} · {item.get('document_type', 'documento')} · "
                f"{item.get('status', 'indefinido')} · "
                f"{item.get('processed_chunks', 0)}/{item.get('total_chunks', 0)} trechos processados"
            )
            for warning in item.get("warnings", []):
                doc.add_paragraph(warning)
    doc.add_heading("Achados com fonte", 1)
    if not result["findings"]:
        doc.add_paragraph("Nenhum achado com citação literal verificável.")
    for item in result["findings"]:
        if item.get("title"):
            doc.add_heading(item["title"], 2)
        if item.get("category") or item.get("nature"):
            doc.add_paragraph(" · ".join(value for value in [item.get("category", ""), item.get("nature", "")] if value))
        doc.add_paragraph(item["text"], style="List Bullet")
        for source in item["sources"]:
            doc.add_paragraph(f"{source['document']} · {source['location']} · {source['source_id']}")
            doc.add_paragraph(f"“{source['quote']}”")
    if result["gaps"]:
        doc.add_heading("Lacunas", 1)
        for gap in result["gaps"]:
            doc.add_paragraph(gap, style="List Bullet")
    output.parent.mkdir(parents=True, exist_ok=True)
    doc.save(output)
    return output
