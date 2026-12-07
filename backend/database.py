import json
import os
from pathlib import Path

import asyncpg
from cryptography.fernet import Fernet
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))
CHAT_MODEL = os.getenv("CHAT_MODEL", "gemini-3.5-flash-lite")
SEARCH_MODE = os.getenv("SEARCH_MODE", "postgres").strip().lower()
if SEARCH_MODE not in {"postgres", "gemini"}:
    raise ValueError("SEARCH_MODE must be postgres or gemini.")
EMBED_MODEL = os.getenv("EMBEDDING_MODEL", "gemini-embedding-001")
PUBLIC_FIELDS = "name, brand_color, welcome_message, business_type, logo_url"
ADMIN_FIELDS = (
    "id, "
    + PUBLIC_FIELDS
    + ", embed_enabled, website_url, allowed_domains, booking_webhook_url, "
    "system_prompt_overrides, google_calendar_id, appointment_minutes, encrypted_google_calendar_key IS NOT NULL AS has_google_calendar_key, encrypted_api_key IS NOT NULL AS has_api_key, "
    "created_at, ingest_state, ingest_detail, indexed_at"
)


async def pool():
    async def codecs(conn):
        await conn.set_type_codec(
            "jsonb",
            schema="pg_catalog",
            encoder=json.dumps,
            decoder=json.loads,
            format="text",
        )

    return await asyncpg.create_pool(
        os.environ["DATABASE_URL"],
        init=codecs,
        min_size=2,
        max_size=12,
        statement_cache_size=0,
    )


def cipher():
    return Fernet(os.environ["ENCRYPTION_KEY"].encode())


def gemini_key(bot):
    if bot["encrypted_api_key"]:
        return cipher().decrypt(bot["encrypted_api_key"].encode()).decode()
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise ValueError("Configure a Gemini key for this workspace or bot.")
    return key
