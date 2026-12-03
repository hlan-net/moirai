"""Telling whether a feed address is already registered (#416).

Two addresses name the same feed when they differ only in what a server does
not care about: ``http`` or ``https``, the case of the host, a ``www.``
prefix, a trailing slash or a fragment. An address that redirects to a
registered one names that feed too.
"""

import logging
from urllib.parse import urlsplit

import requests

logger = logging.getLogger(__name__)

USER_AGENT = "MoiraiBot/1.0 (+https://github.com/hlan-net/moirai)"


def normalize_feed_url(url: str) -> str:
    """A form of the address in which the same feed is written one way."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    port = f":{parts.port}" if parts.port and parts.port not in (80, 443) else ""
    path = parts.path.rstrip("/")
    query = f"?{parts.query}" if parts.query else ""
    return f"{host}{port}{path}{query}"


def resolve_feed_url(url: str, timeout: float = 10) -> str | None:
    """Where the address leads after redirects, or None when it cannot be
    reached. The body is not read."""
    try:
        with requests.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
            allow_redirects=True,
            stream=True,
        ) as res:
            return res.url or None
    except requests.exceptions.RequestException as e:
        logger.info("Could not resolve feed address %s: %s", url, e)
        return None


def find_registered(feeds: list[dict], addresses: list[str | None]) -> dict | None:
    """The registered feed that one of ``addresses`` names, if any."""
    wanted = {normalize_feed_url(a) for a in addresses if a}
    for feed in feeds:
        for field in ("url", "original_url"):
            value = feed.get(field)
            if isinstance(value, str) and normalize_feed_url(value) in wanted:
                return feed
    return None
