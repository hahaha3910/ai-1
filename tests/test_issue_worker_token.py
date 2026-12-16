"""Tests for scripts/issue_worker_token.py (GPT-DEV-032).

Checks that only hashes land in files/stdout, that the raw token goes to the
environment variable path alone, and that unsafe targets are refused.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import issue_worker_token as issuer  # noqa: E402


class FixedRunner:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))

        class Result:
            returncode = 0

        return Result()


class BuildTokenTests(unittest.TestCase):
    def test_entry_has_hash_only(self):
        raw, entry = issuer.build_token(scopes=["worker:poll"], ttl_hours=2, now=1_700_000_000,
                                        worker_id="win-pc-01", agent_id="pickle-1")
        self.assertTrue(raw.startswith("wt_"))
        self.assertGreaterEqual(len(raw), issuer.MIN_TOKEN_LENGTH)
        self.assertEqual(entry["sha256"], issuer.sha256_hex(raw))
        self.assertEqual(entry["expires_at"], 1_700_000_000 + 7200)
        self.assertEqual(entry["scopes"], ["worker:poll"])
        self.assertEqual(entry["worker_id"], "win-pc-01")
        self.assertEqual(entry["agent_id"], "pickle-1")
        for forbidden in ("token", "raw", "secret"):
            self.assertNotIn(forbidden, entry)
        self.assertNotIn(raw, json.dumps(entry))

    def test_worker_and_agent_binding_required(self):
        with self.assertRaises(issuer.TokenIssueError):
            issuer.build_token(worker_id="", agent_id="pickle-1")
        with self.assertRaises(issuer.TokenIssueError):
            issuer.build_token(worker_id="win-pc-01", agent_id="")
        with self.assertRaises(issuer.TokenIssueError):
            issuer.build_token(worker_id="WIN-PC-01", agent_id="pickle-1")
        with self.assertRaises(issuer.TokenIssueError):
            issuer.build_token(worker_id="win-pc-01", agent_id="bad agent!")

    def test_scopes_are_deduplicated_and_validated(self):
        _, entry = issuer.build_token(scopes=["worker:poll", "worker:poll", "worker:report"],
                                      worker_id="win-pc-01", agent_id="pickle-1")
        self.assertEqual(entry["scopes"], ["worker:poll", "worker:report"])
        with self.assertRaises(issuer.TokenIssueError):
            issuer.build_token(scopes=["admin:all"], worker_id="win-pc-01", agent_id="pickle-1")
        with self.assertRaises(issuer.TokenIssueError):
            issuer.build_token(scopes=[], worker_id="win-pc-01", agent_id="pickle-1")

    def test_ttl_bounds(self):
        for value in (0, -1, issuer.MAX_TTL_HOURS + 1):
            with self.assertRaises(issuer.TokenIssueError):
                issuer.build_token(ttl_hours=value, worker_id="win-pc-01", agent_id="pickle-1")
        with self.assertRaises(issuer.TokenIssueError):
            issuer.build_token(ttl_hours="abc", worker_id="win-pc-01", agent_id="pickle-1")

    def test_short_generated_token_rejected(self):
        with self.assertRaises(issuer.TokenIssueError):
            issuer.build_token(token_factory=lambda: "short", worker_id="win-pc-01", agent_id="pickle-1")


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "worker_tokens.json"

    def test_roundtrip_and_merge_cap(self):
        data = issuer.load_registry(self.path)
        for index in range(issuer.MAX_REGISTRY_ENTRIES + 5):
            _, entry = issuer.build_token(worker_id="win-pc-01", agent_id="pickle-1")
            entry["token_id"] = f"wt-{index:04d}"
            data = issuer.merge_registry(data, entry)
        issuer.write_registry(self.path, data)
        loaded = issuer.load_registry(self.path)
        self.assertEqual(len(loaded["tokens"]), issuer.MAX_REGISTRY_ENTRIES)
        self.assertEqual(loaded["tokens"][-1]["token_id"], f"wt-{issuer.MAX_REGISTRY_ENTRIES + 4:04d}")

    def test_registry_rejects_plaintext(self):
        self.path.write_text(json.dumps({"tokens": [{"token_id": "wt-1", "token": "x" * 40}]}), encoding="utf-8")
        with self.assertRaises(issuer.TokenIssueError):
            issuer.load_registry(self.path)

    def test_refuses_path_inside_git_repo(self):
        target = REPO_ROOT / "worker_tokens.json"
        with self.assertRaises(issuer.TokenIssueError):
            issuer.write_registry(target, {"version": 1, "tokens": []})
        self.assertFalse(target.exists())

    @unittest.skipIf(os.name == "nt", "POSIX mode bits only")
    def test_file_mode_is_owner_only(self):
        issuer.write_registry(self.path, {"version": 1, "tokens": []})
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)


class MainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "tokens.json"
        self.raw = "wt_" + "A" * 43

    def generator(self, *, scopes, ttl_hours, worker_id, agent_id):
        return issuer.build_token(
            scopes=scopes, ttl_hours=ttl_hours, worker_id=worker_id, agent_id=agent_id,
            token_factory=lambda: self.raw,
        )

    def capture(self, argv, **kwargs):
        import contextlib
        import io

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = issuer.main(argv, generator=self.generator, **kwargs)
        return code, out.getvalue(), err.getvalue()

    def issue_argv(self, *extra):
        return ["--out", str(self.out), "--worker-id", "win-pc-01", "--agent-id", "pickle-1", *extra]

    def test_raw_token_never_printed(self):
        code, stdout, stderr = self.capture(self.issue_argv())
        self.assertEqual(code, 0)
        self.assertNotIn(self.raw, stdout)
        self.assertNotIn(self.raw, stderr)
        self.assertIn("token_id", stdout)
        saved = self.out.read_text(encoding="utf-8")
        self.assertNotIn(self.raw, saved)
        entries = json.loads(saved)["tokens"]
        self.assertEqual(entries[0]["sha256"], issuer.sha256_hex(self.raw))
        self.assertEqual(entries[0]["worker_id"], "win-pc-01")
        self.assertEqual(entries[0]["agent_id"], "pickle-1")

    def test_binding_flags_required_on_issue(self):
        code, _, stderr = self.capture(["--out", str(self.out)])
        self.assertEqual(code, 2)
        self.assertIn("--worker-id", stderr)
        self.assertFalse(self.out.exists())
        code, _, stderr = self.capture(["--out", str(self.out), "--worker-id", "win-pc-01"])
        self.assertEqual(code, 2)
        self.assertIn("--agent-id", stderr)
        self.assertFalse(self.out.exists())

    def test_set_env_receives_token_and_stdout_stays_clean(self):
        runner = FixedRunner()
        code, stdout, _ = self.capture(self.issue_argv("--set-env"), env_runner=runner)
        self.assertEqual(code, 0)
        self.assertEqual(runner.calls, [["setx", issuer.ENV_VAR, self.raw]])
        self.assertNotIn(self.raw, stdout)
        payload = json.loads(stdout)
        self.assertTrue(payload["env"]["applied"])
        self.assertEqual(payload["env"]["name"], issuer.ENV_VAR)

    def test_set_env_refused_on_non_windows(self):
        if sys.platform == "win32":
            self.skipTest("Windows host")
        code, _, stderr = self.capture(self.issue_argv("--set-env"))
        self.assertEqual(code, 2)
        self.assertIn("Windows", stderr)
        self.assertNotIn(self.raw, stderr)

    def test_list_and_revoke(self):
        self.capture(self.issue_argv())
        code, stdout, _ = self.capture(["--out", str(self.out), "--list"])
        self.assertEqual(code, 0)
        token_id = json.loads(stdout)["tokens"][0]["token_id"]
        code, stdout, _ = self.capture(["--out", str(self.out), "--revoke", token_id])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["revoked"], token_id)
        entries = json.loads(self.out.read_text(encoding="utf-8"))["tokens"]
        self.assertTrue(entries[0]["revoked"])

    def test_revoke_unknown_token(self):
        code, _, stderr = self.capture(["--out", str(self.out), "--revoke", "wt-missing"])
        self.assertEqual(code, 2)
        self.assertIn("wt-missing", stderr)

    def test_gas_json_is_hash_only(self):
        code, stdout, _ = self.capture(self.issue_argv("--print-gas-json"))
        self.assertEqual(code, 0)
        self.assertNotIn(self.raw, stdout)
        last_line = stdout.strip().splitlines()[-1]
        gas = json.loads(last_line)
        self.assertEqual(len(gas["tokens"]), 1)
        self.assertEqual(len(gas["tokens"][0]["sha256"]), 64)
        self.assertEqual(gas["tokens"][0]["worker_id"], "win-pc-01")
        self.assertEqual(gas["tokens"][0]["agent_id"], "pickle-1")

    def test_bad_scope_rejected_by_parser(self):
        with self.assertRaises(SystemExit):
            self.capture(["--out", str(self.out), "--scope", "admin:all"])


if __name__ == "__main__":
    unittest.main()
