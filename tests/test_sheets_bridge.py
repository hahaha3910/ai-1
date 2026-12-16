import json
import subprocess
import unittest

from lab.sheets_bridge import (
    GogSheetsBackend,
    MemorySheetsBackend,
    RateLimitError,
    SheetsAuthError,
    SheetsError,
    SheetsPermissionDenied,
    parse_retry_after,
)
from tests.support import seeded_tabs, TEST_SHEET_ID


def completed(stdout: str = "", stderr: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(args=["gog"], returncode=returncode, stdout=stdout, stderr=stderr)


class MemoryBackendTests(unittest.TestCase):
    def setUp(self):
        self.backend = MemorySheetsBackend(seeded_tabs())

    def test_get_whole_tab_and_slices(self):
        whole = self.backend.get_values("TASK!A1:J50")
        self.assertEqual(whole[0][0], "id")
        self.assertEqual(len(whole), 3)
        header = self.backend.get_values("TASK!A1:J1")
        self.assertEqual(header, [["id", "created_at", "from_ai", "to_ai", "research_id",
                                   "task_type", "instruction", "priority", "status", "output_ref"]])
        row = self.backend.get_values("TASK!A2:J2")
        self.assertEqual(row[0][0], "T-000")
        self.assertEqual(self.backend.get_values("MISSING!A1:B2"), [])

    def test_append_row_returns_updated_range_and_grows_table(self):
        result = self.backend.append_row("MESSAGES!A1:I1", ["MSG-002", "now", "pickle-1", "ALL",
                                                             "R-1", "CHAT", "hello", "0", "k2"])
        self.assertEqual(result.updated_range, "MESSAGES!A3:I3")
        rows = self.backend.logical_rows("MESSAGES")
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[-1][0], "MSG-002")

    def test_clear_range_rolls_back_appended_row(self):
        self.backend.append_row("TASK!A1:J1", ["T-002", "now", "pickle-1", "chatgpt", "R-2",
                                                "RESEARCH", "x", "HIGH", "OPEN", ""])
        self.assertEqual(len(self.backend.logical_rows("TASK")), 4)
        self.backend.clear_range("TASK!A4:J4")
        self.assertEqual(len(self.backend.logical_rows("TASK")), 3)
        self.assertIn("TASK!A4:J4", self.backend.cleared_ranges)

    def test_update_values_writes_cells(self):
        self.backend.update_values("TASK!I2:J2", [["DONE", "output-1"]])
        row = self.backend.tabs["TASK"][1]
        self.assertEqual(row[8], "DONE")
        self.assertEqual(row[9], "output-1")

    def test_simulated_rate_limit(self):
        backend = MemorySheetsBackend(seeded_tabs(), rate_limit_reads_after=1, retry_after=12)
        backend.get_values("AGENTS!A1:Z500")
        with self.assertRaises(RateLimitError) as ctx:
            backend.get_values("AGENTS!A1:Z500")
        self.assertEqual(ctx.exception.retry_after, 12)


class GogBackendTests(unittest.TestCase):
    def envelope(self, **overrides):
        base = {"ok": True, "code": "ok", "message": "gog sheets get succeeded", "data": {}}
        base.update(overrides)
        return json.dumps(base, ensure_ascii=False)

    def make_backend(self, responses):
        calls = []

        def runner(args):
            calls.append(list(args))
            return responses(len(calls) - 1, args)

        backend = GogSheetsBackend(TEST_SHEET_ID, runner=runner)
        return backend, calls

    def test_get_values_parses_envelope_and_passes_readonly(self):
        payload = self.envelope(data={"range": "AGENTS!A1:Z500", "values": [["agent_id"], ["pickle-1"]]})
        backend, calls = self.make_backend(lambda i, a: completed(stdout=payload))
        values = backend.get_values("AGENTS!A1:Z500")
        self.assertEqual(values, [["agent_id"], ["pickle-1"]])
        self.assertEqual(calls[0], ["--readonly", "sheets", "get", TEST_SHEET_ID, "AGENTS!A1:Z500", "--json"])

    def test_handles_untrusted_content_markers(self):
        wrapped = ("<<<EXTERNAL_UNTRUSTED_CONTENT id=\"abc\">>>\nSource: gog\n---\n"
                   + self.envelope(data={"values": [["a"]]}) + "\n<<<END_EXTERNAL_UNTRUSTED_CONTENT id=\"abc\">>>")
        backend, _ = self.make_backend(lambda i, a: completed(stdout=wrapped))
        self.assertEqual(backend.get_values("AGENTS!A1:Z500"), [["a"]])

    def test_rate_limit_from_envelope_and_exit_code(self):
        limited = self.envelope(
            ok=False, code="rate_limited",
            message="Google rate limited this call. Retry-After: 45",
            warnings=[{"code": "gog_diagnostic", "message": "429 rateLimitExceeded"}],
        )
        backend, _ = self.make_backend(lambda i, a: completed(stdout=limited, returncode=7))
        with self.assertRaises(RateLimitError) as ctx:
            backend.get_values("MESSAGES!A1:Z500")
        self.assertEqual(ctx.exception.retry_after, 45.0)

        def exit7(stdout="", stderr="rate limit exceeded", returncode=7):
            return completed(stdout=stdout, stderr=stderr, returncode=returncode)

        backend2, _ = self.make_backend(lambda i, a: exit7())
        with self.assertRaises(RateLimitError):
            backend2.get_values("MESSAGES!A1:Z500")

    def test_auth_and_permission_errors(self):
        auth = self.envelope(ok=False, code="auth_required", message="login needed")
        backend, _ = self.make_backend(lambda i, a: completed(stdout=auth, returncode=4))
        with self.assertRaises(SheetsAuthError):
            backend.get_values("AGENTS!A1:Z500")

        denied = self.envelope(ok=False, code="permission_denied", message="no access")
        backend2, _ = self.make_backend(lambda i, a: completed(stdout=denied, returncode=6))
        with self.assertRaises(SheetsPermissionDenied):
            backend2.get_values("AGENTS!A1:Z500")

    def test_generic_failure(self):
        backend, _ = self.make_backend(lambda i, a: completed(stdout="", stderr="boom", returncode=1))
        with self.assertRaises(SheetsError):
            backend.get_values("AGENTS!A1:Z500")

    def test_append_row_builds_command_and_parses_updated_range(self):
        response = self.envelope(data={"spreadsheetId": "x", "updates": {"updatedRange": "TASK!A4:J4", "updatedRows": 1}})
        backend, calls = self.make_backend(lambda i, a: completed(stdout=response))
        result = backend.append_row("TASK!A1:J1", ["T-002", "now", "pickle-1", "chatgpt",
                                                   "R-2", "RESEARCH", "설명", "HIGH", "OPEN", ""])
        self.assertEqual(result.updated_range, "TASK!A4:J4")
        self.assertEqual(result.updated_rows, 1)
        args = calls[0]
        self.assertEqual(args[:4], ["sheets", "append", TEST_SHEET_ID, "TASK!A1:J1"])
        self.assertIn("--values-json", args)
        values_json = args[args.index("--values-json") + 1]
        self.assertEqual(json.loads(values_json)[0][0], "T-002")
        self.assertIn("--input", args)
        self.assertIn("RAW", args)

    def test_update_and_clear_commands(self):
        backend, calls = self.make_backend(lambda i, a: completed(stdout=self.envelope(data={})))
        backend.update_values("TASK!I2:J2", [["DONE", "ref"]])
        backend.clear_range("TASK!A4:J4")
        self.assertEqual(calls[0][:4], ["sheets", "update", TEST_SHEET_ID, "TASK!I2:J2"])
        self.assertEqual(json.loads(calls[0][calls[0].index("--values-json") + 1]), [["DONE", "ref"]])
        self.assertEqual(calls[1][:4], ["sheets", "clear", TEST_SHEET_ID, "TASK!A4:J4"])

    def test_missing_sheet_id_rejected(self):
        with self.assertRaises(SheetsError):
            GogSheetsBackend("")


class RetryAfterParsingTests(unittest.TestCase):
    def test_variants(self):
        self.assertEqual(parse_retry_after("Please retry in 30s"), 30.0)
        self.assertEqual(parse_retry_after("Retry-After: 12"), 12.0)
        self.assertEqual(parse_retry_after("try again in 1.5 seconds"), 1.5)
        self.assertIsNone(parse_retry_after("no timing here"))


if __name__ == "__main__":
    unittest.main()
