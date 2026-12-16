"""Call/token optimization helpers and a deterministic before/after benchmark.

Covers GPT-DEV-020: local deterministic processing first, event/batch instead
of per-item AI calls, TTL cache with source/version, dedup, delta-only context,
role-minimal calls, early debate stop, bounded retries and a daily call budget
that keeps headroom for the user's own manual use.

No paid API is called anywhere. Token counts are *estimates* (characters // 4)
and are labelled as such; elapsed time is measured locally with
``time.perf_counter``.
"""
from __future__ import annotations

import copy
import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable


def estimate_tokens(value: Any) -> int:
    """Rough token estimate (about 4 characters per token). Estimation only."""
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return max(0, len(value) // 4)


def diff_records(previous: dict[str, dict], current: dict[str, dict]) -> dict[str, Any]:
    """Return only added/changed records (delta) and removed ids."""
    changed: dict[str, dict] = {}
    unchanged = 0
    for key, value in current.items():
        if previous.get(key) != value:
            changed[key] = value
        else:
            unchanged += 1
    removed = sorted(key for key in previous if key not in current)
    return {
        "changed": changed,
        "removed": removed,
        "summary": {
            "changed": len(changed),
            "unchanged": unchanged,
            "removed": len(removed),
            "total": len(current),
        },
    }


def delta_bytes(previous: dict[str, dict], current: dict[str, dict]) -> int:
    delta = diff_records(previous, current)
    payload = {"changed": delta["changed"], "removed": delta["removed"]}
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


class TTLCache:
    """Small in-memory TTL cache keeping source and version metadata per entry."""

    def __init__(self, ttl_seconds: float = 300.0, max_size: int = 256, *, clock: Callable[[], float] | None = None) -> None:
        self.ttl_seconds = float(ttl_seconds)
        self.max_size = max(1, int(max_size))
        self.clock = clock or time.monotonic
        self._entries: dict[str, dict[str, Any]] = {}
        self.hits = 0
        self.misses = 0
        self.sets = 0
        self.evictions = 0

    def get(self, key: str) -> Any | None:
        entry = self._entries.get(key)
        if entry is None:
            self.misses += 1
            return None
        if entry["expires_at"] <= self.clock():
            del self._entries[key]
            self.misses += 1
            return None
        self.hits += 1
        return copy.deepcopy(entry["value"])

    def set(self, key: str, value: Any, *, source: str = "", version: str = "") -> dict[str, Any]:
        now = self.clock()
        if key not in self._entries and len(self._entries) >= self.max_size:
            oldest = min(self._entries, key=lambda k: self._entries[k]["stored_at"])
            del self._entries[oldest]
            self.evictions += 1
        entry = {
            "value": copy.deepcopy(value),
            "stored_at": now,
            "expires_at": now + self.ttl_seconds,
            "source": str(source),
            "version": str(version),
        }
        self._entries[key] = entry
        self.sets += 1
        return {"key": key, "expires_at": entry["expires_at"], "source": entry["source"], "version": entry["version"]}

    def info(self, key: str) -> dict[str, Any] | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        return {
            "expires_at": entry["expires_at"],
            "source": entry["source"],
            "version": entry["version"],
            "expired": entry["expires_at"] <= self.clock(),
        }

    def purge_expired(self) -> int:
        now = self.clock()
        expired = [key for key, entry in self._entries.items() if entry["expires_at"] <= now]
        for key in expired:
            del self._entries[key]
        return len(expired)

    def stats(self) -> dict[str, int]:
        return {
            "entries": len(self._entries),
            "hits": self.hits,
            "misses": self.misses,
            "sets": self.sets,
            "evictions": self.evictions,
        }


class DailyCallBudget:
    """Daily AI-call budget that always keeps headroom for the user's manual use."""

    def __init__(
        self,
        daily_limit: int = 200,
        *,
        reserve_for_user: int = 20,
        path: str | Path | None = None,
        today: Callable[[], date] | None = None,
    ) -> None:
        self.daily_limit = max(0, int(daily_limit))
        self.reserve_for_user = max(0, min(int(reserve_for_user), self.daily_limit))
        self.path = Path(path) if path else None
        self._today = today or date.today
        self._date = self._today().isoformat()
        self.used = 0
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            return
        if isinstance(data, dict) and data.get("date") == self._date:
            try:
                self.used = max(0, int(data.get("used", 0)))
            except (TypeError, ValueError):
                self.used = 0

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"date": self._date, "used": self.used}, ensure_ascii=False)
        self.path.write_text(payload, encoding="utf-8")

    def _rollover(self) -> None:
        current = self._today().isoformat()
        if current != self._date:
            self._date = current
            self.used = 0

    @property
    def usable_limit(self) -> int:
        return max(0, self.daily_limit - self.reserve_for_user)

    def remaining(self) -> int:
        self._rollover()
        return max(0, self.daily_limit - self.used)

    def usable_remaining(self) -> int:
        self._rollover()
        return max(0, self.usable_limit - self.used)

    def can_call(self, count: int = 1) -> bool:
        self._rollover()
        return int(count) > 0 and self.used + int(count) <= self.usable_limit

    def consume(self, count: int = 1, *, role: str = "", reason: str = "") -> dict[str, Any]:
        self._rollover()
        count = max(0, int(count))
        if count > 0 and self.used + count > self.usable_limit:
            return {
                "ok": False,
                "status": "BUDGET_EXHAUSTED",
                "used": self.used,
                "remaining": self.remaining(),
                "usable_remaining": self.usable_remaining(),
                "wait_until": (self._today() + timedelta(days=1)).isoformat() + " 00:00",
                "message": "일일 AI 호출 예산 소진(사용자 수동 사용 여유분 유지) — 대기하고 보고합니다",
                "role": role,
                "reason": reason,
            }
        self.used += count
        self._save()
        status = "CONSUMED" if self.usable_remaining() > 0 else "NEAR_LIMIT"
        return {
            "ok": True,
            "status": status,
            "used": self.used,
            "remaining": self.remaining(),
            "usable_remaining": self.usable_remaining(),
            "warning": "한도 접근 — 다음 호출은 대기/보고" if status == "NEAR_LIMIT" else "",
            "role": role,
            "reason": reason,
        }

    def status(self) -> dict[str, Any]:
        self._rollover()
        return {
            "date": self._date,
            "daily_limit": self.daily_limit,
            "reserve_for_user": self.reserve_for_user,
            "usable_limit": self.usable_limit,
            "used": self.used,
            "remaining": self.remaining(),
            "usable_remaining": self.usable_remaining(),
        }


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded retries with exponential backoff (never unlimited)."""

    max_attempts: int = 2
    base_delay: float = 30.0
    factor: float = 2.0
    max_delay: float = 300.0

    def should_retry(self, attempt: int) -> bool:
        return 1 <= int(attempt) < self.max_attempts

    def delay(self, attempt: int) -> float:
        attempt = max(1, int(attempt))
        return min(self.max_delay, self.base_delay * (self.factor ** (attempt - 1)))


ROLE_BY_TASK_TYPE = {
    "COLLECT": "local_python",
    "CALC": "local_python",
    "PARSE": "local_python",
    "FILTER": "local_python",
    "RESEARCH": "researcher",
    "DESIGN": "researcher",
    "VALIDATION": "validator",
    "REVIEW": "validator",
}


class RoleRouter:
    """Assigns the minimal role per task and stops debate as soon as it settles."""

    def __init__(self, max_debate_rounds: int = 3) -> None:
        self.max_debate_rounds = max(1, int(max_debate_rounds))
        self.calls_by_role: dict[str, int] = {}

    def choose_role(self, task_type: str) -> str:
        return ROLE_BY_TASK_TYPE.get(str(task_type or "").upper(), "researcher")

    def register_call(self, task_type: str) -> str:
        role = self.choose_role(task_type)
        self.calls_by_role[role] = self.calls_by_role.get(role, 0) + 1
        return role

    def should_stop_debate(self, rounds: list[dict[str, Any]]) -> bool:
        """Stop early on consensus or rejection, and never exceed the cap."""
        if len(rounds) >= self.max_debate_rounds:
            return True
        if not rounds:
            return False
        last = rounds[-1]
        return bool(last.get("consensus")) or str(last.get("verdict") or "").upper() == "REJECTED"


# --------------------------------------------------------------------------
# Deterministic before/after benchmark (no API calls, no paid services)
# --------------------------------------------------------------------------

def _build_workload() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    duplicate_indices = {6, 12, 18, 24, 29}  # 5 duplicate observations
    for index in range(30):
        source = index - 1 if index in duplicate_indices else index
        price = 10000 + (source * 137) % 5000
        fee = round(5.5 + (source % 5) * 1.25, 2)
        net = round(price * (1.0 - fee / 100.0), 2)
        rows.append({
            "id": f"OBS-{source:03d}",
            "observation": index,
            "price": price,
            "fee_pct": fee,
            "net": net,
            "ambiguous": source % 10 == 3,  # 3 unique rows need an AI judgement
        })
    return rows


def _rule_decision(rows: list[dict[str, Any]], threshold: float = 9000.0) -> dict[str, bool]:
    """Deterministic local rule: keep when net >= threshold and fee <= 12%."""
    return {
        row["id"]: (row["net"] >= threshold and row["fee_pct"] <= 12.0)
        for row in rows
        if not row["ambiguous"]
    }


def _mock_ai(prompt_text: str, records: list[dict[str, Any]], *, threshold: float = 9000.0) -> dict[str, Any]:
    """Stand-in for an AI call: deterministic, counted, returns per-id decisions."""
    return {
        "decisions": {row["id"]: (row["net"] >= threshold and row["fee_pct"] <= 12.0) for row in records},
        "tokens_estimate": estimate_tokens(prompt_text),
    }


def _run_naive(workload: list[dict[str, Any]]) -> tuple[dict[str, bool], dict[str, Any]]:
    calls = 0
    tokens = 0
    prompt_bytes = 0
    full_context = json.dumps(workload, ensure_ascii=False)
    decisions: dict[str, bool] = {}

    # Naive: one AI call per row, each carrying the entire context.
    for row in workload:
        prompt = full_context + json.dumps(row, ensure_ascii=False)
        calls += 1
        tokens += estimate_tokens(prompt)
        prompt_bytes += len(prompt.encode("utf-8"))
        decisions.update(_mock_ai(prompt, [row])["decisions"])

    # Naive: full 3 debate rounds with full history every time.
    history: list[dict[str, Any]] = [{"round": 1, "consensus": True}]
    for round_no in (2, 3):
        prompt = full_context + json.dumps(history, ensure_ascii=False)
        calls += 1
        tokens += estimate_tokens(prompt)
        prompt_bytes += len(prompt.encode("utf-8"))
        history.append({"round": round_no, "consensus": True})

    # Naive: two failures each retried twice (unbounded policy).
    for _ in range(2):
        for _retry in range(2):
            prompt = full_context
            calls += 1
            tokens += estimate_tokens(prompt)
            prompt_bytes += len(prompt.encode("utf-8"))

    return decisions, {
        "calls": calls,
        "tokens_estimate": tokens,
        "prompt_bytes": prompt_bytes,
        "context_payload_bytes": len(full_context.encode("utf-8")),
    }


def _run_optimized(workload: list[dict[str, Any]], cache_ttl_seconds: float = 300.0) -> tuple[dict[str, bool], dict[str, Any]]:
    calls = 0
    tokens = 0
    prompt_bytes = 0
    cache = TTLCache(ttl_seconds=cache_ttl_seconds, clock=time.monotonic)
    retry = RetryPolicy(max_attempts=2)

    # 1) Dedup identical observations (keep first occurrence).
    unique: dict[str, dict[str, Any]] = {}
    for row in workload:
        unique.setdefault(row["id"], row)

    # 2) Local deterministic rule handles the clear majority at zero AI cost.
    decisions = _rule_decision(list(unique.values()))

    # 3) Only changed/ambiguous rows are batched into one delta context call.
    ambiguous = [row for row in unique.values() if row["ambiguous"]]
    delta_context = [
        {"id": row["id"], "price": row["price"], "fee_pct": row["fee_pct"], "net": row["net"]}
        for row in ambiguous
    ]
    delta_text = json.dumps(delta_context, ensure_ascii=False, separators=(",", ":"))
    cache_key = "ambiguous-batch-" + hashlib.sha256(delta_text.encode("utf-8")).hexdigest()[:12]

    cached = cache.get(cache_key)
    if cached is None:
        prompt = delta_text
        calls += 1
        tokens += estimate_tokens(prompt)
        prompt_bytes += len(prompt.encode("utf-8"))
        batch = _mock_ai(prompt, ambiguous)
        cache.set(cache_key, batch["decisions"], source="local-batch", version="v1")
        # simulate one transient failure retried under the bounded policy (1 retry max)
        attempt = 1
        if retry.should_retry(attempt):
            prompt = delta_text
            calls += 1
            tokens += estimate_tokens(prompt)
            prompt_bytes += len(prompt.encode("utf-8"))
        decisions.update(batch["decisions"])
    # repeat identical request → TTL cache hit (0 calls)
    repeat_hit = cache.get(cache_key)
    cache_hit_recorded = repeat_hit is not None

    # 4) Role-minimal validator call on the batch output only (early debate stop).
    validator_prompt = json.dumps(decisions, ensure_ascii=False, separators=(",", ":"))
    calls += 1
    tokens += estimate_tokens(validator_prompt)
    prompt_bytes += len(validator_prompt.encode("utf-8"))
    router = RoleRouter(max_debate_rounds=3)
    router.register_call("RESEARCH")
    router.register_call("VALIDATION")
    rounds = [{"round": 1, "consensus": True}]
    early_stopped = router.should_stop_debate(rounds)

    return decisions, {
        "calls": calls,
        "tokens_estimate": tokens,
        "prompt_bytes": prompt_bytes,
        "context_payload_bytes": len(delta_text.encode("utf-8")),
        "unique_records": len(unique),
        "local_rule_decisions": len(decisions) - len(ambiguous),
        "ai_batch_records": len(ambiguous),
        "cache_hits": cache.stats()["hits"],
        "repeat_request_cache_hit": cache_hit_recorded,
        "early_stopped_debate": early_stopped,
        "calls_by_role": dict(router.calls_by_role),
    }


def run_benchmark() -> dict[str, Any]:
    """Run the same workload through the naive and optimized paths and compare."""
    workload = _build_workload()

    started = time.perf_counter()
    before_decisions, before = _run_naive(workload)
    before_ms = (time.perf_counter() - started) * 1000.0

    started = time.perf_counter()
    after_decisions, after = _run_optimized(workload)
    after_ms = (time.perf_counter() - started) * 1000.0

    outcome_equal = before_decisions == after_decisions
    quality_before = 1.0 if outcome_equal else 0.0
    quality_after = 1.0 if outcome_equal else 0.0

    before.update({
        "elapsed_ms": round(before_ms, 4),
        "quality": quality_before,
        "cost_krw": 0.0,
    })
    after.update({
        "elapsed_ms": round(after_ms, 4),
        "quality": quality_after,
        "cost_krw": 0.0,
    })

    def reduction(before_value: float, after_value: float) -> float | None:
        if before_value <= 0:
            return None
        return round((before_value - after_value) / before_value * 100.0, 2)

    return {
        "schema": "ai-lab-v05-benchmark",
        "workload": {"records": len(workload), "duplicates": 30 - after["unique_records"],
                     "ambiguous_ai_rows": after["ai_batch_records"]},
        "before": before,
        "after": after,
        "reduction_pct": {
            "calls": reduction(before["calls"], after["calls"]),
            "tokens_estimate": reduction(before["tokens_estimate"], after["tokens_estimate"]),
            "prompt_bytes": reduction(before["prompt_bytes"], after["prompt_bytes"]),
            "context_payload_bytes": reduction(before["context_payload_bytes"], after["context_payload_bytes"]),
        },
        "quality_equal": outcome_equal,
        "notes": [
            "토큰 수는 문자수//4 기반 추정치이며 실제 API 토큰 계측이 아님(유료 API 미호출).",
            "elapsed_ms는 로컬 Python 실행 시간을 perf_counter로 실측한 값임.",
            "품질은 두 경로의 최종 판정 결과 동일 여부(동일=1.0)로 측정함.",
            "비용은 모두 0원(유료 API·투자 0원).",
        ],
    }
