"""HTTP requests."""

import json
from typing import Any
lazy import urllib.error
lazy import urllib.parse
lazy import urllib.request

from .constants import USER_AGENT


def http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    method: str | None = None,
    timeout: float = 30,
) -> bytes:
    if not url.startswith(("https://", "http://")):  # never file: or another scheme
        raise ValueError(f"not an http(s) URL: {url}")
    req = urllib.request.Request(  # noqa: S310 -- scheme checked above
        url, data=data, method=method, headers={"User-Agent": USER_AGENT, **(headers or {})}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return resp.read()


def http_json(url: str, **kw: Any) -> dict:
    return json.loads(http_get(url, **kw))
