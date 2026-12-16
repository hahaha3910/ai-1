"""Authenticated outbound queue transport for the local worker.

The worker only makes outbound HTTPS requests (poll / heartbeat / result).
It never listens on a port: no public port, no inbound connection.
The bearer token is read from an environment variable and is never logged.

Two wire styles are supported (GPT-DEV-035):

``api_style="routes"`` (local queue server, ``lab/queue_server.py``)
    ``<queue_url>/tasks``, ``<queue_url>/heartbeat``, ``<queue_url>/results``
    as separate paths — header mode (``Authorization: Bearer``) or body mode.

``api_style="exec"`` (Google Apps Script web app, ``bridge/Code.gs``)
    One endpoint only: ``POST <queue_url>`` with a JSON body carrying
    ``action`` ("tasks" | "heartbeat" | "results" | ...) and ``worker_token``.
    Apps Script serves the deployed web app at ``/exec`` exactly; an extra path
    segment such as ``/exec/tasks`` is answered by Google's access layer
    (HTTP 401/HTML) before ``doPost`` runs, so the suffix style cannot work
    there. See docs/LOCAL_WORKER.md §8 for the diagnosis and evidence.

``api_style="auto"`` (default) picks ``"exec"`` when the queue URL path ends in
``/exec`` or ``/dev`` (the Apps Script deployment URL) and ``"routes"``
otherwise, so an Apps Script ``queue_url`` needs no config change.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable


class QueueError(RuntimeError):
    """Any queue transport failure.

    ``code`` carries the server-side error code when the endpoint answered with
    a JSON envelope ``{"ok": false, "code": ...}`` (Apps Script always returns
    HTTP 200, so the code in the body is the real error signal).
    """

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = str(code or "")


DEFAULT_ATTEMPT = 1

# Apps Script 는 인증·권한 실패도 HTTP 200 + ok:false 로 돌려준다.
# 이 코드들은 "토큰/권한" 문제이므로 QueueAuthError 로 승격한다.
AUTH_ERROR_CODES = frozenset(
    {
        "WORKER_TOKEN_REQUIRED",
        "WORKER_TOKEN_INVALID",
        "WORKER_TOKEN_EXPIRED",
        "WORKER_TOKEN_REVOKED",
        "WORKER_TOKEN_IN_QUERY",
        "WORKER_SCOPE_DENIED",
        "WORKER_ID_MISMATCH",
        "WORKER_AGENT_MISMATCH",
        "AGENT_MISMATCH",
        "TOKEN_BINDING_MISSING",
        "UNAUTHORIZED",
        "TOKEN_MISSING",
        "TOKEN_INVALID",
        "TOKEN_UNKNOWN",
        "TOKEN_REVOKED",
        "TOKEN_EXPIRED",
        "SCOPE_DENIED",
        "WORKER_ID_MISSING",
    }
)

API_STYLES = ("auto", "routes", "exec")
EXEC_URL_TAILS = ("exec", "dev")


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


def detect_api_style(base_url: str) -> str:
    """Return "exec" for an Apps Script deployment URL, otherwise "routes".

    The Apps Script web app URL is ``https://script.google.com/macros/s/<id>/exec``
    (or ``/dev`` while testing). Anything else is treated as a queue server base
    URL that the worker extends with ``/tasks``, ``/heartbeat``, ``/results``.
    """
    path = urllib.parse.urlparse(str(base_url or "")).path.rstrip("/")
    tail = path.rsplit("/", 1)[-1].lower() if path else ""
    return "exec" if tail in EXEC_URL_TAILS else "routes"


class _QueueRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow Apps Script redirects without breaking the request.

    Google answers ``POST /exec`` with ``302`` to a one-time
    ``script.googleusercontent.com/macros/echo`` URL. Browsers (and urllib's
    default handler) re-issue that hop as ``GET`` without the body, which is
    what the echo URL expects — the script already ran on the first hop.
    ``307``/``308`` mean "repeat the same request", so the POST body is kept;
    the stdlib handler raises for a redirected POST in that case.
    """

    max_repeats = 4
    max_redirections = 6

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001 - stdlib signature
        scheme = urllib.parse.urlparse(str(newurl or "")).scheme.lower()
        if scheme not in ("http", "https"):
            raise QueueError(f"queue redirect to unsupported scheme: {scheme or '(none)'}")
        if code in (307, 308) and req.get_method() == "POST":
            keep = {
                key: value
                for key, value in req.headers.items()
                if key.lower() not in ("content-length", "host")
            }
            return urllib.request.Request(
                newurl,
                data=req.data,
                headers=keep,
                origin_req_host=req.origin_req_host,
                unverifiable=True,
                method="POST",
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class HttpQueueTransport:
    """Outbound-only client for an authenticated queue endpoint.

    api_style="routes" (queue server):
      auth_mode="header": GET  /tasks?worker_id=<id>&limit=<n>  + Authorization: Bearer <token>
      auth_mode="body":   POST /tasks  {"worker_id": <id>, "limit": <n>, "worker_token": <token>}
      POST /heartbeat   → {"ok": true}
      POST /results     → {"ok": true}

    api_style="exec" (Apps Script /exec):
      POST <queue_url> {"action": "tasks",     "worker_id": <id>, "limit": <n>, "worker_token": <token>}
      POST <queue_url> {"action": "heartbeat", "worker_id": <id>, ..., "worker_token": <token>}
      POST <queue_url> {"action": "results",   ...결과..., "worker_token": <token>}

    In body/exec mode the token travels only in the JSON body (never in the URL
    query and never in the Authorization header). The Apps Script web app cannot
    read request headers, and a token in a URL would leak into logs.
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
        api_style: str = "auto",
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
        style = str(api_style or "auto").strip().lower()
        if style not in API_STYLES:
            raise ValueError("api_style must be 'auto', 'routes' or 'exec'")
        self.auth_mode = mode
        self.requested_api_style = style
        self.base_url = base_url.rstrip("/")
        self.api_style = detect_api_style(self.base_url) if style == "auto" else style
        self.__token = token
        self.timeout = float(timeout)
        # 서버 stop 플래그: 응답 본문의 stop:true 를 기억한다 (워커가 안전 정지에 사용).
        self.stop_signal = False
        self.last_status: int | None = None
        self.last_content_type = ""
        self.final_host = ""
        self.redirected = False
        if opener is None:
            self._opener = urllib.request.build_opener(_QueueRedirectHandler()).open
        else:
            self._opener = opener

    def __repr__(self) -> str:  # never expose the token
        return f"HttpQueueTransport(base_url={self.base_url!r}, api_style={self.api_style!r})"

    # ------------------------------------------------------------------
    # Request plumbing
    # ------------------------------------------------------------------
    def _send(self, method: str, url: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, method=method)
        if self.auth_mode == "header" and self.api_style != "exec":
            request.add_header("Authorization", "Bearer " + self.__token)
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json; charset=utf-8")
        try:
            with self._opener(request, timeout=self.timeout) as response:
                raw = response.read()
                self._record_hop(response)
        except urllib.error.HTTPError as exc:
            self.last_status = int(exc.code)
            self.last_content_type = str(exc.headers.get("Content-Type", "")) if exc.headers else ""
            if exc.code in (401, 403):
                raise QueueAuthError(self._http_error_message(exc.code), f"HTTP_{exc.code}") from exc
            raise QueueError(f"queue HTTP {exc.code}", f"HTTP_{exc.code}") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise QueueError(f"queue network error: {exc}") from exc
        if not raw:
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise QueueError(self._non_json_message(), "NOT_JSON") from exc
        if not isinstance(parsed, dict):
            raise QueueError("queue response must be a JSON object", "NOT_JSON_OBJECT")
        return self._validate(parsed)

    def _record_hop(self, response: Any) -> None:
        status = getattr(response, "status", None)
        if status is None:
            getcode = getattr(response, "getcode", None)
            status = getcode() if callable(getcode) else None
        if isinstance(status, int):
            self.last_status = status
        headers = getattr(response, "headers", None)
        if headers is not None and hasattr(headers, "get"):
            self.last_content_type = str(headers.get("Content-Type", "") or "")
        geturl = getattr(response, "geturl", None)
        if callable(geturl):
            final = str(geturl() or "")
            if final:
                # 쿼리(예: 일회용 user_content_key)는 비밀일 수 있으므로 호스트만 남긴다.
                self.final_host = urllib.parse.urlparse(final).hostname or ""
                self.redirected = final.rstrip("/") != self.base_url.rstrip("/")

    def _http_error_message(self, status: int) -> str:
        hint = (
            "Apps Script 는 인증 실패도 HTTP 200 + {\"ok\":false,\"code\":...} 로 돌려줍니다. "
            "HTTP 401 은 보통 ① queue_url 경로가 배포 주소(/exec)와 다르거나(예: /exec/tasks) "
            "② 웹앱 액세스가 '모든 사용자'가 아니어서 Google 로그인 페이지로 가로채일 때 납니다. "
            "Apps Script 라면 queue_url 을 /exec 주소로 두고 api_style=exec (단일 엔드포인트 + 본문 action)로 쓰세요."
        )
        return f"queue auth failed: HTTP {status} — {hint}"

    def _non_json_message(self) -> str:
        status = self.last_status if self.last_status is not None else "(unknown)"
        ctype = self.last_content_type or "(none)"
        message = f"queue response is not valid JSON (HTTP {status}, content-type={ctype})"
        if "html" in ctype.lower():
            message += (
                " — HTML 응답입니다. Apps Script 라면 queue_url 이 배포된 /exec 주소인지, "
                "api_style=exec (단일 엔드포인트 + 본문 action)인지 확인하세요."
            )
        return message

    def _validate(self, parsed: dict) -> dict:
        """Check the JSON envelope: ``ok`` / ``code`` / ``stop``."""
        if parsed.get("stop") is True:
            self.stop_signal = True
        if parsed.get("ok") is False:
            code = str(parsed.get("code") or "").strip()
            message = str(parsed.get("message") or "").strip()[:300]
            detail = f"{code}: {message}" if code and message else (code or message or "queue returned ok=false")
            if code in AUTH_ERROR_CODES:
                raise QueueAuthError(f"queue auth failed — {detail}", code)
            raise QueueError(f"queue error — {detail}", code)
        return parsed

    # ------------------------------------------------------------------
    # Wire calls
    # ------------------------------------------------------------------
    def _exec_request(self, action: str, payload: dict) -> dict:
        body = dict(payload)
        body["action"] = action
        body.setdefault("worker_token", self.__token)
        return self._send("POST", self.base_url, body)

    def call_action(self, action: str, payload: dict | None = None) -> dict:
        """`POST <queue_url>` with `action` — Apps Script(/exec) 방식 전용.

        lease·checkpoint·handoff 같은 추가 라우트도 이 한 경로로 부를 수 있다.
        경로 방식(routes)에서는 사용할 수 없다(ValueError).
        """
        if self.api_style != "exec":
            raise ValueError("call_action requires api_style='exec'")
        return self._exec_request(str(action), dict(payload or {}))

    def _routes_request(self, method: str, path: str, payload: dict | None = None) -> dict:
        body = None if payload is None else dict(payload)
        if self.auth_mode == "body":
            # 서버(웹앱/큐 서버 공통)는 토큰을 JSON 본문으로만 받는다.
            if body is None:
                body = {"worker_token": self.__token}
            else:
                body.setdefault("worker_token", self.__token)
        return self._send(method, self.base_url + path, body)

    def poll(self, worker_id: str, *, limit: int = 1, agent_id: str = "") -> list[dict]:
        count = max(1, int(limit))
        body: dict[str, Any] = {"worker_id": worker_id, "limit": count}
        if agent_id:
            # Apps Script 브리지는 agent_id 가 없으면 WORKER_AGENT_REQUIRED 로 거절한다.
            body["agent_id"] = str(agent_id)
        if self.api_style == "exec":
            response = self._exec_request("tasks", body)
        elif self.auth_mode == "body":
            # POST /tasks — 토큰은 JSON 본문에만 (URL 쿼리·헤더 없음).
            response = self._routes_request("POST", "/tasks", body)
        else:
            query = urllib.parse.urlencode(body)
            response = self._routes_request("GET", f"/tasks?{query}")
        tasks = response.get("tasks")
        if not isinstance(tasks, list):
            raise QueueError("queue response missing tasks list", "TASKS_MISSING")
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
        if self.api_style == "exec":
            return self._exec_request("heartbeat", body)
        return self._routes_request("POST", "/heartbeat", body)

    def submit(self, worker_id: str, result: dict) -> dict:
        body = dict(result)
        body["worker_id"] = worker_id
        body["attempt"] = _lenient_attempt(body.get("attempt"))
        if self.api_style == "exec":
            return self._exec_request("results", body)
        return self._routes_request("POST", "/results", body)


class InMemoryQueueTransport:
    """Local test/integration double with the same interface (no network)."""

    def __init__(self) -> None:
        self.pending: list[dict] = []
        self.heartbeats: list[dict] = []
        self.results: list[dict] = []
        self.fail_next_poll: int = 0
        self.fail_next_heartbeat: int = 0
        self.fail_next_submit: int = 0
        # 서버 stop 플래그 흉내 (Apps Script/큐 서버 응답의 stop:true)
        self.stop_signal: bool = False
        self.server_stop: bool = False

    def push(self, task: dict) -> None:
        item = dict(task)
        item["attempt"] = _lenient_attempt(item.get("attempt"))
        self.pending.append(item)

    def _note_stop(self) -> None:
        if self.server_stop:
            self.stop_signal = True

    def poll(self, worker_id: str, *, limit: int = 1, agent_id: str = "") -> list[dict]:
        if self.fail_next_poll > 0:
            self.fail_next_poll -= 1
            raise QueueError("simulated poll failure")
        self._note_stop()
        take = max(1, int(limit))
        tasks, self.pending = self.pending[:take], self.pending[take:]
        return [dict(task) for task in tasks]

    def heartbeat(self, worker_id: str, payload: dict) -> dict:
        if self.fail_next_heartbeat > 0:
            self.fail_next_heartbeat -= 1
            raise QueueError("simulated heartbeat failure")
        self._note_stop()
        body = dict(payload)
        body["worker_id"] = worker_id
        self.heartbeats.append(body)
        return {"ok": True, "stop": self.server_stop}

    def submit(self, worker_id: str, result: dict) -> dict:
        if self.fail_next_submit > 0:
            self.fail_next_submit -= 1
            raise QueueError("simulated submit failure")
        body = dict(result)
        body["worker_id"] = worker_id
        body["attempt"] = _lenient_attempt(body.get("attempt"))
        self.results.append(body)
        return {"ok": True}
