-- Accelerates ordered, per-document chunk scans for full-document analysis.
-- Safe to run repeatedly; it does not alter or delete existing records.
CREATE INDEX IF NOT EXISTS ix_intelligence_chunks_document_order
    ON intelligence_chunks(case_id, document_id, id);

CREATE INDEX IF NOT EXISTS ix_intelligence_documents_case_model
    ON intelligence_documents(case_id, embedding_model);
