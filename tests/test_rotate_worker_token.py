"""GPT-DEV-038: safe worker token expiry check & rotation helper (scripts/rotate_worker_token.py)."""
from __future__ import annotations

import contextlib
import io
import json
import secrets
import tempfile
import unittest
from pathlib import Path

from scripts import issue_worker_token as issuer
from scripts import rotate_worker_token as rot

NOW = 1_800_000_000.0


def _entry(token_id="wt-old", worker_id="win-pc-01", agent_id="pickle-1", expires_at=None, revoked=False):
    raw = "wt_" + secrets.token_urlsafe(32)
    return raw, {
        "token_id": token_id,
        "sha256": issuer.sha256_hex(raw),
        "expires_at": int(expires_at if expires_at is not None else NOW + 12 * 3600),
        "scopes": ["worker:poll", "worker:report"],
        "worker_id": worker_id,
        "agent_id": agent_id,
        **({"revoked": True} if revoked else {}),
    }


class CheckExpiryTests(unittest.TestCase):
    def test_reports_ok_expiring_expired_revoked_and_needs_rotation(self):
        _, ok_entry = _entry("wt-ok", expires_at=NOW + 72 * 3600)
        _, soon = _entry("wt-soon", worker_id="win-pc-02", expires_at=NOW + 3600)
        data = {"tokens": [ok_entry, soon]}
        report = rot.check_expiry(data, now=NOW, warn_hours=24)
        by_id = {t["token_id"]: t for t in report["tokens"]}
        self.assertEqual(by_id["wt-ok"]["state"], "ok")
        self.assertEqual(by_id["wt-soon"]["state"], "expiring")
        self.assertTrue(report["needs_rotation"], "an expiring token needs rotation")
        # filtering to the healthy worker only -> no rotation
        report2 = rot.check_expiry(data, now=NOW, warn_hours=24, worker_id="win-pc-01", agent_id="pickle-1")
        self.assertFalse(report2["needs_rotation"])
        self.assertEqual(report2["active_count"], 1)

        _, expired = _entry("wt-exp", expires_at=NOW - 10)
        report3 = rot.check_expiry({"tokens": [expired]}, now=NOW)
        self.assertEqual(report3["tokens"][0]["state"], "expired")
        self.assertTrue(report3["needs_rotation"])

        _, revoked = _entry("wt-rev", revoked=True)
        report4 = rot.check_expiry({"tokens": [revoked]}, now=NOW)
        self.assertEqual(report4["tokens"][0]["state"], "revoked")
        self.assertTrue(report4["needs_rotation"])

        report5 = rot.check_expiry(None, now=NOW)
        self.assertTrue(report5["needs_rotation"])
        self.assertEqual(report5["tokens"], [])

    def test_summary_never_contains_hash_or_raw_token(self):
        raw, entry = _entry("wt-ok", expires_at=NOW + 72 * 3600)
        report = rot.check_expiry({"tokens": [entry]}, now=NOW)
        blob = json.dumps(report, ensure_ascii=False)
        self.assertNotIn(raw, blob)
        self.assertNotIn(entry["sha256"], blob)
        self.assertEqual(report["tokens"][0]["hash_prefix"], entry["sha256"][:12])


class RotateTests(unittest.TestCase):
    def test_rotate_revokes_only_same_binding_and_returns_hash_only_registry(self):
        raw_old, old_same = _entry("wt-old-same", worker_id="win-pc-01", agent_id="pickle-1")
        _, other_agent = _entry("wt-other-agent", worker_id="win-pc-02", agent_id="pickle-2")
        _, already = _entry("wt-already-revoked", revoked=True)
        new_raw = "wt_" + secrets.token_urlsafe(32)

        raw, entry, merged, revoked_ids = rot.rotate(
            {"tokens": [old_same, other_agent, already]},
            worker_id="win-pc-01", agent_id="pickle-1", ttl_hours=12,
            now=NOW, token_factory=lambda: new_raw,
        )
        self.assertEqual(raw, new_raw)
        self.assertEqual(revoked_ids, ["wt-old-same"])
        by_id = {t["token_id"]: t for t in merged["tokens"]}
        self.assertTrue(by_id["wt-old-same"]["revoked"])
        self.assertEqual(by_id["wt-old-same"]["revoked_reason"], "rotated")
        self.assertNotIn("revoked", by_id["wt-other-agent"])
        self.assertTrue(by_id["wt-already-revoked"]["revoked"])
        self.assertEqual(entry["worker_id"], "win-pc-01")
        self.assertEqual(entry["agent_id"], "pickle-1")
        self.assertEqual(entry["expires_at"], int(NOW + 12 * 3600))
        self.assertEqual(entry["sha256"], issuer.sha256_hex(new_raw))
        blob = json.dumps(merged, ensure_ascii=False)
        self.assertNotIn(new_raw, blob)
        for entry_item in merged["tokens"]:
            for forbidden in ("token", "raw", "secret", "plaintext", "value"):
                self.assertNotIn(forbidden, entry_item, entry_item)
        self.assertEqual(len(merged["tokens"]), 4)

    def test_rotate_requires_bound_worker_and_agent(self):
        with self.assertRaises(issuer.TokenIssueError):
            rot.rotate(None, worker_id="", agent_id="pickle-1", now=NOW)
        with self.assertRaises(issuer.TokenIssueError):
            rot.rotate(None, worker_id="win-pc-01", agent_id="", now=NOW)

    def test_explicit_token_id_is_revoked_too(self):
        _, same = _entry("wt-a")
        _, other = _entry("wt-b", worker_id="win-pc-02", agent_id="pickle-2")
        _raw, _entry_new, merged, revoked = rot.rotate(
            {"tokens": [same, other]}, worker_id="win-pc-01", agent_id="pickle-1",
            now=NOW, revoke_token_ids=["wt-b"],
        )
        self.assertEqual(sorted(revoked), ["wt-a", "wt-b"])
        by_id = {t["token_id"]: t for t in merged["tokens"]}
        self.assertTrue(by_id["wt-b"]["revoked"])


class RotateCliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = Path(self._tmp.name) / "worker_tokens.json"

    def _run(self, argv, **kw):
        buf = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            code = rot.main(["--out", str(self.out), *argv], **kw)
        return code, buf.getvalue(), err.getvalue()

    def test_check_expiry_exit_codes(self):
        code, _out, _err = self._run(["--check-expiry"], clock=lambda: NOW)
        self.assertEqual(code, 3, "missing registry means rotation is needed")
        self.assertIn('"registry_found": false', _out)

        _, entry = _entry("wt-1", expires_at=NOW + 72 * 3600)
        self.out.write_text(json.dumps({"version": 1, "tokens": [entry]}), encoding="utf-8")
        code, out, _err = self._run(["--check-expiry"], clock=lambda: NOW)
        self.assertEqual(code, 0, out)
        self.assertFalse(json.loads(out)["needs_rotation"])

        _, soon = _entry("wt-2", expires_at=NOW + 600)
        self.out.write_text(json.dumps({"version": 1, "tokens": [entry, soon]}), encoding="utf-8")
        code, out, _err = self._run(["--check-expiry", "--warn-hours", "24"], clock=lambda: NOW)
        self.assertEqual(code, 3, out)
        self.assertTrue(json.loads(out)["needs_rotation"])

    def test_rotate_cli_sets_env_only_and_never_prints_raw_token(self):
        raw_old, old_entry = _entry("wt-old", expires_at=NOW + 600)
        self.out.write_text(json.dumps({"version": 1, "tokens": [old_entry]}), encoding="utf-8")
        new_raw = "wt_" + secrets.token_urlsafe(32)
        captured = {}

        def runner(command, **kwargs):
            captured["command"] = command
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

        def fake_build(**kwargs):
            return issuer.build_token(**kwargs, token_factory=lambda: new_raw)

        code, out, err = self._run(
            ["--rotate", "--worker-id", "win-pc-01", "--agent-id", "pickle-1",
             "--ttl-hours", "12", "--set-env", "--print-gas-json"],
            generator=fake_build, env_runner=runner, clock=lambda: NOW,
        )
        self.assertEqual(code, 0, err + out)
        self.assertNotIn(new_raw, out, "raw token must never be printed")
        self.assertNotIn(new_raw, self.out.read_text(encoding="utf-8"))
        self.assertEqual(captured["command"], ["setx", "AI_LAB_WORKER_TOKEN", new_raw])
        lines = out.strip().splitlines()
        summary = json.loads("\n".join(lines[:-1]))
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["revoked_token_ids"], ["wt-old"])
        self.assertEqual(summary["worker_id"], "win-pc-01")
        self.assertEqual(summary["agent_id"], "pickle-1")
        # the last line is the compact gas json (hashes only)
        gas_line = lines[-1]
        gas = json.loads(gas_line)
        self.assertEqual(len(gas["tokens"]), 2)
        self.assertNotIn(new_raw, gas_line)
        saved = json.loads(self.out.read_text(encoding="utf-8"))
        by_id = {t["token_id"]: t for t in saved["tokens"]}
        self.assertTrue(by_id["wt-old"]["revoked"])
        new_entries = [t for t in saved["tokens"] if t["token_id"] != "wt-old"]
        self.assertEqual(len(new_entries), 1)
        self.assertEqual(new_entries[0]["sha256"], issuer.sha256_hex(new_raw))

    def test_rotate_without_binding_is_an_error(self):
        code, _out, err = self._run(["--rotate", "--worker-id", "win-pc-01"])
        self.assertEqual(code, 2)
        self.assertIn("agent-id", err)


if __name__ == "__main__":
    unittest.main()
