"""HTTP requests, tried again when a server is busy or the network blips."""

import json
import math
import threading
from collections.abc import Sequence
from typing import Any
lazy import ssl
lazy import time
lazy import urllib.error
lazy import urllib.parse
lazy import urllib.request
lazy from email.utils import parsedate_to_datetime

from .constants import USER_AGENT
from .output import note

# Catalogs (Audible, Audnexus, LibriVox, Open Library, Gutenberg) answer a
# burst of lookups with 429 or a passing 5xx. Without a second try, a --batch
# builds that book with local metadata only, then skips it as done. A request
# that's safe to send twice is tried again after these waits (seconds), or
# after the server's Retry-After when that's longer.
WAITS: tuple[float, ...] = (2, 6, 18)
# A longer Retry-After gives up at once: a batch shouldn't stall on one lookup.
MAX_WAIT = 60.0
# A server that failed every try gets one try a request for this long, so a
# catalog that's down costs a batch one failed request a book, not the waits.
DOWN_FOR = 600.0
_down: dict[str, float] = {}  # host -> when (monotonic) it last failed every try
_down_lock = threading.Lock()


def retryable(e: OSError) -> bool:
    """Whether trying again could help: a time-out, a dropped connection, a busy
    or failing server; not an answer such as 404, nor a certificate refused."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code in (408, 425, 429) or (e.code >= 500 and e.code != 501)
    reason = e.reason if isinstance(e, urllib.error.URLError) else e
    return not isinstance(reason, ssl.SSLCertVerificationError)


def retry_after(e: OSError) -> float:
    """The seconds an answer's Retry-After asks for (seconds or a date), else 0."""
    if not isinstance(e, urllib.error.HTTPError):
        return 0.0
    value = (e.headers.get("Retry-After") or "").strip()
    if not value:
        return 0.0
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except TypeError, ValueError:
        return 0.0


def why(e: OSError) -> str:
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code}"
    return str(e.reason if isinstance(e, urllib.error.URLError) else e)


def http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    method: str | None = None,
    timeout: float = 30,
    waits: Sequence[float] | None = None,
) -> bytes:
    """The body of url's answer. waits: the pauses before each new try; by
    default WAITS for a GET (one try while its server is down) and none for
    anything else, which might do its work twice."""
    if not url.startswith(("https://", "http://")):  # never file: or another scheme
        raise ValueError(f"not an http(s) URL: {url}")
    host = urllib.parse.urlsplit(url).netloc
    # Which servers are down is kept for plain GETs; a caller's own waits are its own.
    remember = waits is None and data is None and method in (None, "GET")
    if waits is None:
        waits = WAITS if remember else ()
        with _down_lock:
            if time.monotonic() - _down.get(host, -math.inf) < DOWN_FOR:
                waits = ()
    req = urllib.request.Request(  # noqa: S310 -- scheme checked above
        url, data=data, method=method, headers={"User-Agent": USER_AGENT, **(headers or {})}
    )
    for attempt in range(len(waits) + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
                body = resp.read()
        except OSError as e:
            if isinstance(e, urllib.error.HTTPError):
                e.close()  # its socket; .code and .headers stay
            wait = max(waits[attempt], retry_after(e)) if attempt < len(waits) else math.inf
            if not retryable(e) or wait > MAX_WAIT:
                if remember and retryable(e):
                    with _down_lock:
                        _down[host] = time.monotonic()
                raise
            note(f"{host}: {why(e)}; trying again in {wait:.0f} s")
            time.sleep(wait)
        else:
            if remember:
                with _down_lock:
                    _down.pop(host, None)
            return body
    raise AssertionError("unreachable")


def http_json(url: str, **kw: Any) -> dict[str, Any]:
    return json.loads(http_get(url, **kw))
