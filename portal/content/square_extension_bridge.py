"""Local HTTP bridge between the (unattended) posting pipelines and the Chrome
extension in chrome_extension/ — running in the user's REAL Chrome, since
Binance's bot-detection blocks a Playwright-driven browser outright but doesn't
flag a genuine, already-logged-in Chrome tab the same way.

post_with_coin_card_via_extension() starts a tiny local HTTP server just for the
duration of one post attempt (no standing service): the extension's background
worker polls it every ~30s, picks up the job when it sees one, does the actual
posting in a real tab, and reports the result back here. This call blocks until
that happens or `timeout_s` elapses, then the server shuts down.

Requires the extension to be loaded once (see chrome_extension/README.md) and
Chrome to be running. If either isn't true, this simply times out — callers
should catch that and fall back to the plain-text OpenAPI post.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8765


class _JobState:
    def __init__(self, job_id: str, text: str, coin_symbol: str | None):
        self.job_id = job_id
        self.text = text
        self.coin_symbol = coin_symbol
        self.served = False
        self.result: dict | None = None
        self.event = threading.Event()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 — keep scheduler logs clean
        pass

    def do_GET(self):
        job: _JobState = self.server.job  # type: ignore[attr-defined]
        if self.path == "/pending":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if job and not job.served:
                job.served = True
                self.wfile.write(json.dumps({"id": job.job_id, "text": job.text, "coin_symbol": job.coin_symbol}).encode())
            else:
                self.wfile.write(b"{}")
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        job: _JobState = self.server.job  # type: ignore[attr-defined]
        if self.path == "/result":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            if job and body.get("id") == job.job_id:
                job.result = body
                job.event.set()
            self.send_response(200)
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()


def post_with_coin_card_via_extension(
    text: str, coin_symbol: str | None = None, timeout_s: float = 90.0
) -> None:
    """Blocks until the extension reports a result, or raises TimeoutError /
    RuntimeError. Returns None on success (no post URL is obtainable this way —
    the caller keeps whatever it already has, if anything)."""
    job = _JobState(job_id=uuid.uuid4().hex, text=text, coin_symbol=coin_symbol)

    # Two pipelines (news, hot-movers) can land within the same minute — retry the
    # bind instead of failing outright, since the other side only holds the port
    # for the ~60-90s of its own post attempt.
    server = None
    last_err: OSError | None = None
    for attempt in range(6):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", PORT), _Handler)
            break
        except OSError as exc:
            last_err = exc
            time.sleep(15)
    if server is None:
        raise RuntimeError(f"Không mở được server local sau nhiều lần thử ({last_err}).")
    server.job = job  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        got = job.event.wait(timeout=timeout_s)
        if not got:
            raise TimeoutError(
                f"Extension không phản hồi sau {timeout_s:.0f}s — kiểm tra Chrome đang mở, "
                "extension đã load (chrome://extensions), và đã đăng nhập Binance Square."
            )
        if not job.result or not job.result.get("success"):
            err = job.result.get("error") if job.result else "không có kết quả"
            raise RuntimeError(f"Extension báo lỗi: {err}")
    finally:
        server.shutdown()
        thread.join(timeout=5)
