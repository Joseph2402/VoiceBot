ALTER TABLE knowledge_chunks ALTER COLUMN embedding DROP NOT NULL;
CREATE INDEX IF NOT EXISTS knowledge_full_text ON knowledge_chunks USING gin
    (to_tsvector('simple'::regconfig, content));
