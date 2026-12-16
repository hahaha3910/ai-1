import json
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


class V05DocumentsAndCiTests(unittest.TestCase):
    def read(self, relative: str) -> str:
        return (REPO_ROOT / relative).read_text(encoding="utf-8")

    def test_ci_workflow_runs_tests_and_secret_scan(self):
        workflow_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
        template_path = REPO_ROOT / "ci" / "github-actions-ci.yml"
        if not workflow_path.exists():
            # GitHub App tokens without the `workflows` permission cannot push
            # .github/workflows; the same workflow is kept as a template.
            workflow_path = template_path
        text = workflow_path.read_text(encoding="utf-8")
        self.assertIn("python -m unittest discover -s tests", text)
        self.assertIn("tests.test_security", text)
        self.assertIn("actions/checkout", text)
        self.assertIn("contents: read", text)
        self.assertIn("pull_request", text)
        self.assertIn("push", text)
        self.assertTrue(template_path.exists())
        self.assertEqual(template_path.read_text(encoding="utf-8"), text)

    def test_realtime_feasibility_document(self):
        text = self.read("docs/REALTIME_FEASIBILITY.md")
        for keyword in (
            "Pickle", "Vooy", "ChatGPT", "구독", "API", "webhook",
            "n8n", "Cloudflare Workers", "Apps Script", "GitHub Actions",
            "0원", "30분", "지연", "dedup_key",
        ):
            self.assertIn(keyword, text, keyword)
        self.assertIn("API 호출 권한을 제공하지 않는다", text)

    def test_resource_optimization_document(self):
        text = self.read("docs/RESOURCE_OPTIMIZATION.md")
        for keyword in ("전(단순 방식)", "후(최적화)", "호출 수", "토큰(추정)", "품질", "비용", "0.0", "예산"):
            self.assertIn(keyword, text, keyword)

    def test_local_worker_and_windows_documents(self):
        doc = self.read("docs/LOCAL_WORKER.md")
        for keyword in ("40GB", "STOP", "sandbox_test_file", "safe_compute", "status_check",
                        "handoff", "항목", "outbound", "비관리자"):
            self.assertIn(keyword, doc, keyword)
        windows = self.read("README_WINDOWS.md")
        for keyword in ("install_worker.ps1", "AI_LAB_WORKER_TOKEN", "STOP", "--status", "40GB"):
            self.assertIn(keyword, windows, keyword)

    def test_install_script_is_non_admin_and_has_no_downloads(self):
        text = self.read("scripts/install_worker.ps1")
        self.assertNotIn("#Requires -RunAsAdministrator", text)
        for forbidden in ("Invoke-WebRequest", "Invoke-RestMethod", "Start-BitsTransfer", "curl ", "wget "):
            self.assertNotIn(forbidden, text, forbidden)
        self.assertIn("LOCALAPPDATA", text)
        self.assertIn("schtasks.exe", text)
        self.assertIn("DryRun", text)

    def test_worker_example_config_values(self):
        config = json.loads(self.read("worker/config.example.json"))
        self.assertGreaterEqual(config["min_free_disk_gb"], 40)
        self.assertEqual(config["max_concurrent_jobs"], 1)
        self.assertEqual(config["max_concurrent_gpu_jobs"], 1)
        self.assertEqual(sorted(config["allowed_tasks"]), ["safe_compute", "sandbox_test_file", "status_check"])
        self.assertNotIn("token", config)

    def test_worker_package_has_no_shell_execution(self):
        for path in (REPO_ROOT / "worker").glob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("os.system", text, path.name)
            self.assertNotIn("shell=True", text, path.name)
            self.assertNotIn("eval(", text, path.name)
            self.assertNotIn("exec(", text, path.name)


if __name__ == "__main__":
    unittest.main()
