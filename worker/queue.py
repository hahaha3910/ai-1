"""Authenticated outbound queue transport for the local worker.

The worker only makes outbound HTTPS requests (poll / heartbeat / result).
It never listens on a port: no public port, no inbound connection.
The bearer token is read from an environment variable and is never logged.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable


class QueueError(RuntimeError):
    """Any queue transport failure."""


DEFAULT_ATTEMPT = 1


def normalize_attempt(value: Any) -> int:
    """Validate the optional retry counter ``attempt`` (integer >= 1, default 1)."""
    if value is None or value == "":
        return DEFAULT_ATTEMPT
    if isinstance(value, bool):
        raise QueueError("attempt must be a positive integer")
    if isinstance(value, float) and not value.is_integer():
        raise QueueError("attempt must be a positive integer")
    try:
        attempt = int(value)
    except (TypeError, ValueError) as exc:
        raise QueueError("attempt must be a positive integer") from exc
    if attempt < 1:
        raise QueueError("attempt must be >= 1")
    return attempt


def _lenient_attempt(value: Any) -> int:
    try:
        return normalize_attempt(value)
    except QueueError:
        return DEFAULT_ATTEMPT


class QueueAuthError(QueueError):
    """Missing or rejected worker token."""


def resolve_token(token_env: str, environ: dict[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    token = str(env.get(token_env, "") or "").strip()
    if not token:
        raise QueueAuthError(f"환경변수 {token_env} 에 작업자 인증 토큰이 없습니다")
    return token


class HttpQueueTransport:
    """Outbound-only client for an authenticated queue endpoint.

    Endpoints (base_url + suffix):
      auth_mode="header": GET  /tasks?worker_id=<id>&limit=<n>  + Authorization: Bearer <token>
      auth_mode="body":   POST /tasks  {"worker_id": <id>, "limit": <n>, "worker_token": <token>}
      POST /heartbeat   → {"ok": true}
      POST /results     → {"ok": true}

    In body mode the token travels only in the JSON body (never in the URL query and never
    in the Authorization header). The Apps Script web app cannot read request headers, and
    putting a token in a URL would leak it into logs.
    """

    AUTH_MODES = ("header", "body")

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 15.0,
        opener: Callable[..., Any] | None = None,
        auth_mode: str = "header",
    ) -> None:
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in ("https", "http") or not parsed.hostname:
            raise ValueError("queue_url must be an http(s) URL")
        if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("평문 HTTP 큐는 loopback만 허용 — 원격 큐는 HTTPS 필수")
        if not token:
            raise QueueAuthError("worker token is required")
        mode = str(auth_mode or "header").strip().lower()
        if mode not in self.AUTH_MODES:
            raise ValueError("auth_mode must be 'header' or 'body'")
        self.auth_mode = mode
        self.base_url = base_url.rstrip("/")
        self.__token = token
        self.timeout = float(timeout)
        self._opener = opener or urllib.request.urlopen

    def __repr__(self) -> str:  # never expose the token
        return f"HttpQueueTransport(base_url={self.base_url!r})"

    def _request(self, method: str, path: str, payload: dict | None = None) -> dict:
        body = None if payload is None else dict(payload)
        if self.auth_mode == "body":
            # Apps Script(웹앱)는 요청 헤더를 읽을 수 없어 토큰을 JSON 본문으로만 보낸다.
            # (URL 쿼리에는 절대 넣지 않는다 — 2026-12-16 GPT-DEV-034)
            if body is None:
                body = {"worker_token": self.__token}
            else:
                body.setdefault("worker_token", self.__token)
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(self.base_url + path, data=data, method=method)
        if self.auth_mode == "header":
            request.add_header("Authorization", "Bearer " + self.__token)
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json; charset=utf-8")
        try:
            with self._opener(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise QueueAuthError(f"queue auth failed: HTTP {exc.code}") from exc
            raise QueueError(f"queue HTTP {exc.code}") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise QueueError(f"queue network error: {exc}") from exc
        if not raw:
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise QueueError("queue response is not valid JSON") from exc
        if not isinstance(parsed, dict):
            raise QueueError("queue response must be a JSON object")
        return parsed

    def poll(self, worker_id: str, *, limit: int = 1) -> list[dict]:
        count = max(1, int(limit))
        if self.auth_mode == "body":
            # POST /tasks — 토큰은 JSON 본문에만 (URL 쿼리·헤더 없음).
            response = self._request("POST", "/tasks", {"worker_id": worker_id, "limit": count})
        else:
            query = urllib.parse.urlencode({"worker_id": worker_id, "limit": count})
            response = self._request("GET", f"/tasks?{query}")
        tasks = response.get("tasks")
        if not isinstance(tasks, list):
            raise QueueError("queue response missing tasks list")
        normalized: list[dict] = []
        for task in tasks:
            if not isinstance(task, dict):
                continue
            item = dict(task)
            item["attempt"] = _lenient_attempt(item.get("attempt"))
            normalized.append(item)
        return normalized

    def heartbeat(self, worker_id: str, payload: dict) -> dict:
        body = dict(payload)
        body["worker_id"] = worker_id
        return self._request("POST", "/heartbeat", body)

    def submit(self, worker_id: str, result: dict) -> dict:
        body = dict(result)
        body["worker_id"] = worker_id
        body["attempt"] = _lenient_attempt(body.get("attempt"))
        return self._request("POST", "/results", body)


class InMemoryQueueTransport:
    """Local test/integration double with the same interface (no network)."""

    def __init__(self) -> None:
        self.pending: list[dict] = []
        self.heartbeats: list[dict] = []
        self.results: list[dict] = []
        self.fail_next_poll: int = 0
        self.fail_next_heartbeat: int = 0
        self.fail_next_submit: int = 0

    def push(self, task: dict) -> None:
        item = dict(task)
        item["attempt"] = _lenient_attempt(item.get("attempt"))
        self.pending.append(item)

    def poll(self, worker_id: str, *, limit: int = 1) -> list[dict]:
        if self.fail_next_poll > 0:
            self.fail_next_poll -= 1
            raise QueueError("simulated poll failure")
        take = max(1, int(limit))
        tasks, self.pending = self.pending[:take], self.pending[take:]
        return [dict(task) for task in tasks]

    def heartbeat(self, worker_id: str, payload: dict) -> dict:
        if self.fail_next_heartbeat > 0:
            self.fail_next_heartbeat -= 1
            raise QueueError("simulated heartbeat failure")
        body = dict(payload)
        body["worker_id"] = worker_id
        self.heartbeats.append(body)
        return {"ok": True}

    def submit(self, worker_id: str, result: dict) -> dict:
        if self.fail_next_submit > 0:
            self.fail_next_submit -= 1
            raise QueueError("simulated submit failure")
        body = dict(result)
        body["worker_id"] = worker_id
        body["attempt"] = _lenient_attempt(body.get("attempt"))
        self.results.append(body)
        return {"ok": True}
