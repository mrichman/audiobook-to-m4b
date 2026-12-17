"""HTTP requests tried again when a server is busy (net.py)."""

import http.server
import socket
import ssl
import threading
import urllib.error
from collections.abc import Iterator
from email.utils import formatdate
from typing import Any, final, override

import pytest

from audiobook_to_m4b import net


@final
class Flaky:
    """A server answering each request with the next scripted (status,
    headers), then 200 "ok"; it counts what it was sent."""

    def __init__(self) -> None:
        self.script: list[tuple[int, dict[str, str]]] = []
        self.requests: list[str] = []
        fake = self

        @final
        class Handler(http.server.BaseHTTPRequestHandler):
            @override
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _serve(self) -> None:
                fake.requests.append(self.command)
                status, headers = fake.script.pop(0) if fake.script else (200, {})
                body = b"ok" if status == 200 else b"busy"
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _serve

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/x"
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()


@pytest.fixture
def slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits between tries, not waited; and no server known to be down."""
    waits: list[float] = []
    monkeypatch.setattr("time.sleep", waits.append)
    monkeypatch.setattr(net, "_down", {})
    return waits


@pytest.fixture
def flaky() -> Iterator[Flaky]:
    srv = Flaky()
    yield srv
    srv.httpd.shutdown()
    srv.httpd.server_close()


def test_a_busy_server_is_tried_again(
    flaky: Flaky, slept: list[float], capsys: pytest.CaptureFixture[str]
):
    flaky.script = [(503, {}), (429, {})]
    assert net.http_get(flaky.url) == b"ok"
    assert slept == [2, 6]
    assert len(flaky.requests) == 3
    assert "HTTP 503; trying again in 2 s" in capsys.readouterr().err


def test_retry_after_is_honored_in_seconds_or_as_a_date(flaky: Flaky, slept: list[float]):
    flaky.script = [(429, {"Retry-After": "10"}), (503, {"Retry-After": formatdate(usegmt=True)})]
    assert net.http_get(flaky.url) == b"ok"
    assert slept == [10, 6]  # the longer of ours and theirs; a date already past: ours


def test_a_long_retry_after_gives_up_and_marks_the_server_down(flaky: Flaky, slept: list[float]):
    flaky.script = [(429, {"Retry-After": "3600"})]
    with pytest.raises(urllib.error.HTTPError):
        net.http_get(flaky.url)
    assert slept == []
    flaky.script = [(503, {})]
    with pytest.raises(urllib.error.HTTPError):  # down: one try only
        net.http_get(flaky.url)
    assert len(flaky.requests) == 2 and slept == []


def test_a_server_that_fails_every_try_gets_one_try_until_it_answers(
    flaky: Flaky, slept: list[float]
):
    flaky.script = [(500, {})] * 4
    with pytest.raises(urllib.error.HTTPError):
        net.http_get(flaky.url)
    assert slept == [2, 6, 18] and len(flaky.requests) == 4
    flaky.script = [(502, {})]
    with pytest.raises(urllib.error.HTTPError):
        net.http_get(flaky.url)
    assert len(flaky.requests) == 5
    assert net.http_get(flaky.url) == b"ok"  # answered: tried again as usual from now on
    flaky.script = [(503, {})]
    assert net.http_get(flaky.url) == b"ok"
    assert slept == [2, 6, 18, 2]


@pytest.mark.parametrize("status", [400, 404, 501])
def test_an_answer_is_not_tried_again(flaky: Flaky, slept: list[float], status: int):
    flaky.script = [(status, {})]
    with pytest.raises(urllib.error.HTTPError) as e:
        net.http_get(flaky.url)
    assert e.value.code == status and len(flaky.requests) == 1 and slept == []
    assert net.http_get(flaky.url) == b"ok"  # nor is the server taken for down


def test_a_post_is_sent_once(flaky: Flaky, slept: list[float]):
    """It might have done its work before the error (a --notify sent twice)."""
    flaky.script = [(503, {})]
    with pytest.raises(urllib.error.HTTPError):
        net.http_get(flaky.url, data=b"x", method="POST")
    assert flaky.requests == ["POST"] and slept == []


def test_a_caller_can_choose_its_own_waits(flaky: Flaky, slept: list[float]):
    flaky.script = [(503, {})] * 2
    with pytest.raises(urllib.error.HTTPError):
        net.http_get(flaky.url, waits=(5,))
    assert slept == [5]
    assert net.http_get(flaky.url) == b"ok"  # its failures don't mark the server down


def test_a_refused_connection_is_tried_again(slept: list[float]):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # nothing listens once it's closed
    with pytest.raises(urllib.error.URLError):
        net.http_get(f"http://127.0.0.1:{port}/x")
    assert slept == [2, 6, 18]


def test_a_refused_certificate_is_not_tried_again():
    cert = urllib.error.URLError(ssl.SSLCertVerificationError("self-signed certificate"))
    assert not net.retryable(cert)
    assert net.retryable(urllib.error.URLError(TimeoutError("timed out")))
    assert net.retryable(TimeoutError("timed out"))


def test_only_http_urls():
    with pytest.raises(ValueError, match="not an http"):
        net.http_get("file:///etc/passwd")
