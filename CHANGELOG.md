# Changelog

## 0.5.0
- GitHub Actions CI (`.github/workflows/ci.yml` + `ci/github-actions-ci.yml` template): secret scan + full unittest on push/PR.
- Safe checkpoints (`lab/checkpoints.py`, atomic JSON + SHA-256, pre-restore copy,
  own-files-only retention) and persistent `dedup_key` ledger (`lab/dedup.py`).
- Approval gate for tasks (`lab/gates.py`): install/payment/publish/delete/push or
  explicit `requires_approval` → `PENDING_APPROVAL` (HTTP 202) until approved once.
- Resource optimization (`lab/optimization.py`): TTL cache with source/version,
  daily call budget with user headroom, delta context, role-minimal calls, early
  debate stop, bounded retries, deterministic before/after benchmark.
- Windows local worker MVP (`worker/`): resource guard (40 GB disk floor, download
  preflight, single job/GPU slot, RAM ceiling), outbound authenticated queue
  client, heartbeat, whitelist (`status_check`, `sandbox_test_file`, `safe_compute`),
  STOP file, daily budget, TTL cache, delta-only result delivery.
- Pickle-1 ↔ Pickle-2 checkpoint handoff (`worker/handoff.py`): atomic lease with
  fencing token, checksummed checkpoint, handoff/accept/resume/complete, and
  wait + report when both owners are unavailable.
- Optional `attempt` field (integer >= 1, default 1) in the queue task/result schema
  (`worker/queue.py`) and lease/checkpoint/handoff records (`worker/handoff.py`),
  agreed with Pickle-2 for retry-count tracking (GPT-DEV-027).
- Docs: `docs/REALTIME_FEASIBILITY.md`, `docs/LOCAL_WORKER.md`,
  `docs/RESOURCE_OPTIMIZATION.md`, `README_WINDOWS.md`,
  `scripts/install_worker.ps1` (non-admin), `scripts/benchmark_v05.py`.

## 0.4.0
- 30-second auto-refresh poller with 429-aware exponential backoff and a SHA-256
  fingerprint (ETag-style) per-tab cache.
- `MESSAGES` response timeline and `TASK` completion detection (change events for
  new messages, new tasks, status changes and DONE transitions).
- `AGENTS`-based agent registration with unique `agent_id` **and** alias validation
  (e.g. `pickle-2` / `피클 2` / `Pickle-2`).
- `dedup_key` idempotency and atomic `TASK` + `MESSAGES` registration that rolls
  back the TASK row if the MESSAGES append fails.
- Debate round cap (`round_count <= 3`, configurable) with an approval queue for
  anything above the cap.
- Explicit dispatch-mode badges: auto-invocable vs queue-only vs unconnected.
- Loopback-only HTTP server (`127.0.0.1`, env-overridable), optional API token
  required for non-loopback binding, `.env.example`, in-memory demo mode.

## 0.3.0 (not committed to this repository)
- TASK/MESSAGES integration was exercised in a personal Codespace session; those
  uncommitted files were not available to the v0.4 branch and are not included.

## 0.1.0
Local planning CLI, agent protocol, unit tests and folder scaffold. No remote execution.
