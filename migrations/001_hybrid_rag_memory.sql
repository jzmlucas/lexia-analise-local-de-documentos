-- LexIA: hybrid retrieval indexes and persistent conversation memory.
-- Safe to apply repeatedly on an existing PostgreSQL + pgvector database.
CREATE EXTENSION IF NOT EXISTS vector;

ALTER TABLE intelligence_chunks ADD COLUMN IF NOT EXISTS parent_id text;
ALTER TABLE intelligence_chunks ADD COLUMN IF NOT EXISTS ordinal integer NOT NULL DEFAULT 1;
ALTER TABLE intelligence_chunks ADD COLUMN IF NOT EXISTS content_hash text;

CREATE TABLE IF NOT EXISTS intelligence_chunk_parents (
    id text PRIMARY KEY,
    document_id text NOT NULL REFERENCES intelligence_documents(id) ON DELETE CASCADE,
    case_id text NOT NULL,
    location text NOT NULL,
    content text NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_intelligence_chunks_parent
    ON intelligence_chunks(parent_id);
CREATE INDEX IF NOT EXISTS ix_intelligence_chunks_document_order
    ON intelligence_chunks(case_id, document_id, id);

DROP INDEX IF EXISTS ix_intelligence_chunks_embedding_hnsw;
-- HNSW requires a concrete vector dimension. Create partial expression indexes
-- only for dimensions actually present; this is safe for an unbounded vector column.
DO $$
DECLARE
    dim integer;
    idx text;
BEGIN
    FOR dim IN
        SELECT DISTINCT vector_dims(embedding)
        FROM intelligence_chunks
        WHERE embedding IS NOT NULL
        ORDER BY 1
    LOOP
        IF dim BETWEEN 1 AND 2000 THEN
            idx := format('ix_intelligence_chunks_embedding_hnsw_%s', dim);
            BEGIN
                EXECUTE format(
                    'CREATE INDEX IF NOT EXISTS %I ON intelligence_chunks USING hnsw ((embedding::vector(%s)) vector_cosine_ops) WITH (m=16, ef_construction=64) WHERE vector_dims(embedding) = %s',
                    idx, dim, dim
                );
            EXCEPTION WHEN OTHERS THEN
                RAISE NOTICE 'HNSW index skipped for dimension %: %', dim, SQLERRM;
            END;
        END IF;
    END LOOP;
END $$;
DO $$
BEGIN
    CREATE INDEX IF NOT EXISTS ix_intelligence_chunks_content_fts
        ON intelligence_chunks USING gin (to_tsvector('portuguese', content));
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'Portuguese FTS index skipped: %', SQLERRM;
END $$;

CREATE TABLE IF NOT EXISTS intelligence_memory_events (
    id bigserial PRIMARY KEY,
    case_id text NOT NULL,
    conversation_id text NOT NULL,
    answer_id text NOT NULL UNIQUE,
    memory jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_intelligence_memory_conversation
    ON intelligence_memory_events(case_id, conversation_id, created_at DESC);
