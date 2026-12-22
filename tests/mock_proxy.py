"""A tiny local HTTP proxy for offline tests.

It answers plain-HTTP proxy requests itself (it never connects anywhere),
asks for credentials with a 407 when they're missing, and records what it
received. By default it echoes the request as JSON. Queue responses with
``proxy.respond(status, headers, body)`` to have it answer like a site that uses
HUMAN (PerimeterX), one queued response per request.
"""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _Handler(BaseHTTPRequestHandler):
    server_version = "MockProxy/1.0"

    def log_message(self, *args):  # keep test output quiet
        pass

    def do_GET(self):
        auth = self.headers.get("Proxy-Authorization")
        if not auth:
            self.send_response(407)
            self.send_header("Proxy-Authenticate", 'Basic realm="mock"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.endswith("/favicon.ico"):  # browsers ask for it; keep it out of the queue
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        scheme, _, encoded = auth.partition(" ")
        decoded = base64.b64decode(encoded).decode("utf-8") if scheme == "Basic" else ""
        username, _, password = decoded.partition(":")
        record = {
            "url": self.path,
            "username": username,
            "password": password,
            "headers": {k: v for k, v in self.headers.items() if k.lower() != "proxy-authorization"},
        }
        with self.server.lock:
            self.server.seen.append(record)
            queued = self.server.queue.pop(0) if self.server.queue else None

        if queued is None:
            status, headers = 200, {"Content-Type": "application/json"}
            body = json.dumps(record).encode()
        else:
            status, headers, text = queued
            body = text.encode("utf-8")
        self.send_response(status)
        for name, value in headers.items():
            if name.lower() != "content-length":
                self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class MockProxy:
    def __init__(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.seen = []
        self.server.queue = []
        self.server.lock = threading.Lock()
        self.port = self.server.server_address[1]
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def seen(self) -> list:
        return self.server.seen

    def respond(self, status: int, headers: dict, body: str = "") -> None:
        """Queue the response for the next request."""
        self.server.queue.append((status, dict(headers), body))

    def url(self, username: str, password: str) -> str:
        return f"http://{username}:{password}@127.0.0.1:{self.port}"

    def __enter__(self) -> "MockProxy":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()
