BEGIN;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS btree_gin;
CREATE TYPE business_kind AS ENUM ('ecommerce','service','hybrid');
CREATE TYPE chunk_kind AS ENUM ('product','service','policy','general');
CREATE TABLE bots (
 owner_id uuid,
 embed_enabled boolean NOT NULL DEFAULT false, logo_url text,
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), name text NOT NULL, website_url text NOT NULL,
 business_type business_kind NOT NULL, brand_color text NOT NULL, welcome_message text NOT NULL,
 system_prompt_overrides text NOT NULL DEFAULT '', allowed_domains text[] NOT NULL,
 booking_webhook_url text, encrypted_api_key text, created_at timestamptz NOT NULL DEFAULT now(),
 ingest_state text NOT NULL DEFAULT 'idle', ingest_detail text NOT NULL DEFAULT '',
 indexed_model text, indexed_at timestamptz
);
CREATE TABLE knowledge_chunks (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), bot_id uuid NOT NULL REFERENCES bots ON DELETE CASCADE,
 source_url text NOT NULL, chunk_type chunk_kind NOT NULL, content text NOT NULL,
 metadata jsonb NOT NULL, embedding vector(768)
);
CREATE INDEX knowledge_cosine ON knowledge_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX knowledge_filters ON knowledge_chunks USING gin (bot_id,metadata);
CREATE INDEX IF NOT EXISTS knowledge_full_text ON knowledge_chunks USING gin
    (to_tsvector('simple'::regconfig, content));
CREATE INDEX knowledge_tenant ON knowledge_chunks(bot_id);
CREATE TABLE bookings (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), bot_id uuid NOT NULL REFERENCES bots ON DELETE CASCADE,
 session_id text NOT NULL, customer_name text NOT NULL, customer_email text NOT NULL, customer_phone text NOT NULL,
 item_or_service text NOT NULL, preferred_datetime text NOT NULL, status text NOT NULL DEFAULT 'requested',
 created_at timestamptz NOT NULL DEFAULT now(), fingerprint text NOT NULL, UNIQUE(bot_id,session_id,fingerprint)
);
CREATE INDEX booking_feed ON bookings(bot_id,created_at DESC);
CREATE TABLE webhook_jobs (
 booking_id uuid PRIMARY KEY REFERENCES bookings ON DELETE CASCADE, url text NOT NULL,
 attempts int NOT NULL DEFAULT 0, due_at timestamptz NOT NULL DEFAULT now(), delivered_at timestamptz
);
CREATE TABLE ingest_jobs (
 authorized_url text,
 bot_id uuid PRIMARY KEY REFERENCES bots ON DELETE CASCADE, created_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON bots,knowledge_chunks,bookings,webhook_jobs,ingest_jobs FROM PUBLIC;
-- Prevent direct access through Supabase's generated Data API.
ALTER TABLE bots ENABLE ROW LEVEL SECURITY;
ALTER TABLE knowledge_chunks ENABLE ROW LEVEL SECURITY;
ALTER TABLE bookings ENABLE ROW LEVEL SECURITY;
ALTER TABLE webhook_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE ingest_jobs ENABLE ROW LEVEL SECURITY;
CREATE TABLE chat_usage (
 bot_id uuid PRIMARY KEY REFERENCES bots ON DELETE CASCADE,
 bucket timestamptz NOT NULL, requests int NOT NULL
);
ALTER TABLE chat_usage ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON chat_usage FROM PUBLIC;
ALTER TABLE bots ADD COLUMN IF NOT EXISTS refresh_url text;
ALTER TABLE bots ADD COLUMN IF NOT EXISTS refresh_due timestamptz;
CREATE TABLE IF NOT EXISTS conversation_messages (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 bot_id uuid NOT NULL REFERENCES bots ON DELETE CASCADE,
 session_id text NOT NULL, role text NOT NULL,
 content text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS conversation_feed ON conversation_messages(bot_id, session_id, id);
CREATE TABLE IF NOT EXISTS appointment_slots (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), bot_id uuid NOT NULL REFERENCES bots ON DELETE CASCADE,
 service text NOT NULL, starts_at timestamptz NOT NULL,
 booking_id uuid UNIQUE REFERENCES bookings ON DELETE CASCADE, UNIQUE(bot_id,starts_at)
);
ALTER TABLE conversation_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE appointment_slots ENABLE ROW LEVEL SECURITY;
ALTER TABLE bots ADD COLUMN IF NOT EXISTS google_calendar_id text, ADD COLUMN IF NOT EXISTS encrypted_google_calendar_key text, ADD COLUMN IF NOT EXISTS appointment_minutes integer NOT NULL DEFAULT 30;
COMMIT;
