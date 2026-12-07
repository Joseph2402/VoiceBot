import asyncio
import hashlib
import json
import os
import re
from collections import deque
from urllib.parse import quote, urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup
from defusedxml import ElementTree
from markdownify import markdownify

from . import network
from .database import EMBED_MODEL, SEARCH_MODE, gemini_key
from .gemini import Gemini

PAGE_LIMIT = max(1, min(500, int(os.getenv("PAGE_LIMIT", "50"))))


def objects(value):
    if isinstance(value, list):
        for child in value:
            yield from objects(child)
    if isinstance(value, dict):
        yield value
        yield from objects(value.get("@graph", []))


def product_chunk(url, title, description, fields):
    metadata = {
        "title": title,
        "product_url": url,
        **{k: v for k, v in fields.items() if v is not None},
    }
    content = (
        json.dumps(metadata, ensure_ascii=False)
        + "\n"
        + BeautifulSoup(str(description or ""), "html.parser").get_text(" ", strip=True)
    )
    return url, "product", content[:12000], metadata


def product_image(value, base):
    if isinstance(value, list):
        value = next(iter(value), None)
    if isinstance(value, dict):
        value = value.get("src") or value.get("url") or value.get("contentUrl")
    if isinstance(value, str):
        url = urljoin(base, value)
        if urlsplit(url).scheme == "https":
            return url
    return None


def structured_products(soup, url):
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.get_text())
        except ValueError:
            continue
        for p in objects(data):
            kinds = p.get("@type", [])
            if "Product" not in (
                kinds if isinstance(kinds, list) else [kinds]
            ) or not p.get("name"):
                continue
            for offer in list(objects(p.get("offers"))) or [{}]:
                target = urljoin(url, str(offer.get("url") or p.get("url") or url))
                yield product_chunk(
                    target,
                    p["name"],
                    p.get("description"),
                    {
                        "image_url": product_image(p.get("image"), url),
                        "sku": offer.get("sku", p.get("sku")),
                        "price": offer.get("price"),
                        "currency": offer.get("priceCurrency"),
                        "stock_status": offer.get("availability"),
                        "variant": offer.get("name"),
                        "low_price": offer.get("lowPrice"),
                        "high_price": offer.get("highPrice"),
                    },
                )


def page_chunks(raw, url):
    soup = BeautifulSoup(raw, "html.parser")
    yield from structured_products(soup, url)
    for el in soup.select("nav,footer,script,style,noscript,header,form"):
        el.decompose()
    body = soup.select_one("main,article") or soup.body or soup
    for link in body.select("a[href]"):
        link["href"] = urljoin(url, link["href"])
    md = markdownify(str(body), heading_style="ATX", strip=["img"])
    path = urlsplit(url).path.lower()
    kind = (
        "policy"
        if re.search("policy|policies|shipping|refund|terms|privacy", path)
        else "service"
        if re.search("service|appointment|pricing|treatment|consult", path)
        else "general"
    )
    for section in re.split(r"(?m)(?=^#{1,3} )", md):
        # Approximate four characters per token, with 300 characters of overlap.
        section = section.strip()
        start = 0
        while start < len(section):
            end = min(start + 2000, len(section))
            if end < len(section):
                end = max(end - 120, section.rfind(" ", end - 120, end))
            yield url, kind, section[start:end], {}
            if end == len(section):
                break
            start = end - 300


async def json_feed(client, url):
    raw = await network.fetch(client, url)
    try:
        obj = json.loads(raw or "{}")
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


async def shopify(client, site, limit):
    root = site.rstrip("/") + "/"
    feed = await json_feed(client, urljoin(root, "/products.json?limit=250&page=1"))
    currency = None
    if feed.get("products"):
        currency = (await json_feed(client, urljoin(root, "/cart.js"))).get("currency")
    page = 1
    count = 0
    while isinstance(feed.get("products"), list):
        products = feed["products"]
        for p in products:
            if count >= limit:
                return
            count += 1
            url = urljoin(root, "/products/" + quote(p["handle"], safe=""))
            for v in p.get("variants") or [{}]:
                target = url + ("?variant=" + str(v["id"]) if v.get("id") else "")
                yield product_chunk(
                    target,
                    p["title"],
                    p.get("body_html"),
                    {
                        "image_url": product_image(p.get("images"), root),
                        "variant": v.get("title"),
                        "price": v.get("price"),
                        "currency": v.get("currency") or p.get("currency") or currency,
                        "stock_status": v.get("available"),
                        "sku": v.get("sku"),
                    },
                )
        if len(products) < 250 or count >= limit:
            return
        page += 1
        feed = await json_feed(
            client, urljoin(root, f"/products.json?limit=250&page={page}")
        )


async def crawl(client, site, limit):
    origin = urlsplit(site)

    def internal(base, href):
        url = urldefrag(urljoin(base, href))[0]
        parts = urlsplit(url)
        if (parts.scheme, parts.netloc) == (origin.scheme, origin.netloc):
            return url
        return None

    async for product in shopify(client, site, limit):
        yield product
    pages = deque([site])
    maps = deque([urljoin(site, "/sitemap.xml")])
    seen_maps = set()
    while maps and len(seen_maps) < limit and len(pages) <= limit:
        url = maps.popleft()
        if url in seen_maps:
            continue
        seen_maps.add(url)
        raw = await network.fetch(client, url)
        if not raw:
            continue
        try:
            tree = ElementTree.fromstring(raw)
        except ElementTree.ParseError:
            continue
        for item in tree:
            loc = item.find("{*}loc")
            if loc is None or not loc.text:
                continue
            found = internal(url, loc.text.strip())
            if found and item.tag.split("}")[-1] == "sitemap" and len(maps) < limit:
                maps.append(found)
            elif found and len(pages) <= limit:
                pages.append(found)
    visited = set()
    while pages and len(visited) < limit:
        url = pages.popleft()
        if url in visited:
            continue
        visited.add(url)
        raw = await network.fetch(client, url)
        if not raw or "<" not in raw[:2048]:
            continue
        yield_chunks = page_chunks(raw, url)
        for chunk in yield_chunks:
            yield chunk
        soup = BeautifulSoup(raw, "html.parser")
        for a in soup.select("a[href]"):
            found = internal(url, a["href"])
            if (
                found
                and len(pages) < 3 * limit
                and found not in visited
                and not re.search(
                    r"\.(?:pdf|zip|png|jpe?g|mp[34]|gif|svg|webp)$",
                    urlsplit(found).path,
                    re.IGNORECASE,
                )
            ):
                pages.append(found)


async def rebuild(conn, http, bot):
    gemini = Gemini(http, gemini_key(bot)) if SEARCH_MODE == "gemini" else None
    seen = set()
    batch = []

    async def insert():
        vectors = (
            await gemini.embed([row[2] for row in batch])
            if gemini
            else [None] * len(batch)
        )
        await conn.executemany(
            """INSERT INTO knowledge_chunks
            (bot_id,source_url,chunk_type,content,metadata,embedding)
            VALUES ($1,$2,$3,$4,$5,$6::text::vector)""",
            [(bot["id"], *row, vec) for row, vec in zip(batch, vectors, strict=True)],
        )
        batch.clear()

    # Caller owns the transaction: readers keep the previous index until commit.
    await conn.execute("DELETE FROM knowledge_chunks WHERE bot_id=$1", bot["id"])
    async with network.session() as client, asyncio.timeout(1800):
        async for row in crawl(client, bot["website_url"], PAGE_LIMIT):
            digest = hashlib.sha256((row[0] + "\0" + row[2]).encode()).digest()
            if digest in seen:
                continue
            seen.add(digest)
            if len(seen) > 5000:
                raise ValueError("Crawl exceeds chunk limit. Reduce PAGE_LIMIT.")
            batch.append(row)
            if len(batch) == 32:
                await insert()
        if batch:
            await insert()
    if not seen:
        raise ValueError(
            "No indexable pages were found. Check the canonical website URL."
        )
    await conn.execute(
        """UPDATE bots SET indexed_model=$2,indexed_at=now(),ingest_state='ready',
                       ingest_detail=$3 WHERE id=$1""",
        bot["id"],
        EMBED_MODEL if gemini else "postgres",
        f"{len(seen)} chunks indexed",
    )
