#!/usr/bin/env python3
"""Safe worker token expiry check & rotation helper (GPT-DEV-038).

Reuses ``scripts/issue_worker_token.py`` (same hash-only registry format,
same strict ``worker_id`` + ``agent_id`` binding, same ``setx`` path).

Examples (Windows PC, repo root):

    # 1) check: exit 0 = healthy, 3 = rotation needed (expired/expiring/none)
    python scripts\\rotate_worker_token.py --check-expiry --warn-hours 24

    # 2) rotate: revoke old token(s) for the binding, issue a new bound token,
    #    store only the hash in the registry, set the raw token into the
    #    user environment variable via setx (never printed / never in the sheet)
    python scripts\\rotate_worker_token.py --rotate --worker-id win-pc-01 --agent-id pickle-1 ^
        --ttl-hours 12 --set-env --print-gas-json

The raw token is generated in memory and only handed to ``setx`` (when
``--set-env`` is given).  stdout, the registry file and ``--print-gas-json``
contain hashes and metadata only.  Nothing here contacts Google or any server.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    from scripts import issue_worker_token as issuer
except ImportError:  # pragma: no cover - direct script run: scripts/ is on sys.path
    import issue_worker_token as issuer  # type: ignore[no-redef]

RUNNABLE_STATES = ("ok", "expiring")
EXIT_OK = 0
EXIT_ERROR = 2
EXIT_ROTATION_NEEDED = 3
DEFAULT_WARN_HOURS = 24.0


def _utc_now() -> float:
    return datetime.now(timezone.utc).timestamp()


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat(timespec="seconds")


def summarize_entry(entry: dict[str, Any], *, now: float, warn_hours: float) -> dict[str, Any]:
    """Public metadata for one token (never includes the hash or a raw token)."""
    try:
        expires = float(entry.get("expires_at") or 0)
    except (TypeError, ValueError):
        expires = 0.0
    remaining = expires - now
    revoked = entry.get("revoked") is True
    if revoked:
        state = "revoked"
    elif expires <= 0 or remaining <= 0:
        state = "expired"
    elif remaining <= float(warn_hours) * 3600.0:
        state = "expiring"
    else:
        state = "ok"
    return {
        "token_id": str(entry.get("token_id") or ""),
        "worker_id": entry.get("worker_id") or None,
        "agent_id": entry.get("agent_id") or None,
        "scopes": list(entry.get("scopes") or []),
        "expires_at_utc": _iso(expires) if expires else None,
        "remaining_hours": round(remaining / 3600.0, 2),
        "revoked": revoked,
        "state": state,
        "hash_prefix": str(entry.get("sha256") or "")[:12] or None,
    }


def check_expiry(
    data: dict[str, Any] | None,
    *,
    now: float | None = None,
    warn_hours: float = DEFAULT_WARN_HOURS,
    worker_id: str = "",
    agent_id: str = "",
) -> dict[str, Any]:
    """Report which tokens are expired/expiring and whether rotation is needed."""
    epoch = float(now if now is not None else _utc_now())
    entries = list((data or {}).get("tokens") or [])
    wanted_worker = str(worker_id or "").strip().lower()
    wanted_agent = str(agent_id or "").strip().lower()
    tokens = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        if wanted_worker and str(entry.get("worker_id") or "").lower() != wanted_worker:
            continue
        if wanted_agent and str(entry.get("agent_id") or "").lower() != wanted_agent:
            continue
        tokens.append(summarize_entry(entry, now=epoch, warn_hours=warn_hours))

    active = [t for t in tokens if t["state"] in RUNNABLE_STATES]
    needs_rotation = (
        not active
        or any(t["state"] == "expired" for t in tokens)
        or any(t["state"] == "expiring" for t in active)
    )
    return {
        "ok": True,
        "now_utc": _iso(epoch),
        "warn_hours": float(warn_hours),
        "filter": {"worker_id": wanted_worker or None, "agent_id": wanted_agent or None},
        "tokens": tokens,
        "active_count": len(active),
        "needs_rotation": bool(needs_rotation),
    }


def rotate(
    data: dict[str, Any] | None,
    *,
    worker_id: str,
    agent_id: str,
    scopes: tuple[str, ...] | list[str] = issuer.SCOPES,
    ttl_hours: float = issuer.DEFAULT_TTL_HOURS,
    now: float | None = None,
    token_factory: Callable[[], str] | None = None,
    revoke_token_ids: list[str] | None = None,
) -> tuple[str, dict[str, Any], dict[str, Any], list[str]]:
    """Revoke old active token(s) for the binding and issue one new bound token.

    Returns ``(raw_token, new_entry, new_registry, revoked_token_ids)``.
    Only the hash of the new token is in ``new_registry``.
    """
    epoch = float(now if now is not None else _utc_now())
    base = data if isinstance(data, dict) else {"version": 1, "tokens": []}
    tokens = [dict(item) for item in (base.get("tokens") or []) if isinstance(item, dict)]

    # validate the new token through the existing issuer (same binding rules)
    raw, entry = issuer.build_token(
        scopes=scopes, ttl_hours=ttl_hours, worker_id=worker_id, agent_id=agent_id,
        now=epoch, token_factory=token_factory,
    )

    revoked_ids: list[str] = []
    explicit = {str(t) for t in (revoke_token_ids or []) if str(t).strip()}
    for item in tokens:
        same_binding = (
            str(item.get("worker_id") or "").lower() == worker_id.lower()
            and str(item.get("agent_id") or "").lower() == agent_id.lower()
        )
        if item.get("revoked") is True:
            continue
        if same_binding or str(item.get("token_id") or "") in explicit:
            item["revoked"] = True
            item["revoked_at"] = _iso(epoch)
            item["revoked_reason"] = "rotated"
            revoked_ids.append(str(item.get("token_id") or ""))

    merged = issuer.merge_registry({"tokens": tokens}, entry)
    return raw, entry, merged, revoked_ids


def _load_for_check(out_path: Path) -> dict[str, Any] | None:
    if not out_path.exists():
        return None
    return issuer.load_registry(out_path)


def main(
    argv: list[str] | None = None,
    *,
    generator: Callable[..., tuple[str, dict]] | None = None,
    env_runner: Callable[..., Any] | None = None,
    clock: Callable[[], float] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description="worker 토큰 만료 점검·안전 회전 도우미 (해시만 저장, 원문은 setx 환경변수로만)")
    parser.add_argument("--out", default=str(issuer.DEFAULT_OUT), help="토큰 레지스트리(해시) 경로")
    parser.add_argument("--check-expiry", action="store_true", help="만료/만료 임박 점검만 수행 (exit 3 = 회전 필요)")
    parser.add_argument("--warn-hours", type=float, default=DEFAULT_WARN_HOURS, help="만료 임박 경고 기준 시간")
    parser.add_argument("--rotate", action="store_true", help="기존 토큰 안전 폐기 + 새 바인딩 토큰 발급")
    parser.add_argument("--worker-id", default="", help="(회전/필터) 대상 worker_id")
    parser.add_argument("--agent-id", default="", help="(회전/필터) 대상 agent_id")
    parser.add_argument("--scope", action="append", default=[], choices=list(issuer.SCOPES))
    parser.add_argument("--ttl-hours", type=float, default=issuer.DEFAULT_TTL_HOURS)
    parser.add_argument("--revoke-token-id", action="append", default=[], help="추가로 폐기할 token_id (반복)")
    parser.add_argument("--set-env", action="store_true", help=f"{issuer.ENV_VAR} 를 Windows 사용자 환경변수(setx)로 설정")
    parser.add_argument("--print-gas-json", action="store_true", help="Apps Script LAB_WORKER_TOKENS 값(해시만) 출력")
    parser.add_argument("--json", action="store_true", help="JSON 출력 (기본)")
    args = parser.parse_args(argv)

    out_path = Path(args.out)
    now = float(clock()) if clock is not None else _utc_now()
    try:
        if args.check_expiry:
            try:
                data = _load_for_check(out_path)
            except issuer.TokenIssueError as exc:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
                return EXIT_ERROR
            report = check_expiry(
                data, now=now, warn_hours=args.warn_hours,
                worker_id=args.worker_id, agent_id=args.agent_id,
            )
            report["registry"] = str(out_path)
            report["registry_found"] = data is not None
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return EXIT_ROTATION_NEEDED if report["needs_rotation"] else EXIT_OK

        if args.rotate:
            if not str(args.worker_id or "").strip() or not str(args.agent_id or "").strip():
                print(json.dumps({"ok": False, "error": "--rotate 에는 --worker-id 와 --agent-id 가 모두 필요합니다"}, ensure_ascii=False), file=sys.stderr)
                return EXIT_ERROR
            data = issuer.load_registry(out_path)
            build = generator or issuer.build_token
            # rotate() uses issuer.build_token internally; pass generator via a thin wrapper when injected
            if generator is None:
                raw, entry, merged, revoked_ids = rotate(
                    data, worker_id=args.worker_id, agent_id=args.agent_id,
                    scopes=args.scope or list(issuer.SCOPES), ttl_hours=args.ttl_hours,
                    now=now, revoke_token_ids=args.revoke_token_id,
                )
            else:
                raw, entry = build(scopes=args.scope or list(issuer.SCOPES), ttl_hours=args.ttl_hours,
                                   worker_id=args.worker_id, agent_id=args.agent_id, now=now)
                tokens = [dict(item) for item in (data.get("tokens") or []) if isinstance(item, dict)]
                revoked_ids = []
                explicit = set(args.revoke_token_id or [])
                for item in tokens:
                    if item.get("revoked") is True:
                        continue
                    same_binding = (
                        str(item.get("worker_id") or "").lower() == args.worker_id.lower()
                        and str(item.get("agent_id") or "").lower() == args.agent_id.lower()
                    )
                    if same_binding or str(item.get("token_id") or "") in explicit:
                        item["revoked"] = True
                        item["revoked_at"] = _iso(now)
                        item["revoked_reason"] = "rotated"
                        revoked_ids.append(str(item.get("token_id") or ""))
                merged = issuer.merge_registry({"tokens": tokens}, entry)
            issuer.write_registry(out_path, merged)
            env_result: dict[str, Any] = {"ok": False, "env_var": issuer.ENV_VAR, "applied": False}
            if args.set_env:
                env_result = {**issuer.set_env_windows(issuer.ENV_VAR, raw, runner=env_runner), "applied": True}
            summary = {
                "ok": True,
                "action": "rotate",
                "token_id": entry["token_id"],
                "sha256_prefix": entry["sha256"][:12],
                "expires_at": entry["expires_at"],
                "expires_at_utc": _iso(float(entry["expires_at"])),
                "scopes": entry["scopes"],
                "worker_id": entry.get("worker_id"),
                "agent_id": entry.get("agent_id"),
                "revoked_token_ids": revoked_ids,
                "registry": str(out_path),
                "env": {**env_result, "name": issuer.ENV_VAR},
                "next": (
                    "1) --print-gas-json 값(해시만)을 Apps Script 스크립트 속성 LAB_WORKER_TOKENS 에 붙여넣으세요. "
                    f"2) 원문 토큰은 {issuer.ENV_VAR} 환경변수에만 있습니다(출력하지 않음). "
                    "3) 실제 연결/실행은 별도 승인 후에만 하세요."
                ),
            }
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            if args.print_gas_json:
                print(json.dumps({"tokens": merged["tokens"]}, ensure_ascii=False, separators=(",", ":")))
            return EXIT_OK

        print(json.dumps({"ok": False, "error": "--check-expiry 또는 --rotate 중 하나를 지정하세요"}, ensure_ascii=False), file=sys.stderr)
        return EXIT_ERROR
    except issuer.TokenIssueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
