"""Local HTTP server (loopback by default) for the v0.5 AI R&D Lab command center."""
from __future__ import annotations

import hmac
import json
import re
import threading
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .config import LabConfig, VERSION
from .errors import AtomicWriteError, ConfigError, ConflictError, LabError, NotFoundError, ValidationError
from .sheets_bridge import (
    GogSheetsBackend,
    RateLimitError,
    SheetsAuthError,
    SheetsError,
    SheetsNotFound,
    SheetsPermissionDenied,
)
from .store import LabStore, demo_backend

STATIC_DIR = Path(__file__).resolve().parent / "static"
MAX_BODY_BYTES = 1_000_000
TASK_STATUS_RE = re.compile(r"^/api/tasks/([^/]+)/status$")
APPROVAL_DECISION_RE = re.compile(r"^/api/approvals/([^/]+)/decision$")
CHECKPOINT_RESTORE_RE = re.compile(r"^/api/checkpoints/([^/]+)/restore$")


def build_store(config: LabConfig, *, demo: bool = False, clock=None) -> LabStore:
    """Create a store backed by the gog Sheets adapter (or memory in demo mode)."""
    if demo:
        backend = demo_backend()
    elif config.sheet_id:
        backend = GogSheetsBackend(config.sheet_id, gog_binary=config.gog_binary)
    else:
        raise ConfigError(
            "AI_LAB_SHEET_ID is not set. Copy .env.example to .env and fill it, "
            "or start with --demo for local sample data."
        )
    return LabStore(backend, config, clock=clock)


class LabHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    _serving = False

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        self._serving = True
        try:
            return super().serve_forever(poll_interval)
        finally:
            self._serving = False


class LabRequestHandler(BaseHTTPRequestHandler):
    server_version = "AiLab/" + VERSION
    protocol_version = "HTTP/1.1"
    store: LabStore
    config: LabConfig

    # Keep stdout/stderr quiet during tests and normal operation.
    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        return

    # ------------------------------------------------------------------
    # Plumbing
    # ------------------------------------------------------------------
    def _authorized(self) -> bool:
        token = self.config.api_token
        if not token:
            return True
        header = self.headers.get("Authorization") or ""
        supplied = ""
        if header.lower().startswith("bearer "):
            supplied = header[7:].strip()
        if not supplied:
            supplied = (self.headers.get("X-API-Token") or "").strip()
        return bool(supplied) and hmac.compare_digest(supplied, token)

    def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _drain_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            raise ValidationError("invalid Content-Length") from exc
        if length <= 0:
            return b""
        if length > MAX_BODY_BYTES:
            raise ValidationError("request body too large")
        return self.rfile.read(length)

    def _read_json(self) -> dict:
        raw = self._drain_body()
        if not raw:
            raise ValidationError("request body is required")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("request body must be valid UTF-8 JSON") from exc
        if not isinstance(data, dict):
            raise ValidationError("JSON object required")
        return data

    def _error_response(self, exc: Exception) -> None:
        if isinstance(exc, ValidationError):
            self._json(400, {"ok": False, "error": "validation_error", "message": str(exc)})
        elif isinstance(exc, ConflictError):
            self._json(409, {"ok": False, "error": "conflict", "message": str(exc)})
        elif isinstance(exc, NotFoundError):
            self._json(404, {"ok": False, "error": "not_found", "message": str(exc)})
        elif isinstance(exc, AtomicWriteError):
            self._json(502, {
                "ok": False,
                "error": "atomic_write_failed",
                "message": str(exc),
                "rolled_back": exc.rolled_back,
                "rollback_error": exc.rollback_error,
                "task_id": exc.task_id,
                "updated_range": exc.updated_range,
            })
        elif isinstance(exc, (SheetsAuthError, SheetsPermissionDenied, SheetsNotFound)):
            self._json(502, {"ok": False, "error": "sheets_access_error", "message": str(exc)})
        elif isinstance(exc, RateLimitError):
            self._json(429, {
                "ok": False,
                "error": "rate_limited",
                "message": str(exc),
                "retry_after": exc.retry_after,
            })
        elif isinstance(exc, SheetsError):
            self._json(502, {"ok": False, "error": "sheets_error", "message": str(exc)})
        elif isinstance(exc, ConfigError):
            self._json(500, {"ok": False, "error": "config_error", "message": str(exc)})
        elif isinstance(exc, LabError):
            self._json(400, {"ok": False, "error": "lab_error", "message": str(exc)})
        else:
            self._json(500, {"ok": False, "error": "internal_error", "message": str(exc)})

    def _serve_index(self) -> None:
        index_path = STATIC_DIR / "index.html"
        if index_path.exists():
            body = index_path.read_bytes()
            self._send_bytes(200, body, "text/html; charset=utf-8")
        else:
            self._send_bytes(200, b"<!doctype html><meta charset='utf-8'><h1>AI R&amp;D Lab v0.5</h1>",
                             "text/html; charset=utf-8")

    # ------------------------------------------------------------------
    # Routes
    # ------------------------------------------------------------------
    def do_GET(self):  # noqa: N802 - stdlib naming
        if not self._authorized():
            self.close_connection = True
            return self._json(401, {"ok": False, "error": "unauthorized"})
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                return self._serve_index()
            if path == "/api/health":
                return self._json(200, {
                    "ok": True,
                    "version": VERSION,
                    "agent_id": self.config.agent_id,
                    "time": datetime.now().isoformat(timespec="seconds"),
                })
            if path == "/api/state":
                return self._json(200, {"ok": True, **self.store.state()})
            if path == "/api/timeline":
                research_id = (query.get("research_id") or [None])[0]
                agent_id = (query.get("agent_id") or [None])[0]
                return self._json(200, {
                    "ok": True,
                    "messages": self.store.timeline(research_id=research_id, agent_id=agent_id),
                })
            if path == "/api/agents":
                return self._json(200, {"ok": True, "agents": self.store.list_agents()})
            if path == "/api/approvals":
                status = (query.get("status") or [None])[0]
                items = self.store.approvals.list(status)
                return self._json(200, {"ok": True, "items": [item.to_dict() for item in items]})
            if path == "/api/checkpoints":
                return self._json(200, {"ok": True, "checkpoints": self.store.list_checkpoints()})
            return self._json(404, {"ok": False, "error": "not_found"})
        except Exception as exc:  # noqa: BLE001 - mapped to structured errors
            return self._error_response(exc)

    def do_POST(self):  # noqa: N802 - stdlib naming
        if not self._authorized():
            self.close_connection = True
            return self._json(401, {"ok": False, "error": "unauthorized"})
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/refresh":
                self._drain_body()
                result = self.store.refresh(force=True)
                status = 200 if result.get("ok") else (429 if result.get("rate_limited") else 502)
                return self._json(status, result)

            if path == "/api/agents":
                body = self._read_json()
                result = self.store.register_agent(body)
                return self._json(201, {"ok": True, **result})

            if path == "/api/messages":
                body = self._read_json()
                approved = body.get("approved_item_id") or body.get("approval_id")
                result = self.store.send_message(body, approved_item_id=approved)
                state = result.get("status")
                code = 202 if state == "PENDING_APPROVAL" else (200 if state == "DUPLICATE" else 201)
                return self._json(code, {"ok": True, **result})

            if path == "/api/tasks":
                body = self._read_json()
                approved = body.get("approved_item_id") or body.get("approval_id")
                result = self.store.dispatch_task(body, approved_item_id=approved)
                state = result.get("status")
                code = 202 if state == "PENDING_APPROVAL" else (200 if state == "DUPLICATE" else 201)
                return self._json(code, {"ok": True, **result})

            if path == "/api/checkpoints":
                body = self._read_json()
                result = self.store.create_checkpoint(body.get("label") or "manual")
                return self._json(201, {"ok": True, **result})

            checkpoint_restore_match = CHECKPOINT_RESTORE_RE.match(path)
            if checkpoint_restore_match:
                self._drain_body()
                result = self.store.restore_checkpoint(unquote(checkpoint_restore_match.group(1)))
                return self._json(200, {"ok": True, **result})

            task_match = TASK_STATUS_RE.match(path)
            if task_match:
                body = self._read_json()
                result = self.store.update_task_status(
                    unquote(task_match.group(1)), body.get("status"), body.get("output_ref")
                )
                return self._json(200, {"ok": True, **result})

            approval_match = APPROVAL_DECISION_RE.match(path)
            if approval_match:
                body = self._read_json()
                item = self.store.decide_approval(
                    unquote(approval_match.group(1)), body.get("decision"), body.get("note", "")
                )
                return self._json(200, {"ok": True, "approval": item.to_dict()})

            return self._json(404, {"ok": False, "error": "not_found"})
        except Exception as exc:  # noqa: BLE001 - mapped to structured errors
            return self._error_response(exc)


def _poller_loop(store: LabStore, stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            store.refresh()
        except Exception:  # noqa: BLE001 - keep the loop alive
            traceback.print_exc()
        wait = max(1.0, store.next_wait_seconds())
        stop_event.wait(wait)


def create_server(
    config: LabConfig,
    store: LabStore | None = None,
    *,
    start_poller: bool = True,
) -> LabHTTPServer:
    """Bind the local HTTP server; refuses non-loopback hosts without a token."""
    config.validate_binding()
    store = store or build_store(config)

    class BoundHandler(LabRequestHandler):
        pass

    BoundHandler.store = store
    BoundHandler.config = config
    server = LabHTTPServer((config.host, config.port), BoundHandler)
    server.store = store
    server.config = config
    server.stop_event = threading.Event()
    if start_poller:
        thread = threading.Thread(
            target=_poller_loop, args=(store, server.stop_event), name="lab-poller", daemon=True
        )
        thread.start()
        server.poller_thread = thread
    return server


def shutdown_server(server: LabHTTPServer) -> None:
    server.stop_event.set()
    if getattr(server, "_serving", False):
        server.shutdown()
    server.server_close()
