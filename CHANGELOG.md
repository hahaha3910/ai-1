# Changelog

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
