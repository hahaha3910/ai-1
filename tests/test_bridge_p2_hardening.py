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
        # 빈 속성(미초기화)만 빈 맵 — 파싱 실패 경로에서 {} 로 대체하는 반환이 없고, 맵은 프로토타입 없는 객체다(F-03)
        self.assertNotIn("return {};", body)
        self.assertIn("Object.create(null)", body)
        self.assertIn("toNullProtoMap_(obj)", body)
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


class BridgeP2FixStaticTests(unittest.TestCase):
    """PKL3-RP-073 (F-01/F-02/F-03) + PKL2-RP-049 P3 보강 정적 검사 (항상 실행)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.code = CODE.read_text(encoding="utf-8")
        cls.readme = README.read_text(encoding="utf-8")
        cls.changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

    # ---- F-01: 원장 맵 바이트 예산 자동 정리 ----
    def test_ledger_maps_trim_to_byte_budget_before_8kb_guard(self):
        self.assertRegex(self.code, r"MAX_STATE_PROP_TRIM_BYTES:\s*7200")
        self.assertRegex(self.code, r"MAX_LEDGER_ENTRY_BYTES:\s*6144")
        self.assertRegex(self.code, r"MAX_CHECKPOINT_BYTES:\s*4096")
        meta = _fn_body(self.code, "workerLedgerTrimMeta_")
        self.assertIn("CONFIG.WORKER.DONE_PROP", meta)
        self.assertIn("CONFIG.WORKER.HANDOFFS_PROP", meta)
        self.assertIn("CONFIG.WORKER.CHECKPOINTS_PROP", meta)
        self.assertNotIn("LEASES_PROP", meta)
        self.assertNotIn("ATTEMPTS_PROP", meta)
        trim = _fn_body(self.code, "trimWorkerLedgerMap_")
        self.assertIn("MAX_STATE_PROP_TRIM_BYTES", trim)
        self.assertIn("keys.length > 1", trim)  # 마지막 1건은 지우지 않는다(fail-closed)
        self.assertIn("utf8ByteLength_", trim)
        self.assertIn("WORKER_STATE_TRIMMED", trim)
        save = _fn_body(self.code, "saveWorkerPropMaps_")
        self.assertIn("serializeWorkerState_(name, trimWorkerLedgerMap_(name, list[i].obj))", save)
        self.assertLess(save.index("trimWorkerLedgerMap_"), save.index("props.setProperty"))
        self.assertIn("WORKER_STATE_TOO_LARGE", _fn_body(self.code, "serializeWorkerState_"))

    # ---- F-02: 입력 단계 UTF-8 바이트 상한 ----
    def test_checkpoint_and_handoff_size_checked_at_input(self):
        chk = _fn_body(self.code, "workerCheckpoint_")
        self.assertNotIn("16000", chk)
        self.assertIn("assertCheckpointSize_(checkpoint, 'checkpoint')", chk)
        self.assertIn("assertLedgerEntrySize_(record, 'checkpoint')", chk)
        ho = _fn_body(self.code, "workerHandoff_")
        self.assertIn("assertCheckpointSize_(checkpoint, 'checkpoint')", ho)
        self.assertIn("assertLedgerEntrySize_(record, 'handoff')", ho)
        # 크기 검사가 시트 갱신·상태 저장보다 먼저다
        self.assertLess(ho.index("assertLedgerEntrySize_"), ho.index("setValue('OPEN')"))
        acs = _fn_body(self.code, "assertCheckpointSize_")
        self.assertIn("MAX_CHECKPOINT_BYTES", acs)
        self.assertIn("'FIELD_TOO_LONG'", acs)
        als = _fn_body(self.code, "assertLedgerEntrySize_")
        self.assertIn("MAX_LEDGER_ENTRY_BYTES", als)
        self.assertIn("'FIELD_TOO_LONG'", als)

    # ---- F-03: 프로토타입 키 안전 ----
    def test_prototype_keys_are_not_resolved_from_object_prototype(self):
        self.assertIn("function ownGet_(obj, key, fallback)", self.code)
        self.assertIn("ownGet_(WORKER_ROUTES, action, null)", self.code)
        pm = _fn_body(self.code, "workerPropMap_")
        self.assertIn("Object.create(null)", pm)
        self.assertIn("toNullProtoMap_(obj)", pm)
        lease = _fn_body(self.code, "workerLeaseTasks_")
        self.assertIn("const rowById = Object.create(null);", lease)
        self.assertIn("ownGet_(CONFIG.TASK_TRANSITIONS", self.code)
        self.assertIn("ownGet_(CONFIG.DEBATE_TRANSITIONS", self.code)

    # ---- P3-05: retry_after_seconds 1~600 클램프 ----
    def test_retry_after_is_clamped_to_window(self):
        check = _fn_body(self.code, "authGuardCheck_")
        self.assertRegex(check, r"Math\.min\(CONFIG\.AUTH_GUARD\.WINDOW_SECONDS,\s*Math\.max\(1,")
        rec = _fn_body(self.code, "authGuardRecordFailure_")
        self.assertRegex(rec, r"ttl = Math\.min\(CONFIG\.AUTH_GUARD\.WINDOW_SECONDS,\s*Math\.max\(1,")

    # ---- P3-02 / P3-04 / P3-08: 문서 ----
    def test_readme_and_changelog_fixes(self):
        self.assertIn("WORKER_STATE_UNSERIALIZABLE", self.readme)
        self.assertIn("FIELD_TOO_LONG", self.readme)
        self.assertIn("MAX_STATE_PROP_TRIM_BYTES", self.readme)
        self.assertIn("cache.put", self.readme)
        self.assertNotIn("정적 5 + quickjs 모의 실행 16", self.changelog)
        self.assertIn("정적 6 + 런타임 15", self.changelog)


class BridgeP2F07E30StaticTests(unittest.TestCase):
    """PKL3-RP-074 F-07 + PKL2-RP-050 E-30(PKL3-RP-074 X-14) 보강 정적 검사 (항상 실행)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.code = CODE.read_text(encoding="utf-8")
        cls.docs = (REPO_ROOT / "docs" / "BRIDGE_P2_HARDENING_1221.md").read_text(encoding="utf-8")
        cls.changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

    # ---- F-07: 원장 맵 순환 참조도 serializeWorkerState_ 와 같은 fail-closed ----
    def test_ledger_trim_unserializable_is_fail_closed_like_serialize_state(self):
        helper = _fn_body(self.code, "workerStateUnserializable_")
        self.assertIn("CONFIG.PROPS.WORKER_STOP, 'TRUE'", helper)
        self.assertIn("AppError('WORKER_STATE_UNSERIALIZABLE'", helper)
        self.assertIn("WORKER_STATE_UNSERIALIZABLE prop=", helper)
        ser = _fn_body(self.code, "serializeWorkerState_")
        self.assertIn("workerStateUnserializable_(propName", ser)
        trim = _fn_body(self.code, "trimWorkerLedgerMap_")
        self.assertIn("workerStateUnserializable_(propName", trim)
        # 원장 맵 직렬화도 try 안에서만 수행한다 (순환 참조 TypeError 가 try 밖으로 새지 않는다)
        self.assertLess(trim.index("try {"), trim.index("JSON.stringify(obj)"))
        self.assertLess(trim.index("catch (e)"), trim.index("workerStateUnserializable_(propName"))

    # ---- E-30 / X-14: CHECKPOINTS 엔트리 수 상한 트림도 seq 오름차순 ----
    def test_checkpoints_count_cap_is_trimmed_by_seq_order_before_object_keys(self):
        trim = _fn_body(self.code, "trimWorkerLedgerMap_")
        self.assertLess(trim.index("meta.bySeq"), trim.index("keys.length > meta.maxEntries"))
        self.assertLess(trim.index(".sort("), trim.index("keys.length > meta.maxEntries"))
        chk = _fn_body(self.code, "workerCheckpoint_")
        self.assertIn("trimWorkerLedgerMap_(CONFIG.WORKER.CHECKPOINTS_PROP, checkpoints)", chk)
        self.assertNotIn("Object.keys(checkpoints)", chk)

    def test_docs_and_changelog_record_f07_e30(self):
        for marker in ("F-07", "E-30", "X-14"):
            self.assertIn(marker, self.docs, marker)
        self.assertIn("## 0.7.12", self.changelog)
        self.assertIn("F-07", self.changelog)
        self.assertIn("E-30", self.changelog)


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


def _many_task_sheets(ids) -> dict:
    rows = [list(TASK_HEADERS)]
    for tid in ids:
        rows.append([
            tid, "2026-12-21 10:00", "User", "pickle-1", "R-001", "status_check",
            '{"instruction": "synthetic check"}', "MEDIUM", "OPEN", "", "", "", "win-pc-01",
        ])
    return {"TASK": rows, "MESSAGES": [list(MESSAGES_HEADERS)]}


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

    # ---- F-01 (PKL3-RP-073 P2): 45~65건 연속 완료에도 8KB 가드로 큐가 멈추지 않는다 ------
    def test_done_ledger_trimmed_by_byte_budget_across_65_completions(self):
        ctx = self.make_ctx(sheets=_many_task_sheets([f"T-{i:03d}" for i in range(1, 66)]))
        max_done_bytes = 0
        last_task = None
        for i in range(1, 66):
            if (i - 1) % 5 == 0:
                self.control(ctx, cache={})  # 테스트용: 분당 쓰기 예산 카운터 초기화
            leased = self.lease(ctx)
            self.assertTrue(leased["ok"], leased)
            self.assertFalse(leased["stop"], leased)
            self.assertEqual(len(leased["tasks"]), 1, f"completion {i}")
            task = leased["tasks"][0]
            self.assertEqual(task["task_id"], f"T-{i:03d}")
            done = self.post(ctx, {
                "action": "results", "worker_token": WORKER_TOKEN, "task_id": task["task_id"],
                "lease_id": task["lease_id"], "fencing_token": str(task["fencing_token"]),
                "status": "OK", "result": {"ok": True},
            })
            self.assertTrue(done["ok"], done)
            self.assertEqual(done["status"], "DONE", done)
            st = self.state(ctx)
            self.assertEqual(st["props"][STOP_PROP], "FALSE", f"stopped after completion {i}")
            raw = st["props"][DONE_PROP]
            bytes_used = len(raw.encode("utf-8"))
            max_done_bytes = max(max_done_bytes, bytes_used)
            self.assertLessEqual(bytes_used, 8192, f"completion {i}")
            self.assertLessEqual(len(json.loads(raw)), 60, f"completion {i}")
            last_task = task
        self.assertLessEqual(max_done_bytes, 7200)
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "FALSE")
        done_map = json.loads(st["props"][DONE_PROP])
        task_ids = {v["task_id"] for v in done_map.values()}
        self.assertIn("T-065", task_ids)
        self.assertNotIn("T-001", task_ids)  # 오래된 엔트리부터 정리
        self.assertGreaterEqual(len(done_map), 25)
        self.assertIn("WORKER_STATE_TRIMMED", "\n".join(st["logs"]))
        # 정리 후에도 최근 완료는 DUPLICATE 멱등 응답이 유지된다
        dup = self.post(ctx, {
            "action": "results", "worker_token": WORKER_TOKEN, "task_id": last_task["task_id"],
            "lease_id": last_task["lease_id"], "fencing_token": str(last_task["fencing_token"]),
            "status": "OK", "result": {"ok": True},
        })
        self.assertTrue(dup["ok"], dup)
        self.assertEqual(dup["status"], "DUPLICATE", dup)
        statuses = [r[TASK_HEADERS.index("status")] for r in self.state(ctx)["sheets"]["TASK"][1:]]
        self.assertEqual(statuses, ["DONE"] * 65)

    def test_oversized_ledger_entries_and_untrimmable_maps_still_fail_closed(self):
        # 단일 DONE 엔트리 자체가 8KB 를 넘으면 트림하지 않고 기존처럼 TOO_LARGE + STOP
        ctx = self.make_ctx()
        res = self.try_save_maps(ctx, [{"name": DONE_PROP, "obj": {"task-x": {"x": "a" * 9000}}}])
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "WORKER_STATE_TOO_LARGE")
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "TRUE")
        self.assertNotIn(DONE_PROP, st["props"])

        # LEASES·ATTEMPTS 처럼 트림 불가한 맵은 여러 엔트리여도 정리하지 않고 fail-closed
        ctx = self.make_ctx()
        big_leases = {f"T-{i:03d}": {"lease_id": "wl_x", "pad": "p" * 300} for i in range(40)}
        self.assertGreater(len(json.dumps(big_leases)), 8192)
        res = self.try_save_maps(ctx, [{"name": LEASES_PROP, "obj": big_leases}])
        self.assertEqual(res["code"], "WORKER_STATE_TOO_LARGE")
        self.assertEqual(self.state(ctx)["props"][STOP_PROP], "TRUE")

        # CHECKPOINTS 원장은 20건×600B(약 13KB)여도 예산 안으로 정리되어 저장된다
        ctx = self.make_ctx()
        cps = {f"T-{i:03d}": {"seq": i + 1, "at": "2026-12-21 10:00", "data": {"pad": "x" * 600}} for i in range(20)}
        self.assertGreater(len(json.dumps(cps).encode("utf-8")), 8192)
        res = self.try_save_maps(ctx, [{"name": CHECKPOINTS_PROP, "obj": cps}])
        self.assertTrue(res["ok"], res)
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "FALSE")
        raw = st["props"][CHECKPOINTS_PROP]
        self.assertLessEqual(len(raw.encode("utf-8")), 7200)
        saved = json.loads(raw)
        self.assertIn("T-019", saved)  # 최신(seq 20) 유지
        self.assertNotIn("T-000", saved)  # 오래된 것부터 정리

        # CHECKPOINTS 정리는 삽입 순서가 아니라 seq 기준 오래된 것부터 지운다
        ctx = self.make_ctx()
        cps = {f"T-{i:03d}": {"seq": 100 - i, "at": "2026-12-21 10:00", "data": {"pad": "x" * 600}} for i in range(20)}
        res = self.try_save_maps(ctx, [{"name": CHECKPOINTS_PROP, "obj": cps}])
        self.assertTrue(res["ok"], res)
        saved = json.loads(self.state(ctx)["props"][CHECKPOINTS_PROP])
        self.assertIn("T-000", saved)  # seq 100 (가장 최근)
        self.assertNotIn("T-019", saved)  # seq 81 (가장 오래됨)

    # ---- F-02 (PKL3-RP-073 P3): 입력 단계 UTF-8 바이트 상한으로 사전 거부(STOP 없음) ----
    def test_checkpoint_and_handoff_input_limits_reject_without_stop(self):
        ctx = self.make_ctx(sheets=_many_task_sheets(["T-001", "T-002"]))
        leased = self.lease(ctx)
        task = leased["tasks"][0]
        base = {
            "worker_token": WORKER_TOKEN, "task_id": "T-001",
            "lease_id": task["lease_id"], "fencing_token": str(task["fencing_token"]),
        }
        for bad in ({"big": "x" * 9000}, {"kor": "가" * 1400}):  # 9,000자 / 4,200바이트(문자 수는 4,096 미만)
            res = self.post(ctx, dict(base, action="checkpoint", checkpoint=bad))
            self.assertFalse(res["ok"], res)
            self.assertEqual(res["code"], "FIELD_TOO_LONG", res)
            st = self.state(ctx)
            self.assertEqual(st["props"][STOP_PROP], "FALSE")
            self.assertNotIn(CHECKPOINTS_PROP, st["props"])
            self.assertIn("T-001", json.loads(st["props"][LEASES_PROP]))

        # 정상 크기(약 4KB) 체크포인트는 저장된다
        res = self.post(ctx, dict(base, action="checkpoint", checkpoint={"pad": "x" * 4000}))
        self.assertTrue(res["ok"], res)
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "FALSE")
        self.assertIn("T-001", json.loads(st["props"][CHECKPOINTS_PROP]))

        # T-001 완료 후 T-002 의 4KB 체크포인트가 누적돼도(합계 8KB 초과) 오래된 것 정리로 정상 저장된다
        res = self.post(ctx, dict(base, action="results", status="OK", result={"ok": True}))
        self.assertTrue(res["ok"], res)
        leased2 = self.lease(ctx)
        task2 = leased2["tasks"][0]
        self.assertEqual(task2["task_id"], "T-002")
        res = self.post(ctx, {
            "action": "checkpoint", "worker_token": WORKER_TOKEN, "task_id": "T-002",
            "lease_id": task2["lease_id"], "fencing_token": str(task2["fencing_token"]),
            "checkpoint": {"pad": "x" * 4000},
        })
        self.assertTrue(res["ok"], res)
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "FALSE")
        raw = st["props"][CHECKPOINTS_PROP]
        self.assertLessEqual(len(raw.encode("utf-8")), 7200)
        cps = json.loads(raw)
        self.assertIn("T-002", cps)
        self.assertNotIn("T-001", cps)

        # handoff: 9,000자 체크포인트는 FIELD_TOO_LONG, 시트·상태·lease 무변경 + STOP=FALSE
        res = self.post(ctx, {
            "action": "handoff", "worker_token": WORKER_TOKEN, "task_id": "T-002",
            "lease_id": task2["lease_id"], "fencing_token": str(task2["fencing_token"]),
            "to_worker_id": "win-pc-01", "reason": "synthetic handoff", "checkpoint": {"big": "x" * 9000},
        })
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["code"], "FIELD_TOO_LONG", res)
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "FALSE")
        self.assertNotIn(HANDOFFS_PROP, st["props"])
        self.assertIn("T-002", json.loads(st["props"][LEASES_PROP]))
        self.assertEqual(st["sheets"]["TASK"][2][TASK_HEADERS.index("status")], "IN_PROGRESS")

        # handoff 엔트리 전체가 상한(6,144B)을 넘는 경우도 시트 갱신 전에 거부
        res = self.post(ctx, {
            "action": "handoff", "worker_token": WORKER_TOKEN, "task_id": "T-002",
            "lease_id": task2["lease_id"], "fencing_token": str(task2["fencing_token"]),
            "to_worker_id": "w" * 7000, "reason": "too big", "checkpoint": {},
        })
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["code"], "FIELD_TOO_LONG", res)
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "FALSE")
        self.assertEqual(st["sheets"]["TASK"][2][TASK_HEADERS.index("status")], "IN_PROGRESS")
        self.assertNotIn(HANDOFFS_PROP, st["props"])

        # 정상 handoff 는 성공
        res = self.post(ctx, {
            "action": "handoff", "worker_token": WORKER_TOKEN, "task_id": "T-002",
            "lease_id": task2["lease_id"], "fencing_token": str(task2["fencing_token"]),
            "to_worker_id": "win-pc-01", "reason": "synthetic handoff", "checkpoint": {"pad": "x" * 3500},
        })
        self.assertTrue(res["ok"], res)
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "FALSE")
        self.assertIn("T-002", st["props"][HANDOFFS_PROP])
        self.assertEqual(st["sheets"]["TASK"][2][TASK_HEADERS.index("status")], "OPEN")

    # ---- F-03 (PKL3-RP-073 P3): 프로토타입 키 조회로 INTERNAL_ERROR 가 나지 않는다 ----
    def test_prototype_keys_in_state_maps_and_action_are_safe(self):
        ctx = self.make_ctx()
        for act in ("constructor", "__proto__", "toString", "hasOwnProperty"):
            res = self.post(ctx, {"api_key": SHARED_KEY, "action": act})
            self.assertFalse(res["ok"], act)
            self.assertEqual(res["code"], "UNKNOWN_ACTION", (act, res))

        expired = {
            "__proto__": {"lease_id": "wl_expired_a", "worker_id": "win-pc-01", "agent_id": "pickle-1",
                          "fencing_token": 1, "acquired_at_ms": 1, "expires_at_ms": 1,
                          "attempt": 1, "dedup_key": "task-expired-a", "seq": 0},
            "constructor": {"lease_id": "wl_expired_b", "worker_id": "win-pc-01", "agent_id": "pickle-1",
                            "fencing_token": 2, "acquired_at_ms": 1, "expires_at_ms": 1,
                            "attempt": 1, "dedup_key": "task-expired-b", "seq": 0},
            "toString": {"lease_id": "wl_expired_c", "worker_id": "win-pc-01", "agent_id": "pickle-1",
                         "fencing_token": 3, "acquired_at_ms": 1, "expires_at_ms": 1,
                         "attempt": 1, "dedup_key": "task-expired-c", "seq": 0},
        }
        proto_ids = ["constructor", "__proto__", "toString"]
        ctx = self.make_ctx(
            props=_base_props(**{LEASES_PROP: json.dumps(expired), ATTEMPTS_PROP: json.dumps({"constructor": 1})}),
            sheets=_many_task_sheets(proto_ids),
        )
        for tid in proto_ids:
            leased = self.lease(ctx)
            self.assertTrue(leased["ok"], leased)
            self.assertFalse(leased.get("stop", False), leased)
            self.assertEqual(len(leased["tasks"]), 1, (tid, leased))
            task = leased["tasks"][0]
            self.assertEqual(task["task_id"], tid)
            if tid == "toString":
                ck = self.post(ctx, {
                    "action": "checkpoint", "worker_token": WORKER_TOKEN, "task_id": tid,
                    "lease_id": task["lease_id"], "fencing_token": str(task["fencing_token"]),
                    "checkpoint": {"progress": 1},
                })
                self.assertTrue(ck["ok"], ck)
                self.assertIn("toString", json.loads(self.state(ctx)["props"][CHECKPOINTS_PROP]))
            done = self.post(ctx, {
                "action": "results", "worker_token": WORKER_TOKEN, "task_id": tid,
                "lease_id": task["lease_id"], "fencing_token": str(task["fencing_token"]),
                "status": "OK", "result": {"ok": True},
            })
            self.assertTrue(done["ok"], done)
            self.assertEqual(done["status"], "DONE", done)
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "FALSE")
        self.assertEqual([r[TASK_HEADERS.index("status")] for r in st["sheets"]["TASK"][1:]], ["DONE"] * 3)
        done_map = json.loads(st["props"][DONE_PROP])
        self.assertEqual({v["task_id"] for v in done_map.values()}, set(proto_ids))

        for action in ("handoff/cancel", "handoff/accept"):
            res = self.post(ctx, {"action": action, "worker_token": WORKER_TOKEN, "handoff_id": "constructor"})
            self.assertFalse(res["ok"], res)
            self.assertEqual(res["code"], "WORKER_HANDOFF_NOT_FOUND", (action, res))
            self.assertNotEqual(res["code"], "INTERNAL_ERROR")

        # TASK 상태 전이 맵에서도 프로토타입 키(current status = constructor)를 조회하지 않는다
        sheets2 = _base_sheets()
        sheets2["TASK"][1][TASK_HEADERS.index("status")] = "constructor"
        ctx2 = self.make_ctx(sheets=sheets2)
        res = self.post(ctx2, {
            "api_key": PICKLE_KEY, "action": "update_row", "sheet": "TASK", "id": "T-001",
            "actor_ai": "Pickle", "data": {"status": "OPEN"},
        })
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["code"], "INVALID_TRANSITION", res)

        # "__proto__" 로 action 을 숨겨 프로토타입 체인에서 읽히게 하는 요청은 거부된다(MISSING_ACTION)
        ctx3 = self.make_ctx()
        res = self.post(ctx3, {"api_key": SHARED_KEY, "__proto__": {"action": "info"}})
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["code"], "MISSING_ACTION", res)

    # ---- PKL2-RP-049 P3-05: retry_after_seconds 상한 클램프 ----
    def test_retry_after_seconds_is_clamped_to_window_bounds(self):
        ctx = self.make_ctx()
        now_ms = int(ctx.eval("Date.now()"))
        # 시계 역행(첫 실패 시각이 미래): 계산값 900초 → 600초로 클램프
        ahead = json.dumps({"count": 10, "first_at_ms": now_ms + 300_000})
        self.control(ctx, cache={"LAB_AUTH_FAIL_API": ahead})
        blocked = self.info(ctx)
        self.assertEqual(blocked["code"], "AUTH_RATE_LIMITED")
        self.assertEqual(blocked["retry_after_seconds"], 600)

        # 창 종료 직전: 하한 1초 이상, 상한 600초 이하
        nearly = json.dumps({"count": 10, "first_at_ms": now_ms - 598_000})
        self.control(ctx, cache={"LAB_AUTH_FAIL_API": nearly})
        blocked = self.info(ctx)
        self.assertEqual(blocked["code"], "AUTH_RATE_LIMITED")
        self.assertGreaterEqual(blocked["retry_after_seconds"], 1)
        self.assertLessEqual(blocked["retry_after_seconds"], 600)

        # 실패 기록 TTL 도 600초 상한으로 클램프
        ctx = self.make_ctx()
        now_ms = int(ctx.eval("Date.now()"))
        self.control(ctx, cache={"LAB_AUTH_FAIL_API": json.dumps({"count": 5, "first_at_ms": now_ms + 300_000})})
        res = self.info(ctx, api_key="wrong_key_attempt_value_0001")
        self.assertEqual(res["code"], "UNAUTHORIZED")
        st = self.state(ctx)
        self.assertEqual(st["cacheTtl"]["LAB_AUTH_FAIL_API"], 600)

    # ---- F-07 (PKL3-RP-074 P3): 순환 참조 원장 맵 3종도 WORKER_STATE_UNSERIALIZABLE + STOP fail-closed ----
    def _try_save_circular_checkpoint_map(self, ctx, prop: str) -> dict:
        script = (
            "(function () {"
            "  try {"
            "    var rec = { seq: 1, at: '2026-12-21 10:00', data: { progress: 1 } };"
            "    rec.self = rec;"
            "    var map = {}; map['T-001'] = rec;"
            "    saveWorkerPropMaps_([{ name: " + json.dumps(prop) + ", obj: map }]);"
            "    return JSON.stringify({ ok: true });"
            "  } catch (e) {"
            "    return JSON.stringify({ ok: false, code: e && e.code ? e.code : 'ERR', message: String((e && e.message) || e) });"
            "  }"
            "})()"
        )
        return json.loads(ctx.eval(script))

    def test_circular_ledger_maps_fail_closed_with_unserializable_and_stop(self):
        for prop in (DONE_PROP, HANDOFFS_PROP, CHECKPOINTS_PROP):
            ctx = self.make_ctx(props=_base_props(**{prop: '{"old":1}'}))
            res = self._try_save_circular_checkpoint_map(ctx, prop)
            self.assertFalse(res["ok"], (prop, res))
            self.assertEqual(res["code"], "WORKER_STATE_UNSERIALIZABLE", (prop, res))
            st = self.state(ctx)
            self.assertEqual(st["props"][STOP_PROP], "TRUE", prop)
            self.assertEqual(st["props"][prop], '{"old":1}', prop)  # all-or-nothing: 기존 값 보존
            self.assertIn("WORKER_STATE_UNSERIALIZABLE prop=" + prop, "\n".join(st["logs"]), prop)
            self.assertNotIn(prop, st["propertySetLog"], prop)  # 원장 맵 속성은 쓰이지 않음(STOP만)

        # 순환 참조가 없고 정상인 원장 맵은 그대로 저장된다 (오탐 없음)
        ctx = self.make_ctx()
        res = self.try_save_maps(ctx, [
            {"name": CHECKPOINTS_PROP, "obj": {"T-001": {"seq": 1, "at": "2026-12-21 10:00", "data": {}}}},
        ])
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.state(ctx)["props"][STOP_PROP], "FALSE")

    def test_circular_reference_in_later_map_is_all_or_nothing_with_stop(self):
        ctx = self.make_ctx(props=_base_props(**{DONE_PROP: '{"old":1}', CHECKPOINTS_PROP: '{"old":2}'}))
        script = (
            "(function () {"
            "  try {"
            "    var normal = { 'T-002': { seq: 2, at: '2026-12-21 10:00', data: {} } };"
            "    var rec = { seq: 3, at: '2026-12-21 10:00', data: {} }; rec.self = rec;"
            "    var bad = {}; bad['T-003'] = rec;"
            "    saveWorkerPropMaps_(["
            "      { name: 'LAB_WORKER_DONE', obj: normal },"
            "      { name: 'LAB_WORKER_HANDOFFS', obj: { 'h-1': { seq: 1 } } },"
            "      { name: 'LAB_WORKER_CHECKPOINTS', obj: bad }"
            "    ]);"
            "    return JSON.stringify({ ok: true });"
            "  } catch (e) {"
            "    return JSON.stringify({ ok: false, code: e && e.code ? e.code : 'ERR', message: String((e && e.message) || e) });"
            "  }"
            "})()"
        )
        res = json.loads(ctx.eval(script))
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["code"], "WORKER_STATE_UNSERIALIZABLE", res)
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "TRUE")
        # 앞선 정상 맵도 저장되지 않는다 (all-or-nothing)
        self.assertEqual(st["props"][DONE_PROP], '{"old":1}')
        self.assertEqual(st["props"][CHECKPOINTS_PROP], '{"old":2}')
        self.assertNotIn(HANDOFFS_PROP, st["props"])
        self.assertEqual([k for k in st["propertySetLog"] if k != STOP_PROP], [])
        self.assertIn("WORKER_STATE_UNSERIALIZABLE prop=" + CHECKPOINTS_PROP, "\n".join(st["logs"]))

    # ---- E-30 / X-14 (PKL2-RP-050 · PKL3-RP-074): 정수형 task_id CHECKPOINTS 20건 상한은 seq 순 제거 ----
    def test_checkpoints_count_cap_evicts_oldest_seq_for_integer_task_ids(self):
        # 저장 경로: 정수형 키 1..25 (Object.keys 는 1,2,...,25 순), seq 는 키 1 이 가장 새 것(25)
        cps = {}
        for i in range(1, 26):
            cps[str(i)] = {"seq": 26 - i, "at": "2026-12-21 10:00", "data": {"p": 1}}
        ctx = self.make_ctx()
        res = self.try_save_maps(ctx, [{"name": CHECKPOINTS_PROP, "obj": cps}])
        self.assertTrue(res["ok"], res)
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "FALSE")
        saved = json.loads(st["props"][CHECKPOINTS_PROP])
        self.assertEqual(len(saved), 20)
        self.assertIn("1", saved)       # seq 25 (가장 최근) — Object.keys 첫 키여도 남는다
        self.assertEqual(saved["1"]["seq"], 25)
        self.assertNotIn("25", saved)   # seq 1 (가장 오래됨)
        self.assertNotIn("21", saved)   # seq 5
        self.assertIn("20", saved)      # seq 6
        self.assertEqual(saved["20"]["seq"], 6)

        # 체크포인트 라우트 경로: 기존 정수형 키 2..21 (seq 1..20) 에 새 체크포인트 task_id "1" (seq 21)
        existing = {str(i): {"seq": i - 1, "at": "2026-12-21 10:00", "worker_id": "win-pc-01",
                             "fencing_token": 0, "data": {"p": 1}} for i in range(2, 22)}
        ctx = self.make_ctx(
            props=_base_props(**{CHECKPOINTS_PROP: json.dumps(existing), "LAB_WORKER_CKPT_SEQ": "20"}),
            sheets=_many_task_sheets(["1"]),
        )
        leased = self.lease(ctx)
        self.assertTrue(leased["ok"], leased)
        task = leased["tasks"][0]
        self.assertEqual(task["task_id"], "1")
        ck = self.post(ctx, {
            "action": "checkpoint", "worker_token": WORKER_TOKEN, "task_id": "1",
            "lease_id": task["lease_id"], "fencing_token": str(task["fencing_token"]),
            "checkpoint": {"progress": 1},
        })
        self.assertTrue(ck["ok"], ck)
        st = self.state(ctx)
        self.assertEqual(st["props"][STOP_PROP], "FALSE")
        saved = json.loads(st["props"][CHECKPOINTS_PROP])
        self.assertEqual(len(saved), 20)
        self.assertIn("1", saved)              # 새 체크포인트(seq 21) — Object.keys 첫 키여도 살아남는다
        self.assertEqual(saved["1"]["seq"], 21)
        self.assertNotIn("2", saved)           # seq 1 (가장 오래됨)
        self.assertIn("21", saved)             # seq 20 (두 번째로 최근)


if __name__ == "__main__":
    unittest.main()
