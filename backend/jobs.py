import asyncio
import logging

import httpx
from fastapi.encoders import jsonable_encoder

from . import network
from .scraper import rebuild

log = logging.getLogger(__name__)


async def ingest_once(pool, http):
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("""WITH due AS (
          SELECT id FROM bots WHERE refresh_due<=now() AND refresh_url=website_url
          ORDER BY refresh_due LIMIT 1 FOR UPDATE SKIP LOCKED
        ), scheduled AS (
          UPDATE bots b SET refresh_due=now()+interval '1 day'
          FROM due WHERE b.id=due.id RETURNING b.id,b.refresh_url
        )
        INSERT INTO ingest_jobs(bot_id,authorized_url) SELECT id,refresh_url FROM scheduled
        ON CONFLICT DO NOTHING""")
    async with pool.acquire() as conn, conn.transaction():
        job = await conn.fetchrow("""SELECT bot_id, authorized_url FROM ingest_jobs ORDER BY created_at
                                      LIMIT 1 FOR UPDATE SKIP LOCKED""")
        if job is None:
            return False
        bot_id = job["bot_id"]
        bot = await conn.fetchrow("SELECT * FROM bots WHERE id=$1", bot_id)
        if bot["website_url"] != job["authorized_url"]:
            await conn.execute(
                "UPDATE bots SET ingest_state='failed', ingest_detail=$2 WHERE id=$1",
                bot_id,
                "Confirm permission and queue a new crawl.",
            )
            await conn.execute("DELETE FROM ingest_jobs WHERE bot_id=$1", bot_id)
            return True
        try:
            async with conn.transaction():
                await rebuild(conn, http, bot)
        except Exception as exc:  # noqa: BLE001 - isolate each job or stream failure
            detail = "Crawl failed. Check the website, model access and Gemini quota."
            if isinstance(exc, httpx.HTTPStatusError):
                detail = f"Gemini returned HTTP {exc.response.status_code}. Check the key, model and quota."
                if exc.response.status_code == 429:
                    detail = (
                        "Gemini's embedding limit is blocking this crawl. Check the Gemini "
                        "project's rate limits and retry when quota is available. "
                        "Any previously indexed content is still available."
                    )
            log.warning("Ingestion failed for %s (%s)", bot_id, type(exc).__name__)
            await conn.execute(
                "UPDATE bots SET ingest_state='failed',ingest_detail=$2 WHERE id=$1",
                bot_id,
                detail,
            )
        await conn.execute("DELETE FROM ingest_jobs WHERE bot_id=$1", bot_id)
        return True


async def webhook_once(pool, http):
    async with pool.acquire() as conn, conn.transaction():
        job = await conn.fetchrow("""SELECT * FROM webhook_jobs WHERE delivered_at IS NULL
                                  AND attempts<8 AND due_at<=now() ORDER BY due_at LIMIT 1 FOR UPDATE SKIP LOCKED""")
        if not job:
            return False
        record = dict(
            await conn.fetchrow("SELECT * FROM bookings WHERE id=$1", job["booking_id"])
        )
        record.pop("fingerprint")
        try:
            async with (
                network.session() as client,
                client.post(
                    network.checked_url(job["url"]),
                    json=jsonable_encoder(record),
                    headers={"Idempotency-Key": str(record["id"])},
                    allow_redirects=False,
                ) as response,
            ):
                delivered = 200 <= response.status < 300
        except Exception as exc:  # noqa: BLE001 - isolate each job or stream failure
            log.warning("Webhook %s failed (%s)", record["id"], type(exc).__name__)
            delivered = False
        await conn.execute(
            """UPDATE webhook_jobs SET attempts=attempts+1,
            delivered_at=CASE WHEN $2 THEN now() END,
            due_at=now()+interval '30 seconds'*power(2,attempts) WHERE booking_id=$1""",
            job["booking_id"],
            delivered,
        )
        return True


async def worker(job, pool, http):
    while True:
        try:
            if await job(pool, http):
                continue
        except Exception as exc:  # noqa: BLE001 - isolate each job or stream failure
            log.error("%s failed (%s)", job.__name__, type(exc).__name__)
        await asyncio.sleep(2)
