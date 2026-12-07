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
