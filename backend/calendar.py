"""Reserve Relay openings in a Google calendar owned by the customer."""

import base64
import hashlib
import json
import time
from datetime import timedelta
from urllib.parse import quote

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .database import cipher

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/calendar/v3"


class CalendarUnavailable(Exception):
    pass


def service_account(raw):
    try:
        if len(raw) > 20000:
            raise ValueError
        obj = json.loads(raw)
        email = obj["client_email"]
        key = serialization.load_pem_private_key(
            obj["private_key"].encode(), password=None
        )
        if (
            obj["type"] != "service_account"
            or not email.endswith(".gserviceaccount.com")
            or not isinstance(key, rsa.RSAPrivateKey)
        ):
            raise ValueError
        return email, key
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Enter a valid Google service account JSON key.") from exc


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


async def reserve(http, bot, slot, fingerprint):
    encrypted = bot["encrypted_google_calendar_key"]
    if not encrypted:
        raise CalendarUnavailable()
    email, key = service_account(cipher().decrypt(encrypted.encode()).decode())
    issued = int(time.time())
    claims = {
        "iss": email,
        "scope": "https://www.googleapis.com/auth/calendar",
        "aud": TOKEN_URL,
        "iat": issued,
        "exp": issued + 300,
    }
    assertion = (
        b64(b'{"alg":"RS256","typ":"JWT"}') + b"." + b64(json.dumps(claims).encode())
    )
    assertion += b"." + b64(key.sign(assertion, padding.PKCS1v15(), hashes.SHA256()))
    calendar_id = bot["google_calendar_id"]
    events = f"{API}/calendars/{quote(calendar_id, safe='')}/events"
    event_id = hashlib.sha256(f"relay:{bot['id']}:{slot['id']}".encode()).hexdigest()
    begin = slot["starts_at"]
    end = begin + timedelta(minutes=bot["appointment_minutes"])
    timeout = httpx.Timeout(8.0)
    try:
        auth = await http.post(
            TOKEN_URL,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion.decode(),
            },
            timeout=timeout,
        )
        auth.raise_for_status()
        headers = {"Authorization": "Bearer " + auth.json()["access_token"]}
        existing = await http.get(
            events + "/" + event_id, headers=headers, timeout=timeout
        )
        if existing.status_code != 404:
            existing.raise_for_status()
            event = existing.json()
            return (
                event.get("status") != "cancelled"
                and event.get("extendedProperties", {})
                .get("private", {})
                .get("relayFingerprint")
                == fingerprint
            )
        availability = await http.post(
            API + "/freeBusy",
            headers=headers,
            timeout=timeout,
            json={
                "timeMin": begin.isoformat(),
                "timeMax": end.isoformat(),
                "items": [{"id": calendar_id}],
            },
        )
        availability.raise_for_status()
        result = availability.json()["calendars"][calendar_id]
        if result.get("errors"):
            raise CalendarUnavailable()
        if result["busy"]:
            return False
        response = await http.post(
            events,
            headers=headers,
            timeout=timeout,
            json={
                "id": event_id,
                "summary": slot["service"],
                "start": {"dateTime": begin.isoformat()},
                "end": {"dateTime": end.isoformat()},
                "extendedProperties": {"private": {"relayFingerprint": fingerprint}},
            },
        )
        if response.status_code == 409:
            existing = await http.get(
                events + "/" + event_id, headers=headers, timeout=timeout
            )
            existing.raise_for_status()
            event = existing.json()
            return (
                event.get("status") != "cancelled"
                and event.get("extendedProperties", {})
                .get("private", {})
                .get("relayFingerprint")
                == fingerprint
            )
        response.raise_for_status()
        return True
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        raise CalendarUnavailable() from exc
