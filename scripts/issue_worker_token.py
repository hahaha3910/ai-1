#!/usr/bin/env python3
"""Issue a least-privilege, short-lived worker token (GPT-DEV-032).

The raw token is generated here and handed to the operator's **local
environment variable** ``AI_LAB_WORKER_TOKEN`` only. Everything this script
writes (registry file, stdout, log) contains the SHA-256 hash and metadata,
never the raw token — so nothing secret reaches the sheet, this repository or
a chat window.

Typical use on the Windows PC (run from the repository root, in cmd.exe):

    python scripts\\issue_worker_token.py --scope worker:poll --scope worker:report --ttl-hours 12 --worker-id win-pc-01 --agent-id pickle-1 --set-env

GPT-DEV-037 (v0.6.4) 부터 `--worker-id` 와 `--agent-id` 는 **필수**다. 토큰은 두 값에
바인딩되지 않으면 서버가 TOKEN_BINDING_MISSING 으로 거부한다.

The registry file it writes is what the queue server reads
(``--tokens-file``); its compact form is what the user pastes into the Apps
Script script property ``LAB_WORKER_TOKENS`` (``--print-gas-json``).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

SCOPES = ("worker:poll", "worker:report")
ENV_VAR = "AI_LAB_WORKER_TOKEN"
DEFAULT_TTL_HOURS = 12.0
MAX_TTL_HOURS = 168.0
MIN_TOKEN_LENGTH = 24
MAX_REGISTRY_ENTRIES = 20
DEFAULT_OUT = Path.home() / ".ai-lab-queue" / "worker_tokens.json"


class TokenIssueError(RuntimeError):
    """Operator error (bad scope, unsafe path, unsupported platform)."""


def sha256_hex(value: str) -> str:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat(timespec="seconds")


def build_token(
    *,
    scopes: Iterable[str] = SCOPES,
    ttl_hours: float = DEFAULT_TTL_HOURS,
    worker_id: str = "",
    agent_id: str = "",
    now: float | None = None,
    token_factory: Callable[[], str] | None = None,
) -> tuple[str, dict]:
    """Return ``(raw_token, registry_entry)``; only the entry may be persisted."""
    wanted: list[str] = []
    for scope in scopes:
        name = str(scope).strip()
        if name not in SCOPES:
            raise TokenIssueError(f"알 수 없는 scope: {name} (허용: {', '.join(SCOPES)})")
        if name not in wanted:
            wanted.append(name)
    if not wanted:
        raise TokenIssueError("scope 를 최소 1개 지정해야 합니다")
    try:
        ttl = float(ttl_hours)
    except (TypeError, ValueError) as exc:
        raise TokenIssueError("--ttl-hours 는 숫자여야 합니다") from exc
    if not (0 < ttl <= MAX_TTL_HOURS):
        raise TokenIssueError(f"--ttl-hours 는 0보다 크고 {MAX_TTL_HOURS:g} 이하여야 합니다")
    if not worker_id or not agent_id:
        raise TokenIssueError(
            "토큰에는 --worker-id 와 --agent-id 를 모두 지정해야 합니다 (v0.6.4 필수 바인딩)"
        )
    if not all(ch.isalnum() or ch in "._-" for ch in worker_id) or len(worker_id) < 2 or worker_id != worker_id.lower():
        raise TokenIssueError("--worker-id 는 소문자·숫자·._- 2~32자여야 합니다")
    if not all(ch.isalnum() or ch in "._-" for ch in agent_id) or agent_id != agent_id.lower():
        raise TokenIssueError("--agent-id 는 소문자·숫자·._- 여야 합니다")

    factory = token_factory or (lambda: "wt_" + secrets.token_urlsafe(32))
    raw = str(factory()).strip()
    if len(raw) < MIN_TOKEN_LENGTH:
        raise TokenIssueError(f"생성된 토큰이 너무 짧습니다 (최소 {MIN_TOKEN_LENGTH}자)")
    created = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    entry: dict[str, Any] = {
        "token_id": "wt-" + secrets.token_hex(6),
        "sha256": sha256_hex(raw),
        "expires_at": int(created + ttl * 3600),
        "scopes": wanted,
        "worker_id": worker_id,
        "agent_id": agent_id,
        "created_at": _iso(created),
        "note": "least privilege worker token (hash only; raw token lives in the local env var)",
    }
    return raw, entry


def load_registry(path: Path) -> dict:
    if not path.exists():
        return {"version": 1, "tokens": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise TokenIssueError(f"기존 토큰 레지스트리를 읽을 수 없습니다: {path}") from exc
    if isinstance(data, list):
        data = {"version": 1, "tokens": data}
    if not isinstance(data, dict) or not isinstance(data.get("tokens"), list):
        raise TokenIssueError("토큰 레지스트리 형식이 올바르지 않습니다 ({'tokens': [...]})")
    for entry in data["tokens"]:
        if not isinstance(entry, dict):
            raise TokenIssueError("토큰 레지스트리에 잘못된 항목이 있습니다")
        for key in ("token", "raw", "secret", "plaintext", "value"):
            if entry.get(key):
                raise TokenIssueError(
                    f"기존 레지스트리 {entry.get('token_id', '?')} 에 원문 토큰 필드('{key}')가 있습니다 — 제거 후 다시 실행하세요"
                )
    return data


def merge_registry(data: dict, entry: dict) -> dict:
    tokens = [item for item in data.get("tokens", []) if item.get("token_id") != entry["token_id"]]
    tokens.append(entry)
    order = {"version": 1, "tokens": tokens[-MAX_REGISTRY_ENTRIES:]}
    return order


def _inside_git_repo(path: Path) -> bool:
    for parent in [path.parent, *path.parent.parents]:
        if (parent / ".git").exists():
            return True
    return False


def write_registry(path: Path, data: dict) -> None:
    target = path.expanduser()
    if _inside_git_repo(target):
        raise TokenIssueError(
            f"저장소 안에는 토큰 레지스트리를 쓰지 않습니다: {target} — 저장소 밖 경로를 --out 으로 지정하세요"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass


def set_env_windows(name: str, value: str, *, runner: Callable[..., Any] | None = None) -> dict:
    """Persist the token as a user environment variable without echoing it."""
    if sys.platform != "win32" and runner is None:
        raise TokenIssueError(
            "환경변수 자동 설정은 Windows(setx)에서만 지원합니다. "
            "Windows PC에서 --set-env 로 실행하거나, 환경변수를 직접 설정한 뒤 --set-env 없이 레지스트리만 갱신하세요."
        )
    run = runner or subprocess.run
    result = run(["setx", name, value], capture_output=True, text=True, check=False)
    ok = getattr(result, "returncode", 1) == 0
    if not ok:
        raise TokenIssueError("setx 실행에 실패했습니다 — 권한과 PATH 를 확인하세요")
    return {"ok": True, "env_var": name, "applies_to": "new processes"}


def revoke(data: dict, token_id: str) -> dict:
    found = False
    for entry in data.get("tokens", []):
        if entry.get("token_id") == token_id:
            entry["revoked"] = True
            found = True
    if not found:
        raise TokenIssueError(f"token_id 를 찾을 수 없습니다: {token_id}")
    return data


def main(
    argv: list[str] | None = None,
    *,
    generator: Callable[..., tuple[str, dict]] | None = None,
    env_runner: Callable[..., Any] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="최소권한 단기 worker 토큰 발급 (원문은 로컬 환경변수에만)")
    parser.add_argument("--scope", action="append", default=[], choices=list(SCOPES),
                        help="부여할 scope (반복 지정 가능, 기본: worker:poll + worker:report)")
    parser.add_argument("--ttl-hours", type=float, default=DEFAULT_TTL_HOURS)
    parser.add_argument("--worker-id", default="", help="(필수) 토큰을 특정 worker_id 에 바인딩")
    parser.add_argument("--agent-id", default="", help="(필수) 토큰을 특정 agent_id 에 바인딩")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="토큰 레지스트리(해시) 경로")
    parser.add_argument("--set-env", action="store_true", help=f"{ENV_VAR} 를 Windows 사용자 환경변수로 설정")
    parser.add_argument("--print-gas-json", action="store_true", help="Apps Script LAB_WORKER_TOKENS 값(해시만) 출력")
    parser.add_argument("--list", action="store_true", help="등록된 토큰 메타데이터만 출력")
    parser.add_argument("--revoke", default="", help="지정한 token_id 를 폐기")
    args = parser.parse_args(argv)

    out_path = Path(args.out)
    try:
        data = load_registry(out_path)
        if args.list:
            print(json.dumps({"ok": True, "registry": out_path.name, "tokens": data.get("tokens", [])},
                             ensure_ascii=False, indent=2))
            return 0
        if args.revoke:
            data = revoke(data, args.revoke)
            write_registry(out_path, data)
            print(json.dumps({"ok": True, "revoked": args.revoke, "count": len(data["tokens"])}, ensure_ascii=False))
            return 0

        scopes = args.scope or list(SCOPES)
        if not str(args.worker_id or "").strip() or not str(args.agent_id or "").strip():
            raise TokenIssueError(
                "토큰 발급에는 --worker-id 와 --agent-id 가 모두 필요합니다 "
                "(예: --worker-id win-pc-01 --agent-id pickle-1)"
            )
        build = generator or build_token
        raw, entry = build(
            scopes=scopes, ttl_hours=args.ttl_hours, worker_id=args.worker_id, agent_id=args.agent_id
        )
        data = merge_registry(data, entry)
        write_registry(out_path, data)

        env_result: dict[str, Any] = {"ok": False, "env_var": ENV_VAR, "applied": False}
        if args.set_env:
            env_result = {**set_env_windows(ENV_VAR, raw, runner=env_runner), "applied": True}

        summary = {
            "ok": True,
            "token_id": entry["token_id"],
            "sha256_prefix": entry["sha256"][:12],
            "expires_at": entry["expires_at"],
            "expires_at_utc": _iso(entry["expires_at"]),
            "scopes": entry["scopes"],
            "worker_id": entry.get("worker_id") or None,
            "agent_id": entry.get("agent_id") or None,
            "registry": str(out_path),
            "env": {**env_result, "name": ENV_VAR},
            "next": (
                "1) 이 레지스트리를 queue server 의 --tokens-file 로 쓰거나, --print-gas-json 값을 Apps Script "
                "스크립트 속성 LAB_WORKER_TOKENS 에 붙여넣으세요. "
                f"2) 원문 토큰은 {ENV_VAR} 환경변수에만 있습니다(이 스크립트는 출력하지 않습니다). "
                "3) 실제 연결 전에는 --once 를 실행하지 마세요."
            ),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        if args.print_gas_json:
            print(json.dumps({"tokens": data["tokens"]}, ensure_ascii=False, separators=(",", ":")))
        return 0
    except TokenIssueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
