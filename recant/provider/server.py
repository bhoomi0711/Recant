"""The sandbox as its own process, listening on this machine only.

Standard library on purpose: it keeps the second process small enough for a 512 MB host.
Run with: python -m recant.provider.server --root DIR --port N
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from recant.provider.sandbox import Reply, Sandbox

HANG_SECONDS = 1.5  # longer than the client's timeout, so the client really does give up
MAX_BODY = 200_000
ROUTE = re.compile(r"^/([a-z0-9]{8,40})/([a-z/]+)$")


def make_handler(root: Path, secret: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:  # noqa: N802 - the name the base class requires
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(min(length, MAX_BODY))
            reply = self._reply(raw)
            if reply.hang:
                time.sleep(HANG_SECONDS)
            payload = json.dumps(reply.body).encode()
            try:
                self.send_response(reply.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True  # the caller gave up, which is the point of hanging

        def _reply(self, raw: bytes) -> Reply:
            given = self.headers.get("Authorization", "")
            if not hmac.compare_digest(given, f"Bearer {secret}"):
                return Reply(401, {"error": "unauthorised"})
            match = ROUTE.match(self.path)
            if not match:
                return Reply(404, {"error": "no such route"})
            path = root / match[1] / "provider.db"
            if not path.exists():
                return Reply(404, {"error": "no such workspace"})
            try:
                body = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                return Reply(422, {"error": "not JSON"})
            box = Sandbox(path)
            try:
                return box.handle("POST", match[2], body)
            finally:
                box.close()

        def log_message(self, *args: object) -> None:
            pass

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        """A killed worker drops its connection mid-sentence. That is expected, so say nothing."""


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    server = Server(("127.0.0.1", args.port), make_handler(args.root, os.environ["RECANT_PROVIDER_SECRET"]))
    server.serve_forever()


if __name__ == "__main__":
    main()
