"""STUDIO-MVP-01 단위·회귀 테스트 (stdlib unittest, 오프라인·0원).

실행:
    python3 -m unittest discover -s projects/ai-rd-lab/studio-mvp-01/tests -p "test_*.py" -v
    python3 -m unittest projects.ai-rd-lab...  (경로에 하이픈이 있어 discover 사용 권장)

- Deno가 없는 환경(예: GitHub Actions CI)에서는 JS 실행 테스트를 skip한다(BLOCKED 분리).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TOOLS = PROJECT_ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import studio_check  # noqa: E402
import parity  # noqa: E402


class StaticOfflineBoundaryTests(unittest.TestCase):
    def test_static_offline_checks_pass(self):
        res = studio_check.static_checks()
        self.assertTrue(res["ok"], res["findings"][:5])
        self.assertTrue(res["csp_ok"])
        self.assertTrue(res["local_refs_ok"])

    def test_index_has_required_local_scripts(self):
        res = studio_check.static_checks()
        self.assertEqual(
            res["script_refs"],
            [
                "assets/studio_core.js",
                "assets/studio_data.js",
                "assets/synthetic_scenarios.js",
                "assets/studio_integrations.js",
                "assets/studio_app.js",
            ],
        )

    def test_hidden_file_input_has_aria_label(self):
        html = (PROJECT_ROOT / "index.html").read_text(encoding="utf-8")
        tag = re.search(r'<input[^>]*id="file-import"[^>]*>', html)
        self.assertIsNotNone(tag)
        self.assertIn('aria-label="JSON 백업 파일 불러오기"', tag.group(0))

    def test_quality_dir_is_discoverable(self):
        qdir = studio_check.find_quality_dir()
        self.assertIsNotNone(qdir)
        self.assertTrue((qdir / "quality_loop.py").is_file())
        self.assertTrue((qdir / "sample_problems.py").is_file())


class SyntheticDataIntegrityTests(unittest.TestCase):
    def test_data_matches_quality02_composer_and_rubric(self):
        res = studio_check.data_integrity_checks()
        self.assertTrue(res["ok"], res["errors"][:5])
        self.assertEqual(res["checked_subsets"], 192)
        self.assertEqual(res["problems"], 3)


class LoopPolicyTests(unittest.TestCase):
    def test_python_three_problem_baseline(self):
        rows = studio_check.python_three_problem_run()
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertEqual(row["status"], "AWAITING_APPROVAL")
            self.assertEqual(row["outcome"], "PASS")
            self.assertEqual(row["rounds_run"], 3)
            self.assertEqual(row["revision_count"], 2)
            self.assertEqual(row["defects_fixed_total"], 6)
            self.assertEqual(row["rollback_count"], 0)
            self.assertEqual(row["regression_count"], 0)
            self.assertEqual(row["final_version"], 3)
            self.assertEqual(row["total_cost_krw"], 0.0)
            self.assertFalse(row["approved"])
            self.assertEqual(row["scores"], [0.0, 50.0, 100.0])
            self.assertEqual(sorted(len(x) for x in row["defects_per_round"]), [0, 3, 6])


@unittest.skipUnless(studio_check.find_deno(), "deno 없음 — JS 실행 테스트 BLOCKED(skip)")
class JsEngineParityTests(unittest.TestCase):
    def test_js_engine_matches_quality_loop_python(self):
        res = studio_check.parity_check()
        self.assertTrue(res["ok"], res.get("diffs", res.get("error")))
        self.assertEqual(res["scenarios"], 8)

    def test_synthetic_three_problems_end_to_end(self):
        tmp = Path(tempfile.mkdtemp(prefix="studio-mvp-test-"))
        try:
            js_run = studio_check.synthetic_js_run(tmp)
            self.assertTrue(js_run.get("ok"), js_run.get("error"))
            summary = js_run["summary"]
            self.assertEqual(len(summary["problems"]), 3)
            roles = [p["role"] for p in summary["problems"]]
            self.assertEqual(roles, ["최초 완주 예제", "회귀 테스트 1", "회귀 테스트 2"])
            for p in summary["problems"]:
                self.assertTrue(p["ok"], p)
                self.assertTrue(p["stop_ok"], p)
            self.assertTrue(all(summary["engine"].values()), summary["engine"])
            out = studio_check.verify_outputs(tmp)
            self.assertTrue(out["ok"], out["errors"][:5])
            for p in out["problems"]:
                self.assertEqual(p["rubric_scores_v1_v2_v3"], [0.0, 50.0, 100.0])
                self.assertEqual(p["record_status"], "APPROVED")
                self.assertTrue(p["record_approved"])
            py_rows = studio_check.python_three_problem_run()
            js_summary = dict(summary)
            js_summary["_out_dir"] = str(tmp)
            cmp_res = studio_check.compare_python_js(py_rows, js_summary)
            self.assertTrue(cmp_res["ok"], cmp_res["diffs"][:5])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_record_source_md_and_log_schema_fields(self):
        tmp = Path(tempfile.mkdtemp(prefix="studio-mvp-test-"))
        try:
            js_run = studio_check.synthetic_js_run(tmp)
            self.assertTrue(js_run.get("ok"), js_run.get("error"))
            summary = json.loads((tmp / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(summary.get("schema"))
            self.assertIs(summary.get("syntheticOnly"), True)
            for pid in ("problem-01-campus-facility-report", "problem-02-team-schedule", "problem-03-small-business-promo"):
                d = tmp / pid
                record = json.loads((d / "record.json").read_text(encoding="utf-8"))
                source_md = (d / "source.md").read_text(encoding="utf-8")
                self.assertTrue(record.get("schema"))
                self.assertIs(record.get("syntheticOnly"), True)
                self.assertEqual(record.get("sourceMd"), source_md)
                self.assertEqual(record.get("sourceMdRef", {}).get("generator"), "buildSourceMd")
                self.assertEqual(record.get("sourceMdRef", {}).get("format"), "text/markdown")
                self.assertEqual(record.get("sourceMdRef", {}).get("chars"), len(source_md))
                for fname in ("run.json", "stop_check.json"):
                    doc = json.loads((d / fname).read_text(encoding="utf-8"))
                    self.assertTrue(doc.get("schema"), fname)
                    self.assertIs(doc.get("syntheticOnly"), True, fname)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class IntegrationSlotStaticTests(unittest.TestCase):
    """연동 슬롯(스킬 카드 6종 · MOCK adapter) 정적 오프라인/XSS 경계."""

    def test_integration_module_is_offline_and_has_contract_exports(self):
        mod = (PROJECT_ROOT / "assets" / "studio_integrations.js").read_text(encoding="utf-8")
        self.assertIn("global.StudioIntegrations = api", mod)
        for forbidden in (
            "http://", "https://", "fetch(", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon",
            "Deno.Command", "child_process", "require(", "import ",
        ):
            self.assertNotIn(forbidden, mod)
        for label, pat in (
            ("innerHTML", r"\.innerHTML\s*="),
            ("insertAdjacentHTML", r"\.insertAdjacentHTML\s*\("),
            ("document.write", r"document\.write\s*\("),
            ("eval", r"(?<![A-Za-z0-9_])eval\s*\("),
            ("new Function", r"new\s+Function\s*\("),
        ):
            self.assertIsNone(re.search(pat, mod), label)
        for token in (
            "DRAFT (SYNTHETIC)", "validateSkillCardBundle", "applySkillCardToStep",
            "MOCK_ADAPTER_STATES", "evaluateAdapterGate",
            "UNCONNECTED", "AUTH_REQUIRED", "ZERO_COST_BLOCKED", "SIMULATED", "APPROVAL_REQUIRED",
            "Higgsfield", "CapCut", "Skydive", "FFmpeg",
        ):
            self.assertIn(token, mod, token)
        self.assertNotIn("CONNECTED\"", mod, "계약에 연결 완료 상태를 두지 않는다(항상 모의)")

    def test_integration_panel_in_index_is_outside_step_panels(self):
        html = (PROJECT_ROOT / "index.html").read_text(encoding="utf-8")
        main_end = html.index("</main>")
        slot_pos = html.index('id="integration-slot"')
        self.assertGreater(slot_pos, main_end)
        self.assertIn('id="slot-skill-file"', html)
        self.assertIn('aria-label="스킬 카드 번들 JSON 또는 MD 파일 불러오기"', html)
        self.assertIn('src="assets/studio_integrations.js"', html)
        self.assertLess(html.index("assets/studio_integrations.js"), html.index("assets/studio_app.js"))
        self.assertIn("연동 슬롯 (DRAFT · 오프라인 모의)", html)

    def test_studio_app_slot_wiring_uses_dom_text_only(self):
        app = (PROJECT_ROOT / "assets" / "studio_app.js").read_text(encoding="utf-8")
        for token in ("window.StudioIntegrations", "initSlot", "applySlotSkillCard", "importSlotSkillFile", "runSlotGate"):
            self.assertIn(token, app)
        self.assertIsNone(re.search(r"\.innerHTML\s*=", app))
        self.assertIsNone(re.search(r"(?<![A-Za-z0-9_])eval\s*\(", app))

    def test_integration_static_checks_pass(self):
        res = studio_check.integration_static_checks()
        self.assertTrue(res["ok"], res["findings"])


@unittest.skipUnless(studio_check.find_deno(), "deno 없음 — JS 연동 슬롯 계약 테스트 BLOCKED(skip)")
class IntegrationContractJsTests(unittest.TestCase):
    """스킬 카드 검증·적용, MOCK adapter 상태 전이/실패닫힘, XSS/민감값 경계 (Deno 실행)."""

    @classmethod
    def setUpClass(cls):
        cls.res = studio_check.integration_contract_check()

    def test_skill_card_bundle_validation_and_apply(self):
        self.assertTrue(self.res["ok"], self.res.get("failed_checks") or self.res.get("error"))
        self.assertEqual(self.res["failed"], 0)
        self.assertGreaterEqual(self.res["groups"]["skill"]["passed"], 20)
        self.assertEqual(self.res["groups"]["skill"]["failed"], 0)
        names = {c["name"]: c for c in self.res["checks"]}
        for required in (
            "skill_default_bundle_valid", "skill_kinds_exact_six", "skill_steps_cover_1_to_9",
            "skill_validate_rejects_operational_promotion", "skill_apply_xss_text_literal",
            "skill_validate_rejects_sensitive_value", "skill_parse_md_roundtrip",
            "skill_parse_rejects_malformed_json", "skill_parse_rejects_oversized",
            "skill_fixture_raw_schema_and_meta", "skill_fixture_parse_and_validate_ok",
            "skill_fixture_cards_whitelisted_preserved", "skill_fixture_applies_all_steps_1_to_9",
            "skill_fixture_md_roundtrip", "skill_fixture_promotion_blocked", "skill_fixture_sensitive_blocked",
            "skill_fixture_rejects_missing_duplicate_unknown_kind",
            "skill_slot_raw_metadata", "skill_slot_integrated_metadata", "skill_slot_parse_and_validate_ok",
            "skill_slot_bundle_meta_preserved", "skill_slot_applies_all_steps_1_to_9", "skill_slot_md_roundtrip",
            "skill_slot_promotion_blocked", "skill_slot_sensitive_blocked",
            "skill_field_bridge_slot_aliases", "skill_field_bridge_fixture_aliases",
            "skill_field_bridge_primary_precedence",
        ):
            self.assertIn(required, names)
            self.assertTrue(names[required]["ok"], names[required])

    def test_mock_adapter_state_transition_and_fail_closed(self):
        self.assertEqual(self.res["groups"]["adapter"]["failed"], 0)
        self.assertGreaterEqual(self.res["groups"]["adapter"]["passed"], 15)
        names = {c["name"]: c for c in self.res["checks"]}
        for required in (
            "adapter_states_exact_five", "adapter_tools_exact_four", "adapter_registry_default_stop",
            "adapter_gate_default_context_blocks_all", "adapter_gate_stop_blocks_simulated_even_approved",
            "adapter_gate_unapproved_simulated_blocked", "adapter_gate_simulated_allowed_only_full_guard",
            "adapter_gate_cost_blocks_zero_budget", "adapter_transition_stop_blocks_all",
            "adapter_transition_valid_path_with_approval", "adapter_transition_illegal_blocked",
        ):
            self.assertIn(required, names)
            self.assertTrue(names[required]["ok"], names[required])

    def test_contract_summary_zero_cost_zero_external(self):
        names = {c["name"]: c for c in self.res["checks"]}
        self.assertTrue(names["contract_summary_zero_cost_stop"]["ok"])
        self.assertTrue(names["contract_api_exports"]["ok"])
        self.assertIs(self.res.get("syntheticOnly"), True)


class P2StaticContractTests(unittest.TestCase):
    """P2 4건(S-01·L-03/L-04·L-05·L-08) 정적 계약 — Deno 없이도 검증."""

    @staticmethod
    def _sensitive_block(name: str) -> str:
        text = (PROJECT_ROOT / "assets" / name).read_text(encoding="utf-8")
        m = re.search(r"var SENSITIVE_PATTERNS = \[(.*?)\n  \];", text, re.S)
        assert m is not None, name
        return re.sub(r"\s+", " ", m.group(1)).strip()

    def test_sensitive_patterns_synced_between_core_and_integrations(self):
        core = self._sensitive_block("studio_core.js")
        integ = self._sensitive_block("studio_integrations.js")
        self.assertEqual(core, integ, "studio_core.js ↔ studio_integrations.js 민감값 패턴 불일치")
        for token in ("AKIA", "ASIA", "eyJ", "sk-", "비밀번호", "인증번호", "long_token"):
            self.assertIn(token, core)

    def test_core_has_p2_normalization_and_loop_guards(self):
        core = (PROJECT_ROOT / "assets" / "studio_core.js").read_text(encoding="utf-8")
        for token in (
            "normalizeSensitiveText", "NFKC", "isBenignHexDigest", "MAX_FIXES_PER_ROUND",
            "sanitizeImportedLoop", "sanitizeImportedRound", "recheckRequired", "shapeError",
            "isValidIdeaResultShape", "IMPORT_LIMITS",
        ):
            self.assertIn(token, core, token)
        for token in ("normalizeSensitiveText", "NFKC", "isBenignHexDigest"):
            self.assertIn(token, (PROJECT_ROOT / "assets" / "studio_integrations.js").read_text(encoding="utf-8"), token)

    def test_app_has_stop_save_lock_and_transactional_import(self):
        app = (PROJECT_ROOT / "assets" / "studio_app.js").read_text(encoding="utf-8")
        for token in (
            "applyStopLock", "releaseStopLock", "data-stop-locked", "저장 차단(STOP)", "STOP_LATCH_KEY",
            "clearPendingSave", "prevProject", "recheckRequired", "STOP이 켜져 있어 JSON 불러오기를 차단했습니다",
        ):
            self.assertIn(token, app, token)

    def test_p2_security_runner_present(self):
        runner = PROJECT_ROOT / "js_tests" / "run_p2_security.js"
        self.assertTrue(runner.is_file())
        text = runner.read_text(encoding="utf-8")
        for token in (
            "filter_detects_phone_variants", "filter_detects_token_and_kv_variants",
            "filter_allows_git_sha_and_benign_text", "filter_core_integrations_sync",
            "shape_rejects_bad_nesting", "loop_approved_reset_to_awaiting_recheck",
            "loop_tampered_policy_and_state_rejected",
        ):
            self.assertIn(token, text, token)

    def test_sensitive_normalization_block_synced(self):
        def block(name: str) -> str:
            text = (PROJECT_ROOT / "assets" / name).read_text(encoding="utf-8")
            start = text.index("  // L-08 P3 보강")
            end = text.index("  // 정상적인 40자 git SHA-1")
            return text[start:end]

        core = block("studio_core.js")
        integ = block("studio_integrations.js")
        self.assertEqual(core, integ, "studio_core.js ↔ studio_integrations.js 민감값 정규화/패턴 블록 불일치")
        for token in ("SENSITIVE_SCAN_MAX_DEPTH", "\\u034F", "\\u180B-\\u180F", "\\u200B-\\u200F", "\\u2800", "\\u3164", "\\uFE00-\\uFE0F", "\\uFFA0"):
            self.assertIn(token, core, token)

    def test_p3_prototype_maps_and_bounds_present(self):
        core = (PROJECT_ROOT / "assets" / "studio_core.js").read_text(encoding="utf-8")
        integ = (PROJECT_ROOT / "assets" / "studio_integrations.js").read_text(encoding="utf-8")
        app = (PROJECT_ROOT / "assets" / "studio_app.js").read_text(encoding="utf-8")
        for token in (
            "Object.create(null)", "input.rounds.length > policy.maxRounds",
            "input.status === STATUS.RUNNING && input.outcome === OUTCOME.PASS",
            "rounds[finalVersion - 1] && rounds[finalVersion - 1].rolledBack",
            "rec.evaluation.defects.length > IMPORT_LIMITS.defects",
            "defectsIn.length > IMPORT_LIMITS.defects",
            "collectStrings(value, path, out, depth)", "nesting_depth",
        ):
            self.assertIn(token, core, token)
        self.assertGreaterEqual(core.count("Object.create(null)"), 3)
        self.assertGreaterEqual(integ.count("Object.create(null)"), 4)
        for token in (
            "#integration-slot input, #integration-slot textarea, #integration-slot select, #integration-slot button",
            "MAX_IMPORT_FILE_BYTES", "JSON 파일이 너무 큽니다", "스킬 카드 번들 파일이 너무 큽니다",
        ):
            self.assertIn(token, app, token)
        # STOP 잠금 선택자는 접이식 <summary>를 잠그지 않는다(열람 유지)
        selector = app[app.index("function stopLockNodes()"): app.index("function releaseStopLock()")]
        self.assertNotIn("summary", selector)
        self.assertIn("initSlot();", app)
        self.assertIn("applyStopLock();\n  }", app)

    def test_p2_runner_synthetic_literals_are_split(self):
        """정적 비밀값/PII 스캐너의 기계 P0 오탐을 피하도록 합성 샘플 리터럴을 분할 조립한다(피클 2 참고 메모)."""
        runner = (PROJECT_ROOT / "js_tests" / "run_p2_security.js").read_text(encoding="utf-8")
        self.assertIn("const J = (...parts) => parts.join('')", runner)
        contiguous = [
            "900101" + "-" + "1234567",
            "AKIA" + "IOSFODNN7EXAMPLE",
            "3782" + "822463" + "10005",
            "4111" + "-1111" + "-1111" + "-1111",
            "4111" + "1111" + "1111" + "1111",
            "password = abc",
            "sk-" + "abc-def",
        ]
        for needle in contiguous:
            self.assertNotIn(needle, runner, f"분할 조립 필요: {needle[:6]}…")
        for token in (
            "filter_detects_invisible_and_separator_variants",
            "filter_detects_case_insensitive_and_korean_particle",
            "normalize_criteria_prototype_names_distinct",
            "normalize_evaluation_prototype_criterion_ids_kept",
            "integration_bundle_prototype_card_id_rejected",
            "loop_rounds_exceed_policy_max_rejected",
            "loop_running_outcome_pass_rejected",
            "loop_final_version_rolled_back_rejected",
            "evaluation_defects_over_limit_rejected",
            "scan_sensitive_depth_limit_fail_closed",
        ):
            self.assertIn(token, runner, token)


@unittest.skipUnless(studio_check.find_deno() or shutil.which("node"), "deno·node 없음 — BLOCKED(skip)")
class AssignmentsJsTests(unittest.TestCase):
    """AI 직원별 업무 배정 규칙 — Deno 또는 Node로 실제 실행."""

    def test_assignment_runner_all_pass(self):
        deno = studio_check.find_deno()
        script = str(PROJECT_ROOT / "js_tests" / "run_assignments.js")
        cmd = [deno, "run", "--no-remote", "--allow-read", script] if deno else [shutil.which("node"), script]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout[-800:] + proc.stderr[-800:])
        res = json.loads(proc.stdout)
        self.assertEqual(res["failed"], 0)
        self.assertGreaterEqual(res["passed"], 22)


@unittest.skipUnless(studio_check.find_deno(), "deno 없음 — JS 실행 테스트 BLOCKED(skip)")
class P2SecurityJsTests(unittest.TestCase):
    """P2 4건 회귀 — Deno로 studio_core.js/studio_integrations.js 실제 실행."""

    @classmethod
    def setUpClass(cls):
        cls.res = studio_check.p2_security_check()

    def test_p2_security_runner_all_pass(self):
        self.assertTrue(self.res["ok"], self.res.get("failed_checks") or self.res.get("error"))
        self.assertEqual(self.res["failed"], 0)
        self.assertEqual(self.res.get("syntheticOnly"), True)
        self.assertGreaterEqual(self.res["passed"], 33)

    def test_l08_filter_group(self):
        g = self.res["groups"]["filter"]
        self.assertEqual(g["failed"], 0)
        self.assertGreaterEqual(g["passed"], 7)

    def test_l03_l04_normalize_group(self):
        g = self.res["groups"]["normalize"]
        self.assertEqual(g["failed"], 0)
        self.assertGreaterEqual(g["passed"], 8)

    def test_l05_loop_group(self):
        g = self.res["groups"]["loop"]
        self.assertEqual(g["failed"], 0)
        self.assertGreaterEqual(g["passed"], 10)
        names = {c["name"]: c for c in self.res["checks"]}
        for required in (
            "loop_approved_reset_to_awaiting_recheck", "loop_recheck_can_be_reapproved",
            "loop_forged_approval_on_awaiting_cleared", "loop_tampered_policy_and_state_rejected",
            "loop_approved_without_rounds_rejected", "loop_valid_running_and_two_round_preserved",
            "loop_rounds_exceed_policy_max_rejected", "loop_running_outcome_pass_rejected",
            "loop_final_version_rolled_back_rejected", "evaluation_defects_over_limit_rejected",
            "scan_sensitive_depth_limit_fail_closed", "normalize_criteria_prototype_names_distinct",
            "normalize_evaluation_prototype_criterion_ids_kept", "integration_bundle_prototype_card_id_rejected",
            "loop_pass_outcome_requires_effective_pass_round", "loop_halted_or_running_approval_object_rejected",
            "loop_awaiting_recheck_required_preserved", "normalize_evaluate_ideas_own_score_keys_only",
        ):
            self.assertIn(required, names)
            self.assertTrue(names[required]["ok"], names[required])


class RehearsalRegressionTests(unittest.TestCase):
    """연수 리허설(12/21)에서 발견된 4단계 반론 표 렌더 회귀 가드."""

    def test_step4_objections_render_into_objection_table(self):
        app = (PROJECT_ROOT / "assets" / "studio_app.js").read_text(encoding="utf-8")
        start = app.index("  function renderStep4() {")
        end = app.index("  // ------------------------------------------------------------------\n  // 5단계", start)
        body = app[start:end]
        sim_part, obj_part = body.split("var ob = byId('s4-obj-body'); clear(ob);", 1)
        self.assertIn("tb.appendChild(tr);", sim_part, "유사 서비스 행은 #s4-similar-body(tb)에 붙여야 한다")
        self.assertNotIn("tb.appendChild(tr);", obj_part, "반론 행은 #s4-similar-body(tb)가 아니라 #s4-obj-body(ob)에 붙여야 한다")
        self.assertIn("ob.appendChild(tr);", obj_part, "반론 행은 #s4-obj-body(ob)에 붙여야 한다")
        self.assertIn("aria-label', '반론 '", obj_part)
        self.assertEqual(body.count("appendChild(tr);"), 2, body.count("appendChild(tr);"))

    def test_preview_srcdoc_injects_same_document_anchor_guard(self):
        """12/21 리허설 회귀: 합성 시제품의 href="#..." CTA가 sandbox srcdoc 프레임을 부모 index.html로 내비게이션하지 않도록 미리보기 사본에만 가드를 주입한다."""
        app = (PROJECT_ROOT / "assets" / "studio_app.js").read_text(encoding="utf-8")
        self.assertIn("function previewSrcdoc(html)", app)
        self.assertIn("frame.srcdoc = previewSrcdoc(html);", app)
        self.assertIn("PREVIEW_ANCHOR_GUARD", app)
        self.assertIn("if(h.charAt(0)===\"#\"){e.preventDefault();}", app)
        # 저장 산출물은 바꾸지 않는다: srcdoc 대입은 단일 지점
        self.assertEqual(app.count(".srcdoc ="), 1)

    def test_hmw_build_uses_korean_subject_particle(self):
        """12/21 리허설 회귀: '재학생가'처럼 받침 있는 who 뒤에 '가'가 붙지 않도록 '이/가'를 고른다."""
        app = (PROJECT_ROOT / "assets" / "studio_app.js").read_text(encoding="utf-8")
        self.assertIn("function koreanSubjectParticle(word)", app)
        self.assertIn("koreanSubjectParticle(who) + ' '", app)
        self.assertIn("% 28", app)
        self.assertNotIn("who + '가 '", app)



class P3ResidualAndFixtureTests(unittest.TestCase):
    """RP-055 잔여 P3 보강(P3-D preview 가드 위치·L-06·L-05 R4~R7)과 muse-1 스킬 카드 6종 호환 픽스처 — 정적 계약."""

    def test_preview_guard_scanner_targets_last_real_body_case_insensitive(self):
        app = (PROJECT_ROOT / "assets" / "studio_app.js").read_text(encoding="utf-8")
        self.assertIn("function findPreviewGuardIndex(html)", app)
        self.assertIn("var at = findPreviewGuardIndex(html);", app)
        # 첫 </body> 고정 indexOf를 쓰지 않는다
        self.assertNotIn("var at = html.indexOf('</body>');", app)
        self.assertIn("</body>", app)  # 주석/문서화 문자열
        scanner = app[app.index("function findPreviewGuardIndex(html)"): app.index("function previewSrcdoc(html)")]
        self.assertIn("last = lt", scanner)                       # 마지막 실제 </body>
        self.assertIn("/i.test(html.slice(lt, lt + 16))", scanner)  # 대소문자 무시
        for tag in ("script", "style", "textarea", "title", "noscript"):
            self.assertIn("'" + tag + "'", scanner)
        self.assertIn("'<!--'", scanner)
        self.assertIn("var closeRe = new RegExp('</' + tag + '", scanner)
        self.assertIn(", 'ig');", scanner)
        self.assertIn("closeRe.lastIndex = gt + 1;", scanner)
        self.assertIn("i = cm.index + cm[0].length; continue;", scanner)
        self.assertIn("last = -1", scanner)
        # 저장 산출물 불변: srcdoc 대입은 여전히 단일 지점
        self.assertEqual(app.count(".srcdoc ="), 1)

    def test_core_l06_l05_residual_guards_present(self):
        core = (PROJECT_ROOT / "assets" / "studio_core.js").read_text(encoding="utf-8")
        for token in (
            "Object.prototype.hasOwnProperty.call(scores, crit.id) ? scores[crit.id] : undefined",
            "var scores = Object.create(null);",
            "passRound.evaluation.passed !== true",
            "passRound.regressions.length !== 0",
            "상태에는 승인 기록이 있을 수 없습니다.",
            "loop.recheckRequired = input.recheckRequired === true;",
        ):
            self.assertIn(token, core, token)
        self.assertGreaterEqual(core.count("Object.create(null)"), 4)

    def test_slot_manual_load_and_apply_have_stop_guards(self):
        app = (PROJECT_ROOT / "assets" / "studio_app.js").read_text(encoding="utf-8")
        for token in (
            "STOP이 켜져 있어 스킬 카드 적용이 차단됩니다",
            "STOP이 켜져 있어 스킬 카드 번들 가져오기가 차단됩니다",
        ):
            self.assertIn(token, app, token)
        # STOP 잠금 선택자는 여전히 슬롯 입력·버튼·선택을 모두 포함한다
        self.assertIn("#integration-slot input, #integration-slot textarea, #integration-slot select, #integration-slot button", app)

    def test_muse1_skill_cards_fixture_schema(self):
        fx = PROJECT_ROOT / "js_tests" / "fixtures" / "muse1_skill_cards_draft_sample.json"
        self.assertTrue(fx.is_file(), fx)
        doc = json.loads(fx.read_text(encoding="utf-8"))
        self.assertEqual(doc.get("schema"), "studio-mvp-01-skill-cards/1")
        self.assertEqual(doc.get("status"), "DRAFT")
        self.assertIs(doc.get("operational"), False)
        self.assertIs(doc.get("syntheticOnly"), True)
        self.assertEqual(doc.get("effectVerified"), False)
        kinds = ["empathy-problem", "similar-differentiation", "mvp-requirements", "ui-ux-accessibility", "qa-debug", "pitch-storyboard"]
        self.assertEqual([c["id"] for c in doc["cards"]], kinds)
        covered = set()
        for c in doc["cards"]:
            self.assertIs(c.get("operational"), False)
            self.assertIs(c.get("effectVerified"), False)
            for key in ("minInput", "prompt", "outputFormat", "version", "source", "license"):
                self.assertIsInstance(c.get(key), str)
                self.assertTrue(c[key].strip(), f"{c['id']}.{key}")
            for key in ("failureExamples", "acceptanceCriteria", "dependencies", "conflicts"):
                self.assertIsInstance(c.get(key), list, f"{c['id']}.{key}")
            self.assertTrue(c["questions"] and c["checklist"] and c["guardrails"], c["id"])
            covered.update(c["steps"])
        self.assertEqual(covered, set(range(1, 10)))
        text = fx.read_text(encoding="utf-8")
        self.assertNotIn("http://", text)
        self.assertNotIn("https://", text)

    def test_muse1_skill_cards_v2_slot_fixture_integrated_metadata(self):
        """MUSE1-RP-031 슬롯 통합 픽스처 — raw 원본 보존 + syntheticOnly/effectVerified/bundleId/title 메타 보강."""
        import hashlib
        fdir = PROJECT_ROOT / "js_tests" / "fixtures"
        raw_p = fdir / "muse1_skill_cards_v2_slot_1221.raw.json"
        int_p = fdir / "muse1_skill_cards_v2_slot_1221.json"
        self.assertTrue(raw_p.is_file() and int_p.is_file())
        raw_bytes = raw_p.read_bytes()
        self.assertEqual(len(raw_bytes), 22269)
        self.assertEqual(
            hashlib.sha256(raw_bytes).hexdigest(),
            "c6014a8d87c17c8f25608e19ad57e9c1f04f7c814369cd60c5c77fd3df74c126",
        )
        raw = json.loads(raw_bytes.decode("utf-8"))
        doc = json.loads(int_p.read_text(encoding="utf-8"))
        kinds = ["empathy-problem", "similar-differentiation", "mvp-requirements", "ui-ux-accessibility", "qa-debug", "pitch-storyboard"]
        self.assertEqual(raw.get("schema"), "studio-mvp-01-skill-cards/1")
        self.assertEqual(raw.get("status"), "DRAFT")
        self.assertIs(raw.get("operational"), False)
        self.assertEqual([c["id"] for c in raw["cards"]], kinds)
        self.assertEqual(doc.get("syntheticOnly"), True)
        self.assertEqual(doc.get("effectVerified"), False)
        self.assertEqual(doc.get("bundleId"), "muse1-skill-cards-v2-slot-1221-0.2.0-draft")
        self.assertIn("MUSE1-RP-031", doc.get("title", ""))
        self.assertEqual(doc.get("version"), "0.2.0-draft")
        for key in ("schema", "status", "label", "operational", "version", "author", "note", "cards", "evidence_round2", "slot_compat"):
            self.assertEqual(doc.get(key), raw.get(key), key)
        self.assertEqual(doc["evidence_round2"].get("n"), 3)
        self.assertEqual(doc["slot_compat"].get("derived_from").split()[0], "skill_cards_v2_draft.json")
        covered = set()
        for card in doc["cards"]:
            self.assertIs(card.get("operational"), False)
            self.assertEqual(card.get("status"), "DRAFT")
            self.assertIsInstance(card.get("min_input"), list)
            self.assertIsInstance(card.get("acceptance"), list)
            self.assertIsInstance(card.get("failure_example"), str)
            self.assertTrue(card.get("questions") and card.get("checklist") and card.get("guardrails"))
            covered.update(card["steps"])
        self.assertEqual(covered, set(range(1, 10)))
        text = int_p.read_text(encoding="utf-8")
        self.assertNotIn("http://", text)
        self.assertNotIn("https://", text)


class HandoffAndDocsTests(unittest.TestCase):
    def test_handoff_template_has_required_sections(self):
        text = (PROJECT_ROOT / "handoff" / "INDEPENDENT_REVIEW_HANDOFF.md").read_text(encoding="utf-8")
        for needle in ("역할", "입력", "출력", "수용 테스트", "승인", "STOP", "0원"):
            self.assertIn(needle, text)

    def test_readme_documents_backup_and_run(self):
        text = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        for needle in ("index.html", "localStorage", "JSON", "백업", "복구", "STOP", "BLOCKED"):
            self.assertIn(needle, text)

    def test_committed_verification_json_logs_have_schema_and_synthetic_only(self):
        vdir = PROJECT_ROOT / "outputs" / "verification"
        json_files = sorted(p for p in vdir.rglob("*.json"))
        self.assertTrue(json_files)
        for p in json_files:
            doc = json.loads(p.read_text(encoding="utf-8"))
            self.assertTrue(isinstance(doc.get("schema"), str) and doc.get("schema"), str(p))
            self.assertIs(doc.get("syntheticOnly"), True, str(p))


class AccessibilityMarkupTests(unittest.TestCase):
    """STUDIO-UI-POLISH-1222 — 키보드·ARIA 정적 회귀 검사."""

    @classmethod
    def setUpClass(cls):
        cls.html = (PROJECT_ROOT / "index.html").read_text(encoding="utf-8")
        cls.app = (PROJECT_ROOT / "assets" / "studio_app.js").read_text(encoding="utf-8")

    def test_focus_targets_are_programmatically_focusable(self):
        self.assertIn('<main id="main" class="wrap" tabindex="-1">', self.html)
        for n in range(1, 10):
            self.assertIn(f'<h2 id="h-step{n}" tabindex="-1">', self.html)
            self.assertIn(f'<div id="s{n}-errors" class="errors" role="alert" tabindex="-1">', self.html)

    def test_scrollable_previews_are_keyboard_reachable(self):
        for pid in ("s9-summary-md", "slot-skill-output"):
            self.assertRegex(self.html, rf'<pre id="{pid}"[^>]*tabindex="0" role="region" aria-label="[^"]+"')

    def test_stepper_help_is_inside_header_landmark(self):
        self.assertLess(self.html.index('id="stepper-help"'), self.html.index("</header>"))

    def test_aria_id_references_resolve(self):
        import re
        ids = re.findall(r'\sid="([^"]+)"', self.html)
        self.assertEqual(len(ids), len(set(ids)))
        refs = re.findall(r'\s(?:for|aria-labelledby|aria-describedby)="([^"]+)"', self.html)
        for ref in refs:
            for one in ref.split():
                self.assertIn(one, ids)

    def test_keyboard_and_focus_wiring_present(self):
        for needle in ("addEventListener('keydown', onStepperKeydown)", "goStep(target)",
                       "'click', rememberDelete, true", "'click', restoreDeleteFocus"):
            self.assertIn(needle, self.app)


if __name__ == "__main__":
    unittest.main()
