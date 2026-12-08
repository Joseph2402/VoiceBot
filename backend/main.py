import asyncio
import hmac
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    HTTPException,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
)

from . import database, live
from .agent import answer
from .jobs import ingest_once, webhook_once, worker
from .network import checked_url

STATIC = Path(__file__).resolve().parents[1] / "static"
log = logging.getLogger(__name__)


class WidgetLogFilter(logging.Filter):
    def filter(self, record):
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            path = args[2]
            if path.startswith("/api/widget/"):
                record.args = (*args[:2], path.split("?", 1)[0], *args[3:])
        return True


@asynccontextmanager
async def lifespan(app):
    database.cipher()
    access_logger = logging.getLogger("uvicorn.access")
    widget_log_filter = WidgetLogFilter()
    access_logger.addFilter(widget_log_filter)
    async with (
        await database.pool() as pool,
        httpx.AsyncClient(timeout=60, trust_env=False) as http,
    ):
        await pool.fetchval("SELECT count(*) FROM ingest_jobs")
        app.state.pool, app.state.http = pool, http
        tasks = [
            asyncio.create_task(worker(fn, pool, http))
            for fn in (ingest_once, webhook_once)
        ]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            access_logger.removeFilter(widget_log_filter)


app = FastAPI(title="Relay • Website assistants", lifespan=lifespan)
widget = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
widget.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["POST", "GET"],
    allow_headers=["Content-Type"],
    allow_credentials=False,
)


def auth_config():
    url = os.getenv("SUPABASE_URL", "").rstrip("/")
    key = os.getenv("SUPABASE_PUBLISHABLE_KEY", "")
    if not url.startswith("https://") or not key:
        raise HTTPException(503, "Email sign-in is not configured.")
    return url + "/auth/v1", key


class Login(BaseModel):
    email: str = Field(max_length=254)
    password: SecretStr


@app.post("/api/signup")
async def signup(body: Login):
    base, key = auth_config()
    result = await app.state.http.post(
        base + "/signup",
        headers={"apikey": key},
        json={"email": body.email, "password": body.password.get_secret_value()},
    )
    if result.status_code == 429:
        raise HTTPException(429, "Too many attempts. Please try again later.")
    if not result.is_success:
        raise HTTPException(
            400,
            "Signup failed. Check the email and password, or sign in if you already have an account.",
        )
    return JSONResponse(
        {"access_token": result.json().get("access_token")},
        headers={"Cache-Control": "no-store"},
    )


def is_operator(user_id):
    return (
        bool(user_id)
        and str(user_id) == os.getenv("RELAY_OPERATOR_USER_ID", "").strip()
    )


@app.post("/api/login")
async def login(body: Login):
    base, key = auth_config()
    result = await app.state.http.post(
        base + "/token?grant_type=password",
        headers={"apikey": key},
        json={"email": body.email, "password": body.password.get_secret_value()},
    )
    if not result.is_success:
        raise HTTPException(401, "Sign-in failed. Check your email and password.")
    session = result.json()
    return JSONResponse(
        {
            "access_token": session["access_token"],
            "operator": is_operator(session["user"]["id"]),
        },
        headers={"Cache-Control": "no-store"},
    )


async def authorize(request: Request):
    header = request.headers.get("authorization", "")
    request.state.owner = None
    if not header.startswith("Bearer ") or not os.getenv("SUPABASE_PUBLISHABLE_KEY"):
        raise HTTPException(401, "Sign in to access this workspace.")
    base, key = auth_config()
    result = await app.state.http.get(
        base + "/user", headers={"apikey": key, "Authorization": header}
    )
    if not result.is_success:
        raise HTTPException(401, "Session expired. Sign in again.")
    owner = UUID(result.json()["id"])
    if is_operator(owner):
        return
    request.state.owner = owner
    if "bot_id" in request.path_params:
        try:
            bot_id = UUID(request.path_params["bot_id"])
        except ValueError:
            raise HTTPException(404, "Bot not found.")
        if not await app.state.pool.fetchval(
            "SELECT 1 FROM bots WHERE id=$1 AND owner_id=$2", bot_id, owner
        ):
            raise HTTPException(404, "Bot not found.")


admin = APIRouter(prefix="/api/bots", dependencies=[Depends(authorize)])


class Settings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True
    )
    name: str = Field(min_length=1, max_length=100)
    logo_url: str | None = Field(
        default=None,
        pattern=r"^data:image/(png|jpeg|webp|gif);base64,[A-Za-z0-9+/]+={0,2}$",
        max_length=350000,
    )
    website_url: str = Field(min_length=1, max_length=2000)
    business_type: Literal["ecommerce", "service", "hybrid"]
    brand_color: str = Field(default="#176256", pattern=r"^#[0-9a-fA-F]{6}$")
    welcome_message: str = Field(
        default="Hello! How can I help?", min_length=1, max_length=500
    )
    system_prompt_overrides: str = Field(default="", max_length=2000)
    allowed_domains: list[str] = Field(default_factory=list, max_length=30)
    booking_webhook_url: str | None = Field(default=None, max_length=2000)
    api_key: SecretStr | None = None
    google_calendar_id: str | None = Field(default=None, max_length=512)
    appointment_minutes: int = Field(default=30, ge=5, le=480)
    google_calendar_key: SecretStr | None = None

    @field_validator("google_calendar_key")
    @classmethod
    def validate_calendar_key(cls, value):
        if value:
            from .calendar import service_account

            service_account(value.get_secret_value())
        return value

    @field_validator("website_url", "booking_webhook_url")
    @classmethod
    def url(cls, value):
        return checked_url(value) if value else value

    @field_validator("allowed_domains")
    @classmethod
    def domains(cls, values):
        clean = []
        for value in values:
            host = value.strip().lower().rstrip(".")
            if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*", host):
                raise ValueError("Use exact hostnames without paths, schemes or ports.")
            clean.append(host)
        return list(dict.fromkeys(clean))

    def columns(self):
        data = self.model_dump(exclude={"api_key", "google_calendar_key"})
        if "logo_url" not in self.model_fields_set:
            data.pop("logo_url")
        if not data["allowed_domains"]:
            data["allowed_domains"] = [urlsplit(self.website_url).hostname]
        if "api_key" in self.model_fields_set:
            key = self.api_key.get_secret_value().strip() if self.api_key else ""
            data["encrypted_api_key"] = (
                database.cipher().encrypt(key.encode()).decode() if key else None
            )
        for field in ("google_calendar_id", "appointment_minutes"):
            if field not in self.model_fields_set:
                data.pop(field)
        if "google_calendar_key" in self.model_fields_set:
            value = self.google_calendar_key
            data["encrypted_google_calendar_key"] = (
                database.cipher().encrypt(value.get_secret_value().encode()).decode()
                if value
                else None
            )
        return data


@app.exception_handler(RequestValidationError)
@widget.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    # Never echo secrets or visitor data in validation responses.
    return JSONResponse(
        {"detail": [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()]},
        status_code=422,
    )


@admin.get("")
async def list_bots(request: Request):
    rows = await app.state.pool.fetch(
        "SELECT "
        + database.ADMIN_FIELDS
        + " FROM bots WHERE $1::uuid IS NULL OR owner_id=$1 ORDER BY created_at DESC",
        request.state.owner,
    )
    return list(map(dict, rows))


@admin.post("", status_code=201)
async def create(settings: Settings, request: Request):
    values = settings.columns()
    values["owner_id"] = request.state.owner
    cols = ", ".join(values)
    binds = ", ".join(f"${i}" for i in range(1, len(values) + 1))
    return dict(
        await app.state.pool.fetchrow(
            f"INSERT INTO bots ({cols}) VALUES ({binds}) RETURNING "
            + database.ADMIN_FIELDS,
            *values.values(),
        )
    )


async def require_bot(id, fields):
    bot = await app.state.pool.fetchrow(f"SELECT {fields} FROM bots WHERE id=$1", id)
    if not bot:
        raise HTTPException(404, "Bot not found.")
    return bot


@admin.get("/{bot_id}")
async def get_bot(bot_id: UUID):
    return dict(await require_bot(bot_id, database.ADMIN_FIELDS))


@admin.put("/{bot_id}")
async def update(bot_id: UUID, settings: Settings):
    values = settings.columns()
    assignments = ", ".join(f"{key}=${i}" for i, key in enumerate(values, 2))
    row = await app.state.pool.fetchrow(
        f"UPDATE bots SET {assignments} WHERE id=$1 RETURNING " + database.ADMIN_FIELDS,
        bot_id,
        *values.values(),
    )
    if not row:
        raise HTTPException(404, "Bot not found.")
    return dict(row)


@admin.delete("/{bot_id}", status_code=204)
async def remove(bot_id: UUID):
    if (
        await app.state.pool.execute("DELETE FROM bots WHERE id=$1", bot_id)
        == "DELETE 0"
    ):
        raise HTTPException(404, "Bot not found.")
    return Response(status_code=204)


class CrawlPermission(BaseModel):
    authorized: Literal[True]
    website_url: str = Field(min_length=1, max_length=2000)


@admin.post("/{bot_id}/ingest", status_code=202)
async def ingest(bot_id: UUID, permission: CrawlPermission):
    async with app.state.pool.acquire() as conn, conn.transaction():
        website = await conn.fetchval(
            "SELECT website_url FROM bots WHERE id=$1", bot_id
        )
        if website is None:
            raise HTTPException(404, "Bot not found.")
        if website != permission.website_url:
            raise HTTPException(
                409,
                "The website changed. Reload its settings and confirm permission again.",
            )
        inserted = await conn.fetchval(
            """INSERT INTO ingest_jobs(bot_id, authorized_url) VALUES($1,$2)
                                      ON CONFLICT DO NOTHING RETURNING bot_id""",
            bot_id,
            website,
        )
        if inserted:
            await conn.execute(
                "UPDATE bots SET ingest_state='pending',ingest_detail='Crawl queued or running' WHERE id=$1",
                bot_id,
            )
    return {"status": "pending"}


@admin.get("/{bot_id}/activity")
async def activity(bot_id: UUID):
    bot = await require_bot(bot_id, "indexed_at, refresh_due, refresh_url, website_url")
    pool = app.state.pool
    stats = await pool.fetchrow(
        """SELECT count(DISTINCT session_id) FILTER (WHERE role='user') AS conversations,
        count(*) FILTER (WHERE role='unanswered') AS unanswered,
        count(*) FILTER (WHERE role='handoff') AS handoffs,
        (SELECT count(*) FROM bookings WHERE bot_id=$1) AS bookings
        FROM conversation_messages WHERE bot_id=$1""",
        bot_id,
    )
    sources = await pool.fetch(
        """SELECT source_url, count(*) AS chunks,
        count(*) FILTER (WHERE chunk_type='product' AND coalesce(metadata->>'image_url','')='') AS missing_images
        FROM knowledge_chunks WHERE bot_id=$1 GROUP BY source_url ORDER BY source_url LIMIT 100""",
        bot_id,
    )
    inbox = await pool.fetch(
        """SELECT session_id, max(created_at) AS updated_at,
        bool_or(role='handoff') AND
        max(id) FILTER (WHERE role IN ('handoff','user')) > coalesce(max(id) FILTER (WHERE role='human'),0) AS needs_reply
        FROM conversation_messages WHERE bot_id=$1 GROUP BY session_id ORDER BY max(id) DESC LIMIT 25""",
        bot_id,
    )
    slots = await pool.fetch(
        """SELECT id,service,starts_at,booking_id FROM appointment_slots
        WHERE bot_id=$1 AND starts_at>now() ORDER BY starts_at LIMIT 100""",
        bot_id,
    )
    return {
        "stats": dict(stats),
        "sources": [dict(r) for r in sources],
        "inbox": [dict(r) for r in inbox],
        "slots": [dict(r) for r in slots],
        "indexed_at": bot["indexed_at"],
        "scheduled": bot["refresh_url"] == bot["website_url"],
    }


@admin.put("/{bot_id}/refresh")
async def refresh_schedule(bot_id: UUID, permission: CrawlPermission | None = None):
    pool = app.state.pool
    if permission is None:
        await pool.execute(
            "UPDATE bots SET refresh_url=NULL, refresh_due=NULL WHERE id=$1", bot_id
        )
    elif not await pool.fetchval(
        """UPDATE bots SET refresh_url=website_url,refresh_due=now()+interval '1 day'
        WHERE id=$1 AND website_url=$2 RETURNING id""",
        bot_id,
        permission.website_url,
    ):
        raise HTTPException(409, "The website changed. Confirm permission again.")
    return {"scheduled": permission is not None}


class AppointmentSlot(BaseModel):
    service: str = Field(min_length=1, max_length=120)
    starts_at: AwareDatetime


@admin.post("/{bot_id}/slots", status_code=201)
async def add_slot(bot_id: UUID, slot: AppointmentSlot):
    await require_bot(bot_id, "id")
    if slot.starts_at <= datetime.now(timezone.utc):
        raise HTTPException(422, "Choose a time in the future.")
    if not await app.state.pool.fetchval(
        """INSERT INTO appointment_slots(bot_id,service,starts_at)
        VALUES($1,$2,$3) ON CONFLICT DO NOTHING RETURNING id""",
        bot_id,
        slot.service,
        slot.starts_at,
    ):
        raise HTTPException(409, "That time already exists.")
    return {"saved": True}


@admin.delete("/{bot_id}/slots/{slot_id}", status_code=204)
async def remove_slot(bot_id: UUID, slot_id: UUID):
    if not await app.state.pool.fetchval(
        """DELETE FROM appointment_slots WHERE bot_id=$1 AND id=$2
        AND booking_id IS NULL RETURNING id""",
        bot_id,
        slot_id,
    ):
        raise HTTPException(409, "Only an available slot can be removed.")
    return Response(status_code=204)


class InboxMessage(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    session_id: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=4000)


@admin.get("/{bot_id}/inbox")
async def inbox(bot_id: UUID, session_id: str):
    rows = await app.state.pool.fetch(
        """SELECT role,content,created_at FROM conversation_messages
        WHERE bot_id=$1 AND session_id=$2 ORDER BY id DESC LIMIT 100""",
        bot_id,
        session_id,
    )
    return [dict(r) for r in reversed(rows)]


@admin.post("/{bot_id}/reply")
async def reply_to_visitor(bot_id: UUID, body: InboxMessage):
    if not await app.state.pool.fetchval(
        """INSERT INTO conversation_messages(bot_id,session_id,role,content)
        SELECT $1,$2,'human',$3 WHERE EXISTS(SELECT 1 FROM conversation_messages WHERE bot_id=$1 AND session_id=$2)
        RETURNING id""",
        bot_id,
        body.session_id,
        body.message,
    ):
        raise HTTPException(404, "Conversation not found.")
    return {"saved": True}


@admin.get("/{bot_id}/bookings")
async def bookings(bot_id: UUID, offset: int = 0):
    await require_bot(bot_id, "id")
    rows = await app.state.pool.fetch(
        """SELECT b.id,b.customer_name,b.customer_email,b.customer_phone,
        b.item_or_service,b.preferred_datetime,b.status,b.created_at,
        CASE WHEN w.delivered_at IS NOT NULL THEN 'delivered' WHEN w.attempts>=8 THEN 'failed'
             WHEN w.booking_id IS NOT NULL THEN 'pending' ELSE 'off' END AS webhook
        FROM bookings b LEFT JOIN webhook_jobs w ON w.booking_id=b.id
        WHERE b.bot_id=$1 ORDER BY b.created_at DESC,b.id LIMIT 50 OFFSET $2""",
        bot_id,
        max(0, offset),
    )
    return list(map(dict, rows))


def preview_signature(bot_id, expires):
    return hmac.digest(
        os.environ["ENCRYPTION_KEY"].encode(),
        f"relay-preview:{bot_id}:{expires}".encode(),
        "sha256",
    ).hex()


@admin.post("/{bot_id}/preview")
async def issue_preview(bot_id: UUID):
    await require_bot(bot_id, "id")
    expires = int(time.time()) + 1800
    return {"preview": f"{expires}.{preview_signature(bot_id, expires)}"}


@admin.put("/{bot_id}/embed")
async def enable_embed(request: Request, bot_id: UUID, enabled: bool):
    if request.state.owner is not None:
        raise HTTPException(403, "Only operators can change installation access.")
    if not await app.state.pool.fetchval(
        "UPDATE bots SET embed_enabled=$2 WHERE id=$1 RETURNING id", bot_id, enabled
    ):
        raise HTTPException(404, "Bot not found.")
    return {"embed_enabled": enabled}


async def widget_bot(request, bot_id):
    bot = await require_bot(bot_id, "*")
    expires, _, signature = request.query_params.get("preview", "").partition(".")
    if (
        expires.isascii()
        and expires.isdecimal()
        and len(expires) <= 12
        and int(expires) >= time.time()
        and hmac.compare_digest(
            signature.encode(), preview_signature(bot_id, expires).encode()
        )
    ):
        return bot
    if not bot["embed_enabled"]:
        raise HTTPException(403, "Website installation is locked.")
    raw = request.headers.get("origin") or request.headers.get("referer", "")
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").rstrip(".")
        valid = (
            parsed.scheme in ("http", "https")
            and parsed.username is None
            and parsed.password is None
        )
    except ValueError:
        valid = False
    if not valid or not (
        host in bot["allowed_domains"]
        or (
            os.getenv("DEV_MODE", "").lower() == "true"
            and host in {"localhost", "127.0.0.1", "::1"}
        )
    ):
        raise HTTPException(403, "This website is not enabled for this bot.")
    return bot


@widget.websocket("/voice/{bot_id}")
async def voice(socket: WebSocket, bot_id: UUID, session_id: str = ""):
    try:
        bot = await widget_bot(socket, bot_id)
    except HTTPException:
        await socket.close(code=1008)
        return
    if session_id and await human_handoff(bot_id, session_id):
        await socket.close(code=1008)
        return
    if live.slots.locked():
        await socket.close(code=1013)
        return
    await socket.accept()
    try:
        async with live.slots, asyncio.timeout(300):
            await live.conversation(socket, app.state.pool, bot)
    except WebSocketDisconnect:
        return
    except Exception as exc:
        log.warning("Live voice ended for %s (%s)", bot_id, type(exc).__name__)
        await socket.close(code=1011)
        return
    await socket.close()


@widget.get("/config/{bot_id}")
async def config(request: Request, bot_id: UUID):
    bot = await widget_bot(request, bot_id)
    return {k: bot[k] for k in database.PUBLIC_FIELDS.split(", ")}


async def human_handoff(bot_id, session_id):
    return await app.state.pool.fetchval(
        """SELECT EXISTS(SELECT 1 FROM conversation_messages
        WHERE bot_id=$1 AND session_id=$2 AND role='handoff')""",
        bot_id,
        session_id,
    )


@widget.post("/handoff/{bot_id}")
async def request_handoff(request: Request, bot_id: UUID, body: InboxMessage):
    await widget_bot(request, bot_id)
    await app.state.pool.execute(
        """INSERT INTO conversation_messages(bot_id,session_id,role,content)
        SELECT $1,$2,'handoff',$3 WHERE NOT EXISTS(
          SELECT 1 FROM conversation_messages WHERE bot_id=$1 AND session_id=$2 AND role='handoff')""",
        bot_id,
        body.session_id,
        body.message,
    )
    return {"requested": True}


@widget.get("/replies/{bot_id}")
async def visitor_replies(
    request: Request,
    bot_id: UUID,
    session_id: str,
    after: int = 0,
    include_mode: bool = False,
):
    await widget_bot(request, bot_id)
    rows = await app.state.pool.fetch(
        """SELECT id,content FROM conversation_messages
        WHERE bot_id=$1 AND session_id=$2 AND role='human' AND id>$3 ORDER BY id LIMIT 50""",
        bot_id,
        session_id,
        after,
    )
    replies = [dict(r) for r in rows]
    if include_mode:
        return {"replies": replies, "human": await human_handoff(bot_id, session_id)}
    return replies


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=12000)


class Chat(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    bot_id: UUID
    session_id: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=4000)
    history: list[Turn] = Field(default_factory=list, max_length=16)


@widget.post("/chat")
async def chat(request: Request, body: Chat):
    bot = await widget_bot(request, body.bot_id)
    used = await app.state.pool.fetchval(
        """INSERT INTO chat_usage(bot_id,bucket,requests)
        VALUES($1,date_trunc('minute',now()),1) ON CONFLICT(bot_id) DO UPDATE SET
        requests=CASE WHEN chat_usage.bucket=excluded.bucket THEN chat_usage.requests+1 ELSE 1 END,
        bucket=excluded.bucket RETURNING requests""",
        body.bot_id,
    )
    if used > int(os.getenv("CHAT_PER_MINUTE", "60")):
        raise HTTPException(
            429,
            "Chat is busy. Please try again in a minute.",
            headers={"Retry-After": "60"},
        )

    async def stream():
        try:
            await app.state.pool.execute(
                "INSERT INTO conversation_messages(bot_id,session_id,role,content) VALUES($1,$2,'user',$3)",
                body.bot_id,
                body.session_id,
                body.message,
            )
            if await human_handoff(body.bot_id, body.session_id):
                yield 'data: {"human":true,"done":true}\n\n'
                return
            reply = []
            async with asyncio.timeout(120):
                async for token in answer(app.state.pool, app.state.http, bot, body):
                    if isinstance(token, str):
                        reply.append(token)
                    elif token.get("unanswered"):
                        await app.state.pool.execute(
                            "INSERT INTO conversation_messages(bot_id,session_id,role,content) VALUES($1,$2,'unanswered',$3)",
                            body.bot_id,
                            body.session_id,
                            body.message,
                        )
                        continue
                    yield (
                        "data: "
                        + json.dumps(
                            token if isinstance(token, dict) else {"text": token}
                        )
                        + "\n\n"
                    )
            if reply:
                await app.state.pool.execute(
                    "INSERT INTO conversation_messages(bot_id,session_id,role,content) VALUES($1,$2,'assistant',$3)",
                    body.bot_id,
                    body.session_id,
                    "".join(reply)[:12000],
                )
            yield 'data: {"done":true}\n\n'
        except httpx.HTTPStatusError as exc:
            operation = exc.request.url.path.rsplit(":", 1)[-1]
            log.warning(
                "Gemini %s failed for bot %s (HTTP %s)",
                operation,
                body.bot_id,
                exc.response.status_code,
            )
            if exc.response.status_code == 503:
                yield 'data: {"error":"The AI service is temporarily busy. Try again in a moment or choose Connect to human."}\n\n'
            else:
                yield 'data: {"error":"Chat is unavailable. Please try again later."}\n\n'
        except Exception as exc:  # noqa: BLE001 - isolate each job or stream failure
            log.warning("Chat failed for %s (%s)", body.bot_id, type(exc).__name__)
            yield 'data: {"error":"Chat is unavailable. Please try again later."}\n\n'

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


@app.get("/")
async def dashboard():
    return FileResponse(
        STATIC / "dashboard.html", headers={"Cache-Control": "no-store"}
    )


@app.get("/widget.js")
async def javascript():
    return FileResponse(
        STATIC / "widget.js",
        media_type="application/javascript",
        headers={
            "Access-Control-Allow-Origin": "*",
            "Cross-Origin-Resource-Policy": "cross-origin",
            "Cache-Control": "no-cache",
        },
    )


@app.get("/dashboard.js")
async def dashboard_script():
    return FileResponse(
        STATIC / "dashboard.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/healthz")
async def health():
    await app.state.pool.fetchval("SELECT 1")
    return {"status": "ok"}


app.include_router(admin)
app.mount("/api/widget", widget)


@app.get("/privacy")
async def privacy():
    return FileResponse(STATIC / "privacy.html")


@app.get("/terms")
async def terms():
    return FileResponse(STATIC / "terms.html")


@app.get("/console.css")
async def console_style():
    return FileResponse(STATIC / "console.css", media_type="text/css")
