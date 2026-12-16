# Changelog

## 0.6.1
- POST-body-only authentication (GPT-DEV-034):
  - `bridge/Code.gs` (v1.3.0, public-safe copy) + `bridge/README.md` deployment procedure:
    `doGet` returns only `{"ok":true,"service":"ai-lab-worker-bridge","note":"use POST body"}`
    (no auth, no data); all worker routes (`tasks`, `lease`, `heartbeat`, `checkpoint`,
    `results`, `handoff`, `handoff/accept`, `handoff/cancel`) accept `POST` + JSON body
    `worker_token` only (query `worker_token` → `WORKER_TOKEN_IN_QUERY`), validating
    `expires_at`, scope and `worker_id` binding on every path; the hardcoded spreadsheet id
    was removed (property `LAB_SPREADSHEET_ID` only, fail-closed).
  - `worker/queue.py`: `auth_mode="body"` now polls with `POST /tasks` and sends the token
    only in the JSON body — never in the URL query or headers (`header` mode keeps
    `GET /tasks` + `Authorization: Bearer`).
  - `lab/queue_server.py`: URL query `worker_token` is rejected (`TOKEN_MISSING` 401),
    `POST /tasks` is supported like `GET /tasks`, and only the header or POST JSON body
    token is verified.
  - Tests: 236 unit tests (57 queue server incl. body-token scope/binding/expiry per route,
    31 worker, 6 bridge static checks), `tests.test_security` 0 findings; Apps Script mock
    bridge tests 52/52, OpenAPI 0 failures.

## 0.6.0
- Authenticated worker queue server (`lab/queue_server.py`): SHA-256 hashed bearer
  tokens with `expires_at` + least-privilege scopes (`worker:poll`, `worker:report`),
  atomic lease with monotonic `fencing_token`, `dedup_key`/`attempt` validation,
  bounded retries (2) then terminal failure, `STOP` flag that still accepts results,
  checkpoint and handoff routes (`/checkpoint`, `/handoff`, `/handoff/accept`,
  `/handoff/cancel`), `/results` extension fields (`fencing_token`, `phase`, `seq`,
  `release`, `defer_seconds`). Loopback-only binding (no public port).
- Short-lived token issuance (`scripts/issue_worker_token.py`): raw token goes only to
  the local `AI_LAB_WORKER_TOKEN` environment variable; registry files (0600, outside any
  git repository) contain hashes and metadata only; `--print-gas-json` for the Apps Script
  property `LAB_WORKER_TOKENS`; `--revoke`.
- Incident policy in `GUIDELINES.md` §6 (GPT-DEV-031): reversible errors self-heal with at
  most 2 bounded retries; user-action or severe errors stop work, notify Booy first with the
  Pickle fallback, and state that actual push delivery is unverified. Secrets exposure and
  unbounded retries forbidden.
- Apps Script bridge v1.2 (`work/ai-lab-bridge/Code.gs`, outside this repository): worker
  routes `/tasks`, `/lease`, `/heartbeat`, `/checkpoint`, `/results`, `/handoff`,
  `/handoff/accept`, `/handoff/cancel` with in-body `worker_token`, hash+expiry+scope checks,
  lease/fencing, bounded attempts, STOP property.
- Worker client: `auth_mode` (`header` default, `body` for the Apps Script web app which cannot
  read request headers) in `worker/queue.py` and `WorkerConfig`; `config.example.json` no longer
  carries an example queue URL (the operator pastes their own deployed `/exec` address).
- Docs: `docs/WORKER_QUEUE.md` (protocol, tokens, STOP, client auth mode, verification),
  `docs/LOCAL_WORKER.md` §7.
- Tests: 225 unit tests (156 + 52 queue server + 17 incl. body-auth worker tests); bridge 46/46, OpenAPI 0 failures.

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
