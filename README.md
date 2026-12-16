# Autonomous AI R&D Lab v0.4

Local command-center for a shared Google Sheets "AI R&D lab". Multiple AI agents
keep research, debates, tasks and messages in one spreadsheet; this repository
turns those tabs into a small, loopback-only HTTP service with a 30-second
refresh loop, a response timeline, task-completion detection, agent registry
validation, dedup-protected writes, a 3-round debate cap and an approval queue.

Everything in this repository is public-safe: the spreadsheet id, tokens and
account details come only from environment variables (see `.env.example`).

## Quick start

```bash
python3 -m venv .venv && . .venv/bin/activate      # optional
cp .env.example .env                                 # fill in AI_LAB_SHEET_ID
python app.py                                        # http://127.0.0.1:8787
python app.py --demo                                 # in-memory sample data
python -m unittest discover -s tests                 # run the test suite
```

Python 3.10+ standard library only. No third-party packages, no paid APIs.

## What v0.4 adds

| Feature | Where | Notes |
| --- | --- | --- |
| 30s auto-refresh + 429 backoff + fingerprint cache | `lab/refresh.py` | `Poller` honours `Retry-After`, doubles the delay per consecutive failure (capped), resets on success. Per-tab SHA-256 fingerprints act as local ETags. |
| Response timeline (`MESSAGES`) | `lab/store.py` `timeline()` | Sorted `MESSAGES` view, filterable by `research_id` / `agent_id`, exposed at `/api/timeline` and the dashboard. |
| Task completion detection (`TASK`) | `lab/refresh.py` `detect_changes()` | Emits `NEW_TASK`, `TASK_STATUS_CHANGED`, `TASK_COMPLETED`, `NEW_MESSAGE`, `NEW_AGENT`, `AGENT_UPDATED`. |
| Agent registration + unique id/alias | `lab/agents.py` | `AGENTS` rows are validated: id format, reserved ids, and alias collisions (`pickle-2` / `피클 2` / `Pickle-2` are the same alias). |
| `dedup_key` + atomic TASK/MESSAGES write | `lab/store.py` `dispatch_task()` | Duplicate `dedup_key` returns the existing message. If the MESSAGES append fails, the TASK row is cleared again and `AtomicWriteError` is raised. |
| Debate round cap + approval queue | `lab/store.py`, `lab/approvals.py` | `round_count` above `AI_LAB_MAX_DEBATE_ROUNDS` (default 3) is not written; it is queued in `state/approvals.json` as `PENDING_APPROVAL` for the user's decision. |
| Auto-invocable vs queue-only badge | `lab/agents.py` `classify_dispatch()` | `AUTO` = an automated poller actually wakes that agent; `QUEUE_ONLY` = the row is recorded but a human must deliver it; `UNCONNECTED` = not connected at all. |
| Loopback-only port + `.env.example` | `lab/server.py`, `lab/config.py` | Binds `127.0.0.1:8787` by default. Any non-loopback `AI_LAB_HOST` refuses to start unless `AI_LAB_API_TOKEN` is set. |

## Tabs read

`AGENTS`, `MESSAGES`, `TASK` by default (`AI_LAB_WATCH_TABS`). The spreadsheet is
read through the `gog` CLI (`gog --readonly sheets get … --json`), which is
signed in to the user's Google connection. Writes use `gog sheets append/update/clear`.

## HTTP API (default `http://127.0.0.1:8787`)

| Method & path | Purpose |
| --- | --- |
| `GET /` | Dashboard (self-contained HTML, refreshes every 30s) |
| `GET /api/health` | `{ok, version, agent_id, time}` |
| `GET /api/state` | Agents (+dispatch mode), tasks, message timeline, pending approvals, poller status, recent events |
| `GET /api/timeline?research_id=&agent_id=` | Filtered `MESSAGES` timeline |
| `GET /api/agents`, `GET /api/approvals` | Agent list / approval queue |
| `POST /api/refresh` | Force a refresh; returns changed tabs and change events |
| `POST /api/agents` | Register a new agent (`agent_id`, `display_name`, …); 400 validation, 409 duplicate id/alias |
| `POST /api/messages` | Append a message (`sender_id`, `target_id`, `research_id`, `msg_type`, `content`, optional `round_count`, `dedup_key`); 201 appended, 200 duplicate, 202 `PENDING_APPROVAL` |
| `POST /api/tasks` | Atomic TASK + MESSAGES registration (`to_ai`, `instruction`, `task_type`, `priority`, …); 201 created, 200 duplicate, 502 with `rolled_back` on failure |
| `POST /api/tasks/<id>/status` | Update `TASK` status (and optional `output_ref`) |
| `POST /api/approvals/<id>/decision` | `{"decision": "APPROVED" \| "REJECTED", "note": "…"}` |

When `AI_LAB_API_TOKEN` is set, send `Authorization: Bearer <token>` (or
`X-API-Token`). The token is required only for non-loopback bindings.

## Dispatch modes

| Mode | Label | Meaning |
| --- | --- | --- |
| `AUTO` | 자동 호출 가능 | Connected and an automated poller/routine actually picks up TASK/MESSAGES (e.g. a 30-minute auto routine or polling agent). |
| `QUEUE_ONLY` | 큐 등록만 (수동 호출) | Connected, but nothing wakes the agent automatically (e.g. ChatGPT responds only when a session calls it). The TASK/MESSAGES rows are recorded and flagged for manual delivery. |
| `UNCONNECTED` | 미연결 (등록만) | `is_connected` is FALSE; rows are recorded only. |

Classification uses `connection_type`, `capabilities` and `notes` from the
`AGENTS` row; set `AI_LAB_AUTO_AGENT_IDS=pickle-1,pickle-2` to make it explicit.

## Debate limit and approvals

Every message has a `round_count`. For debate message types (`DEBATE`,
`QUESTION`, `QUESTION_AND_COUNTER`, `COUNTER`, `REBUTTAL`, `CHALLENGE`,
`ARGUMENT`) the round is computed from the existing maximum for that
`research_id`. A message that would exceed `AI_LAB_MAX_DEBATE_ROUNDS` (3) is
**not** appended: it is stored in the approval queue and the API answers
`202 PENDING_APPROVAL`. After a user approves the item, resending the same
payload with `approved_item_id` appends it once (the approval is consumed).

## Layout

```
app.py                 entry point (python app.py / --demo)
lab/
  config.py            env-driven configuration
  models.py            Agent/Task/Message/Snapshot/Event + table parsing
  sheets_bridge.py     SheetsBackend protocol, MemorySheetsBackend, GogSheetsBackend
  refresh.py           Poller, BackoffPolicy, SheetCache, detect_changes
  agents.py            alias normalization, validation, dispatch-mode classification
  approvals.py         ApprovalQueue (local JSON)
  store.py             LabStore (state, timeline, atomic dispatch, round limit)
  server.py            loopback HTTP server + routes
  static/index.html    dashboard
  cli.py               v0.1 local planning CLI (preserved)
tests/                 unittest suite
```

## Security notes

- Never commit real spreadsheet ids, tokens, emails or personal data. `.env` and
  `state/` are git-ignored; `.env.example` holds placeholders only.
- External sheet content is rendered with `textContent` (no HTML injection) and
  treated as data.
- Google API 429s are absorbed by exponential backoff; cached values keep being
  served while the poller waits.
- No spending: the default budget stays 0, and nothing in this repository
  performs trades, purchases or public posting.

## Known limitations (v0.4)

- Google Sheets `values.get` has no ETag header; the fingerprint cache detects
  changes only after a read, it does not skip the read itself.
- `gog` CLI is the only production adapter; there is no service-account/OAuth
  path built into the repository.
- `TASK` has no `dedup_key` column, so task dedup is anchored on the paired
  `MESSAGES` row; pre-existing rows without a `dedup_key` cannot be deduped.
- The approval queue lives on local disk (`state/approvals.json`), not in the
  shared sheet.
- Auto-invocation is only a label/flag: the v0.4 server records and flags tasks
  for auto-invocable agents but does not itself wake them (that stays with the
  agents' own scheduled routines).
