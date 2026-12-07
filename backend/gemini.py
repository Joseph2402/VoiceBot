import asyncio
import json
import math
import random
from urllib.parse import quote

from .database import CHAT_MODEL, EMBED_MODEL

BASE = "https://generativelanguage.googleapis.com/v1beta/models/"


def retry_delay(response, attempt):
    delays = [min(30, 2 ** (attempt + 1)) + random.random()]
    try:
        delays.append(float(response.headers.get("Retry-After", "0")))
    except ValueError:
        pass
    try:
        for detail in response.json()["error"].get("details", []):
            if detail.get("@type") == "type.googleapis.com/google.rpc.RetryInfo":
                delays.append(float(detail["retryDelay"].removesuffix("s")))
    except (ValueError, KeyError, AttributeError, TypeError):
        pass
    return max(delays)


class Gemini:
    def __init__(self, client, key):
        self.client = client
        self.headers = {"x-goog-api-key": key}

    async def embed(self, texts, query=False):
        model = "models/" + EMBED_MODEL
        requests = [
            {
                "model": model,
                "content": {"parts": [{"text": t}]},
                "outputDimensionality": 768,
                "taskType": "RETRIEVAL_QUERY" if query else "RETRIEVAL_DOCUMENT",
            }
            for t in texts
        ]
        retries = 0 if query else 4
        for attempt in range(retries + 1):
            r = await self.client.post(
                BASE + quote(EMBED_MODEL, safe="") + ":batchEmbedContents",
                headers=self.headers,
                json={"requests": requests},
            )
            if r.status_code != 429 or attempt == retries:
                break
            delay = retry_delay(r, attempt)
            if delay > 120:
                break
            await asyncio.sleep(delay)
        r.raise_for_status()
        vectors = [entry["values"] for entry in r.json()["embeddings"]]
        if len(vectors) != len(texts) or any(
            len(v) != 768 or not all(map(math.isfinite, v)) for v in vectors
        ):
            raise ValueError("Invalid embedding dimensions.")
        return [json.dumps(v, separators=(",", ":")) for v in vectors]

    async def stream(self, body):
        url = BASE + quote(CHAT_MODEL, safe="") + ":streamGenerateContent?alt=sse"
        for attempt in range(3):
            async with self.client.stream(
                "POST", url, headers=self.headers, json=body
            ) as r:
                if r.status_code == 503 and attempt < 2:
                    await r.aread()
                    delay = retry_delay(r, attempt)
                    if delay > 15:
                        r.raise_for_status()
                else:
                    r.raise_for_status()
                    async for line in r.aiter_lines():
                        if line.startswith("data:"):
                            packet = json.loads(line[5:])
                            for candidate in packet.get("candidates", [])[:1]:
                                for part in candidate.get("content", {}).get(
                                    "parts", []
                                ):
                                    if not part.get("thought"):
                                        yield part
                    return
            await asyncio.sleep(delay)
