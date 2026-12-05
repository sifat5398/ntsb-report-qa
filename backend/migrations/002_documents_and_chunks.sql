-- Documents and their chunks (DECISIONS.md D-019).
-- Never edit this file after it has been applied: add a new numbered file instead.

CREATE TABLE documents (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  title           text NOT NULL,
  source_url      text,
  accident_number text,
  content_hash    text NOT NULL UNIQUE,  -- sha256 of the file bytes: a file is never ingested twice
  page_count      int  NOT NULL CHECK (page_count > 0),
  status          text NOT NULL DEFAULT 'processing'
                  CHECK (status IN ('processing', 'ready', 'failed')),
  error           text,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE chunks (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  document_id     uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  chunk_config    text NOT NULL CHECK (chunk_config IN ('small', 'large')),
  chunk_index     int  NOT NULL CHECK (chunk_index >= 0),
  section         text,
  context         text NOT NULL,             -- e.g. 'ANC21LA073 | Probable Cause and Findings'
  text            text NOT NULL CHECK (btrim(text) <> ''),  -- exact slice of the cleaned pages
  page_start      int  NOT NULL CHECK (page_start >= 1),
  page_end        int  NOT NULL,
  spans           jsonb NOT NULL,            -- [{"page": 1, "start": 9, "end": 120}, ...]
  overlap_chars   int  NOT NULL DEFAULT 0 CHECK (overlap_chars >= 0),
  -- Embedding columns: all four are set together, or all are NULL (= not embedded yet).
  embedding       vector(768),
  embedding_model text,                      -- e.g. 'gemini-embedding-001@768'
  embed_hash      text,                      -- sha256 of the exact text that was embedded
  embedded_at     timestamptz,
  tsv             tsvector GENERATED ALWAYS AS (
                    setweight(to_tsvector('english', context), 'A') ||
                    setweight(to_tsvector('english', text), 'B')) STORED,
  created_at      timestamptz NOT NULL DEFAULT now(),
  CHECK (page_end >= page_start),
  CHECK (num_nulls(embedding, embedding_model, embed_hash, embedded_at) IN (0, 4)),
  UNIQUE (document_id, chunk_config, chunk_index)  -- re-runs cannot create duplicate chunks
);

-- Approximate nearest-neighbour index. Retrieval must filter by chunk_config;
-- the filter is applied AFTER the index scan, so it can return fewer than k rows (D-019).
CREATE INDEX chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX chunks_tsv_gin ON chunks USING gin (tsv);
CREATE INDEX chunks_not_embedded ON chunks (document_id) WHERE embedding IS NULL;
