"""Checks for the offline sheet -> command-center snapshot exporter.

Target: tools/export_command_center_snapshot.py
Output must stay compatible with command-center-mobile/sample_snapshot.json and with the
guards in command-center-mobile/app.js (standard library unittest only; no network).
"""
from __future__ import annotations

import ast
import csv
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "tools" / "export_command_center_snapshot.py"
APP_DIR = REPO_ROOT / "command-center-mobile"
SAMPLE = APP_DIR / "sample_snapshot.json"
APP_JS = APP_DIR / "app.js"
DOC = REPO_ROOT / "docs" / "CMD_CENTER_EXPORTER_1222.md"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import export_command_center_snapshot as exporter  # noqa: E402

KST = timezone(timedelta(hours=9))
NOW = "2026-12-22T01:00:00+09:00"
NOW_DT = datetime(2026, 12, 22, 1, 0, 0, tzinfo=KST)

TASK_HEADER = [
    "id",
    "created_at",
    "from_ai",
    "to_ai",
    "research_id",
    "task_type",
    "instruction",
    "priority",
    "status",
    "output_ref",
    "parent_task_id",
    "depth",
]
MESSAGE_HEADER = [
    "msg_id",
    "created_at",
    "sender_id",
    "target_id",
    "research_id",
    "msg_type",
    "content",
    "round_count",
    "dedup_key",
]
AGENT_HEADER = ["agent_id", "display_name", "role", "connection_type", "is_connected", "last_verified_at", "capabilities", "notes"]

# Same eight rules as SENSITIVE_PATTERNS in command-center-mobile/app.js.
# The app blocks import when any of them matches the snapshot text.
# JS `\b` is ASCII-only ([A-Za-z0-9_]); Python's `\b` treats Korean as a word character,
# so the two `\b` rules are written here with an equivalent ASCII JS-word-boundary
# translation. JS `\b` holds on either side of a word char, so the end boundary must be
# after a word char (`(?<=[A-Za-z0-9_])(?![A-Za-z0-9_])`); a trailing `-` is NOT a boundary
# (PKL3-RP-080 N-01: '0' + '-' * 42 is not a long-token match in app.js).
# JS `\s` also includes U+FEFF (and excludes \x1c-\x1f/\x85), so phone separators use the
# same explicit JS whitespace class as the exporter.
JS_SPACE_CLASS = r" \t\n\v\f\r\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
JS_WORD_BOUNDARY = r"(?:(?<![A-Za-z0-9_])(?=[A-Za-z0-9_])|(?<=[A-Za-z0-9_])(?![A-Za-z0-9_]))"
APP_JS_PATTERNS = {
    "api-key": r"AIza[0-9A-Za-z_\-]{16,}",
    "github-token": r"(?:ghp|gho|ghu|ghs|ghr|github_pat)_[0-9A-Za-z_]{16,}",
    "private-key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "bearer": r"Bearer[ \t]+[A-Za-z0-9._\-]{16,}",
    "slack-token": r"xox[baprs]-[0-9A-Za-z\-]{10,}",
    "email": r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}",
    "phone-kr": r"(?<![A-Za-z0-9_])01[016789][\-" + JS_SPACE_CLASS + r".]?[0-9]{3,4}[\-" + JS_SPACE_CLASS + r".]?[0-9]{4}(?![A-Za-z0-9_])",
    "long-token": JS_WORD_BOUNDARY + r"(?=[A-Za-z0-9_\-]{32,}" + JS_WORD_BOUNDARY + r")(?=[A-Za-z0-9_\-]*[0-9])[A-Za-z0-9_\-]{32,}" + JS_WORD_BOUNDARY,
}

DANGEROUS_KEYS = {"__proto__", "constructor", "prototype"}


def _secret_values() -> dict[str, str]:
    """Synthetic secret-like values built at runtime (repository scan stays clean)."""
    return {
        "sk": "sk-" + "A1b2C3d4E5f6G7h8I9j0",
        "google": "AI" + "za" + "A1b2C3d4E5f6G7h8I9j0K1l2",
        "ghp": "gh" + "p_" + "B1c2D3e4F5g6H7i8J9k0L1m2",
        "pat": "github_" + "pat_" + "C1d2E3f4G5h6I7j8K9l0",
        "bearer": "Bearer " + "a1b2c3d4e5f6g7h8",
        "private_key": "-----BE" + "GIN RSA PRIVATE" + " KEY-----",
        "email": "syn" + chr(64) + "example.invalid",
        "phone": "0" + "10-" + "1234-" + "5678",
        "long_token": "k8F2mQ9xZ7pL4vN6rT1wY3bH5jC0sD8e",
    }


def _task_row(**overrides) -> dict[str, str]:
    row = {
        "id": "T-001",
        "created_at": "2026-12-21T10:00:00+09:00",
        "from_ai": "pickle-1",
        "to_ai": "chatgpt",
        "research_id": "COMMAND_CENTER",
        "task_type": "BUILD",
        "instruction": "합성 과제",
        "priority": "HIGH",
        "status": "OPEN",
        "output_ref": "",
        "parent_task_id": "",
        "depth": "0",
    }
    row.update(overrides)
    return row


def _message_row(**overrides) -> dict[str, str]:
    row = {
        "msg_id": "MSG-001",
        "created_at": "2026-12-21T10:00:00+09:00",
        "sender_id": "pickle-1",
        "target_id": "ALL",
        "research_id": "COMMAND_CENTER",
        "msg_type": "REPORT",
        "content": "합성 메시지",
        "round_count": "0",
        "dedup_key": "d-001",
    }
    row.update(overrides)
    return row


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )


def _write_delimited(path: Path, header: list[str], rows: list[dict[str, str]], delimiter: str = ",", encoding: str = "utf-8") -> None:
    with open(path, "w", encoding=encoding, newline="") as handle:
        writer = csv.writer(handle, delimiter=delimiter)
        writer.writerow(header)
        for row in rows:
            writer.writerow([row.get(col, "") for col in header])


def _app_scan(text: str) -> list[str]:
    hits: list[str] = []
    for kind, source in APP_JS_PATTERNS.items():
        for match in re.finditer(source, text):
            if match.group(0):
                hits.append(kind)
    return sorted(set(hits))


def _app_redact_like(text: str) -> str:
    """app.js redactSensitive와 같은 순서·패턴으로 바꾼 결과(라벨은 [REDACTED]로 정규화)."""
    out = text
    for _kind, source in APP_JS_PATTERNS.items():
        out = re.sub(source, "[REDACTED]", out)
    return out


def _app_scan_findings(text: str) -> list[tuple[str, str]]:
    """(kind, maskPreview) 목록 — app.js scanSensitiveText와 같은 순서·형식."""
    out: list[tuple[str, str]] = []
    for kind, source in APP_JS_PATTERNS.items():
        for match in re.finditer(source, text):
            token = match.group(0)
            if not token:
                continue
            preview = "••••" if len(token) <= 4 else token[:4] + "••••••"
            out.append((kind, preview))
            if len(out) >= 20:
                return out
    return out


def _exporter_scan_findings(text: str) -> list[tuple[str, str]]:
    """scan_sensitive_text를 app.js 8종과 같은 형식으로. app.js에 없는 api-key-sk는 뺀다."""
    out: list[tuple[str, str]] = []
    for finding in exporter.scan_sensitive_text(text):
        if finding["kind"] not in APP_JS_PATTERNS:
            continue
        token = text[finding["start"]:finding["start"] + finding["length"]]
        preview = "••••" if len(token) <= 4 else token[:4] + "••••••"
        out.append((finding["kind"], preview))
    return out


def _walk_keys(value) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            keys.add(key)
            keys.update(_walk_keys(child))
    elif isinstance(value, list):
        for child in value:
            keys.update(_walk_keys(child))
    return keys


def _export_text(task_rows=None, message_rows=None, agent_rows=None, **kwargs) -> tuple[dict, str]:
    snap = exporter.build_snapshot(
        task_rows,
        message_rows,
        agent_rows,
        generated_at=kwargs.pop("generated_at", NOW),
        **kwargs,
    )
    text = exporter.serialize_snapshot(snap)
    return json.loads(text), text


class ExporterStaticGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source = SCRIPT.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)

    def test_script_exists_and_compiles(self):
        self.assertTrue(SCRIPT.is_file())
        self.assertGreater(SCRIPT.stat().st_size, 1000)

    def test_stdlib_imports_only(self):
        allowed = {
            "__future__",
            "argparse",
            "csv",
            "io",
            "json",
            "math",
            "os",
            "re",
            "sys",
            "tempfile",
            "datetime",
            "pathlib",
            "typing",
        }
        imported: set[str] = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertTrue(imported, "no imports found")
        self.assertEqual(imported - allowed, set())

    def test_no_network_or_shell_tokens_in_source(self):
        for token in (
            "urllib",
            "socket",
            "http.client",
            "requests",
            "urllib3",
            "httpx",
            "urlopen",
            "subprocess",
            "ftplib",
            "smtplib",
            "websocket",
            "http://",
            "https://",
        ):
            self.assertNotIn(token, self.source, token)

    def test_core_guards_and_constants_present(self):
        self.assertEqual(exporter.SCHEMA_ID, "command-center-mobile.snapshot.v1")
        self.assertEqual(exporter.STALE_THRESHOLD_HOURS, 72)
        for key in DANGEROUS_KEYS:
            self.assertIn(key, exporter.DANGEROUS_KEYS)
        self.assertIn("[REDACTED]", self.source)
        self.assertIn("command-center-mobile", self.source)
        for kind in (
            "private-key",
            "bearer",
            "api-key-sk",
            "google-api-key",
            "github-token",
            "email",
            "phone-kr",
            "long-token",
        ):
            self.assertIn(kind, self.source, kind)

    def test_script_has_main_guard(self):
        self.assertIn('if __name__ == "__main__":', self.source)


class ParsingTests(unittest.TestCase):
    def test_csv_parsing_with_bom_and_quoted_comma(self):
        text = '\ufeffid,status,instruction\r\nT-1,OPEN,"쉼표, 포함"\r\n'
        rows = exporter.parse_rows(text, "csv")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "T-1")
        self.assertEqual(rows[0]["instruction"], "쉼표, 포함")

    def test_tsv_parsing(self):
        text = "id\tstatus\tinstruction\nT-1\tIN_PROGRESS\t탭 구분\t값\n"
        rows = exporter.parse_rows(text, "tsv")
        # Extra cells beyond the header are ignored.
        self.assertEqual(rows[0]["status"], "IN_PROGRESS")
        self.assertEqual(rows[0]["instruction"], "탭 구분")

    def test_json_array_and_object_forms(self):
        rows = [_task_row(id="T-1"), _task_row(id="T-2")]
        parsed_array = exporter.parse_rows(json.dumps(rows), "json")
        self.assertEqual([r["id"] for r in parsed_array], ["T-1", "T-2"])

        parsed_object = exporter.parse_rows(json.dumps({"tasks": rows}), "json", source_name="tasks.json")
        self.assertEqual([r["id"] for r in parsed_object], ["T-1", "T-2"])

        messages = [_message_row(msg_id="M-1"), _message_row(msg_id="M-2")]
        parsed_messages = exporter.parse_rows(json.dumps({"messages": messages}), "json", source_name="messages.json")
        self.assertEqual([r["msg_id"] for r in parsed_messages], ["M-1", "M-2"])

    def test_auto_mode_detection_by_extension_and_sniffing(self):
        csv_text = "id,status\nT-1,OPEN\n"
        tsv_text = "id\tstatus\nT-1\tOPEN\n"
        json_text = json.dumps([{"id": "T-1", "status": "OPEN"}])
        self.assertEqual(exporter.detect_mode("tasks.csv", csv_text), "csv")
        self.assertEqual(exporter.detect_mode("tasks.tsv", tsv_text), "tsv")
        self.assertEqual(exporter.detect_mode("tasks.json", json_text), "json")
        self.assertEqual(exporter.detect_mode("export.txt", csv_text), "csv")
        self.assertEqual(exporter.detect_mode("export.txt", tsv_text), "tsv")
        self.assertEqual(exporter.detect_mode("export.txt", json_text), "json")
        self.assertEqual(len(exporter.parse_rows(csv_text, "auto", source_name="x.txt")), 1)

    def test_csv_field_over_limit_raises_export_error(self):
        text = "id,status,instruction\nT-1,OPEN," + ("A" * 200000) + "\n"
        with self.assertRaises(exporter.ExportError) as ctx:
            exporter.parse_rows(text, "csv")
        self.assertIn("CSV", str(ctx.exception))
        self.assertNotIn("AAAA", str(ctx.exception))

    def test_cr_only_csv_parses(self):
        rows = exporter.parse_rows("id,status,instruction\rT-1,OPEN,값\rT-2,DONE,b\r", "csv")
        self.assertEqual([r["id"] for r in rows], ["T-1", "T-2"])
        self.assertEqual(rows[0]["instruction"], "값")
        self.assertEqual(rows[1]["status"], "DONE")

    def test_lone_surrogate_fails_closed(self):
        parsed = exporter.parse_rows('[{"id":"T1","status":"OPEN","instruction":"x\\ud800y"}]', "json")
        snap = exporter.build_snapshot(parsed, None, generated_at=NOW)
        with self.assertRaises(exporter.ExportError):
            exporter.serialize_snapshot(snap)
        with self.assertRaises(exporter.ExportError):
            exporter.parse_rows("id,status\nT-1,\ud800\n", "csv")

    def test_empty_inputs_fail_closed(self):
        with self.assertRaises(exporter.ExportError):
            exporter.parse_rows("", "csv")
        with self.assertRaises(exporter.ExportError):
            exporter.parse_rows("   \n  \n", "csv")
        with self.assertRaises(exporter.ExportError):
            exporter.parse_rows("id,status\n", "csv")  # header only
        with self.assertRaises(exporter.ExportError):
            exporter.parse_rows("id\tstatus\n", "tsv")
        with self.assertRaises(exporter.ExportError):
            exporter.parse_rows("", "json")
        with self.assertRaises(exporter.ExportError):
            exporter.parse_rows("[]", "json")
        with self.assertRaises(exporter.ExportError):
            exporter.parse_rows('{"meta": 1}', "json")

    def test_malformed_json_error_does_not_echo_input(self):
        text = '{"tasks": [{"id": "T-1", "instruction": "SECRET_MARKER_ABC oops"}]'
        with self.assertRaises(exporter.ExportError) as ctx:
            exporter.parse_rows(text, "json")
        self.assertIn("줄", str(ctx.exception))
        self.assertNotIn("SECRET_MARKER_ABC", str(ctx.exception))

    def test_missing_required_columns_fail_closed(self):
        with self.assertRaises(exporter.ExportError) as ctx:
            exporter.build_snapshot([{"status": "OPEN"}], None, generated_at=NOW)
        self.assertIn("id", str(ctx.exception))
        with self.assertRaises(exporter.ExportError) as ctx:
            exporter.build_snapshot([{"id": "T-1"}], None, generated_at=NOW)
        self.assertIn("status", str(ctx.exception))
        with self.assertRaises(exporter.ExportError) as ctx:
            exporter.build_snapshot(None, [{"content": "x"}], generated_at=NOW)
        self.assertIn("msg_id", str(ctx.exception))
        with self.assertRaises(exporter.ExportError):
            exporter.build_snapshot([], [], generated_at=NOW)
        with self.assertRaises(exporter.ExportError):
            exporter.build_snapshot(None, None, generated_at=NOW)

    def test_blank_required_value_fails_closed(self):
        with self.assertRaises(exporter.ExportError):
            exporter.build_snapshot([_task_row(id="")], None, generated_at=NOW)
        with self.assertRaises(exporter.ExportError):
            exporter.build_snapshot([_task_row(status="")], None, generated_at=NOW)
        with self.assertRaises(exporter.ExportError):
            exporter.build_snapshot(None, [_message_row(msg_id="")], generated_at=NOW)

    def test_oversized_input_rejected(self):
        too_big = "a" * (5 * 1024 * 1024 + 1)
        with self.assertRaises(exporter.ExportError):
            exporter.parse_rows(too_big, "csv")


class RedactionTests(unittest.TestCase):
    def test_redaction_rules_use_ascii_word_boundaries_not_python_unicode_b(self):
        for kind, pattern in exporter._SENSITIVE_RULES + exporter._APP_PARITY_RULES:
            self.assertNotIn(r"\b", pattern.pattern, kind)
        rules = dict(exporter._APP_PARITY_RULES)
        self.assertIn("(?<![A-Za-z0-9_])", rules["phone-kr"].pattern)
        self.assertIn("(?![A-Za-z0-9_])", rules["phone-kr"].pattern)
        # PKL3-RP-080 N-01: long-token 끝 경계는 반드시 단어문자 뒤여야 한다(하이픈 끝 제외).
        self.assertIn("(?<=[A-Za-z0-9_])", rules["long-token"].pattern)
        self.assertIn("(?![A-Za-z0-9_])", rules["long-token"].pattern)
        self.assertNotIn("(?=[A-Za-z0-9_\\-]{32,}(?![A-Za-z0-9_]))", rules["long-token"].pattern)
        self.assertIn("(?<=[A-Za-z0-9_])", exporter._LONG_TOKEN_RE.pattern)
        # PKL3-RP-082 N-09/R3-01: 고엔트로피 _LONG_TOKEN_RE 시작 경계도 JS \b여야 한다.
        # 예전 (?<![A-Za-z0-9_\-])는 비단어문자 뒤 '-'에서도 시작해 하이픈을 흡수·합산했다.
        self.assertNotIn("(?<![A-Za-z0-9_\\-])", exporter._LONG_TOKEN_RE.pattern)
        self.assertTrue(exporter._LONG_TOKEN_RE.pattern.startswith(exporter._JS_WORD_BOUNDARY))
        self.assertIn("(?<![A-Za-z0-9_])(?=[A-Za-z0-9_])", exporter._LONG_TOKEN_RE.pattern)

    def test_long_token_boundary_parity_with_app_js_on_hyphen_edges(self):
        hex32 = "0123456789abcdef0123456789abcdef"
        # 앱(app.js)이 잡지 않는 모양 — 익스포터도 잡지 않아야 한다(과탐·과마스킹 0).
        for text in (
            "0" + "-" * 42,
            "1" + "-" * 42,
            hex32[:-1] + "-",  # 단어문자 31자 + 하이픈 → 경계 없음
            "aB3" + "-" * 42,
        ):
            self.assertEqual(_app_scan_findings(text), [], repr(text))
            self.assertEqual(_exporter_scan_findings(text), [], repr(text))
            redacted, count = exporter.redact_text(text)
            self.assertEqual(redacted, text, repr(text))
            self.assertEqual(count, 0, repr(text))
        # 단어문자에서 끝나는 부분이 있으면 앱과 같이 그 부분까지만 마스킹하고 하이픈은 남긴다.
        lowent_dash = "A" * 30 + "1234" + "-" * 42
        self.assertEqual(_app_scan_findings(lowent_dash), _exporter_scan_findings(lowent_dash))
        redacted, count = exporter.redact_text(lowent_dash)
        self.assertEqual(redacted, "[REDACTED]" + "-" * 42)
        self.assertEqual(count, 1)
        # 앱과 같은 스팬·횟수: 32자 뒤 하이픈은 경계에서 끝나 하이픈은 남는다.
        redacted, count = exporter.redact_text(hex32 + "-")
        self.assertEqual(redacted, "[REDACTED]-")
        self.assertEqual(count, 1)
        self.assertEqual(_app_scan_findings(hex32 + "-"), _exporter_scan_findings(hex32 + "-"))
        # 앞 하이픈은 앱과 같이 단어문자에서 시작한다('-0123…' → '0123…'부터).
        self.assertEqual(_app_scan_findings("-" + hex32), _exporter_scan_findings("-" + hex32))
        self.assertEqual(_exporter_scan_findings("-" + hex32), [("long-token", hex32[:4] + "••••••")])
        # 기존 마스킹은 유지.
        snap, out_text = _export_text([_task_row(id="T-HYPHEN", instruction="0" + "-" * 42)])
        self.assertIn("0" + "-" * 42, out_text)
        self.assertEqual(snap["meta"]["redactedCount"], 0)

    def test_long_token_structured_parity_fuzz_matches_app_rules(self):
        # PKL3-RP-080 N-01 재현용 구조화 퍼지 1,200건(고정 시드).
        import random

        rng = random.Random(20261222)
        body_chars = "abcdefACDEF0159___--- 0"
        pre_ctx = ["", "값", "a", "0", "_", "-", " ", ".", "(", "가나", "!", "/", ":", "—", "\t", "Z9_"]
        post_ctx = ["", "값", "a", "0", "_", "-", " ", ".", ")", "가나", "?", "/", ":", "—", "9Z_", "-x", "-1"]

        def body(n: int, ensure_digit: bool = True) -> str:
            chars = [rng.choice(body_chars) for _ in range(n)]
            if ensure_digit and not any(c.isdigit() for c in chars):
                chars[rng.randrange(n)] = rng.choice("0123456789")
            return "".join(chars)

        def shape(i: int) -> str:
            kind = i % 8
            pre, post = rng.choice(pre_ctx), rng.choice(post_ctx)
            if kind == 0:
                core = body(rng.randint(28, 40))
            elif kind == 1:
                core = rng.choice("01") + "-" * rng.randint(30, 50)
            elif kind == 2:
                core = body(rng.randint(20, 35)) + "-" * rng.randint(1, 15)
            elif kind == 3:
                core = "-" * rng.randint(1, 15) + body(rng.randint(20, 35))
            elif kind == 4:
                core = body(rng.randint(15, 20)) + rng.choice([" ", "", "\t", "-", "--", " - ", "_", "__"]) + body(rng.randint(15, 20))
            elif kind == 5:
                core = "aB3-" * rng.randint(4, 12)
            elif kind == 6:
                core = body(rng.randint(31, 33), ensure_digit=False)
            else:
                core = "".join(rng.choice("0123456789") for _ in range(rng.randint(30, 40))) + "-" * rng.randint(0, 8)
            return pre + core + post

        from collections import Counter

        py_only = app_only = 0
        for i in range(1200):
            text = shape(i)
            py = Counter(_exporter_scan_findings(text))
            app = Counter(_app_scan_findings(text))
            py_only += sum((py - app).values())
            app_only += sum((app - py).values())
            # 같은 스팬·횟수(순서 포함)여야 한다.
            self.assertEqual(py, app, f"case {i}: {text!r}")
        self.assertEqual(py_only, 0)
        self.assertEqual(app_only, 0)

    def test_long_token_start_boundary_parity_with_app_js_and_redact_text(self):
        # PKL3-RP-082 N-09/R3-01: _LONG_TOKEN_RE 시작 경계를 JS \b로 통일 → redact_text/앱 출력 패리티.
        tok34 = "aB3dE5fG7hI9jK1lM3nO5pQ7rS9tU1vW2x"
        tok31 = tok34[:31]
        hex32 = "0123456789abcdef0123456789abcdef"
        # (a) 토큰 앞 하이픈을 흡수하지 않고 남긴다(앱과 같은 스팬·같은 출력).
        for text, expected in (
            (" -" + tok34, " -[REDACTED]"),
            ("-" + tok34, "-[REDACTED]"),
            ("--" + tok34, "--[REDACTED]"),
            (" -" + hex32, " -[REDACTED]"),
            ("-" + hex32, "-[REDACTED]"),
        ):
            redacted, count = exporter.redact_text(text)
            self.assertEqual(redacted, expected, repr(text))
            self.assertEqual(count, 1, repr(text))
            self.assertEqual(redacted, _app_redact_like(text), repr(text))
            self.assertEqual(_app_scan_findings(text), _exporter_scan_findings(text), repr(text))
        # (b) 선행 하이픈을 32자 최소 길이에 합산하지 않는다 → 앱과 같이 미탐지.
        for text in ("-" + tok31, " -" + tok31, "--" + tok31, " -" + hex32[:31]):
            self.assertEqual(_app_scan_findings(text), [], repr(text))
            self.assertEqual(_exporter_scan_findings(text), [], repr(text))
            redacted, count = exporter.redact_text(text)
            self.assertEqual(redacted, text, repr(text))
            self.assertEqual(count, 0, repr(text))
            self.assertEqual(redacted, _app_redact_like(text), repr(text))
        # 단어문자 뒤 하이픈은 런이 단어문자에서 시작하므로 양쪽 모두 통째로 마스킹한다.
        self.assertEqual(_app_scan_findings("a-" + tok31), _exporter_scan_findings("a-" + tok31))
        redacted, count = exporter.redact_text("a-" + tok31)
        self.assertEqual(redacted, "[REDACTED]", "a-" + tok31)
        self.assertEqual(count, 1)
        self.assertEqual(redacted, _app_redact_like("a-" + tok31))
        # 기존 RP-080 회귀 방어 유지: '0'+'-'*42는 미탐지, 31자+'-'도 미탐지, 32자+'-'는 32자만.
        for text in ("0" + "-" * 42, tok31 + "-"):
            redacted, count = exporter.redact_text(text)
            self.assertEqual(redacted, text, repr(text))
            self.assertEqual(count, 0, repr(text))
            self.assertEqual(redacted, _app_redact_like(text), repr(text))
        redacted, count = exporter.redact_text(hex32 + "-")
        self.assertEqual(redacted, "[REDACTED]-")
        self.assertEqual(count, 1)
        self.assertEqual(redacted, _app_redact_like(hex32 + "-"))

    def test_long_token_redact_text_parity_fuzz_with_app_rules(self):
        # PKL3-RP-082 N-09/R3-01: redact_text 출력 vs 앱 redactSensitive(정규화) 1,500건 패리티.
        import random

        rng = random.Random(2026122209)
        body_chars = "abcdefACDEF0159___--- 0"
        pre_ctx = ["", "값", "a", "0", "_", "-", " ", ".", "(", "가나", "!", "/", ":", "—", "\t", "Z9_", "--", " -"]
        post_ctx = ["", "값", "a", "0", "_", "-", " ", ".", ")", "가나", "?", "/", ":", "—", "9Z_", "-x", "-1", "--", " -"]

        def body(n: int) -> str:
            chars = [rng.choice(body_chars) for _ in range(n)]
            if not any(c.isdigit() for c in chars):
                chars[rng.randrange(n)] = rng.choice("0123456789")
            return "".join(chars)

        mismatches = []
        for i in range(1500):
            shape = i % 10
            pre, post = rng.choice(pre_ctx), rng.choice(post_ctx)
            if shape == 0:
                core = " -" + body(rng.randint(28, 38))
            elif shape == 1:
                core = "-" * rng.randint(1, 3) + body(rng.randint(28, 36))
            elif shape == 2:
                core = body(rng.randint(28, 38))
            elif shape == 3:
                core = body(rng.randint(20, 35)) + "-" * rng.randint(1, 15)
            elif shape == 4:
                core = "-" * rng.randint(1, 15) + body(rng.randint(20, 35))
            elif shape == 5:
                core = "aB3-" * rng.randint(4, 12)
            elif shape == 6:
                core = "0-" * rng.randint(10, 25)
            elif shape == 7:
                core = "01" + "-" * rng.randint(30, 50)
            elif shape == 8:
                core = body(rng.randint(10, 16)) + rng.choice([" ", "", "\t", "-", "--", " - ", "_", "__"]) + body(rng.randint(10, 16))
            else:
                core = "a-" + body(rng.randint(25, 34))
            text = pre + core + post
            redacted, _count = exporter.redact_text(text)
            if redacted != _app_redact_like(text):
                mismatches.append(text)
        self.assertEqual(mismatches, [])

    def test_long_token_run_scanner_matches_reference_regex(self):
        # PKL3-RP-084: 런 단위 선형 스캔(_redact_long_tokens)은 기준 정규식 _LONG_TOKEN_RE.sub와
        # 출력·치환 횟수가 100% 같아야 한다(하이픈 경계·분리 세그먼트·엔트로피 경계 포함).
        import random

        def reference(text: str) -> tuple[str, int]:
            count = 0

            def _repl(match):
                nonlocal count
                token = match.group(0)
                if exporter.shannon_entropy(token) >= exporter.MIN_TOKEN_ENTROPY:
                    count += 1
                    return exporter.REDACTED
                return token

            return exporter._LONG_TOKEN_RE.sub(_repl, text), count

        hex32 = "0123456789abcdef0123456789abcdef"
        tok34 = "aB3dE5fG7hI9jK1lM3nO5pQ7rS9tU1vW2x"
        edge_cases = [
            "1-" * 20,
            "0" + "-" * 42,
            "1" + "-" * 42,
            "A" * 30 + "1234" + "-" * 42,
            " -" + tok34,
            "-" + tok34,
            "--" + tok34,
            "-" + tok34[:31],
            " -" + tok34[:31],
            "a-" + tok34[:31],
            hex32 + "-",
            "-" * 10 + "a1" * 16 + "-" * 10,
            "1-" * 20 + " " + "1-" * 20 + "a",
            ("1-" * 20 + " ") * 3,
            "0" * 40,
            "a" * 32,
        ]
        for text in edge_cases:
            self.assertEqual(exporter._redact_long_tokens(text), reference(text), repr(text))
        rng = random.Random(2026122212)
        alphabet = "aB1-_ ."
        for _ in range(600):
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(28, 60)))
            self.assertEqual(exporter._redact_long_tokens(text), reference(text), repr(text))

    def test_korean_adjacent_sk_key_and_bearer_are_redacted(self):
        secrets = _secret_values()
        bearer = "Bea" + "rer" + " " + "a1b2c3d4e5f6g7h8"
        snap, text = _export_text(
            [
                _task_row(id="T-KR-SK", instruction="토큰" + secrets["sk"]),
                _task_row(id="T-KR-BEARER", instruction="값" + bearer),
            ]
        )
        self.assertNotIn(secrets["sk"], text)
        self.assertNotIn("a1b2c3d4e5f6g7h8", text)
        self.assertIn("[REDACTED]", text)
        self.assertEqual(snap["meta"]["redactedCount"], 2)
        self.assertEqual(exporter.scan_sensitive_text(text), [])
        self.assertEqual(_app_scan(text), [])

    def test_korean_adjacent_long_tokens_are_masked_for_app_parity(self):
        lowent = "A" * 30 + "1234"
        digits = "1" * 40
        cases = [
            ("leading_low_entropy", "값" + lowent, lowent),
            ("leading_all_digits", "번호" + digits, digits),
            ("trailing_low_entropy", lowent + "값", lowent),
            ("space_control", "값 " + lowent, lowent),
        ]
        for label, instruction, token in cases:
            snap, text = _export_text([_task_row(id="T-KR-TOK", instruction=instruction)])
            self.assertNotIn(token, text, label)
            self.assertIn("[REDACTED]", text, label)
            self.assertGreaterEqual(snap["meta"]["redactedCount"], 1, label)
            self.assertEqual(exporter.scan_sensitive_text(text), [], label)
            self.assertEqual(_app_scan(text), [], label)

    def test_js_whitespace_phone_separator_is_masked(self):
        # JS `\s`는 U+FEFF를 공백으로 보지만 Python `\s`는 보지 않는다(PKL2-RP-053 F-03-GAP).
        cases = [
            "010\ufeff1234\ufeff5678",
            "010\ufeff1234-5678",
            "010-1234\ufeff5678",
            "연락\ufeff010-1234-5678",
        ]
        for phone_text in cases:
            snap, text = _export_text([_task_row(id="T-FEFF", instruction=phone_text)])
            self.assertNotIn("1234", text, repr(phone_text))
            self.assertIn("[REDACTED]", text, repr(phone_text))
            self.assertGreaterEqual(snap["meta"]["redactedCount"], 1, repr(phone_text))
            self.assertEqual(exporter.scan_sensitive_text(text), [], repr(phone_text))
            self.assertEqual(_app_scan(text), [], repr(phone_text))

    def test_email_redaction_is_linear_and_has_no_partial_leak(self):
        start = time.perf_counter()
        redacted, count = exporter.redact_text("a" * 100000)
        self.assertLess(time.perf_counter() - start, 2.0)
        self.assertEqual(redacted, "a" * 100000)
        self.assertEqual(count, 0)

        start = time.perf_counter()
        redacted, _count = exporter.redact_text("a" * 30000 + "@" + "b" * 30000)
        self.assertLess(time.perf_counter() - start, 2.0)
        self.assertEqual(redacted, "a" * 30000 + "@" + "b" * 30000)

        long_local = "a" * 100 + "@example.com"
        redacted, count = exporter.redact_text(long_local)
        self.assertEqual(redacted, "[REDACTED]")
        self.assertEqual(count, 1)
        self.assertEqual(_app_scan(redacted), [])

    def test_long_token_numeric_hyphen_runs_are_linear_not_quadratic(self):
        # PKL3-RP-084 E-02/E-03~E-05: 알파벳 없는 `'1-'*n` 런에서 문자 룩어헤드가 JS 워드 경계
        # 시작 후보마다 끝까지 재스캔해 O(n²)(9fa45a7: 100k자 41~68초)가 되던 회귀.
        # 런 단위 선형 스캔으로 O(n)이어야 하고 출력·횟수는 기존 규칙과 같아야 한다.
        text = "1-" * 50000  # 100,000자
        start = time.perf_counter()
        redacted, count = exporter.redact_text(text)
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 0.5, f"'1-'*50000: {elapsed:.3f}s")
        self.assertEqual(redacted, "[REDACTED]-")
        self.assertEqual(count, 1)

        # 문자 없는 세그먼트가 50개로 이어져도 선형이어야 한다(100,050자).
        separated = ("1-" * 1000 + " ") * 50
        start = time.perf_counter()
        redacted, count = exporter.redact_text(separated)
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 0.5, f"separated: {elapsed:.3f}s")
        self.assertEqual(redacted, "[REDACTED]- " * 50)
        self.assertEqual(count, 50)

        # 문자 룩어헤드가 세그먼트 끝에서 실패하던 혼합 입력(문자는 뒤쪽에만).
        mixed = "1-" * 4000 + " " + "1-" * 4000 + "a"
        start = time.perf_counter()
        redacted, count = exporter.redact_text(mixed)
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 0.5, f"mixed: {elapsed:.3f}s")
        self.assertEqual(redacted, "[REDACTED]- [REDACTED]")
        self.assertEqual(count, 2)

    def test_redacts_all_sensitive_kinds(self):
        secrets = _secret_values()
        task_rows = [
            _task_row(
                id="T-SEC-1",
                instruction=f"sk {secrets['sk']} google {secrets['google']} ghp {secrets['ghp']} pat {secrets['pat']}",
            ),
            _task_row(
                id="T-SEC-2",
                instruction=f"bearer {secrets['bearer']} key {secrets['private_key']} "
                f"mail {secrets['email']} tel {secrets['phone']}",
            ),
            _task_row(id="T-SEC-3", instruction=f"token {secrets['long_token']}"),
        ]
        message_rows = [_message_row(msg_id="M-SEC-1", content=f"연락처 {secrets['email']}")]
        snap, text = _export_text(task_rows, message_rows)

        for name, value in secrets.items():
            self.assertNotIn(value, text, name)
        self.assertEqual(snap["meta"]["redactedCount"], 10)
        self.assertEqual(text.count("[REDACTED]"), 10)
        self.assertEqual(exporter.scan_sensitive_text(text), [])
        self.assertEqual(_app_scan(text), [])

    def test_low_entropy_32_char_token_is_masked_for_app_parity(self):
        token = "A" * 30 + "1234"
        snap, text = _export_text([_task_row(id="T-LOW", instruction=f"값 {token}")])
        self.assertNotIn(token, text)
        self.assertEqual(snap["meta"]["redactedCount"], 1)
        self.assertEqual(exporter.scan_sensitive_text(text), [])
        self.assertEqual(_app_scan(text), [])

    def test_redaction_applies_to_agent_and_message_fields(self):
        secrets = _secret_values()
        agent_rows = [
            {
                "agent_id": "agent-x",
                "display_name": "에이전트 X",
                "role": "역할",
                "notes": f"메모 {secrets['phone']}",
                "last_verified_at": "2026-12-21T10:00:00+09:00",
            }
        ]
        message_rows = [_message_row(msg_id="M-1", content=f"키 {secrets['ghp']}")]
        snap, text = _export_text([_task_row(id="T-1", owner="agent-x")], message_rows, agent_rows)
        self.assertNotIn(secrets["phone"], text)
        self.assertNotIn(secrets["ghp"], text)
        self.assertIn("[REDACTED]", snap["agents"][0]["note"])
        self.assertEqual(snap["meta"]["redactedCount"], 2)

    def test_scan_reports_kind_without_raw_value(self):
        secrets = _secret_values()
        findings = exporter.scan_sensitive_text(f"key={secrets['google']}")
        kinds = {item["kind"] for item in findings}
        self.assertIn("api-key", kinds)
        self.assertNotIn(secrets["google"], json.dumps(findings))
        self.assertEqual(exporter.scan_sensitive_text("평범한 텍스트 1234"), [])

    def test_clean_input_reports_zero_redactions(self):
        snap, text = _export_text([_task_row(id="T-1")], [_message_row(msg_id="M-1")])
        self.assertEqual(snap["meta"]["redactedCount"], 0)
        self.assertNotIn("[REDACTED]", text)

    def test_serialize_sweep_catches_leftover_token(self):
        snap = exporter.build_snapshot([_task_row(id="T-1")], None, generated_at=NOW)
        token = "B" * 30 + "5678"
        snap["tasks"][0]["title"] = token  # bypasses field cleaning on purpose
        text = exporter.serialize_snapshot(snap)
        self.assertNotIn(token, text)
        self.assertEqual(exporter.scan_sensitive_text(text), [])
        self.assertEqual(_app_scan(text), [])
        self.assertGreaterEqual(json.loads(text)["meta"]["redactedCount"], 1)


class PrototypePollutionTests(unittest.TestCase):
    def test_dangerous_keys_dropped_from_delimited_header(self):
        text = "id,status,__proto__,constructor,prototype,instruction\nT-1,OPEN,a,b,c,본문\n"
        rows = exporter.parse_rows(text, "csv")
        self.assertEqual(set(rows[0].keys()), {"id", "status", "instruction"})
        self.assertEqual(rows[0]["instruction"], "본문")

    def test_dangerous_keys_dropped_from_json(self):
        payload = {
            "__proto__": {"polluted": True},
            "constructor": {"prototype": {"polluted": True}},
            "tasks": [
                {
                    "id": "T-1",
                    "status": "OPEN",
                    "instruction": "본문",
                    "__proto__": {"polluted": True},
                    "constructor": "x",
                    "prototype": "y",
                }
            ],
            "messages": [
                {
                    "msg_id": "M-1",
                    "content": "메시지",
                    "__proto__": {"polluted": True},
                    "constructor": "z",
                }
            ],
        }
        task_rows = exporter.parse_rows(json.dumps(payload["tasks"]), "json", source_name="tasks.json")
        message_rows = exporter.parse_rows(json.dumps(payload["messages"]), "json", source_name="messages.json")
        for row in task_rows + message_rows:
            self.assertFalse(DANGEROUS_KEYS & set(row.keys()))
        snap, text = _export_text(task_rows, message_rows)
        self.assertEqual(snap["tasks"][0]["id"], "T-1")
        self.assertNotIn("__proto__", text)
        self.assertNotIn("polluted", text)
        self.assertEqual(_walk_keys(snap) & DANGEROUS_KEYS, set())

    def test_agent_id_constructor_is_value_not_key(self):
        task_rows = [
            _task_row(id="T-1", to_ai="constructor", status="OPEN"),
            _task_row(id="T-2", to_ai="__proto__", status="DONE"),
            _task_row(id="T-3", to_ai="prototype", status="BLOCKED"),
        ]
        snap, text = _export_text(task_rows, None)
        self.assertEqual(_walk_keys(snap) & DANGEROUS_KEYS, set())
        agent_ids = [item["id"] for item in snap["aggregates"]["agents"]]
        self.assertIn("constructor", agent_ids)
        self.assertIn("__proto__", agent_ids)
        by_id = {item["id"]: item for item in snap["aggregates"]["agents"]}
        self.assertEqual(by_id["constructor"]["counts"], {"OPEN": 1, "IN_PROGRESS": 0, "BLOCKED": 0, "DONE": 0})
        self.assertEqual(by_id["prototype"]["counts"]["BLOCKED"], 1)
        self.assertEqual(_app_scan(text), [])


class TimeAndStaleTests(unittest.TestCase):
    def test_stale_boundary_exactly_72_hours(self):
        exactly = (NOW_DT - timedelta(hours=72)).isoformat(timespec="seconds")
        older = (NOW_DT - timedelta(hours=72, seconds=1)).isoformat(timespec="seconds")
        newer = (NOW_DT - timedelta(hours=71, minutes=59)).isoformat(timespec="seconds")
        rows = [
            _task_row(id="T-EXACT", created_at=exactly),
            _task_row(id="T-OLD", created_at=older),
            _task_row(id="T-NEW", created_at=newer),
            _task_row(id="T-NONE", created_at=""),
            _task_row(id="T-BAD", created_at="not-a-date"),
        ]
        snap, _text = _export_text(rows, None)
        by_id = {t["id"]: t for t in snap["tasks"]}
        self.assertIs(by_id["T-EXACT"]["isStale"], False)
        self.assertIs(by_id["T-OLD"]["isStale"], True)
        self.assertIs(by_id["T-NEW"]["isStale"], False)
        self.assertIsNone(by_id["T-NONE"]["isStale"])
        self.assertIsNone(by_id["T-BAD"]["isStale"])
        self.assertEqual(by_id["T-NONE"]["updated_at"], "")
        self.assertEqual(snap["aggregates"]["tasks"]["stale"], 1)
        self.assertEqual(snap["aggregates"]["tasks"]["unknownTime"], 2)
        self.assertEqual(snap["staleThresholdHours"], 72)
        self.assertEqual(snap["meta"]["staleThresholdHours"], 72)
        self.assertEqual(snap["aggregates"]["staleThresholdHours"], 72)

    def test_excel_serial_and_time_formats(self):
        self.assertEqual(exporter.normalize_timestamp("46372.61319444444")[0], "2026-12-16T14:43:00+09:00")
        self.assertEqual(exporter.normalize_timestamp(46372.61319444444)[0], "2026-12-16T14:43:00+09:00")
        self.assertEqual(exporter.normalize_timestamp("2026-12-16")[0], "2026-12-16T00:00:00+09:00")
        self.assertEqual(exporter.normalize_timestamp("2026-12-16 KST")[0], "2026-12-16T00:00:00+09:00")
        self.assertEqual(exporter.normalize_timestamp("2026-12-16 17:13 KST")[0], "2026-12-16T17:13:00+09:00")
        self.assertEqual(exporter.normalize_timestamp("2026-12-16T08:00:00Z")[0], "2026-12-16T17:00:00+09:00")
        self.assertEqual(exporter.normalize_timestamp("2026-12-16T08:00:00+00:00")[0], "2026-12-16T17:00:00+09:00")

    def test_updated_at_column_wins_over_created_at(self):
        rows = [
            {
                "id": "T-1",
                "status": "DONE",
                "created_at": "2026-12-01T00:00:00+09:00",
                "updated_at": "2026-12-21T23:00:00+09:00",
            }
        ]
        snap, _text = _export_text(rows, None)
        self.assertEqual(snap["tasks"][0]["updated_at"], "2026-12-21T23:00:00+09:00")
        self.assertIs(snap["tasks"][0]["isStale"], False)

    def test_status_normalization(self):
        self.assertEqual(exporter.normalize_status("in progress"), "IN_PROGRESS")
        self.assertEqual(exporter.normalize_status("IN-PROGRESS"), "IN_PROGRESS")
        self.assertEqual(exporter.normalize_status(" inprogress "), "IN_PROGRESS")
        self.assertEqual(exporter.normalize_status("done"), "DONE")
        self.assertEqual(exporter.normalize_status("blocked"), "BLOCKED")
        self.assertEqual(exporter.normalize_status("open"), "OPEN")
        self.assertEqual(exporter.normalize_status("보류"), "보류")
        self.assertEqual(exporter.normalize_status("DONE (2026-12-20 17:04 KST)"), "DONE")
        self.assertEqual(exporter.normalize_status("DONE — 검증 완료"), "DONE")
        self.assertEqual(exporter.normalize_status("OPEN (대기)"), "OPEN")
        self.assertEqual(exporter.normalize_status("IN_PROGRESS — 2/3"), "IN_PROGRESS")
        self.assertEqual(exporter.normalize_status("BLOCKED: 승인 대기"), "BLOCKED")
        self.assertEqual(exporter.normalize_status("DONE_1"), "DONE_1")

    def test_status_normalization_space_hyphen_and_alias_annotations(self):
        # PKL3-RP-080 N-02: 공백/하이픈 뒤 ASCII 영숫자 주석·INPROGRESS 별칭 주석.
        for value in (
            "DONE - KST", "DONE-KST", "DONE 2026-12-20", "DONE 1/2", "done - kst",
            "DONE KST", "DONE  -  KST", "DONE\t-\tKST", "DONE-2026-12-20", "DONE 2026-12-20 17:04 KST",
        ):
            self.assertEqual(exporter.normalize_status(value), "DONE", value)
        for value in (
            "INPROGRESS (2/3)", "inprogress (2/3)", "IN-PROGRESS (2/3)", "IN PROGRESS (2/3)",
            "INPROGRESS-2/3", "INPROGRESS 2/3", "IN_PROGRESS 2/3", "IN_PROGRESS-2/3", "IN  PROGRESS",
        ):
            self.assertEqual(exporter.normalize_status(value), "IN_PROGRESS", value)
        self.assertEqual(exporter.normalize_status("OPEN 1/2"), "OPEN")
        self.assertEqual(exporter.normalize_status("OPEN - 대기"), "OPEN")
        self.assertEqual(exporter.normalize_status("BLOCKED-KST"), "BLOCKED")

    def test_status_normalization_preserves_non_targets(self):
        # 기존 비대상은 그대로 OTHER/원문으로 남는다.
        for value, expected in (
            ("DONE_1", "DONE_1"),
            ("DONEBY", "DONEBY"),
            ("DONEKST", "DONEKST"),
            ("DONE_BY_USER", "DONE_BY_USER"),
            ("OPEN_1", "OPEN_1"),
            ("OPENED", "OPENED"),
            ("IN_PROGRESS_1", "IN_PROGRESS_1"),
            ("INPROGRESS_2", "INPROGRESS_2"),
            ("보류", "보류"),
            ("CANCELLED", "CANCELLED"),
        ):
            self.assertEqual(exporter.normalize_status(value), expected, value)
        # 기존 관대한 접기(관찰 항목)는 유지.
        self.assertEqual(exporter.normalize_status("DONE?"), "DONE")
        self.assertEqual(exporter.normalize_status("OPEN!"), "OPEN")


class AggregationTests(unittest.TestCase):
    def test_agent_task_counts_states_and_last_activity(self):
        task_rows = [
            _task_row(id="T-1", to_ai="pickle-1", status="OPEN", created_at="2026-12-21T09:00:00+09:00"),
            _task_row(id="T-2", to_ai="pickle-1", status="IN_PROGRESS", created_at="2026-12-21T10:00:00+09:00"),
            _task_row(id="T-3", to_ai="pickle-1", status="DONE", created_at="2026-12-20T10:00:00+09:00"),
            _task_row(id="T-4", to_ai="pickle-1", status="DONE", created_at="2026-12-19T10:00:00+09:00"),
            _task_row(id="T-5", to_ai="chatgpt", status="BLOCKED", created_at="2026-12-18T08:00:00+09:00"),
            _task_row(id="T-6", to_ai="chatgpt", status="DONE", created_at="2026-12-20T08:00:00+09:00"),
            _task_row(id="T-7", to_ai="muse-1", status="OPEN", created_at="2026-12-21T12:00:00+09:00"),
            _task_row(id="T-8", to_ai="claude-1", status="DONE", created_at="2026-12-21T11:00:00+09:00"),
        ]
        message_rows = [
            _message_row(msg_id="M-1", sender_id="pickle-1", created_at="2026-12-21T23:30:00+09:00", content="최신 활동"),
            _message_row(msg_id="M-2", sender_id="chatgpt", created_at="2026-12-20T09:00:00+09:00", content="이전 활동"),
            _message_row(msg_id="M-3", sender_id="user", created_at="2026-12-21T23:55:00+09:00", content="사람 메시지"),
        ]
        snap, text = _export_text(task_rows, message_rows)
        agg = {item["id"]: item for item in snap["aggregates"]["agents"]}
        agents = {item["id"]: item for item in snap["agents"]}

        self.assertNotIn("user", agg)  # human sender is not an AI agent
        self.assertEqual(agg["pickle-1"]["counts"], {"OPEN": 1, "IN_PROGRESS": 1, "BLOCKED": 0, "DONE": 2})
        self.assertEqual(agg["pickle-1"]["lastActivityAt"], "2026-12-21T23:30:00+09:00")
        self.assertIs(agg["pickle-1"]["isStale"], False)
        self.assertEqual(agg["pickle-1"]["staleTaskCount"], 0)
        self.assertEqual(agents["pickle-1"]["state"], "working")
        self.assertEqual(agents["pickle-1"]["task_counts"], agg["pickle-1"]["counts"])

        self.assertEqual(agg["chatgpt"]["counts"], {"OPEN": 0, "IN_PROGRESS": 0, "BLOCKED": 1, "DONE": 1})
        self.assertEqual(agg["chatgpt"]["lastActivityAt"], "2026-12-20T09:00:00+09:00")
        self.assertIs(agg["chatgpt"]["isStale"], False)
        self.assertEqual(agg["chatgpt"]["staleTaskCount"], 1)  # T-5 (89h old); T-6 is 41h old
        self.assertEqual(agents["chatgpt"]["state"], "blocked")

        self.assertEqual(agg["muse-1"]["counts"], {"OPEN": 1, "IN_PROGRESS": 0, "BLOCKED": 0, "DONE": 0})
        self.assertEqual(agents["muse-1"]["state"], "waiting")
        self.assertEqual(agg["claude-1"]["counts"], {"OPEN": 0, "IN_PROGRESS": 0, "BLOCKED": 0, "DONE": 1})
        self.assertEqual(agents["claude-1"]["state"], "waiting")

        self.assertEqual(snap["aggregates"]["tasks"]["total"], 8)
        self.assertEqual(
            snap["aggregates"]["tasks"]["byStatus"],
            {"OPEN": 2, "IN_PROGRESS": 1, "BLOCKED": 1, "DONE": 4, "OTHER": 0},
        )
        self.assertEqual(snap["aggregates"]["tasks"]["stale"], 1)  # only T-5 is older than 72h at NOW
        self.assertEqual(snap["aggregates"]["messages"]["total"], 3)
        self.assertEqual(snap["aggregates"]["messages"]["lastMessageAt"], "2026-12-21T23:55:00+09:00")
        self.assertEqual(_app_scan(text), [])

    def test_stale_agent_without_recent_activity(self):
        task_rows = [_task_row(id="T-1", from_ai="pickle-1", to_ai="vooy-1", status="DONE", created_at="2026-12-18T00:00:00+09:00")]
        snap, _text = _export_text(task_rows, None)
        agg = {item["id"]: item for item in snap["aggregates"]["agents"]}
        agents = {item["id"]: item for item in snap["agents"]}
        self.assertEqual(agg["vooy-1"]["lastActivityAt"], "2026-12-18T00:00:00+09:00")
        self.assertIs(agg["vooy-1"]["isStale"], True)
        self.assertEqual(agg["vooy-1"]["staleTaskCount"], 1)
        self.assertIs(agents["vooy-1"]["isStale"], True)

    def test_agent_without_activity_has_unknown_state_and_null_stale(self):
        task_rows = [_task_row(id="T-1", from_ai="req-1", to_ai="pickle-1", status="OPEN", created_at=NOW)]
        snap, _text = _export_text(task_rows, None)
        agg = {item["id"]: item for item in snap["aggregates"]["agents"]}
        agents = {item["id"]: item for item in snap["agents"]}
        self.assertIn("req-1", agg)
        self.assertEqual(agg["req-1"]["counts"], {"OPEN": 0, "IN_PROGRESS": 0, "BLOCKED": 0, "DONE": 0})
        self.assertIsNone(agg["req-1"]["lastActivityAt"])
        self.assertIsNone(agg["req-1"]["isStale"])
        self.assertEqual(agents["req-1"]["state"], "unknown")
        self.assertEqual(agents["req-1"]["last_active_at"], "")

    def test_agents_sheet_supplies_name_role_note(self):
        agent_rows = [
            {
                "agent_id": "pickle-1",
                "display_name": "피클 1",
                "role": "주 연구 실행",
                "notes": "연결 확인",
                "last_verified_at": "2026-12-21T20:00:00+09:00",
            }
        ]
        snap, _text = _export_text([_task_row(id="T-1", to_ai="pickle-1")], None, agent_rows)
        agent = snap["agents"][0]
        self.assertEqual(agent["id"], "pickle-1")
        self.assertEqual(agent["name"], "피클 1")
        self.assertEqual(agent["role"], "주 연구 실행")
        self.assertEqual(agent["note"], "연결 확인")

    def test_annotated_status_counts_as_its_leading_status(self):
        task_rows = [
            _task_row(id="T-A", status="DONE (2026-12-20 17:04 KST)", to_ai="agent-a", created_at="2026-12-21T09:00:00+09:00"),
            _task_row(id="T-B", status="DONE — 검증 완료", to_ai="agent-a", created_at="2026-12-21T10:00:00+09:00"),
            _task_row(id="T-C", status="OPEN (대기)", to_ai="agent-a", created_at="2026-12-21T11:00:00+09:00"),
        ]
        snap, text = _export_text(task_rows, None)
        by_status = snap["aggregates"]["tasks"]["byStatus"]
        self.assertEqual(by_status, {"OPEN": 1, "IN_PROGRESS": 0, "BLOCKED": 0, "DONE": 2, "OTHER": 0})
        agent = {a["id"]: a for a in snap["aggregates"]["agents"]}["agent-a"]
        self.assertEqual(agent["counts"], {"OPEN": 1, "IN_PROGRESS": 0, "BLOCKED": 0, "DONE": 2})
        self.assertEqual({t["status"] for t in snap["tasks"]}, {"DONE", "OPEN"})
        self.assertEqual({a["id"]: a["state"] for a in snap["agents"]}["agent-a"], "waiting")
        self.assertEqual(_app_scan(text), [])

    def test_space_hyphen_and_alias_status_annotations_are_aggregated(self):
        # PKL3-RP-080 N-02: 'DONE - KST'·'DONE-KST'·'DONE 2026-12-20'·'DONE 1/2'·'INPROGRESS (2/3)'
        task_rows = [
            _task_row(id="T-N1", status="DONE - KST", to_ai="agent-a"),
            _task_row(id="T-N2", status="DONE-KST", to_ai="agent-a"),
            _task_row(id="T-N3", status="DONE 2026-12-20", to_ai="agent-a"),
            _task_row(id="T-N4", status="DONE 1/2", to_ai="agent-b"),
            _task_row(id="T-N5", status="INPROGRESS (2/3)", to_ai="agent-b"),
            _task_row(id="T-N6", status="DONE_1", to_ai="agent-b"),
        ]
        snap, text = _export_text(task_rows, None)
        self.assertEqual(
            snap["aggregates"]["tasks"]["byStatus"],
            {"OPEN": 0, "IN_PROGRESS": 1, "BLOCKED": 0, "DONE": 4, "OTHER": 1},
        )
        agents = {a["id"]: a for a in snap["aggregates"]["agents"]}
        self.assertEqual(agents["agent-a"]["counts"], {"OPEN": 0, "IN_PROGRESS": 0, "BLOCKED": 0, "DONE": 3})
        self.assertEqual(agents["agent-b"]["counts"], {"OPEN": 0, "IN_PROGRESS": 1, "BLOCKED": 0, "DONE": 1})
        stored = {t["id"]: t["status"] for t in snap["tasks"]}
        self.assertEqual(stored["T-N1"], "DONE")
        self.assertEqual(stored["T-N5"], "IN_PROGRESS")
        self.assertEqual(stored["T-N6"], "DONE_1")
        self.assertEqual(_app_scan(text), [])
        self.assertEqual(exporter.scan_sensitive_text(text), [])

    def test_agent_cap_30_applies_to_agents_and_aggregates(self):
        task_rows = [_task_row(id=f"T-{i:02d}", status="OPEN", to_ai=f"agent-{i:02d}") for i in range(35)]
        snap, text = _export_text(task_rows, None)
        self.assertEqual(snap["meta"]["itemLimits"]["agents"], 30)
        self.assertEqual(len(snap["agents"]), 30)
        self.assertEqual(len(snap["aggregates"]["agents"]), 30)
        self.assertEqual([a["id"] for a in snap["agents"]], [a["id"] for a in snap["aggregates"]["agents"]])
        self.assertEqual(snap["agents"][0]["id"], "agent-00")
        self.assertEqual(snap["agents"][-1]["id"], "agent-29")
        self.assertEqual(snap["aggregates"]["tasks"]["total"], 35)
        self.assertEqual(snap["meta"]["sourceRowCounts"]["tasks"], 35)
        self.assertEqual(_app_scan(text), [])

    def test_snapshot_size_guard_still_fails_closed_for_oversized_snapshot(self):
        # 항목 상한(20/30/200/200)이 적용된 뒤에도 최종 스냅샷 크기 검사는 방어선으로 남는다.
        snap = exporter.build_snapshot([_task_row(id="T-1")], None, generated_at=NOW)
        snap["messages"] = [
            {"id": f"M-{i:04d}", "time": "", "sender": "x", "subject": "", "text": "가" * 400}
            for i in range(1500)
        ]
        with self.assertRaises(exporter.ExportError) as ctx:
            exporter.serialize_snapshot(snap)
        self.assertIn("상한", str(ctx.exception))

    def test_tracks_aggregate_by_research_id(self):
        task_rows = [
            _task_row(id="T-1", research_id="BRIDGE", to_ai="pickle-1", status="OPEN", created_at="2026-12-21T01:00:00+09:00"),
            _task_row(id="T-2", research_id="BRIDGE", to_ai="pickle-1", status="DONE", created_at="2026-12-21T02:00:00+09:00"),
            _task_row(id="T-3", research_id="BRIDGE", to_ai="chatgpt", status="DONE", created_at="2026-12-21T03:00:00+09:00"),
            _task_row(id="T-4", research_id="PCOBS", to_ai="pickle-1", status="BLOCKED", created_at="2026-12-20T03:00:00+09:00"),
            _task_row(id="T-5", research_id="QUALITY", to_ai="muse-1", status="DONE", created_at="2026-12-20T04:00:00+09:00"),
            _task_row(id="T-6", research_id="", to_ai="vooy-1", status="OPEN", created_at="2026-12-20T05:00:00+09:00"),
        ]
        snap, text = _export_text(task_rows, None)
        tracks = {t["name"]: t for t in snap["tracks"]}
        self.assertEqual(set(tracks), {"BRIDGE", "PCOBS", "QUALITY", "UNASSIGNED"})
        self.assertEqual(tracks["BRIDGE"]["status"], "OPEN 1 · IN_PROGRESS 0 · BLOCKED 0 · DONE 2")
        self.assertEqual(tracks["BRIDGE"]["status_tone"], "warn")
        self.assertEqual(tracks["BRIDGE"]["owner"], "pickle-1")  # 2 vs 1
        self.assertEqual(tracks["BRIDGE"]["updated_at"], "2026-12-21T03:00:00+09:00")
        self.assertEqual(tracks["BRIDGE"]["branch"], "")
        self.assertEqual(tracks["BRIDGE"]["commit"], "")
        self.assertEqual(tracks["PCOBS"]["status_tone"], "danger")
        self.assertEqual(tracks["QUALITY"]["status_tone"], "ok")
        self.assertEqual(tracks["QUALITY"]["status"], "OPEN 0 · IN_PROGRESS 0 · BLOCKED 0 · DONE 1")
        self.assertEqual(tracks["UNASSIGNED"]["status_tone"], "warn")
        for track in snap["tracks"]:
            self.assertIn(track["status_tone"], {"ok", "warn", "danger", "neutral"})
            self.assertIn("STOP=TRUE", track["gate"])
            self.assertNotIn("%", track["status"])
            self.assertTrue(track["id"].startswith("track-"))
        self.assertEqual(_app_scan(text), [])

    def test_no_estimated_progress_fields(self):
        task_rows = [
            _task_row(id="T-1", status="IN_PROGRESS"),
            _task_row(id="T-2", status="DONE"),
        ]
        snap, text = _export_text(task_rows, [_message_row(msg_id="M-1")])
        keys = {k.lower() for k in _walk_keys(snap)} - {"in_progress"}
        for forbidden in ("progress", "percent", "percentage", "score", "eta", "completion"):
            pattern = re.compile(r"(^|_)" + forbidden + r"($|_)")
            self.assertFalse(any(pattern.search(key) for key in keys), forbidden)
        self.assertNotIn("%", text)

    def test_item_caps_and_aggregate_totals(self):
        base = datetime(2026, 12, 1, 0, 0, 0, tzinfo=KST)
        task_rows = []
        for i in range(210):
            ts = (base + timedelta(minutes=i)).isoformat(timespec="seconds")
            task_rows.append(_task_row(id=f"T-{i:04d}", status="OPEN", created_at=ts))
        snap, text = _export_text(task_rows, None)
        self.assertEqual(len(snap["tasks"]), 200)
        self.assertEqual(snap["aggregates"]["tasks"]["total"], 210)
        self.assertEqual(snap["aggregates"]["tasks"]["byStatus"]["OPEN"], 210)
        emitted_ids = {t["id"] for t in snap["tasks"]}
        self.assertNotIn("T-0000", emitted_ids)  # oldest dropped
        self.assertIn("T-0209", emitted_ids)  # newest kept
        self.assertEqual(_app_scan(text), [])

    def test_messages_sorted_ascending_and_capped(self):
        base = datetime(2026, 12, 20, 0, 0, 0, tzinfo=KST)
        message_rows = []
        for i in range(205):
            ts = (base + timedelta(minutes=i)).isoformat(timespec="seconds")
            message_rows.append(_message_row(msg_id=f"M-{i:04d}", created_at=ts, content=f"본문 {i}"))
        snap, _text = _export_text(None, message_rows)
        self.assertEqual(len(snap["messages"]), 200)
        self.assertEqual(snap["messages"][0]["id"], "M-0005")
        self.assertEqual(snap["messages"][-1]["id"], "M-0204")
        times = [m["time"] for m in snap["messages"]]
        self.assertEqual(times, sorted(times))
        self.assertEqual(snap["aggregates"]["messages"]["total"], 205)

    def test_message_subject_and_text_mapping(self):
        message_rows = [_message_row(msg_id="M-9", msg_type="TASK", target_id="pickle-1", content="지시 내용")]
        snap, _text = _export_text(None, message_rows)
        message = snap["messages"][0]
        self.assertEqual(message["id"], "M-9")
        self.assertEqual(message["sender"], "pickle-1")
        self.assertEqual(message["subject"], "[TASK] → pickle-1")
        self.assertEqual(message["text"], "지시 내용")

    def test_long_text_truncated_like_app_limits(self):
        task_rows = [_task_row(id="T-1", instruction="가" * 500)]
        message_rows = [_message_row(msg_id="M-1", content="나" * 1000)]
        snap, _text = _export_text(task_rows, message_rows)
        self.assertEqual(len(snap["tasks"][0]["title"]), 160)
        self.assertEqual(len(snap["messages"][0]["text"]), 400)


class SchemaCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.base_sample = json.loads(SAMPLE.read_text(encoding="utf-8"))
        cls.app_js = APP_JS.read_text(encoding="utf-8")
        cls.result = _run_cli("--sample", "--now", "2026-12-22T00:54:00+09:00")
        if cls.result.returncode == 0:
            cls.sample_text = cls.result.stdout
            cls.generated = json.loads(cls.sample_text)
        else:
            cls.sample_text = ""
            cls.generated = {}

    def test_sample_cli_succeeds(self):
        self.assertEqual(self.result.returncode, 0, self.result.stderr)
        self.assertTrue(self.generated)

    def test_app_js_schema_constant_matches(self):
        self.assertIn("command-center-mobile.snapshot.v1", self.app_js)
        self.assertEqual(self.generated["schema"], self.base_sample["schema"])
        self.assertEqual(self.generated["schemaVersion"], self.base_sample["schema"])

    def test_top_level_contract_matches_sample_snapshot(self):
        for key in ("schema", "synthetic", "generated_at", "gates", "tracks", "agents", "tasks", "messages"):
            self.assertIn(key, self.generated, key)
            self.assertIsInstance(self.generated[key], type(self.base_sample[key]), key)
        self.assertIn("schemaVersion", self.generated)
        self.assertIn("generatedAt", self.generated)
        self.assertEqual(self.generated["generatedAt"], self.generated["generated_at"])
        self.assertEqual(self.generated["staleThresholdHours"], 72)
        self.assertIs(self.generated["synthetic"], True)

        gen_dt = datetime.fromisoformat(self.generated["generated_at"])
        base_dt = datetime.fromisoformat(self.base_sample["generated_at"])
        self.assertEqual(gen_dt.utcoffset(), base_dt.utcoffset())
        self.assertEqual(gen_dt.isoformat(), "2026-12-22T00:54:00+09:00")

        self.assertEqual(set(self.generated["gates"].keys()), set(self.base_sample["gates"].keys()))
        self.assertIs(self.generated["gates"]["stop"], True)
        self.assertIs(self.generated["gates"]["main_unchanged"], True)
        self.assertEqual(self.generated["gates"]["origin_main"], "0bddb7a")
        self.assertEqual(self.generated["gates"]["cost_krw"], 0)

        def keys_of(items: list[dict]) -> set[str]:
            keys: set[str] = set()
            for item in items:
                keys.update(item.keys())
            return keys

        for section in ("tracks", "agents", "tasks", "messages"):
            self.assertTrue(self.generated[section], section)
            base_keys = keys_of(self.base_sample[section])
            gen_keys = keys_of(self.generated[section])
            self.assertTrue(base_keys <= gen_keys, f"{section}: missing {base_keys - gen_keys}")

    def test_generated_sample_values_use_app_vocabulary(self):
        for agent in self.generated["agents"]:
            self.assertIn(agent["state"], {"waiting", "working", "blocked", "unknown"})
        for track in self.generated["tracks"]:
            self.assertIn(track["status_tone"], {"ok", "warn", "danger", "neutral"})
            self.assertNotIn("%", track["status"])
        for task in self.generated["tasks"]:
            self.assertIn(task["status"], {"OPEN", "IN_PROGRESS", "BLOCKED", "DONE"})
        for section in ("tracks", "agents", "tasks", "messages"):
            ids = [item["id"] for item in self.generated[section]]
            self.assertEqual(len(ids), len(set(ids)), section)
            for item_id in ids:
                self.assertTrue(item_id, section)

    def test_generated_sample_passes_app_js_sensitive_scan(self):
        self.assertEqual(_app_scan(self.sample_text), [])
        self.assertEqual(exporter.scan_sensitive_text(self.sample_text), [])

    def test_generated_sample_semantics(self):
        snap = self.generated
        self.assertEqual(snap["meta"]["redactedCount"], 0)
        self.assertEqual(snap["meta"]["networkCalls"], 0)
        self.assertIs(snap["meta"]["offline"], True)
        self.assertEqual(snap["aggregates"]["tasks"]["total"], len(snap["tasks"]))
        self.assertEqual(snap["aggregates"]["tasks"]["stale"], 3)
        stale_ids = {t["id"] for t in snap["tasks"] if t["isStale"] is True}
        self.assertEqual(stale_ids, {"syn-task-001", "syn-task-002", "syn-task-005"})
        by_id = {a["id"]: a for a in snap["agents"]}
        self.assertEqual(by_id["syn-agent-01"]["state"], "working")
        self.assertEqual(by_id["syn-agent-02"]["state"], "waiting")
        self.assertEqual(by_id["syn-agent-03"]["state"], "blocked")
        self.assertIs(by_id["syn-agent-05"]["isStale"], True)
        self.assertEqual(len(snap["tracks"]), 3)

    def test_local_file_input_is_marked_not_synthetic(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "tasks.csv"
            _write_delimited(tasks, TASK_HEADER, [_task_row(id="T-1")])
            result = _run_cli("--tasks", str(tasks), "--now", NOW)
        self.assertEqual(result.returncode, 0, result.stderr)
        snap = json.loads(result.stdout)
        self.assertIs(snap["synthetic"], False)
        self.assertIs(snap["meta"]["synthetic"], False)
        self.assertEqual(snap["gates"]["origin_main"], "0bddb7a")

    def test_importable_api_produces_same_contract(self):
        task_rows = [_task_row(id="T-1", status="DONE")]
        snap = exporter.build_snapshot(task_rows, None, generated_at=NOW, mode="csv")
        text = exporter.serialize_snapshot(snap)
        parsed = json.loads(text)
        self.assertEqual(parsed["schema"], "command-center-mobile.snapshot.v1")
        self.assertEqual(parsed["generated_at"], NOW)
        self.assertEqual(parsed["tasks"][0]["status"], "DONE")
        self.assertEqual(_app_scan(text), [])


class CliTests(unittest.TestCase):
    def test_help_exits_zero(self):
        result = _run_cli("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("usage:", result.stdout)
        for flag in ("--tasks", "--messages", "--mode", "--sample", "--out", "--now"):
            self.assertIn(flag, result.stdout)

    def test_sample_to_stdout(self):
        result = _run_cli("--sample", "--now", NOW)
        self.assertEqual(result.returncode, 0, result.stderr)
        snap = json.loads(result.stdout)
        self.assertEqual(snap["generated_at"], NOW)
        self.assertTrue(result.stdout.endswith("\n"))

    def test_sample_to_out_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "snapshot.json"
            result = _run_cli("--sample", "--now", NOW, "--out", str(out))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertTrue(out.is_file())
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["generated_at"], NOW)

    def test_out_dash_is_stdout(self):
        result = _run_cli("--sample", "--now", NOW, "--out", "-")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["generated_at"], NOW)

    def test_csv_tsv_json_end_to_end_agree(self):
        task_rows = [
            _task_row(id="T-1", status="OPEN", instruction="과제 1"),
            _task_row(id="T-2", status="IN_PROGRESS", to_ai="pickle-1", instruction="과제 2"),
            _task_row(id="T-3", status="DONE", to_ai="chatgpt", instruction="과제 3"),
        ]
        message_rows = [_message_row(msg_id="M-1", content="메시지 1")]
        snapshots = []
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _write_delimited(base / "tasks.csv", TASK_HEADER, task_rows, ",")
            _write_delimited(base / "messages.csv", MESSAGE_HEADER, message_rows, ",")
            _write_delimited(base / "tasks.tsv", TASK_HEADER, task_rows, "\t")
            _write_delimited(base / "messages.tsv", MESSAGE_HEADER, message_rows, "\t")
            (base / "tasks.json").write_text(json.dumps(task_rows), encoding="utf-8")
            (base / "messages.json").write_text(json.dumps({"messages": message_rows}), encoding="utf-8")
            for mode, t_file, m_file in (
                ("csv", base / "tasks.csv", base / "messages.csv"),
                ("tsv", base / "tasks.tsv", base / "messages.tsv"),
                ("json", base / "tasks.json", base / "messages.json"),
            ):
                result = _run_cli("--tasks", str(t_file), "--messages", str(m_file), "--mode", mode, "--now", NOW)
                self.assertEqual(result.returncode, 0, f"{mode}: {result.stderr}")
                snapshots.append(json.loads(result.stdout))
            # auto mode also works from the file extensions
            result = _run_cli("--tasks", str(base / "tasks.tsv"), "--messages", str(base / "messages.tsv"), "--now", NOW)
            self.assertEqual(result.returncode, 0, result.stderr)
            snapshots.append(json.loads(result.stdout))
        for snap in snapshots:
            tasks = {(t["id"], t["status"], t["owner"]) for t in snap["tasks"]}
            self.assertEqual(
                tasks,
                {("T-1", "OPEN", "chatgpt"), ("T-2", "IN_PROGRESS", "pickle-1"), ("T-3", "DONE", "chatgpt")},
            )
            self.assertEqual([m["id"] for m in snap["messages"]], ["M-1"])
            self.assertEqual(snap["generated_at"], NOW)

    def test_agents_file_is_applied(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            _write_delimited(base / "tasks.csv", TASK_HEADER, [_task_row(id="T-1", to_ai="pickle-1")])
            _write_delimited(
                base / "agents.csv",
                AGENT_HEADER,
                [
                    {
                        "agent_id": "pickle-1",
                        "display_name": "피클 1",
                        "role": "주 연구 실행",
                        "last_verified_at": "2026-12-21T12:00:00+09:00",
                        "notes": "확인됨",
                    }
                ],
            )
            result = _run_cli("--tasks", str(base / "tasks.csv"), "--agents", str(base / "agents.csv"), "--now", NOW)
        self.assertEqual(result.returncode, 0, result.stderr)
        snap = json.loads(result.stdout)
        self.assertEqual(snap["agents"][0]["name"], "피클 1")
        self.assertEqual(snap["agents"][0]["role"], "주 연구 실행")

    def test_deterministic_with_fixed_now(self):
        first = _run_cli("--sample", "--now", NOW)
        second = _run_cli("--sample", "--now", NOW)
        self.assertEqual(first.returncode, 0)
        self.assertEqual(first.stdout, second.stdout)

    def test_cli_long_token_numeric_hyphen_run_is_linear(self):
        # PKL3-RP-084 E-05: CLI 종단(JSON 지시문 `'1-'*n`) 8k/16k자 <0.5s · O(n).
        timings: dict[int, float] = {}
        for total_chars in (8000, 16000):
            with tempfile.TemporaryDirectory() as tmp:
                tasks = Path(tmp) / "tasks.json"
                rows = [{"id": "T-1", "status": "OPEN", "instruction": "1-" * (total_chars // 2)}]
                tasks.write_text(json.dumps(rows), encoding="utf-8")
                start = time.perf_counter()
                result = _run_cli("--tasks", str(tasks), "--now", NOW)
                elapsed = time.perf_counter() - start
            self.assertEqual(result.returncode, 0, result.stderr)
            snap = json.loads(result.stdout)
            self.assertEqual(snap["tasks"][0]["title"], "[REDACTED]-")
            self.assertEqual(snap["meta"]["redactedCount"], 1)
            self.assertLess(elapsed, 0.5, f"{total_chars} chars: {elapsed:.3f}s")
            timings[total_chars] = elapsed
        # 프로세스 기동 오버헤드를 감안해도 16k는 8k의 2.3배+0.05초 미만이어야 한다(9fa45a7: 3.5배).
        self.assertLess(timings[16000], timings[8000] * 2.3 + 0.05, timings)

    def test_gates_flags_reflected(self):
        result = _run_cli(
            "--sample",
            "--now",
            NOW,
            "--stop",
            "false",
            "--main-unchanged",
            "false",
            "--cost-krw",
            "500",
            "--origin-main",
            "abc1234",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        snap = json.loads(result.stdout)
        gates = snap["gates"]
        self.assertIs(gates["stop"], False)
        self.assertIs(gates["main_unchanged"], False)
        self.assertEqual(gates["cost_krw"], 500)
        self.assertEqual(gates["origin_main"], "abc1234")
        self.assertIn("STOP=FALSE", gates["note"])
        self.assertIn("변경 감지", gates["note"])
        self.assertIn("500원", gates["note"])

    def test_synthetic_flag_on_file_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "tasks.csv"
            _write_delimited(tasks, TASK_HEADER, [_task_row(id="T-1")])
            result = _run_cli("--tasks", str(tasks), "--now", NOW, "--synthetic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIs(json.loads(result.stdout)["synthetic"], True)

    def test_no_inputs_fails_closed(self):
        result = _run_cli()
        self.assertEqual(result.returncode, 2)
        self.assertIn("오류:", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_sample_with_tasks_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "tasks.csv"
            _write_delimited(tasks, TASK_HEADER, [_task_row(id="T-1")])
            result = _run_cli("--sample", "--tasks", str(tasks))
        self.assertEqual(result.returncode, 2)
        self.assertIn("오류:", result.stderr)

    def test_invalid_now_fails_closed(self):
        result = _run_cli("--sample", "--now", "어제쯤")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--now", result.stderr)

    def test_invalid_mode_rejected_by_argparse(self):
        result = _run_cli("--sample", "--mode", "xml")
        self.assertEqual(result.returncode, 2)

    def test_missing_file_fails_closed(self):
        result = _run_cli("--tasks", "/nonexistent/definitely-not-here.csv")
        self.assertEqual(result.returncode, 2)
        self.assertIn("오류:", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_directory_as_input_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_cli("--tasks", tmp)
        self.assertEqual(result.returncode, 2)

    def test_empty_file_fails_closed_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "tasks.csv"
            tasks.write_text("", encoding="utf-8")
            out = Path(tmp) / "snapshot.json"
            result = _run_cli("--tasks", str(tasks), "--out", str(out))
            self.assertEqual(result.returncode, 2)
            self.assertIn("오류:", result.stderr)
            self.assertFalse(out.exists())

    def test_header_only_fails_closed_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "tasks.csv"
            _write_delimited(tasks, TASK_HEADER, [])
            out = Path(tmp) / "snapshot.json"
            result = _run_cli("--tasks", str(tasks), "--out", str(out))
            self.assertEqual(result.returncode, 2)
            self.assertFalse(out.exists())

    def test_malformed_json_fails_closed_without_echoing_content(self):
        secrets = _secret_values()
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "tasks.json"
            tasks.write_text('{"tasks": [{"id": "T-1", "instruction": "' + secrets["google"] + '" oops', encoding="utf-8")
            out = Path(tmp) / "snapshot.json"
            result = _run_cli("--tasks", str(tasks), "--mode", "json", "--out", str(out))
            self.assertEqual(result.returncode, 2)
            self.assertNotIn(secrets["google"], result.stderr)
            self.assertNotIn(secrets["google"], result.stdout)
            self.assertFalse(out.exists())

    def test_missing_required_column_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "tasks.csv"
            _write_delimited(tasks, ["id", "instruction"], [_task_row(id="T-1")])
            result = _run_cli("--tasks", str(tasks))
        self.assertEqual(result.returncode, 2)
        self.assertIn("status", result.stderr)

    def test_invalid_utf8_file_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "tasks.csv"
            tasks.write_bytes(b"\xff\xfe\x00\x01")
            result = _run_cli("--tasks", str(tasks))
        self.assertEqual(result.returncode, 2)

    def test_csv_field_over_limit_fails_closed_exit2_no_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "bigfield.csv"
            out = Path(tmp) / "snapshot.json"
            tasks.write_text("id,status,instruction\nT-1,OPEN," + ("A" * 200000) + "\n", encoding="utf-8")
            result = _run_cli("--tasks", str(tasks), "--out", str(out))
            self.assertEqual(result.returncode, 2)
            self.assertIn("오류:", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertFalse(out.exists())

    def test_cr_only_csv_cli_parses(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "tasks.csv"
            tasks.write_bytes("id,status,instruction\rT-1,OPEN,값\rT-2,DONE,b\r".encode("utf-8"))
            result = _run_cli("--tasks", str(tasks), "--now", NOW)
        self.assertEqual(result.returncode, 0, result.stderr)
        snap = json.loads(result.stdout)
        self.assertEqual({t["id"] for t in snap["tasks"]}, {"T-1", "T-2"})

    def test_lone_surrogate_json_fails_closed_exit2_no_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "surrogate.json"
            out = Path(tmp) / "snapshot.json"
            tasks.write_text('[{"id":"T1","status":"OPEN","instruction":"x\\ud800y"}]', encoding="utf-8")
            result = _run_cli("--tasks", str(tasks), "--out", str(out))
        self.assertEqual(result.returncode, 2)
        self.assertIn("오류:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertFalse(out.exists())

    def test_protected_output_path_refused_and_base_sample_untouched(self):
        before = hashlib.sha256(SAMPLE.read_bytes()).hexdigest()
        for force in (False, True):
            args = ["--sample", "--now", NOW, "--out", str(SAMPLE)]
            if force:
                args.append("--force")
            result = _run_cli(*args)
            self.assertEqual(result.returncode, 2)
            self.assertIn("보호 경로", result.stderr)
        after = hashlib.sha256(SAMPLE.read_bytes()).hexdigest()
        self.assertEqual(before, after)
        # any other file in command-center-mobile/ is protected too
        result = _run_cli("--sample", "--now", NOW, "--out", str(APP_DIR / "new-file.json"))
        self.assertEqual(result.returncode, 2)
        self.assertFalse((APP_DIR / "new-file.json").exists())

    def test_existing_output_requires_force(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "snapshot.json"
            out.write_text("기존 내용", encoding="utf-8")
            result = _run_cli("--sample", "--now", NOW, "--out", str(out))
            self.assertEqual(result.returncode, 2)
            self.assertEqual(out.read_text(encoding="utf-8"), "기존 내용")
            result = _run_cli("--sample", "--now", NOW, "--out", str(out), "--force")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["generated_at"], NOW)

    def test_output_path_is_directory_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_cli("--sample", "--now", NOW, "--out", tmp)
        self.assertEqual(result.returncode, 2)

    def test_failed_run_leaves_existing_output_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "snapshot.json"
            out.write_text("보존", encoding="utf-8")
            bad_tasks = Path(tmp) / "tasks.csv"
            _write_delimited(bad_tasks, TASK_HEADER, [])
            result = _run_cli("--tasks", str(bad_tasks), "--out", str(out), "--force")
            self.assertEqual(result.returncode, 2)
            self.assertEqual(out.read_text(encoding="utf-8"), "보존")


class DocumentationTests(unittest.TestCase):
    def test_doc_exists_and_covers_usage_guards_limits(self):
        self.assertTrue(DOC.is_file())
        text = DOC.read_text(encoding="utf-8")
        for keyword in (
            "export_command_center_snapshot.py",
            "--tasks",
            "--messages",
            "--mode",
            "--sample",
            "--out",
            "redactedCount",
            "[REDACTED]",
            "__proto__",
            "staleThresholdHours",
            "72",
            "오프라인",
            "네트워크",
            "추정 진행률",
            "command-center-mobile.snapshot.v1",
            "131,072",
            "서로게이트",
            "ASCII",
            "N-01",
            "N-02",
            "DONE - KST",
            "INPROGRESS (2/3)",
            "(?<=[A-Za-z0-9_])(?![A-Za-z0-9_])",
            "RP-084",
            "런 단위",
        ):
            self.assertIn(keyword, text, keyword)
        self.assertNotRegex(text, r"https?://")
        self.assertNotRegex(text, r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
        self.assertNotRegex(text, r"\b01[016789][\-\s.]?\d{3,4}[\-\s.]?\d{4}\b")


if __name__ == "__main__":
    unittest.main()
