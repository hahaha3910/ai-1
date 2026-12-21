"""bridge P2 hardening (v1.4.2, CLAUDE1-MSG-1221-01 / PKL2-CLAUDE-001) regression tests.

Covers the four P2 improvements on bridge/Code.gs:
  (a) workerPropMap_ fail-closed on corrupt JSON (STATE_CORRUPT + LAB_WORKER_STOP=TRUE)
  (b) saveWorkerPropMaps_ all-or-nothing save with an 8KB UTF-8 byte guard + rollback
  (c) bumpWriteBudget_ inside the LockService script lock + fail-closed on Cache outage
  (d) authenticate_/authenticateWorker_ failure rate limit (CacheService) + secret-free audit logs

The static checks always run (stdlib only; CI safe). The runtime checks execute the real
bridge/Code.gs inside quickjs with tests/bridge_gas_mocks.js (synthetic ids/keys only) and
are skipped where the quickjs package is unavailable.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CODE = REPO_ROOT / "bridge" / "Code.gs"
README = REPO_ROOT / "bridge" / "README.md"
MOCK_JS = Path(__file__).resolve().parent / "bridge_gas_mocks.js"

HAVE_QUICKJS = importlib.util.find_spec("quickjs") is not None

LEASES_PROP = "LAB_WORKER_LEASES"
ATTEMPTS_PROP = "LAB_WORKER_ATTEMPTS"
DONE_PROP = "LAB_WORKER_DONE"
HANDOFFS_PROP = "LAB_WORKER_HANDOFFS"
CHECKPOINTS_PROP = "LAB_WORKER_CHECKPOINTS"
STOP_PROP = "LAB_WORKER_STOP"
TOKENS_PROP = "LAB_WORKER_TOKENS"

SHARED_KEY = "test_shared_key_0001"
CHATGPT_KEY = "test_chatgpt_key_0001"
PICKLE_KEY = "test_pickle_key_0001"
ENQUEUE_KEY = "test_enqueue_key_0001"
WORKER_TOKEN = "test_worker_token_p2_0001"
WRONG_WORKER_TOKEN = "wrong_worker_token_p2_9999"

SHEET_ID = "test-sheet-id"


def _fn_body(code: str, name: str) -> str:
    m = re.search(r"function " + re.escape(name) + r"\([^\n]*\)\s*\{(.*?)\n\}", code, re.S)
    if not m:
        raise AssertionError(f"function {name} not found")
    return m.group(1)


class BridgeP2StaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.code = CODE.read_text(encoding="utf-8")
        cls.readme = README.read_text(encoding="utf-8")

    def test_version_is_142(self):
        self.assertIn("VERSION: '1.4.2'", self.code)
        self.assertIn("Code.gs)  v1.4.2", self.code)
        self.assertIn("v1.4.2", self.readme)
        self.assertIn("CLAUDE1-MSG-1221-01", self.code)

    # ---- (a) workerPropMap_ fail-closed -------------------------------------
    def test_worker_prop_map_fails_closed_on_corrupt_json(self):
        body = _fn_body(self.code, "workerPropMap_")
        self.assertIn("workerStateCorrupt_(propName, 'json_parse_error')", body)
        self.assertIn("workerStateCorrupt_(propName, 'not_object')", body)
        self.assertNotIn("아래에서 빈 맵 반환", body)
        # 빈 속성(미초기화)만 {} — 파싱 실패 경로에서 {} 로 대체하는 반환이 없어야 한다
        self.assertEqual(body.count("return {};"), 1)
        corrupt = _fn_body(self.code, "workerStateCorrupt_")
        self.assertIn("CONFIG.PROPS.WORKER_STOP, 'TRUE'", corrupt)
        self.assertIn("AppError('STATE_CORRUPT'", corrupt)
        self.assertIn("WORKER_STATE_CORRUPT", corrupt)
        # 원문 상태(JSON)를 로그에 남기지 않는다
        self.assertNotIn("String(raw)", corrupt)
        self.assertNotIn("raw.slice", corrupt)

    # ---- (b) atomic save + 8KB guard ----------------------------------------
    def test_save_worker_prop_maps_is_atomic_with_size_guard(self):
        maps = _fn_body(self.code, "saveWorkerPropMaps_")
        self.assertLess(maps.index("serializeWorkerState_"), maps.index("props.setProperty"))
        self.assertIn("readback_mismatch", maps)
        self.assertIn("deleteProperty", maps)
        self.assertIn("WORKER_STATE_SAVE_FAILED", maps)
        self.assertIn("CONFIG.PROPS.WORKER_STOP, 'TRUE'", maps)
        ser = _fn_body(self.code, "serializeWorkerState_")
        self.assertIn("CONFIG.WORKER.MAX_STATE_PROP_BYTES", ser)
        self.assertIn("utf8ByteLength_", ser)
        self.assertIn("WORKER_STATE_TOO_LARGE", ser)
        self.assertRegex(self.code, r"MAX_STATE_PROP_BYTES:\s*8\s*\*\s*1024")
        wrapper = _fn_body(self.code, "saveWorkerPropMap_")
        self.assertIn("saveWorkerPropMaps_([{ name: propName, obj: obj }])", wrapper)
        # 여러 상태를 따로 저장하던 옛 패턴(중간 실패 시 불일치)이 남아 있으면 안 된다
        multiline = self.code.replace("\r\n", "\n")
        self.assertIsNone(
            re.search(r"saveWorkerPropMap_\([^\n]*\);\n\s*saveWorkerPropMap_\(", multiline),
            "adjacent saveWorkerPropMap_ calls must use saveWorkerPropMaps_",
        )
        self.assertGreaterEqual(len(re.findall(r"saveWorkerPropMaps_\(\[", multiline)), 7)

    # ---- (c) write budget inside lock + fail-closed -------------------------
    def test_write_budget_is_inside_lock_and_fails_closed(self):
        mutate = _fn_body(self.code, "mutate_")
        self.assertIn("withScriptLock_(function () {", mutate)
        lock_at = mutate.index("withScriptLock_")
        budget_at = mutate.index("bumpWriteBudget_();")
        self.assertGreater(budget_at, lock_at)
        self.assertNotIn("bumpWriteBudget_();\n  return withScriptLock_", mutate)
        budget = _fn_body(self.code, "bumpWriteBudget_")
        self.assertNotIn("요청을 막지 않는다", budget)
        self.assertIn("WRITE_BUDGET_UNAVAILABLE", budget)
        self.assertIn("RATE_LIMITED", budget)
        self.assertIn("CONFIG.WRITE_BUDGET_KEY", budget)
        self.assertIn("CacheService.getScriptCache()", budget)

    # ---- (d) auth failure rate limit + audit log ----------------------------
    def test_auth_guard_and_audit_logging(self):
        auth = _fn_body(self.code, "authenticate_")
        self.assertIn("authGuardCheck_('api')", auth)
        self.assertIn("authGuardRecordFailure_('api')", auth)
        self.assertIn("authAudit_('success', 'shared', 'OK')", auth)
        self.assertIn("authAudit_('success', 'enqueue', 'OK')", auth)
        self.assertIn("authAudit_('success', 'ai', 'OK')", auth)
        self.assertIn("authAudit_('failure', 'api_key', 'UNAUTHORIZED')", auth)
        # 제출된 키 값이 감사 로그로 넘어가지 않는다
        for line in auth.splitlines():
            if "authAudit_(" in line:
                self.assertNotIn("presented", line)
                self.assertNotIn("shared", line.replace("'shared'", ""))
        wauth = _fn_body(self.code, "authenticateWorker_")
        self.assertIn("authGuardCheck_('worker')", wauth)
        self.assertIn("authGuardRecordFailure_('worker')", wauth)
        self.assertIn("authAudit_('success', 'worker_token', 'OK')", wauth)
        check = _fn_body(self.code, "authGuardCheck_")
        self.assertIn("AUTH_RATE_LIMITED", check)
        self.assertIn("CONFIG.AUTH_GUARD.MAX_FAILURES", check)
        self.assertIn("CONFIG.AUTH_GUARD.WINDOW_SECONDS", check)
        self.assertIn("retryable: true", check)
        audit = _fn_body(self.code, "authAudit_")
        self.assertIn("outcome:", audit)
        self.assertIn("key_type:", audit)
        self.assertIn("reason:", audit)
        for forbidden in ("presented", "sha256", "worker_token.value", "api_key:"):
            self.assertNotIn(forbidden, audit)
        self.assertIn("AUTH_GUARD_UNAVAILABLE", self.code)
        self.assertRegex(self.code, r"WINDOW_SECONDS:\s*600")
        self.assertRegex(self.code, r"MAX_FAILURES:\s*10")

    def test_readme_documents_p2_controls(self):
        for code_name in (
            "STATE_CORRUPT", "WORKER_STATE_TOO_LARGE", "WORKER_STATE_SAVE_FAILED",
            "WRITE_BUDGET_UNAVAILABLE", "RATE_LIMITED", "AUTH_RATE_LIMITED",
            "AUTH_GUARD_UNAVAILABLE",
        ):
            self.assertIn(code_name, self.readme, code_name)
        self.assertIn("8KB", self.readme)


# ---------------------------------------------------------------------------
# Runtime tests (quickjs): execute the real bridge/Code.gs with gas mocks
# ---------------------------------------------------------------------------

def _token_entry(token: str, worker_id: str, agent_id: str, scopes, ttl: int = 3600) -> dict:
    return {
        "token_id": "wt-" + worker_id,
        "sha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "expires_at": int(time.time()) + ttl,
        "scopes": scopes,
        "worker_id": worker_id,
        "agent_id": agent_id,
    }


TASK_HEADERS = [
    "id", "created_at", "from_ai", "to_ai", "research_id", "task_type", "instruction",
    "priority", "status", "output_ref", "parent_task_id", "depth", "target_worker_id",
]
TASK_ROW = [
    "T-001", "2026-12-21 10:00", "User", "pickle-1", "R-001", "status_check",
    '{"instruction": "synthetic check"}', "MEDIUM", "OPEN", "", "", "", "win-pc-01",
]
MESSAGES_HEADERS = [
    "msg_id", "created_at", "sender_id", "target_id", "research_id", "msg_type",
    "content", "round_count", "dedup_key",
]


def _base_sheets() -> dict:
    return {
        "TASK": [list(TASK_HEADERS), list(TASK_ROW)],
        "MESSAGES": [list(MESSAGES_HEADERS)],
    }


def _base_props(**overrides) -> dict:
    props = {
        "LAB_API_KEY": SHARED_KEY,
        "LAB_API_KEY_CHATGPT": CHATGPT_KEY,
        "LAB_API_KEY_PICKLE": PICKLE_KEY,
        "LAB_ENQUEUE_API_KEY": ENQUEUE_KEY,
        "LAB_SPREADSHEET_ID": SHEET_ID,
        TOKENS_PROP: json.dumps([_token_entry(WORKER_TOKEN, "win-pc-01", "pickle-1", ["worker:poll", "worker:report"])]),
        STOP_PROP: "FALSE",
    }
    props.update({k: str(v) for k, v in overrides.items()})
    return props


@unittest.skipUnless(HAVE_QUICKJS, "quickjs python package is not installed")
class BridgeP2RuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import quickjs  # noqa: F401
        cls._quickjs = quickjs
        cls.mock_src = MOCK_JS.read_text(encoding="utf-8")
        cls.code_src = CODE.read_text(encoding="utf-8")

    # ---- harness helpers ---------------------------------------------------
    def make_ctx(self, props: dict | None = None, sheets: dict | None = None):
        ctx = self._quickjs.Context()
        ctx.set_memory_limit(512 * 1024 * 1024)
        ctx.set_max_stack_size(4 * 1024 * 1024)
        ctx.set_time_limit(60)
        ctx.eval(self.mock_src)
        ctx.eval(self.code_src)
        cfg = {
            "spreadsheetId": SHEET_ID,
            "props": props if props is not None else _base_props(),
            "sheets": sheets if sheets is not None else _base_sheets(),
        }
        ctx.eval("__reset(" + json.dumps(cfg, ensure_ascii=False) + ")")
        return ctx

    def state(self, ctx) -> dict:
        return json.loads(ctx.eval("__getState()"))

    def control(self, ctx, **flags):
        ctx.eval("__control(" + json.dumps(flags, ensure_ascii=False) + ")")

    def post(self, ctx, payload: dict) -> dict:
        return json.loads(ctx.eval("__callPost(" + json.dumps(payload, ensure_ascii=False) + ")"))

    def try_save_maps(self, ctx, updates: list) -> dict:
        return json.loads(ctx.eval("__trySaveWorkerPropMaps(" + json.dumps(json.dumps(updates, ensure_ascii=False)) + ")"))

    def info(self, ctx, api_key=SHARED_KEY) -> dict:
        return self.post(ctx, {"api_key": api_key, "action": "info"})

    def lease(self, ctx, token=WORKER_TOKEN) -> dict:
        return self.post(ctx, {"action": "lease", "worker_token": token})

    # ---- (a) corrupt state -------------------------------------------------
    def test_corrupt_state_props_fail_closed_with_state_corrupt_and_stop(self):
        broken = "{not-json-at-all"
        for prop in (LEASES_PROP, ATTEMPTS_PROP):
            ctx = self.make_ctx(props=_base_props(**{prop: broken}))
            res = self.lease(ctx)
            self.assertFalse(res["ok"], prop)
            self.assertEqual(res["code"], "STATE_CORRUPT", prop)
            st = self.state(ctx)
            self.assertEqual(st["props"][STOP_PROP], "TRUE", prop)
            self.assertIn("WORKER_STATE_CORRUPT prop=" + prop, "\n".join(st["logs"]))
            self.assertNotIn(broken, "\n".join(st["logs"]))
            # TASK 행은 건드려지지 않는다
            task_row = st["sheets"]["TASK"][1]
            self.assertEqual(task_row[TASK_HEADERS.index("status")], "OPEN")
            # STOP 전환 후 다음 poll 은 작업 없이 stop:true
            res2 = self.lease(ctx)
            self.assertTrue(res2["ok"])
            self.assertTrue(res2["stop"])
            self.assertEqual(res2["tasks"], [])
            self.assertEqual(res2["leases"], [])

        # DONE 원장 손상: results 가 leases/attempts 를 읽은 뒤 done 을 읽다 STATE_CORRUPT
        ctx = self.make_ctx(props=_base_props(**{DONE_PROP: broken}))
        res = self.post(ctx, {
            "action": "results", "worker_token": WORKER_TOKEN, "task_id": "T-001",
            "lease_id": "wl_missing", "fencing_token": "1", "status": "OK",
        })
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "STATE_CORRUPT")
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "TRUE")
        self.assertIn("WORKER_STATE_CORRUPT prop=" + DONE_PROP, "\n".join(st["logs"]))

        # 비객체 JSON (배열·문자열·null) 도 손상으로 본다
        for bad in ("[]", '"text"', "null", "123"):
            ctx = self.make_ctx(props=_base_props(**{LEASES_PROP: bad}))
            out = json.loads(ctx.eval("__tryWorkerPropMap('" + LEASES_PROP + "')"))
            self.assertFalse(out["ok"], bad)
            self.assertEqual(out["code"], "STATE_CORRUPT", bad)
            self.assertEqual(self.state(ctx)["props"][STOP_PROP], "TRUE", bad)

        # 빈 속성·미설정은 정상 빈 맵
        ctx = self.make_ctx()
        out = json.loads(ctx.eval("__tryWorkerPropMap('" + LEASES_PROP + "')"))
        self.assertTrue(out["ok"])
        self.assertEqual(out["value"], {})
        self.assertEqual(self.state(ctx)["props"][STOP_PROP], "FALSE")

    def test_normal_worker_flow_still_works_in_v142(self):
        ctx = self.make_ctx()
        leased = self.lease(ctx)
        self.assertTrue(leased["ok"])
        self.assertFalse(leased["stop"])
        self.assertEqual(len(leased["tasks"]), 1)
        task = leased["tasks"][0]
        self.assertEqual(task["task_id"], "T-001")

        st = self.state(ctx)
        leases = json.loads(st["props"][LEASES_PROP])
        attempts = json.loads(st["props"][ATTEMPTS_PROP])
        self.assertIn("T-001", leases)
        self.assertEqual(leases["T-001"]["attempt"], 1)
        self.assertEqual(attempts, {})  # 첫 lease 는 실패 이력이 없어 ATTEMPTS 가 비어 있다
        self.assertEqual(st["sheets"]["TASK"][1][TASK_HEADERS.index("status")], "IN_PROGRESS")

        hb = self.post(ctx, {
            "action": "heartbeat", "worker_token": WORKER_TOKEN, "task_id": "T-001",
            "lease_id": task["lease_id"], "fencing_token": str(task["fencing_token"]),
        })
        self.assertTrue(hb["ok"])

        done = self.post(ctx, {
            "action": "results", "worker_token": WORKER_TOKEN, "task_id": "T-001",
            "lease_id": task["lease_id"], "fencing_token": str(task["fencing_token"]),
            "status": "OK", "result": {"ok": True},
        })
        self.assertTrue(done["ok"])
        self.assertEqual(done["status"], "DONE")
        st = self.state(ctx)
        self.assertEqual(st["sheets"]["TASK"][1][TASK_HEADERS.index("status")], "DONE")
        self.assertEqual(json.loads(st["props"][LEASES_PROP]), {})
        self.assertEqual(json.loads(st["props"][ATTEMPTS_PROP]), {})
        done_map = json.loads(st["props"][DONE_PROP])
        self.assertEqual(len(done_map), 1)
        self.assertEqual(list(done_map.values())[0]["task_id"], "T-001")
        self.assertEqual(st["props"][STOP_PROP], "FALSE")

        dup = self.post(ctx, {
            "action": "results", "worker_token": WORKER_TOKEN, "task_id": "T-001",
            "lease_id": task["lease_id"], "fencing_token": str(task["fencing_token"]),
            "status": "OK", "result": {"ok": True},
        })
        self.assertTrue(dup["ok"])
        self.assertEqual(dup["status"], "DUPLICATE")

    def test_expired_lease_reap_persists_removal_even_without_new_pick(self):
        expired_lease = {"T-001": {
            "lease_id": "wl_expired", "worker_id": "win-pc-01", "agent_id": "pickle-1",
            "fencing_token": 1, "acquired_at_ms": 1, "expires_at_ms": 1,
            "attempt": 2, "dedup_key": "task-expired", "seq": 0,
        }}
        sheets = _base_sheets()
        sheets["TASK"][1][TASK_HEADERS.index("status")] = "IN_PROGRESS"
        ctx = self.make_ctx(
            props=_base_props(**{LEASES_PROP: json.dumps(expired_lease), ATTEMPTS_PROP: json.dumps({"T-001": 2})}),
            sheets=sheets,
        )
        res = self.lease(ctx)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["tasks"], [])  # attempt 2 -> 3 > MAX_ATTEMPTS(2) 라 BLOCKED, 재 lease 없음
        st = self.state(ctx)
        self.assertEqual(st["sheets"]["TASK"][1][TASK_HEADERS.index("status")], "BLOCKED")
        self.assertEqual(json.loads(st["props"][LEASES_PROP]), {})
        self.assertEqual(json.loads(st["props"][ATTEMPTS_PROP]), {"T-001": 3})
        self.assertEqual(st["props"][STOP_PROP], "FALSE")
        # 다음 poll 에서 다시 회수되어 attempts 가 또 늘어나지 않는다
        res2 = self.lease(ctx)
        self.assertTrue(res2["ok"])
        self.assertEqual(json.loads(self.state(ctx)["props"][ATTEMPTS_PROP]), {"T-001": 3})

    def test_expired_lease_is_reaped_and_re_picked_as_next_attempt(self):
        expired_lease = {"T-001": {
            "lease_id": "wl_expired", "worker_id": "win-pc-01", "agent_id": "pickle-1",
            "fencing_token": 1, "acquired_at_ms": 1, "expires_at_ms": 1,
            "attempt": 1, "dedup_key": "task-expired", "seq": 0,
        }}
        sheets = _base_sheets()
        sheets["TASK"][1][TASK_HEADERS.index("status")] = "IN_PROGRESS"
        ctx = self.make_ctx(props=_base_props(**{LEASES_PROP: json.dumps(expired_lease)}), sheets=sheets)
        res = self.lease(ctx)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["tasks"]), 1)
        self.assertEqual(res["tasks"][0]["attempt"], 2)
        st = self.state(ctx)
        self.assertEqual(json.loads(st["props"][ATTEMPTS_PROP]), {"T-001": 2})
        self.assertNotEqual(json.loads(st["props"][LEASES_PROP])["T-001"]["lease_id"], "wl_expired")

    # ---- (b) atomic save + 8KB guard ---------------------------------------
    def test_oversize_save_is_rejected_all_or_nothing(self):
        ctx = self.make_ctx()
        updates = [
            {"name": LEASES_PROP, "obj": {"t": "x" * 9000}},
            {"name": ATTEMPTS_PROP, "obj": {"t": 1}},
        ]
        res = self.try_save_maps(ctx, updates)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "WORKER_STATE_TOO_LARGE")
        st = self.state(ctx)
        self.assertNotIn(LEASES_PROP, st["props"])
        self.assertNotIn(ATTEMPTS_PROP, st["props"])
        self.assertEqual(st["props"][STOP_PROP], "TRUE")
        self.assertNotIn(ATTEMPTS_PROP, st["propertySetLog"])

        # UTF-8 바이트 기준: 문자열 길이는 8192 미만이어도 한글 2900자(8700+ 바이트)는 거부
        ctx = self.make_ctx()
        updates = [
            {"name": LEASES_PROP, "obj": {"t": "가" * 2900}},
            {"name": ATTEMPTS_PROP, "obj": {"t": 2}},
        ]
        self.assertLess(len(json.dumps(updates[0]["obj"], ensure_ascii=False)), 8192)
        res = self.try_save_maps(ctx, updates)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "WORKER_STATE_TOO_LARGE")
        st = self.state(ctx)
        self.assertNotIn(LEASES_PROP, st["props"])
        self.assertNotIn(ATTEMPTS_PROP, st["props"])

        # 기존 값이 있는 상태에서 넘치면 둘 다 그대로 보존된다
        ctx = self.make_ctx(props=_base_props(**{LEASES_PROP: '{"old":1}', ATTEMPTS_PROP: '{"old":2}'}))
        res = self.try_save_maps(ctx, [
            {"name": LEASES_PROP, "obj": {"t": "x" * 9000}},
            {"name": ATTEMPTS_PROP, "obj": {"new": 2}},
        ])
        self.assertEqual(res["code"], "WORKER_STATE_TOO_LARGE")
        st = self.state(ctx)
        self.assertEqual(st["props"][LEASES_PROP], '{"old":1}')
        self.assertEqual(st["props"][ATTEMPTS_PROP], '{"old":2}')
        self.assertEqual(st["props"][STOP_PROP], "TRUE")

    def test_save_maps_within_limit_succeeds_and_roundtrips(self):
        ctx = self.make_ctx()
        updates = [
            {"name": LEASES_PROP, "obj": {"T-001": {"lease_id": "wl_test", "attempt": 1}}},
            {"name": ATTEMPTS_PROP, "obj": {"T-001": 1}},
        ]
        res = self.try_save_maps(ctx, updates)
        self.assertTrue(res["ok"])
        st = self.state(ctx)
        self.assertEqual(json.loads(st["props"][LEASES_PROP]), updates[0]["obj"])
        self.assertEqual(json.loads(st["props"][ATTEMPTS_PROP]), updates[1]["obj"])
        self.assertEqual(st["props"][STOP_PROP], "FALSE")

        # 경계 직전(8192바이트 이하)은 통과, 1바이트라도 넘으면 거부
        base = json.dumps({"t": ""}, separators=(",", ":"))  # {"t":""} = 8 chars + 1 byte
        exact = "a" * (8192 - 8)
        self.assertEqual(len(('{"t":"' + exact + '"}').encode("utf-8")), 8192)
        res = self.try_save_maps(ctx, [{"name": LEASES_PROP, "obj": {"t": exact}}])
        self.assertTrue(res["ok"])
        self.assertEqual(self.state(ctx)["props"][STOP_PROP], "FALSE")
        over = "a" * (8192 - 8 + 1)
        self.assertEqual(len(('{"t":"' + over + '"}').encode("utf-8")), 8193)
        res = self.try_save_maps(ctx, [{"name": LEASES_PROP, "obj": {"t": over}}])
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "WORKER_STATE_TOO_LARGE")
        # 거부 후에도 직전 정상 값은 그대로
        self.assertEqual(json.loads(self.state(ctx)["props"][LEASES_PROP]), {"t": exact})

    def test_save_maps_rolls_back_on_mid_write_failure(self):
        ctx = self.make_ctx(props=_base_props(**{LEASES_PROP: '{"old":1}', ATTEMPTS_PROP: '{"old":2}'}))
        self.control(ctx, setPropertyFailKey=ATTEMPTS_PROP)
        res = self.try_save_maps(ctx, [
            {"name": LEASES_PROP, "obj": {"new": 1}},
            {"name": ATTEMPTS_PROP, "obj": {"new": 2}},
        ])
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "WORKER_STATE_SAVE_FAILED")
        st = self.state(ctx)
        self.assertEqual(st["props"][LEASES_PROP], '{"old":1}')
        self.assertEqual(st["props"][ATTEMPTS_PROP], '{"old":2}')
        self.assertEqual(st["props"][STOP_PROP], "TRUE")
        self.assertIn("WORKER_STATE_SAVE_FAILED", "\n".join(st["logs"]))

        # 이전 값이 없던 경우 롤백은 속성 삭제
        ctx = self.make_ctx()
        self.control(ctx, setPropertyFailKey=ATTEMPTS_PROP)
        res = self.try_save_maps(ctx, [
            {"name": LEASES_PROP, "obj": {"new": 1}},
            {"name": ATTEMPTS_PROP, "obj": {"new": 2}},
        ])
        self.assertEqual(res["code"], "WORKER_STATE_SAVE_FAILED")
        st = self.state(ctx)
        self.assertNotIn(LEASES_PROP, st["props"])
        self.assertNotIn(ATTEMPTS_PROP, st["props"])
        self.assertEqual(st["props"][STOP_PROP], "TRUE")

    def test_save_maps_detects_silent_truncation_via_readback(self):
        ctx = self.make_ctx(props=_base_props(**{LEASES_PROP: '{"old":1}', ATTEMPTS_PROP: '{"old":2}'}))
        self.control(ctx, truncatePropertyKey=LEASES_PROP, truncatePropertyLength=4)
        res = self.try_save_maps(ctx, [
            {"name": LEASES_PROP, "obj": {"new": 1}},
            {"name": ATTEMPTS_PROP, "obj": {"new": 2}},
        ])
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "WORKER_STATE_SAVE_FAILED")
        st = self.state(ctx)
        self.assertEqual(st["props"][LEASES_PROP], '{"old":1}')
        self.assertEqual(st["props"][ATTEMPTS_PROP], '{"old":2}')
        self.assertEqual(st["props"][STOP_PROP], "TRUE")

    # ---- (c) write budget inside lock + fail-closed ------------------------
    def test_write_budget_cache_access_happens_inside_script_lock(self):
        ctx = self.make_ctx()
        res = json.loads(ctx.eval("__tryMutate()"))
        self.assertTrue(res["ok"])
        st = self.state(ctx)
        self.assertGreaterEqual(st["lockCalls"], 1)
        self.assertFalse(st["lockHeld"])
        budget_calls = [c for c in st["cacheCalls"] if c["key"] == "LAB_WRITE_COUNT"]
        self.assertGreaterEqual(len(budget_calls), 2)  # get + put
        self.assertEqual([c["op"] for c in budget_calls[:2]], ["get", "put"])
        self.assertTrue(all(c["whileLocked"] for c in budget_calls), budget_calls)
        self.assertEqual(st["cache"]["LAB_WRITE_COUNT"], "1")

        # HTTP append 경로도 잠금 안에서 예산을 올린다
        ctx = self.make_ctx()
        res = self.post(ctx, {
            "api_key": SHARED_KEY, "action": "append", "sheet": "MESSAGES",
            "data": {"sender_id": "user", "target_id": "all", "content": "synthetic p2 budget check", "msg_type": "USER"},
        })
        self.assertTrue(res["ok"], res)
        st = self.state(ctx)
        budget_calls = [c for c in st["cacheCalls"] if c["key"] == "LAB_WRITE_COUNT"]
        self.assertTrue(budget_calls)
        self.assertTrue(all(c["whileLocked"] for c in budget_calls), budget_calls)

    def test_write_budget_rate_limited_at_20_per_minute(self):
        ctx = self.make_ctx()
        for i in range(20):
            res = json.loads(ctx.eval("__tryMutate()"))
            self.assertTrue(res["ok"], f"call {i + 1}: {res}")
        over = json.loads(ctx.eval("__tryMutate()"))
        self.assertFalse(over["ok"])
        self.assertEqual(over["code"], "RATE_LIMITED")
        st = self.state(ctx)
        self.assertEqual(st["cache"]["LAB_WRITE_COUNT"], "20")
        self.assertFalse(st["lockHeld"])

    def test_write_budget_cache_failure_is_fail_closed(self):
        for flag in ("cacheDownGet", "cacheDownPut", "cacheDownFactory"):
            ctx = self.make_ctx()
            self.control(ctx, **{flag: True})
            res = json.loads(ctx.eval("__tryMutate()"))
            self.assertFalse(res["ok"], flag)
            self.assertEqual(res["code"], "WRITE_BUDGET_UNAVAILABLE", flag)
            self.assertTrue(res["retryable"], flag)
            st = self.state(ctx)
            self.assertFalse(st["lockHeld"], flag)

        # 손상된 카운터도 fail-closed
        ctx = self.make_ctx()
        self.control(ctx, cache={"LAB_WRITE_COUNT": "not-a-number"})
        res = json.loads(ctx.eval("__tryMutate()"))
        self.assertEqual(res["code"], "WRITE_BUDGET_UNAVAILABLE")

        # HTTP 쓰기: 캐시 put 장애 시에도 쓰기가 거부되고 시트가 바뀌지 않는다
        # (get 장애는 인증 가드에서 먼저 AUTH_GUARD_UNAVAILABLE 로 fail-closed 된다)
        ctx = self.make_ctx()
        self.control(ctx, cacheDownPut=True)
        res = self.post(ctx, {
            "api_key": SHARED_KEY, "action": "append", "sheet": "MESSAGES",
            "data": {"sender_id": "user", "target_id": "all", "content": "should not be written", "msg_type": "USER"},
        })
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "WRITE_BUDGET_UNAVAILABLE")
        self.assertEqual(len(self.state(ctx)["sheets"]["MESSAGES"]), 1)

        # CacheService 전체 장애(get)는 인증 가드에서 AUTH_GUARD_UNAVAILABLE 로 먼저 차단
        ctx = self.make_ctx()
        self.control(ctx, cacheDownGet=True)
        res = self.post(ctx, {
            "api_key": SHARED_KEY, "action": "append", "sheet": "MESSAGES",
            "data": {"sender_id": "user", "target_id": "all", "content": "should not be written", "msg_type": "USER"},
        })
        self.assertEqual(res["code"], "AUTH_GUARD_UNAVAILABLE")
        self.assertEqual(len(self.state(ctx)["sheets"]["MESSAGES"]), 1)

    # ---- (d) auth rate limit + audit logs ----------------------------------
    def _audit_lines(self, st: dict) -> list:
        return [line for line in st["logs"] if line.startswith("AUTH_AUDIT ")]

    def test_auth_audit_logs_key_type_only_and_never_key_values(self):
        ctx = self.make_ctx()
        res = self.info(ctx)
        self.assertTrue(res["ok"])
        self.assertEqual(res["version"], "1.4.2")
        st = self.state(ctx)
        audits = self._audit_lines(st)
        self.assertTrue(any('"outcome":"success"' in a and '"key_type":"shared"' in a for a in audits), audits)
        logs_blob = "\n".join(st["logs"])
        for secret in (SHARED_KEY, CHATGPT_KEY, PICKLE_KEY, ENQUEUE_KEY):
            self.assertNotIn(secret, logs_blob)

        self.assertTrue(self.info(ctx, api_key=CHATGPT_KEY)["ok"])
        self.assertTrue(self.info(ctx, api_key=ENQUEUE_KEY)["ok"])
        audits = self._audit_lines(self.state(ctx))
        self.assertTrue(any('"key_type":"ai"' in a and '"outcome":"success"' in a for a in audits))
        self.assertTrue(any('"key_type":"enqueue"' in a and '"outcome":"success"' in a for a in audits))

        wrong = "wrong_key_attempt_value_0001"
        res = self.info(ctx, api_key=wrong)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "UNAUTHORIZED")
        st = self.state(ctx)
        audits = self._audit_lines(st)
        self.assertTrue(any('"outcome":"failure"' in a and '"key_type":"api_key"' in a and '"reason":"UNAUTHORIZED"' in a for a in audits))
        self.assertNotIn(wrong, "\n".join(st["logs"]))
        for secret in (SHARED_KEY, CHATGPT_KEY, PICKLE_KEY, ENQUEUE_KEY):
            self.assertNotIn(secret, "\n".join(st["logs"]))

        res = self.post(ctx, {"action": "info"})
        self.assertEqual(res["code"], "UNAUTHORIZED")
        audits = self._audit_lines(self.state(ctx))
        self.assertTrue(any('"reason":"UNAUTHORIZED_MISSING"' in a for a in audits))

        # 작업자 토큰 성공 로그 — 토큰 원문·해시 모두 남지 않는다
        ctx = self.make_ctx()
        leased = self.lease(ctx)
        self.assertTrue(leased["ok"], leased)
        st = self.state(ctx)
        audits = self._audit_lines(st)
        self.assertTrue(any('"outcome":"success"' in a and '"key_type":"worker_token"' in a for a in audits), audits)
        blob = "\n".join(st["logs"])
        self.assertNotIn(WORKER_TOKEN, blob)
        token_hash = hashlib.sha256(WORKER_TOKEN.encode("utf-8")).hexdigest()
        self.assertNotIn(token_hash, blob)

    def test_auth_rate_limit_after_ten_failures_api_and_worker_separate(self):
        ctx = self.make_ctx()
        wrong = "wrong_key_attempt_value_0001"
        for i in range(10):
            res = self.info(ctx, api_key=wrong)
            self.assertEqual(res["code"], "UNAUTHORIZED", f"attempt {i + 1}")
        st = self.state(ctx)
        self.assertEqual(json.loads(st["cache"]["LAB_AUTH_FAIL_API"])["count"], 10)

        blocked = self.info(ctx, api_key=SHARED_KEY)
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["code"], "AUTH_RATE_LIMITED")
        self.assertTrue(blocked["retryable"])
        self.assertGreaterEqual(blocked["retry_after_seconds"], 1)
        self.assertLessEqual(blocked["retry_after_seconds"], 600)
        self.assertTrue(any('"outcome":"blocked"' in a and 'AUTH_RATE_LIMITED' in a for a in self._audit_lines(self.state(ctx))))
        # 차단 중에는 잘못된 키도 UNAUTHORIZED 로 비교하지 않는다
        self.assertEqual(self.info(ctx, api_key=wrong)["code"], "AUTH_RATE_LIMITED")
        # API 키 차단은 작업자 토큰 인증을 막지 않는다 (종류별 카운터 분리)
        leased = self.lease(ctx)
        self.assertTrue(leased["ok"], leased)

        # 작업자 토큰 실패 10회 → 11번째 정상 토큰도 차단
        ctx = self.make_ctx()
        for i in range(10):
            res = self.lease(ctx, token=WRONG_WORKER_TOKEN)
            self.assertEqual(res["code"], "WORKER_TOKEN_INVALID", f"attempt {i + 1}")
        st_blocked = self.lease(ctx, token=WORKER_TOKEN)
        self.assertFalse(st_blocked["ok"])
        self.assertEqual(st_blocked["code"], "AUTH_RATE_LIMITED")
        # 작업자 차단은 API 키 인증을 막지 않는다
        self.assertTrue(self.info(ctx)["ok"])

        # CacheService 장애 시 인증 가드 fail-closed
        ctx = self.make_ctx()
        self.control(ctx, cacheDownGet=True)
        res = self.info(ctx)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "AUTH_GUARD_UNAVAILABLE")
        self.assertTrue(res["retryable"])
        res = self.lease(ctx)
        self.assertEqual(res["code"], "AUTH_GUARD_UNAVAILABLE")

    def test_auth_guard_window_expiry_and_no_reset_on_success(self):
        ctx = self.make_ctx()
        now_ms = int(ctx.eval("Date.now()"))
        # 10분 창이 지난 실패 카운터는 차단하지 않는다
        expired = json.dumps({"count": 10, "first_at_ms": now_ms - 601_000})
        self.control(ctx, cache={"LAB_AUTH_FAIL_API": expired})
        self.assertTrue(self.info(ctx)["ok"])

        # 창 안(now 기준 10회)이면 차단
        active = json.dumps({"count": 10, "first_at_ms": now_ms - 1_000})
        self.control(ctx, cache={"LAB_AUTH_FAIL_API": active})
        blocked = self.info(ctx)
        self.assertEqual(blocked["code"], "AUTH_RATE_LIMITED")
        self.assertGreaterEqual(blocked["retry_after_seconds"], 599)
        self.assertLessEqual(blocked["retry_after_seconds"], 600)

        # 성공은 실패 카운터를 지우지 않는다: 실패 5 → 성공 1 → 실패 5 → 다음은 차단
        ctx = self.make_ctx()
        wrong = "wrong_key_attempt_value_0001"
        for _ in range(5):
            self.assertEqual(self.info(ctx, api_key=wrong)["code"], "UNAUTHORIZED")
        self.assertTrue(self.info(ctx)["ok"])
        for _ in range(5):
            self.assertEqual(self.info(ctx, api_key=wrong)["code"], "UNAUTHORIZED")
        self.assertEqual(self.info(ctx)["code"], "AUTH_RATE_LIMITED")

    def test_get_remains_public_status_without_auth_or_cache(self):
        ctx = self.make_ctx()
        out = json.loads(ctx.eval("__callGet({})"))
        self.assertTrue(out["ok"])
        self.assertEqual(out["service"], "ai-lab-worker-bridge")
        st = self.state(ctx)
        self.assertEqual(st["cacheCalls"], [])
        self.assertEqual(st["lockCalls"], 0)


if __name__ == "__main__":
    unittest.main()
