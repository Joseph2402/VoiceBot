import json
import math
from urllib.parse import quote

from .database import CHAT_MODEL, EMBED_MODEL

BASE = "https://generativelanguage.googleapis.com/v1beta/models/"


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
        r = await self.client.post(
            BASE + quote(EMBED_MODEL, safe="") + ":batchEmbedContents",
            headers=self.headers,
            json={"requests": requests},
        )
        r.raise_for_status()
        vectors = [entry["values"] for entry in r.json()["embeddings"]]
        if len(vectors) != len(texts) or any(
            len(v) != 768 or not all(map(math.isfinite, v)) for v in vectors
        ):
            raise ValueError("Invalid embedding dimensions.")
        return [json.dumps(v, separators=(",", ":")) for v in vectors]

    async def stream(self, body):
        url = BASE + quote(CHAT_MODEL, safe="") + ":streamGenerateContent?alt=sse"
        async with self.client.stream(
            "POST", url, headers=self.headers, json=body
        ) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if line.startswith("data:"):
                    packet = json.loads(line[5:])
                    for candidate in packet.get("candidates", [])[:1]:
                        for part in candidate.get("content", {}).get("parts", []):
                            if not part.get("thought"):
                                yield part
