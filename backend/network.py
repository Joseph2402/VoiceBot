"""Resolve public destinations at connection time, including literal IPs."""

import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.resolver import ThreadedResolver
from yarl import URL


def public_ip(value):
    ip = ipaddress.ip_address(value)
    if not ip.is_global or ip.is_multicast or getattr(ip, "ipv4_mapped", None):
        raise ValueError("Destination must be a public internet address.")


def checked_url(url):
    # Use the connector's own IDNA and URL normalization before checking the host.
    url = str(URL(url))
    p = urlsplit(url)
    if (
        p.scheme not in ("http", "https")
        or not p.hostname
        or p.username is not None
        or p.password is not None
    ):
        raise ValueError("Enter a public HTTP or HTTPS URL.")
    if p.port not in (80, 443, None) or "%" in p.hostname or "\\" in p.netloc:
        raise ValueError("Invalid destination.")
    try:
        ip = ipaddress.ip_address(p.hostname)
    except ValueError:
        # Some socket stacks accept shortened, octal, or integer IPv4 literals.
        try:
            ip = ipaddress.ip_address(socket.inet_aton(p.hostname))
        except OSError:
            return url
    public_ip(ip)
    return url


class PublicResolver(ThreadedResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        records = await super().resolve(host, port, family)
        for record in records:
            public_ip(record["host"])
        return records


def session():
    return aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(resolver=PublicResolver()),
        timeout=aiohttp.ClientTimeout(total=15),
        trust_env=False,
        headers={"User-Agent": "WebsiteKnowledgeBot/1.0"},
    )


async def fetch(client, url, redirects=3):
    async with client.get(checked_url(url), allow_redirects=False) as response:
        if response.status in (301, 302, 303, 307, 308) and redirects:
            target = urljoin(url, response.headers.get("Location", ""))
            if urlsplit(target).netloc == urlsplit(url).netloc and target != url:
                return await fetch(client, target, redirects - 1)
        if response.status == 429 or response.status >= 500:
            response.raise_for_status()
        if response.status != 200:
            return None
        data = bytearray()
        async for block in response.content.iter_chunked(65536):
            data.extend(block)
            if len(data) > 5_000_000:
                raise ValueError("Page exceeds the crawl size limit.")
        return data.decode(response.charset or "utf-8", errors="replace")
