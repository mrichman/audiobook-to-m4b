"""HTTP requests."""

import json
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
    req = urllib.request.Request(
        url, data=data, method=method, headers={"User-Agent": USER_AGENT, **(headers or {})}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def http_json(url: str, **kw) -> dict:
    return json.loads(http_get(url, **kw))
