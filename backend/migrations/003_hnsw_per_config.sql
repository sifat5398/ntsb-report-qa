-- One HNSW index per chunk preset (DECISIONS.md D-022).
-- Never edit this file after it has been applied: add a new numbered file instead.
--
-- Why: retrieval always filters by chunk_config. With one global index, HNSW
-- applies that filter AFTER its graph walk, so a query could return fewer than
-- k rows (D-019). A partial index holds only one preset's rows, so the filter
-- costs nothing. Queries must put the preset in the SQL as a literal
-- (chunk_config = 'small'), not as a parameter, or Postgres cannot prove that a
-- (generic, prepared) plan matches the partial index.

DROP INDEX chunks_embedding_hnsw;

CREATE INDEX chunks_embedding_hnsw_small ON chunks
  USING hnsw (embedding vector_cosine_ops) WHERE chunk_config = 'small';

CREATE INDEX chunks_embedding_hnsw_large ON chunks
  USING hnsw (embedding vector_cosine_ops) WHERE chunk_config = 'large';
