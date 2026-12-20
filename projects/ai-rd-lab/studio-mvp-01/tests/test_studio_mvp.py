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
            ["assets/studio_core.js", "assets/studio_data.js", "assets/synthetic_scenarios.js", "assets/studio_app.js"],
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


if __name__ == "__main__":
    unittest.main()
