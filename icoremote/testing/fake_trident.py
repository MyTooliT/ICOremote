"""Fake Trident server that records every request it receives

The golden tests (``test_trident_golden.py``) use it to pin what ICOapi sends
to Trident and to the presigned storage URL: methods, paths, selected headers
and bodies. Responses are scripted through the attributes of ``FakeTrident``.
"""

# -- Imports ------------------------------------------------------------------

import hashlib
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

# -- Constants ----------------------------------------------------------------

BASE_PATH = "api/v1"

# Headers that are part of "how a request is sent". The user agent is left out
# on purpose: it contains the version of the requests library.
RECORDED_HEADERS = (
    "accept",
    "accept-encoding",
    "authorization",
    "connection",
    "content-length",
    "content-type",
    "cookie",
    "transfer-encoding",
)

# -- Classes ------------------------------------------------------------------


class FakeTrident:  # pylint: disable=too-many-instance-attributes
    """Trident stand-in with scriptable answers"""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.login_status = 200
        self.refresh_status = 200
        self.list_status = 200
        self.list_payload: dict[str, Any] = {
            "files": [],
            "total": 0,
            "page": 1,
            "size": 0,
        }
        self.register_status = 200
        self.upload_url_status = 200
        self.put_status = 200
        self.put_delay = 0.0
        """Seconds the server takes before it answers the PUT of a file"""
        self.upload_url_payload: dict[str, Any] | None = None
        # Number of authorized requests (not login or refresh) that are
        # answered with 401 before they work
        self.reject_authorized = 0
        self.stored: dict[str, bytes] = {}
        self._tokens = 0
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )

    # -- Server ---------------------------------------------------------------

    @property
    def port(self) -> int:
        """Port of the server"""

        return int(self._server.server_address[1])

    @property
    def domain(self) -> str:
        """Domain (host and port) as used in ``dataspace.yaml``"""

        return f"127.0.0.1:{self.port}"

    def start(self) -> None:
        """Start serving"""

        self._thread.start()

    def stop(self) -> None:
        """Stop serving and free the port"""

        self._server.shutdown()
        self._server.server_close()

    # -- Recording ------------------------------------------------------------

    def transcript(self, files: tuple[Path, ...] = ()) -> list[dict[str, Any]]:
        """Everything received so far, without volatile values

        A body that is the content of one of ``files`` (their bytes change
        with every run, since HDF5 files hold their creation time) is
        recorded as ``<content of NAME>``.
        """

        known = {
            hashlib.sha256(path.read_bytes()).hexdigest(): path.name
            for path in files
        }
        entries = json.loads(
            json.dumps(self.requests).replace(self.domain, "<domain>")
        )
        for entry in entries:
            name = known.get(entry["body_sha256"])
            if name is not None:
                entry["body_sha256"] = f"<content of {name}>"
                entry["body_bytes"] = f"<size of {name}>"
        return entries

    def _record(self, handler: BaseHTTPRequestHandler, body: bytes) -> None:
        entry: dict[str, Any] = {
            "method": handler.command,
            "path": handler.path,
            "headers": {
                name: handler.headers[name]
                for name in RECORDED_HEADERS
                if handler.headers.get(name) is not None
            },
            "body_bytes": len(body),
            "body_sha256": hashlib.sha256(body).hexdigest(),
        }
        if "json" in handler.headers.get("content-type", ""):
            entry["json"] = json.loads(body)
            entry["raw"] = body.decode("utf-8")
        with self._lock:
            self.requests.append(entry)

    # -- Answers --------------------------------------------------------------

    def _next_tokens(self) -> dict[str, str]:
        with self._lock:
            self._tokens += 1
            number = self._tokens
        return {
            "access_token": f"access-{number}",
            "refresh_token": f"refresh-{number}",
        }

    # A routing table: one branch per route of Trident
    def _answer(
        self, handler: BaseHTTPRequestHandler, body: bytes
    ) -> tuple[int, Any]:
        path = handler.path.split("?")[0]
        method = handler.command
        prefix = f"/{BASE_PATH}"

        if method == "PUT" and path.startswith("/s3/"):
            if self.put_delay:
                time.sleep(self.put_delay)
            if self.put_status // 100 == 2:
                self.stored[path] = body
            return self.put_status, None

        if method == "POST" and path == f"{prefix}/auth/login":
            if self.login_status // 100 != 2:
                return self.login_status, {"detail": "login failed"}
            return 200, self._next_tokens()

        if method == "POST" and path == f"{prefix}/auth/refresh":
            if self.refresh_status // 100 != 2:
                return self.refresh_status, {"detail": "refresh failed"}
            return 200, self._next_tokens()

        with self._lock:
            if self.reject_authorized > 0:
                self.reject_authorized -= 1
                return 401, {"detail": "expired"}

        if method == "GET" and path == f"{prefix}/management/files":
            return self.list_status, self.list_payload

        if method == "POST" and path == f"{prefix}/management/files":
            if self.register_status // 100 != 2:
                return self.register_status, {"detail": "register failed"}
            key = json.loads(body)["key"]
            return 200, {"presignedUrl": f"{self.url}/s3/{key}?signature=x"}

        match = re.fullmatch(
            rf"{prefix}/management/files/(\d+)/upload-url", path
        )
        if method == "GET" and match:
            if self.upload_url_status // 100 != 2:
                return self.upload_url_status, {"detail": "no upload url"}
            if self.upload_url_payload is not None:
                return 200, self.upload_url_payload
            return 200, {
                "presignedUrl": f"{self.url}/s3/file-{match[1]}?signature=y"
            }

        return 404, {"detail": f"unknown route {method} {path}"}

    @property
    def url(self) -> str:
        """Base URL of the server"""

        return f"http://{self.domain}"

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            """Record the request and answer as scripted"""

            def _handle(self) -> None:
                length = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(length) if length else b""
                outer._record(self, body)
                status, payload = outer._answer(self, body)
                data = b"" if payload is None else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _handle

            def log_message(self, format: str, *args: Any) -> None:
                """Do not print anything"""

        return Handler
