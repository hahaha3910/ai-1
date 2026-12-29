"""Checks for the offline mobile command center PoC (command-center-mobile/).

Static checks use only the Python standard library and always run.
Browser checks use Playwright when it is installed and a Chromium binary can start;
otherwise the browser test class is reported as BLOCKED (unittest skip).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unittest
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / "command-center-mobile"
INDEX = APP_DIR / "index.html"
APP_JS = APP_DIR / "app.js"
STYLES = APP_DIR / "styles.css"
SAMPLE = APP_DIR / "sample_snapshot.json"
README = APP_DIR / "README.md"

MESSAGE_COLUMNS = [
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

EXPECTED_TRACKS = {
    "QUALITY-04": "b2cbefc",
    "bridge": "b45434f",
    "Studio 통합본": "b9612f0",
    "D-PREP": "0bddb7a",
}

KST = timezone(timedelta(hours=9))

try:  # Playwright is optional; CI runs stdlib unittest only.
    from playwright.sync_api import sync_playwright  # type: ignore
except Exception:  # pragma: no cover - environment dependent
    sync_playwright = None

PW_SKIP_REASON = "BLOCKED: playwright 미설치"


class _HtmlCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.meta = []
        self.scripts = []
        self.links = []
        self.styles = []
        self.ids = set()
        self.labels_for = set()
        self.aria_live = 0
        self.handler_attrs = []
        self.style_attrs = []
        self.roles = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        self.tags.append(tag)
        if tag == "meta":
            self.meta.append(d)
        if tag == "script":
            self.scripts.append(d)
        if tag == "link":
            self.links.append(d)
        if tag == "style":
            self.styles.append(d)
        if "id" in d:
            self.ids.add(d["id"])
        if tag == "label" and "for" in d:
            self.labels_for.add(d["for"])
        if "aria-live" in d:
            self.aria_live += 1
        if "role" in d:
            self.roles.append(d["role"])
        for key, _value in attrs:
            low = key.lower()
            if low.startswith("on"):
                self.handler_attrs.append((tag, key))
            if low == "style":
                self.style_attrs.append((tag, key))


def _relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)

    def channel(c: int) -> float:
        c = c / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def _contrast(a: str, b: str) -> float:
    la, lb = _relative_luminance(a), _relative_luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _synthetic_secret(kind: str) -> str:
    if kind == "api_key":
        return "AI" + "za" + "A" * 30
    if kind == "github":
        return "gh" + "p_" + "B" * 30
    if kind == "email":
        return "syn" + chr(64) + "example.invalid"
    if kind == "phone":
        return "0" + "10-" + "1234-" + "5678"
    if kind == "private_key":
        return "-----BE" + "GIN " + "RSA PRIVATE" + " KEY-----"
    raise ValueError(kind)


# Built at runtime so the repository secret scan never sees a literal long hex token.
def _hex40() -> str:
    return "0123456789abcdef" * 2 + "01234567"


def _hex64() -> str:
    return "0123456789abcdef" * 4


SYN_UUID = "123e4567-e89b-12d3-a456-426614174000"


class CommandCenterMobileStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = INDEX.read_text(encoding="utf-8")
        cls.js = APP_JS.read_text(encoding="utf-8")
        cls.css = STYLES.read_text(encoding="utf-8")
        cls.sample_text = SAMPLE.read_text(encoding="utf-8")
        cls.sample = json.loads(cls.sample_text)
        cls.readme = README.read_text(encoding="utf-8")
        cls.html = _HtmlCollector()
        cls.html.feed(cls.index)

    @unittest.skipUnless(shutil.which("node"), "BLOCKED: Node.js 미설치")
    def test_sender_evidence_node_dom_double(self):
        proc = subprocess.run(
            ["node", "--test", str(REPO_ROOT / "tests" / "test_command_center_activity.js")],
            capture_output=True, text=True, timeout=30, cwd=REPO_ROOT,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_required_files_exist_and_are_wired(self):
        for path in (INDEX, APP_JS, STYLES, SAMPLE, README):
            self.assertTrue(path.is_file(), path)
            self.assertGreater(path.stat().st_size, 100, path)
        self.assertIn('href="styles.css"', self.index)
        self.assertIn('src="app.js"', self.index)

    def test_strict_csp_meta_present(self):
        csp_metas = [
            m for m in self.html.meta
            if (m.get("http-equiv") or "").lower() == "content-security-policy"
        ]
        self.assertEqual(len(csp_metas), 1)
        csp = csp_metas[0].get("content", "")
        for directive in (
            "default-src 'none'",
            "script-src 'self'",
            "style-src 'self'",
            "img-src 'self'",
            "connect-src 'none'",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'none'",
        ):
            self.assertIn(directive, csp, directive)

    def test_index_has_no_inline_script_style_or_event_handlers(self):
        self.assertEqual(self.html.styles, [], "inline <style> is not allowed under CSP")
        self.assertEqual(self.html.handler_attrs, [], "inline event handlers are not allowed")
        self.assertEqual(self.html.style_attrs, [], "inline style attributes are blocked by CSP")
        self.assertGreaterEqual(len(self.html.scripts), 1)
        for script in self.html.scripts:
            self.assertEqual(script.get("src"), "app.js", script)
            self.assertTrue(set(script.keys()) <= {"src", "defer", "async"}, script)
            self.assertNotIn("type", script)
        for link in self.html.links:
            self.assertEqual(link.get("rel"), "stylesheet")
            self.assertEqual(link.get("href"), "styles.css")

    def test_no_external_urls_or_network_calls(self):
        for name, text in (("index.html", self.index), ("app.js", self.js), ("styles.css", self.css), ("sample", self.sample_text)):
            self.assertNotRegex(text, r"https?://", name)
            self.assertNotIn("//cdn", text, name)
        for forbidden in (
            "@import",
            "url(",
        ):
            self.assertNotIn(forbidden, self.css, forbidden)
        for forbidden in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "new Function",
            "fetch(",
            "XMLHttpRequest",
            "WebSocket",
            "EventSource",
            "sendBeacon",
            "import(",
            "srcdoc",
            "javascript:",
        ):
            self.assertNotIn(forbidden, self.js, forbidden)
        self.assertNotRegex(self.js, r"\.style\.")
        self.assertGreaterEqual(self.js.count("textContent"), 2)

    def test_safety_guards_present(self):
        for token in (
            "Object.create(null)",
            "Object.prototype.hasOwnProperty.call",
            "function sanitizeSnapshot",
            "function scanSensitiveText",
            "function redactSensitive",
            "function maskPreview",
            "function parseSnapshotText",
            "[차단:",
        ):
            self.assertIn(token, self.js, token)
        for kind in (
            "api-key",
            "github-token",
            "private-key",
            "bearer",
            "slack-token",
            "email",
            "phone-kr",
            "long-token",
        ):
            self.assertIn("'" + kind + "'", self.js, kind)
        # Import is blocked before JSON parsing; findings never carry the raw value.
        self.assertIn("if (findings.length > 0)", self.js)
        self.assertIn("var preview = maskPreview(m[0])", self.js)

    def test_refresh_timer_and_gate_copy(self):
        self.assertIn("5 * 60 * 1000", self.js)
        self.assertIn("REFRESH_INTERVAL_MS", self.js)
        self.assertIn("setInterval", self.js)
        self.assertIn("visibilitychange", self.js)
        for gate in ("STOP=TRUE", "origin/main 무변경", "0원"):
            self.assertIn(gate, self.js, gate)
            self.assertIn(gate, self.index, gate)
        self.assertIn("추정 진행률은 표시하지 않습니다", self.index)
        self.assertIn("connect-src 'none'", self.index)

    def test_command_generator_static(self):
        for command in ("STATUS_CHECK", "PAUSE_ALL", "APPROVE_MERGE", "ASSIGN_TASK", "CUSTOM"):
            self.assertIn(command, self.js, command)
        for token in (
            "USER-MSG-",
            "COMMAND_CENTER",
            "sender_id",
            "target_id",
            "research_id",
            "msg_type",
            "round_count",
            "dedup_key",
            "window.navigator",
            "clipboard",
        ):
            self.assertIn(token, self.js, token)
        positions = [self.js.index("row." + col + " =") for col in MESSAGE_COLUMNS]
        self.assertEqual(positions, sorted(positions), "MESSAGES 9 columns must stay in sheet order")
        self.assertIn("실제 시트에는 쓰지 않습니다", self.index)

    def test_sample_snapshot_is_synthetic_and_matches_tracks(self):
        sample = self.sample
        self.assertEqual(sample["schema"], "command-center-mobile.snapshot.v1")
        self.assertIs(sample["synthetic"], True)
        gates = sample["gates"]
        self.assertIs(gates["stop"], True)
        self.assertIs(gates["main_unchanged"], True)
        self.assertEqual(gates["cost_krw"], 0)
        self.assertEqual(gates["origin_main"], "0bddb7a")

        tracks = {t["name"]: t["commit"] for t in sample["tracks"]}
        self.assertEqual(tracks, EXPECTED_TRACKS)
        for track in sample["tracks"]:
            self.assertIn(track["status_tone"], {"ok", "warn", "danger", "neutral"})

        for section in ("tracks", "agents", "tasks", "messages"):
            self.assertTrue(sample[section], section)
            for item in sample[section]:
                self.assertTrue(item["id"].startswith("syn-"), item["id"])

        states = {a["state"] for a in sample["agents"]}
        self.assertTrue({"working", "waiting", "blocked"} <= states)

        # Sample text must not contain anything the guards treat as sensitive.
        self.assertNotRegex(self.sample_text, r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
        self.assertNotRegex(self.sample_text, r"01[016789][\-\s.]?\d{3,4}[\-\s.]?\d{4}")
        self.assertNotIn("AI" + "za", self.sample_text)
        self.assertNotIn("gh" + "p_", self.sample_text)
        self.assertNotIn("PRIVATE" + " KEY", self.sample_text)
        self.assertNotRegex(self.sample_text, r"[0-9a-fA-F]{40,}")

        gen = datetime.fromisoformat(sample["generated_at"])
        stale = 0
        for task in sample["tasks"]:
            updated = datetime.fromisoformat(task["updated_at"])
            if gen - updated >= timedelta(days=3):
                stale += 1
        self.assertEqual(stale, 2)

    def test_contrast_ratios_dark_and_light(self):
        blocks = re.findall(r":root\s*\{(.*?)\}", self.css, re.S)
        self.assertGreaterEqual(len(blocks), 2)
        dark = dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})", blocks[0]))
        light = dict(dark)
        light.update(dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})", blocks[1])))

        text_pairs = [
            ("text", "bg"),
            ("text", "bg-elev"),
            ("muted", "bg"),
            ("muted", "bg-elev"),
            ("accent", "bg"),
            ("accent-text", "accent-bg"),
            ("ok-text", "ok-bg"),
            ("warn-text", "warn-bg"),
            ("danger-text", "danger-bg"),
            ("neutral-text", "neutral-bg"),
        ]
        for theme_name, palette in (("dark", dark), ("light", light)):
            for fg, bg in text_pairs:
                ratio = _contrast(palette[fg], palette[bg])
                self.assertGreaterEqual(ratio, 4.5, f"{theme_name} {fg} on {bg} = {ratio:.2f}")
            for bg in ("bg", "bg-elev"):
                ratio = _contrast(palette["focus"], palette[bg])
                self.assertGreaterEqual(ratio, 3.0, f"{theme_name} focus on {bg} = {ratio:.2f}")

    def test_readme_documents_scope_and_guards(self):
        for keyword in (
            "오프라인",
            "5분",
            "STOP=TRUE",
            "0원",
            "복사",
            "차단",
            "Object.create(null)",
            "CSP",
            "합성",
            "playwright",
            "연결되어 있지 않습니다",
        ):
            self.assertIn(keyword, self.readme, keyword)
        self.assertNotRegex(self.readme, r"https?://")
        self.assertNotRegex(self.readme, r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
        # PKL2 P3-02: the old "works as a single file" wording must be gone.
        self.assertNotIn("파일 하나만으로", self.readme)
        self.assertIn("3개 파일", self.readme)
        for name in ("index.html", "styles.css", "app.js"):
            self.assertIn(name, self.readme)

    def test_p3_hardening_sources_present(self):
        # 1) Email O(n^2) guard: bounded quantifiers + '@' fast-exit.
        self.assertIn("requires: '@'", self.js)
        self.assertIn("{1,64}@", self.js)
        self.assertIn("{1,255}", self.js)
        self.assertIn("text.indexOf(p.requires) < 0", self.js)
        # 2) long-token exemptions (git SHA / SHA-256 / UUID / own msg_id) and secret prefixes.
        self.assertIn("function isAllowedIdentifier", self.js)
        self.assertIn("ALLOWED_IDENTIFIER_PATTERNS", self.js)
        self.assertIn("USER-MSG-[0-9]{8}-[0-9]{4}", self.js)
        self.assertIn("user-msg-[0-9]{8}-[0-9]{4}", self.js)
        self.assertIn("AKIA[0-9A-Z]{16}", self.js)
        self.assertIn("sk-[A-Za-z0-9_", self.js)
        # 3) Sensitive pattern strengthening (case-insensitive, PGP, +82/02, normalization).
        self.assertIn("PGP PRIVATE KEY BLOCK", self.js)
        self.assertIn("flags: 'gi'", self.js)
        self.assertIn("+82", self.js)
        self.assertIn("function normalizeForScan", self.js)
        self.assertIn("\\u200B", self.js)
        self.assertIn("\\uFF01-\\uFF5E", self.js)
        # 4) 3-day boundary is inclusive (>= 72h).
        self.assertIn("age >= staleMs(snap)", self.js)
        self.assertNotIn("age > STALE_AFTER_MS", self.js)
        # 5) Sort newest-first before the MAX_ITEMS slice for tasks and messages.
        self.assertIn("function sortNewestFirst", self.js)
        self.assertIn("sortNewestFirst(tasks, 'updated_at', refMs).slice(0, MAX_ITEMS.tasks)", self.js)
        self.assertIn("sortNewestFirst(messages, 'time', refMs).slice(0, MAX_ITEMS.messages)", self.js)
        # 6) Control characters stripped and same-minute suffix counter present.
        self.assertIn("\\u0000-\\u001F\\u007F", self.js)
        self.assertIn("function nextCommandSuffix", self.js)
        self.assertIn("commandSequence", self.js)

    def test_final_p3_sources_present(self):
        # 1) PKL3 T-36 / PKL2 P3-05: compact scan keeps the original left token boundary for sk-.
        self.assertIn("function buildCompactScan", self.js)
        self.assertIn("function isCompactTokenBoundary", self.js)
        self.assertIn("compactMap.source.charCodeAt(origin - 1)", self.js)
        self.assertIn("if (compact && !isCompactTokenBoundary(p, m, compactMap)) {", self.js)
        # 2) PKL3 T-34 / PKL2 P3-06: invisible format / bidi / filler characters normalized away.
        self.assertIn("\\u00AD\\u034F\\u061C\\u180E", self.js)
        self.assertIn("\\u200B-\\u200F\\u202A-\\u202E\\u2060-\\u2069", self.js)
        self.assertIn("\\u3164\\u2800\\uFEFF", self.js)
        # 3) PKL3 C-13c / PKL2 P3-04: per-(stamp|type) counter map instead of a single slot.
        self.assertIn("var commandSequence = Object.create(null);", self.js)
        self.assertIn("hasOwn(commandSequence, key)", self.js)
        self.assertIn("commandSequence[key]", self.js)
        self.assertNotIn("commandSequence.key", self.js)
        self.assertNotIn("commandSequence.count", self.js)

    def test_t43_t42_sources_present(self):
        # 1) PKL3 T-43 / PKL2 P3-07: a rejected compact sk- match must not consume its span;
        #    retry resumes from m.index + 1 or later so a nested real secret is still matched.
        self.assertIn("function compactResumeIndex", self.js)
        self.assertIn("re.lastIndex = compactResumeIndex(text, m, compactMap);", self.js)
        self.assertIn("var base = m.index + 1;", self.js)
        self.assertIn("var span = text.slice(base, limit);", self.js)
        self.assertIn("return base + next;", self.js)
        self.assertIn("function isCompactLeftBoundaryOk", self.js)
        self.assertNotIn("if (compact && !isCompactTokenBoundary(p, m, compactMap)) continue;", self.js)
        # 2) PKL3 T-42 / PKL2 O-06: INVISIBLE_CHAR_RE also strips Unicode Format characters.
        self.assertIn("\\u0890-\\u0891", self.js)
        self.assertIn("\\u{13439}-\\u{1343F}", self.js)
        self.assertIn("\\p{Cf}]/gu;", self.js)
        self.assertIn("var INVISIBLE_CHAR_RE = /", self.js)


@unittest.skipIf(sync_playwright is None, PW_SKIP_REASON)
class CommandCenterMobileBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = None
        cls._browser = None
        try:
            cls._pw = sync_playwright().start()
            cls._browser = cls._pw.chromium.launch()
        except Exception as exc:  # pragma: no cover - environment dependent
            try:
                if cls._pw is not None:
                    cls._pw.stop()
            except Exception:
                pass
            cls._pw = None
            cls._browser = None
            raise unittest.SkipTest("BLOCKED: chromium 실행 불가 - " + str(exc).splitlines()[0][:140])

    @classmethod
    def tearDownClass(cls):
        if cls._browser is not None:
            cls._browser.close()
        if cls._pw is not None:
            cls._pw.stop()

    def new_page(self, width=390, height=844, color_scheme="dark"):
        ctx = self._browser.new_context(
            viewport={"width": width, "height": height},
            color_scheme=color_scheme,
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        requests = []
        errors = []
        page.on("request", lambda req: requests.append(req.url))
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on(
            "console",
            lambda msg: errors.append("console:" + msg.text) if msg.type == "error" else None,
        )
        return ctx, page, requests, errors

    def open_sample(self, page, sample_text=None):
        page.goto(INDEX.as_uri(), wait_until="load")
        text = self._sample_text if sample_text is None else sample_text
        page.fill("#snapshotInput", text)
        page.click("#snapshotLoadBtn")

    @property
    def _sample_text(self):
        return SAMPLE.read_text(encoding="utf-8")

    def wait_for_tracks(self, page, count=4):
        page.locator(".track-card").nth(count - 1).wait_for()

    def test_01_empty_state_accessible_and_offline(self):
        _ctx, page, requests, errors = self.new_page()
        page.goto(INDEX.as_uri(), wait_until="load")
        self.assertIn("연구소 관제실", page.inner_text("h1"))
        self.assertIn("로컬 스냅샷 불러오기", page.inner_text("body"))
        self.assertEqual(page.locator("main#main").count(), 1)
        self.assertGreaterEqual(page.locator("[aria-live]").count(), 3)
        self.assertGreaterEqual(page.locator("[role='alert']").count(), 1)

        control_ids = page.evaluate(
            "Array.from(document.querySelectorAll('input[id], select[id], textarea[id]')).map(e => e.id)"
        )
        self.assertGreaterEqual(len(control_ids), 7)
        for control_id in control_ids:
            self.assertEqual(page.locator('label[for="' + control_id + '"]').count(), 1, control_id)

        buttons = page.locator("button")
        self.assertGreaterEqual(buttons.count(), 7)
        for idx in range(buttons.count()):
            self.assertTrue(buttons.nth(idx).inner_text().strip(), f"button {idx} has no visible name")

        for url in requests:
            self.assertTrue(url.startswith("file://"), url)
        self.assertEqual(errors, [])

    def test_02_sample_snapshot_renders_read_first_view(self):
        _ctx, page, requests, errors = self.new_page()
        self.open_sample(page)
        self.wait_for_tracks(page, 4)

        track_text = page.inner_text("#trackList")
        for name, commit in EXPECTED_TRACKS.items():
            self.assertIn(name, track_text)
            self.assertIn(commit, track_text)
        self.assertEqual(page.locator(".track-card").count(), 4)

        gates = page.inner_text("#gatePills")
        for gate in ("STOP=TRUE", "origin/main 무변경", "0bddb7a", "0원", "합성 샘플"):
            self.assertIn(gate, gates, gate)

        summary = page.evaluate(
            "Array.from(document.querySelectorAll('#agentSummary .summary-card')).map("
            "c => [c.querySelector('.lbl').textContent, c.querySelector('.num').textContent])"
        )
        self.assertEqual(dict(summary), {"대기": "2", "진행": "2", "막힘": "1"})
        self.assertEqual(page.locator(".agent-card").count(), 5)
        self.assertIn("마지막 발신 기록:", page.inner_text("#agentList"))

        self.assertEqual(page.locator(".task-card").count(), 5)
        self.assertEqual(page.locator(".task-card.is-stale").count(), 2)
        self.assertIn("3일 이상 오래된 업무 2건", page.inner_text("#staleSummary"))
        self.assertIn("3일+", page.inner_text("#taskList"))

        self.assertEqual(page.locator(".message-card").count(), 5)
        self.assertIn("트랙 4", page.inner_text("#snapshotMeta"))
        self.assertTrue(page.locator("#syntheticBanner").is_visible())
        self.assertNotEqual(page.inner_text("#lastRefresh"), "없음")
        self.assertEqual(page.evaluate("window.CommandCenterMobile.REFRESH_INTERVAL_MS"), 300000)
        self.assertEqual(page.evaluate("window.CommandCenterMobile.STALE_AFTER_MS"), 3 * 24 * 60 * 60 * 1000)

        # File input path uses FileReader -> same parse/sanitize pipeline.
        page.set_input_files("#snapshotFile", str(SAMPLE))
        page.wait_for_selector("#loadStatus:has-text('파일: sample_snapshot.json')")
        self.assertEqual(page.locator(".track-card").count(), 4)

        # Malformed JSON is rejected with a generic error and keeps the old snapshot.
        page.fill("#snapshotInput", "{")
        page.click("#snapshotLoadBtn")
        self.assertIn("JSON 형식 오류", page.inner_text("#loadStatus"))
        self.assertEqual(page.locator(".track-card").count(), 4)

        for url in requests:
            self.assertTrue(url.startswith("file://"), url)
        self.assertEqual(errors, [])

    def test_sender_evidence_separate_from_legacy_assignment_and_registry(self):
        _ctx, page, requests, errors = self.new_page()
        snap = {
            "schema": "command-center-mobile.snapshot.v1", "synthetic": True,
            "generated_at": "2026-12-22T01:00:00+09:00",
            "agents": [
                {"id": "agent-a", "name": "Agent A", "state": "working",
                 "last_active_at": "2026-12-22T00:59:00+09:00",
                 "last_verified_at": "2026-12-22T00:00:00+09:00",
                 "connection_registered": True},
                {"id": "agent-b", "name": "Agent B", "state": "waiting",
                 "last_sent_at": "2026-12-18T00:00:00+09:00",
                 "connection_registered": False},
                {"id": "agent-c", "name": "Agent C", "state": "unknown"},
            ],
            "messages": [
                {"id": "message-a", "sender": "Agent A", "time": "2026-12-22T00:59:00+09:00"},
                {"id": "message-b", "sender": "agent-b", "time": "2026-12-23T00:00:00+09:00"},
                {"id": "message-c", "sender": "agent-c", "time": "2026-12-21T23:00:00+09:00"},
            ],
        }
        self.open_sample(page, json.dumps(snap))
        page.wait_for_selector(".agent-card")
        cards = page.locator(".agent-card")
        self.assertEqual(cards.count(), 3)
        self.assertIn("업무 진행", cards.nth(0).inner_text())
        self.assertIn("마지막 발신 기록: 미확인", cards.nth(0).inner_text())
        self.assertIn("연결 등록 기록: 예", cards.nth(0).inner_text())
        self.assertIn("발신 기록 72시간 이상 경과", cards.nth(1).inner_text())
        self.assertIn("연결 등록 기록: 아니오", cards.nth(1).inner_text())
        self.assertIn("마지막 발신 기록: 2시간 전", cards.nth(2).inner_text())
        self.assertIn("연결 등록 기록: 미확인", cards.nth(2).inner_text())
        self.assertIn("실시간 연결 미확인", page.inner_text("#snapshotMeta"))
        self.assertTrue(all(url.startswith("file://") for url in requests))
        self.assertEqual(errors, [])

    def test_03_xss_payload_stays_text(self):
        _ctx, page, _requests, errors = self.new_page()
        payload = json.loads(self._sample_text)
        payload["tracks"][0]["name"] = 'XSS<img src=x onerror="window.__xss=1">'
        payload["agents"][0]["name"] = "<script>window.__xss=2</script>"
        payload["tasks"][0]["title"] = '<svg onload="window.__xss=3">'
        payload["messages"][0]["text"] = '"><iframe src="javascript:window.__xss=4"></iframe>'
        self.open_sample(page, json.dumps(payload, ensure_ascii=False))
        self.wait_for_tracks(page, 4)

        self.assertTrue(page.evaluate("typeof window.__xss === 'undefined'"))
        self.assertEqual(page.locator("#main img, #main script, #main svg, #main iframe").count(), 0)
        self.assertIn('<img src=x onerror="window.__xss=1">', page.inner_text("#trackList"))
        self.assertEqual(errors, [])

    def test_04_prototype_pollution_ignored(self):
        _ctx, page, _requests, errors = self.new_page()
        payload = json.loads(self._sample_text)
        payload["__proto__"] = {"polluted": True}
        payload["constructor"] = {"prototype": {"polluted2": True}}
        payload["agents"][0]["__proto__"] = {"polluted3": True}
        payload["agents"].append(
            {
                "id": "__proto__",
                "name": "프로토 오염 시도",
                "role": "합성",
                "state": "working",
                "last_active_at": "2026-12-22T00:00:00+09:00",
                "note": "합성",
            }
        )
        self.open_sample(page, json.dumps(payload, ensure_ascii=False))
        self.wait_for_tracks(page, 4)

        result = page.evaluate(
            "(() => ({a: typeof ({}).polluted, b: typeof Object.prototype.polluted, "
            "c: typeof ({}).polluted2, d: typeof ({}).polluted3, "
            "tracks: document.querySelectorAll('.track-card').length, "
            "agents: document.querySelectorAll('.agent-card').length}))()"
        )
        self.assertEqual(result, {"a": "undefined", "b": "undefined", "c": "undefined", "d": "undefined", "tracks": 4, "agents": 6})
        self.assertIn("프로토 오염 시도", page.inner_text("#agentList"))
        self.assertEqual(errors, [])

    def test_05_sensitive_tokens_blocked_and_masked(self):
        _ctx, page, _requests, errors = self.new_page()
        self.open_sample(page)
        self.wait_for_tracks(page, 4)

        api_key = _synthetic_secret("api_key")
        email = _synthetic_secret("email")
        phone = _synthetic_secret("phone")
        bad = json.loads(self._sample_text)
        bad["messages"][0]["text"] = "노출 테스트 " + api_key + " " + email + " " + phone
        bad["tracks"][0]["note"] = "메모 " + _synthetic_secret("private_key")
        bad_text = json.dumps(bad, ensure_ascii=False)
        page.fill("#snapshotInput", bad_text)
        page.click("#snapshotLoadBtn")

        self.assertTrue(page.locator("#blockedBanner").is_visible())
        banner = page.inner_text("#blockedBanner")
        self.assertIn("차단", banner)
        self.assertIn("••••", banner)
        self.assertIn("API 키 의심", banner)
        self.assertIn("차단", page.inner_text("#loadStatus"))
        self.assertEqual(page.input_value("#snapshotInput"), "")
        self.assertEqual(page.locator(".track-card").count(), 4)

        body = page.inner_text("body")
        content = page.content()
        for secret in (api_key, email, phone):
            self.assertNotIn(secret, body)
            self.assertNotIn(secret, content)
        self.assertEqual(errors, [])

    def test_06_command_generator_two_step_copy_only(self):
        _ctx, page, requests, errors = self.new_page()
        self.open_sample(page)
        self.wait_for_tracks(page, 4)

        self.assertEqual(page.locator("#commandType").input_value(), "STATUS_CHECK")
        self.assertFalse(page.locator("#fieldAssignee").is_visible())
        self.assertFalse(page.locator("#fieldMergeRef").is_visible())
        self.assertTrue(page.locator("#commandConfirmBtn").is_disabled())
        self.assertFalse(page.locator("#commandOutput").is_visible())

        page.click("#commandPreviewBtn")
        self.assertFalse(page.locator("#commandConfirmBtn").is_disabled())
        self.assertTrue(page.locator("#commandPreview").is_visible())
        self.assertFalse(page.locator("#commandOutput").is_visible())
        self.assertIn("STATUS_CHECK", page.inner_text("#commandPreviewText"))

        page.click("#commandConfirmBtn")
        self.assertTrue(page.locator("#commandOutput").is_visible())
        row = json.loads(page.inner_text("#commandJsonOutput"))
        self.assertEqual(list(row.keys()), MESSAGE_COLUMNS)
        self.assertRegex(row["msg_id"], r"^USER-MSG-\d{8}-\d{4}-STATUS_CHECK$")
        self.assertEqual(row["sender_id"], "user")
        self.assertEqual(row["target_id"], "ALL")
        self.assertEqual(row["research_id"], "COMMAND_CENTER")
        self.assertEqual(row["msg_type"], "USER")
        self.assertEqual(row["round_count"], "0")
        self.assertTrue(row["created_at"].endswith(" KST"))
        self.assertTrue(row["dedup_key"].startswith("user-msg-"))
        self.assertIn("STATUS_CHECK", row["content"])

        tsv = page.inner_text("#commandTsvOutput").split("\t")
        self.assertEqual(len(tsv), 9)
        self.assertEqual(tsv[0], row["msg_id"])
        self.assertEqual(tsv[2], "user")
        self.assertEqual(tsv[6], row["content"])

        page.click("#copyJsonBtn")
        page.wait_for_selector("#copyStatus:not(:empty)")
        self.assertTrue(page.inner_text("#copyStatus"))

        # Editing any field invalidates a preview/confirmation.
        page.fill("#commandDetail", "추가 메모")
        self.assertTrue(page.locator("#commandConfirmBtn").is_disabled())
        self.assertFalse(page.locator("#commandOutput").is_visible())

        page.select_option("#commandType", "APPROVE_MERGE")
        self.assertTrue(page.locator("#fieldMergeRef").is_visible())
        self.assertFalse(page.locator("#fieldAssignee").is_visible())
        page.click("#commandPreviewBtn")
        self.assertTrue(page.locator("#commandError").is_visible())
        self.assertIn("브랜치@커밋", page.inner_text("#commandError"))
        self.assertTrue(page.locator("#commandConfirmBtn").is_disabled())
        page.fill("#mergeRef", "feat/example@b2cbefc")
        page.click("#commandPreviewBtn")
        page.click("#commandConfirmBtn")
        merge_row = json.loads(page.inner_text("#commandJsonOutput"))
        self.assertIn("APPROVE_MERGE feat/example@b2cbefc", merge_row["content"])
        self.assertTrue(merge_row["msg_id"].endswith("-APPROVE_MERGE"))

        page.select_option("#commandType", "ASSIGN_TASK")
        self.assertTrue(page.locator("#fieldAssignee").is_visible())
        page.click("#commandPreviewBtn")
        self.assertIn("담당 AI", page.inner_text("#commandError"))
        page.fill("#commandAssignee", "syn-agent-01")
        page.fill("#commandDetail", "모바일 점검")
        page.click("#commandPreviewBtn")
        page.click("#commandConfirmBtn")
        assign_row = json.loads(page.inner_text("#commandJsonOutput"))
        self.assertIn("ASSIGN_TASK → syn-agent-01: 모바일 점검", assign_row["content"])

        page.select_option("#commandType", "CUSTOM")
        page.fill("#commandDetail", "")
        page.click("#commandPreviewBtn")
        self.assertTrue(page.locator("#commandError").is_visible())
        page.fill("#commandDetail", "전체 상태 알려줘")
        page.click("#commandPreviewBtn")
        page.click("#commandConfirmBtn")
        custom_row = json.loads(page.inner_text("#commandJsonOutput"))
        self.assertEqual(custom_row["content"], "[사용자 명령] 전체 상태 알려줘")

        page.select_option("#commandType", "STATUS_CHECK")
        options = page.evaluate(
            "Array.from(document.getElementById('commandTarget').options).map(o => o.value)"
        )
        self.assertIn("ALL", options)
        self.assertIn("syn-agent-01", options)
        page.select_option("#commandTarget", "syn-agent-01")
        page.click("#commandPreviewBtn")
        page.click("#commandConfirmBtn")
        targeted = json.loads(page.inner_text("#commandJsonOutput"))
        self.assertEqual(targeted["target_id"], "syn-agent-01")

        page.select_option("#commandType", "PAUSE_ALL")
        page.select_option("#commandTarget", "ALL")
        page.fill("#commandDetail", "점검 중 일시정지")
        page.click("#commandPreviewBtn")
        page.click("#commandConfirmBtn")
        pause_row = json.loads(page.inner_text("#commandJsonOutput"))
        self.assertIn("PAUSE_ALL", pause_row["content"])
        self.assertIn("점검 중 일시정지", pause_row["content"])
        overflow = page.evaluate("({sw: document.documentElement.scrollWidth, iw: window.innerWidth})")
        self.assertLessEqual(overflow["sw"], overflow["iw"] + 1, overflow)

        for url in requests:
            self.assertTrue(url.startswith("file://"), url)
        self.assertEqual(errors, [])

    def test_07_five_minute_timer_reparses_local_snapshot(self):
        _ctx, page, requests, errors = self.new_page()
        page.clock.install()
        page.goto(INDEX.as_uri(), wait_until="load")
        page.evaluate(
            "text => { document.getElementById('snapshotInput').value = text; "
            "document.getElementById('snapshotLoadBtn').click(); }",
            self._sample_text,
        )
        self.assertEqual(page.evaluate("window.CommandCenterMobile.getState().refreshCount"), 0)
        self.assertEqual(page.locator(".track-card").count(), 4)

        page.clock.fast_forward(300000)
        self.assertEqual(page.evaluate("window.CommandCenterMobile.getState().refreshCount"), 1)
        self.assertIn("갱신", page.inner_text("#refreshAnnounce"))
        state = page.evaluate(
            "(() => { const s = window.CommandCenterMobile.getState(); "
            "return {next: s.nextRefreshAt, last: s.lastRefreshAt, raw: typeof s.rawText}; })()"
        )
        self.assertEqual(state["next"] - state["last"], 300000)
        self.assertEqual(state["raw"], "string")

        page.clock.fast_forward(300000)
        self.assertEqual(page.evaluate("window.CommandCenterMobile.getState().refreshCount"), 2)

        for url in requests:
            self.assertTrue(url.startswith("file://"), url)
        self.assertEqual(errors, [])

    def test_08_mobile_viewports_and_color_schemes(self):
        shots_dir = os.environ.get("CCM_SCREENSHOT_DIR")
        if shots_dir:
            Path(shots_dir).mkdir(parents=True, exist_ok=True)
        seen_bg = {}
        for width in (360, 430):
            for scheme in ("dark", "light"):
                _ctx, page, requests, errors = self.new_page(width=width, height=820, color_scheme=scheme)
                self.open_sample(page)
                self.wait_for_tracks(page, 4)
                overflow = page.evaluate(
                    "({sw: document.documentElement.scrollWidth, iw: window.innerWidth})"
                )
                self.assertLessEqual(overflow["sw"], overflow["iw"] + 1, (width, scheme, overflow))
                bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
                seen_bg[scheme] = bg
                if shots_dir:
                    page.screenshot(
                        path=str(Path(shots_dir) / f"mobile-{width}-{scheme}.png"),
                        full_page=True,
                    )
                for url in requests:
                    self.assertTrue(url.startswith("file://"), url)
                self.assertEqual(errors, [])
        self.assertNotEqual(seen_bg["dark"], seen_bg["light"])

    def test_09_email_scan_fast_and_bounded(self):
        _ctx, page, _requests, errors = self.new_page()
        page.goto(INDEX.as_uri(), wait_until="load")
        result = page.evaluate(
            """() => {
                const scan = window.CommandCenterMobile.scanSensitiveText;
                const t0 = performance.now();
                const longPlain = scan('a'.repeat(200000));
                const t1 = performance.now();
                const longAt = scan('a'.repeat(80000) + '@' + 'b'.repeat(80000));
                const t2 = performance.now();
                return {
                    plainCount: longPlain.length,
                    plainMs: t1 - t0,
                    atCount: longAt.length,
                    atMs: t2 - t1
                };
            }"""
        )
        self.assertEqual(result["plainCount"], 0)
        self.assertEqual(result["atCount"], 0)
        self.assertLess(result["plainMs"], 1000, result)
        self.assertLess(result["atMs"], 2000, result)

        # A synthetic email is still detected by the bounded pattern.
        email = _synthetic_secret("email")
        kinds = page.evaluate(
            "text => window.CommandCenterMobile.scanSensitiveText(text).map(f => f.kind)",
            "연락 " + email,
        )
        self.assertEqual(kinds, ["email"])

        # A large alphanumeric paste without '@' scans fast and fails as JSON, not as a block.
        status = page.evaluate(
            "text => { const r = window.CommandCenterMobile.parseSnapshotText(text); "
            "return {blocked: r.blocked, ok: r.ok}; }",
            "a" * 60000,
        )
        self.assertEqual(status, {"blocked": False, "ok": False})
        self.assertEqual(errors, [])

    def test_10_sha_uuid_and_own_ids_not_flagged_but_secrets_are(self):
        _ctx, page, _requests, errors = self.new_page()
        page.goto(INDEX.as_uri(), wait_until="load")
        h40 = _hex40()
        h64 = _hex64()
        own_id = "USER-MSG-20261222-0130-STATUS_CHECK-2"
        own_dedup = "user-msg-20261222-0130-status_check-2"
        exempt_text = " ".join([
            h40,
            h64,
            SYN_UUID,
            "USER-MSG-20261222-0130-STATUS_CHECK",
            own_dedup,
        ])
        found = page.evaluate(
            "text => window.CommandCenterMobile.scanSensitiveText(text).map(f => f.kind)",
            exempt_text,
        )
        self.assertEqual(found, [])

        payload = json.loads(self._sample_text)
        payload["tracks"][0]["note"] = "커밋 " + h40
        payload["agents"][0]["note"] = "해시 " + h64
        payload["messages"][0]["subject"] = "UUID " + SYN_UUID
        payload["messages"][0]["text"] = "msg_id " + own_id + " dedup " + own_dedup
        self.open_sample(page, json.dumps(payload, ensure_ascii=False))
        self.wait_for_tracks(page, 4)
        self.assertFalse(page.locator("#blockedBanner").is_visible())
        body = page.inner_text("body")
        self.assertIn(h40, body)
        self.assertIn(h64, body)
        self.assertIn(SYN_UUID, body)
        self.assertIn(own_id, body)

        # Secret prefixes and non-exempt tokens are still blocked.
        secret_cases = [
            ("sk" + "-" + "AbCdEf0123456789xyzXYZ01", "api-key"),
            ("gh" + "p_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8", "github-token"),
            ("AK" + "IA" + "IOSFODNN7EXAMPL1", "api-key"),
            ("AbCdEf12" * 4, "long-token"),
            ("ab12" * 10 + "c", "long-token"),
        ]
        for text, expected_kind in secret_cases:
            kinds = page.evaluate(
                "text => window.CommandCenterMobile.scanSensitiveText(text).map(f => f.kind)",
                text,
            )
            self.assertIn(expected_kind, kinds, text)
        self.assertEqual(errors, [])

    def test_11_sensitive_pattern_variants(self):
        _ctx, page, _requests, errors = self.new_page()
        page.goto(INDEX.as_uri(), wait_until="load")
        bearer_token = "Ab1Cd2Ef3Gh4Ij5Kl6Mn7Op8"
        variants = [
            ("bearer " + bearer_token, "bearer"),
            ("-----be" + "gin rsa private " + "key-----", "private-key"),
            ("-----BE" + "GIN PGP PRIVATE KEY BLOCK-----", "private-key"),
            ("-----be" + "gin pgp private key block-----", "private-key"),
            ("+82 " + "10-" + "1234-" + "5678", "phone-kr"),
            ("+82 " + "2-" + "123-" + "4567", "phone-kr"),
            ("0" + "2-" + "123-" + "4567", "phone-kr"),
            ("0" + "10-" + "1234-" + "5678", "phone-kr"),
            ("\uff10\uff11\uff10\uff0d\uff11\uff12\uff13\uff14\uff0d\uff15\uff16\uff17\uff18", "phone-kr"),
            ("AK" + "IA" + "IOSFODNN7EXAMPL1", "api-key"),
            ("gh" + "p_" + "ABCDEFGH" + "\u200b" + "IJKLMNOPQRSTUVWX123456", "github-token"),
            ("gh" + "p_" + "ABCDEFGH" + " " + "IJKLMNOPQRSTUVWX123456", "github-token"),
            ("sk" + "-" + "AbCdEf0123456789xyzXYZ01", "api-key"),
        ]
        for text, expected_kind in variants:
            kinds = page.evaluate(
                "text => window.CommandCenterMobile.scanSensitiveText(text).map(f => f.kind)",
                text,
            )
            self.assertIn(expected_kind, kinds, repr(text))

        # Integration: a lowercase bearer token in a snapshot blocks the load.
        bad = json.loads(self._sample_text)
        bad["messages"][0]["text"] = "토큰 테스트 bearer " + bearer_token
        page.fill("#snapshotInput", json.dumps(bad, ensure_ascii=False))
        page.click("#snapshotLoadBtn")
        self.assertTrue(page.locator("#blockedBanner").is_visible())
        self.assertIn("Bearer", page.inner_text("#blockedBanner"))
        self.assertNotIn(bearer_token, page.inner_text("body"))
        self.assertEqual(page.locator(".track-card").count(), 0)
        self.assertEqual(errors, [])

    def test_12_stale_boundary_and_newest_retained_after_cap(self):
        _ctx, page, _requests, errors = self.new_page()
        # Exactly 72h is stale; 1 second younger is not.
        boundary = json.loads(self._sample_text)
        boundary["generated_at"] = "2026-12-22T00:54:00+09:00"
        boundary["tasks"] = [
            {
                "id": "syn-task-exact",
                "title": "정확히 72시간 업무",
                "owner": "syn-agent-01",
                "status": "OPEN",
                "updated_at": "2026-12-19T00:54:00+09:00",
            },
            {
                "id": "syn-task-under",
                "title": "72시간 미만 업무",
                "owner": "syn-agent-01",
                "status": "OPEN",
                "updated_at": "2026-12-19T00:54:01+09:00",
            },
        ]
        self.open_sample(page, json.dumps(boundary, ensure_ascii=False))
        page.locator(".task-card").nth(1).wait_for()
        self.assertEqual(page.locator(".task-card.is-stale").count(), 1)
        self.assertIn("3일 이상 오래된 업무 1건 / 전체 2건", page.inner_text("#staleSummary"))
        stale_text = page.locator(".task-card.is-stale").inner_text()
        self.assertIn("정확히 72시간 업무", stale_text)
        self.assertIn("3일+ · 3일 경과", stale_text)
        under_text = page.locator(".task-card", has_text="72시간 미만 업무").inner_text()
        self.assertNotIn("3일+", under_text)

        # Oldest-first 205 tasks / 205 messages must keep the newest 200 after the cap.
        big = json.loads(self._sample_text)
        tasks = []
        tbase = datetime(2026, 12, 19, 0, 0, tzinfo=KST)
        for idx in range(205):
            tasks.append(
                {
                    "id": "syn-task-%03d" % idx,
                    "title": "과제 %03d" % idx,
                    "owner": "syn-agent-01",
                    "status": "OPEN",
                    "updated_at": (tbase + timedelta(minutes=idx)).isoformat(),
                }
            )
        messages = []
        mbase = datetime(2026, 12, 20, 0, 0, tzinfo=KST)
        for idx in range(205):
            messages.append(
                {
                    "id": "syn-msg-%03d" % idx,
                    "time": (mbase + timedelta(minutes=idx)).isoformat(),
                    "sender": "syn-agent-01",
                    "subject": "메시지 %03d" % idx,
                    "text": "본문 %03d" % idx,
                }
            )
        big["tasks"] = tasks
        big["messages"] = messages
        keep = page.evaluate(
            """text => {
                const r = window.CommandCenterMobile.parseSnapshotText(text);
                if (!r.ok) return {ok: false, error: r.error};
                const t = r.snapshot.tasks, m = r.snapshot.messages;
                return {
                    ok: true,
                    taskCount: t.length,
                    taskFirst: t[0].title,
                    taskHasNewest: t.some(x => x.title === '과제 204'),
                    taskHasOldest: t.some(x => x.title === '과제 000'),
                    msgCount: m.length,
                    msgHasNewest: m.some(x => x.subject === '메시지 204'),
                    msgHasOldest: m.some(x => x.subject === '메시지 000')
                };
            }""",
            json.dumps(big, ensure_ascii=False),
        )
        self.assertTrue(keep["ok"], keep)
        self.assertEqual(keep["taskCount"], 200)
        self.assertEqual(keep["taskFirst"], "과제 204")
        self.assertTrue(keep["taskHasNewest"])
        self.assertFalse(keep["taskHasOldest"])
        self.assertEqual(keep["msgCount"], 200)
        self.assertTrue(keep["msgHasNewest"])
        self.assertFalse(keep["msgHasOldest"])
        self.assertEqual(errors, [])

    def test_13_command_control_chars_and_same_minute_suffix(self):
        _ctx, page, requests, errors = self.new_page()
        page.goto(INDEX.as_uri(), wait_until="load")
        res = page.evaluate(
            """() => {
                const build = window.CommandCenterMobile.buildCommand;
                const scan = window.CommandCenterMobile.scanSensitiveText;
                const d1 = new Date('2030-01-01T00:15:10+09:00');
                const d1b = new Date('2030-01-01T00:15:50+09:00');
                const d2 = new Date('2030-01-01T00:16:00+09:00');
                const base = { type: 'STATUS_CHECK', target: 'ALL', assignee: '', mergeRef: '', detail: '' };
                const a = build(base, d1);
                const b = build(base, d1b);
                const c = build(base, d1b);
                const n = build(base, d2);
                const other = build({ type: 'PAUSE_ALL', target: 'ALL', assignee: '', mergeRef: '', detail: '' }, d1);
                const dirty = build({
                    type: 'CUSTOM', target: 'ALL', assignee: '', mergeRef: '',
                    detail: '점검\u0000\u001b[31m중\u0007\u007f입니다'
                }, d2);
                return {
                    ok: a.ok && b.ok && c.ok && n.ok && other.ok && dirty.ok,
                    ids: [a.row.msg_id, b.row.msg_id, c.row.msg_id, n.row.msg_id, other.row.msg_id],
                    dedups: [a.row.dedup_key, b.row.dedup_key, c.row.dedup_key, n.row.dedup_key],
                    scanIds: [
                        scan(a.row.msg_id).length,
                        scan(b.row.msg_id).length,
                        scan(b.row.dedup_key).length,
                        scan(c.row.msg_id).length
                    ],
                    dirtyContent: dirty.row.content,
                    dirtyHasControl: /[\u0000-\u001f\u007f]/.test(dirty.row.content),
                    dirtyJsonControl: /[\u0000-\u001f\u007f]/.test(dirty.jsonLine)
                };
            }"""
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["ids"][0], "USER-MSG-20300101-0015-STATUS_CHECK")
        self.assertEqual(res["ids"][1], "USER-MSG-20300101-0015-STATUS_CHECK-2")
        self.assertEqual(res["ids"][2], "USER-MSG-20300101-0015-STATUS_CHECK-3")
        self.assertEqual(res["ids"][3], "USER-MSG-20300101-0016-STATUS_CHECK")
        self.assertEqual(res["ids"][4], "USER-MSG-20300101-0015-PAUSE_ALL")
        self.assertEqual(res["dedups"][0], "user-msg-20300101-0015-status_check")
        self.assertEqual(res["dedups"][1], "user-msg-20300101-0015-status_check-2")
        self.assertEqual(res["dedups"][2], "user-msg-20300101-0015-status_check-3")
        self.assertEqual(res["dedups"][3], "user-msg-20300101-0016-status_check")
        self.assertEqual(res["scanIds"], [0, 0, 0, 0])
        self.assertFalse(res["dirtyHasControl"])
        self.assertFalse(res["dirtyJsonControl"])
        self.assertIn("점검", res["dirtyContent"])
        self.assertIn("입니다", res["dirtyContent"])

        # Control characters in snapshot fields are stripped before rendering too.
        payload = json.loads(self._sample_text)
        payload["tracks"][0]["name"] = "트랙\u0000\u001b[31m오염\u0007\u007f시도"
        self.open_sample(page, json.dumps(payload, ensure_ascii=False))
        self.wait_for_tracks(page, 4)
        track_title = page.locator(".track-card h3").first.text_content()
        self.assertIsNone(re.search(r"[\u0000-\u001f\u007f]", track_title), repr(track_title))
        self.assertIn("트랙", track_title)
        self.assertIn("오염", track_title)

        for url in requests:
            self.assertTrue(url.startswith("file://"), url)
        self.assertEqual(errors, [])

    def test_14_compact_scan_sk_boundary_no_word_false_positive(self):
        _ctx, page, requests, errors = self.new_page()
        page.goto(INDEX.as_uri(), wait_until="load")
        scan = "t => window.CommandCenterMobile.scanSensitiveText(t).map(f => f.kind)"

        # Ordinary English words ending in "sk-" must not be misread as sk- API keys
        # after the whitespace-stripped compact pass (PKL3 T-36 / PKL2 P3-05).
        benign = [
            "disk- usage monitor 1234567890",
            "task- 20261222deadlinetracking",
            "mask- ABCDEFGHIJKLMNOPQRST",
            "risk- 0123456789abcdefghij",
            "보고서: disk- usage monitor 1234567890 / task- 20261222deadlinetracking",
            "plain text without any secret 1234567890",
        ]
        for text in benign:
            self.assertEqual(page.evaluate(scan, text), [], repr(text))

        # Real sk- keys (including the space-split "sk- <token>" form) stay blocked.
        secrets = [
            "sk- AbCdEf0123456789xyzXYZ01",
            "sk- 12345678901234567890",
            "API sk- AbCdEf0123456789xyzXYZ01",
            "토큰 sk- AbCdEf0123456789xyzXYZ01",
            "토큰sk- AbCdEf0123456789xyzXYZ01",
            "sk-AbCdEf0123456789xyzXYZ01",
        ]
        for text in secrets:
            self.assertIn("api-key", page.evaluate(scan, text), repr(text))

        # Redaction keeps benign wording intact and still blocks split sk- keys.
        self.assertEqual(
            page.evaluate("t => window.CommandCenterMobile.redactSensitive(t)", "disk- usage monitor 1234567890"),
            "disk- usage monitor 1234567890",
        )
        self.assertEqual(
            page.evaluate("t => window.CommandCenterMobile.redactSensitive(t)", "sk- AbCdEf0123456789xyzXYZ01"),
            "[차단:api-key]",
        )

        # Integration: a snapshot with ordinary "disk- usage..." prose loads normally.
        payload = json.loads(self._sample_text)
        payload["tracks"][0]["note"] = "disk- usage monitor 1234567890"
        payload["messages"][0]["subject"] = "task- 20261222deadlinetracking"
        payload["messages"][0]["text"] = "mask- ABCDEFGHIJKLMNOPQRST and disk- usage monitor 1234567890"
        self.open_sample(page, json.dumps(payload, ensure_ascii=False))
        self.wait_for_tracks(page, 4)
        self.assertFalse(page.locator("#blockedBanner").is_visible())
        self.assertIn("disk- usage monitor 1234567890", page.inner_text("body"))

        # Integration: the space-split sk- key still blocks the snapshot.
        bad = json.loads(self._sample_text)
        bad["messages"][0]["text"] = "키 sk- AbCdEf0123456789xyzXYZ01"
        page.fill("#snapshotInput", json.dumps(bad, ensure_ascii=False))
        page.click("#snapshotLoadBtn")
        self.assertTrue(page.locator("#blockedBanner").is_visible())
        self.assertIn("API 키 의심", page.inner_text("#blockedBanner"))
        self.assertNotIn("AbCdEf0123456789", page.inner_text("body"))

        for url in requests:
            self.assertTrue(url.startswith("file://"), url)
        self.assertEqual(errors, [])

    def test_15_invisible_format_and_bidi_chars_normalized(self):
        _ctx, page, requests, errors = self.new_page()
        page.goto(INDEX.as_uri(), wait_until="load")
        scan = "t => window.CommandCenterMobile.scanSensitiveText(t).map(f => f.kind)"
        invisible = [
            0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E,
            0x2060, 0x2061, 0x2064, 0x2066, 0x2069, 0xFEFF,
            0x00AD, 0x034F, 0x180E, 0x061C, 0x3164, 0x2800,
        ]
        for cp in invisible:
            ch = chr(cp)
            ghp = "ghp_ABCDEFGH" + ch + "IJKLMNOPQRSTUVWX123456"
            self.assertIn("github-token", page.evaluate(scan, ghp), hex(cp))
            aiza = "AIzaSyA1234567890" + ch + "ABCDEFGHIJKLMNOP"
            self.assertIn("api-key", page.evaluate(scan, aiza), hex(cp))
            sk = "sk-AbCdEf0123" + ch + "456789xyzXYZ01"
            self.assertIn("api-key", page.evaluate(scan, sk), hex(cp))
        # Every invisible format character is removed by normalizeForScan (redact path).
        for cp in invisible:
            out = page.evaluate("t => window.CommandCenterMobile.redactSensitive(t)", "a" + chr(cp) + "b")
            self.assertEqual(out, "ab", hex(cp))

        # Integration: an invisible-char-split token in a snapshot blocks the load.
        bad = json.loads(self._sample_text)
        bad["messages"][0]["text"] = "토큰 ghp_ABCDEFGH\u200eIJKLMNOPQRSTUVWX123456"
        page.fill("#snapshotInput", json.dumps(bad, ensure_ascii=False))
        page.click("#snapshotLoadBtn")
        self.assertTrue(page.locator("#blockedBanner").is_visible())
        self.assertIn("GitHub 토큰 의심", page.inner_text("#blockedBanner"))
        self.assertEqual(page.locator(".track-card").count(), 0)
        self.assertNotIn("ABCDEFGH", page.inner_text("body"))

        # A snapshot carrying invisible formatting around normal prose still loads.
        ok = json.loads(self._sample_text)
        ok["tracks"][0]["note"] = "disk- usage\u200e monitor 1234567890"
        page.fill("#snapshotInput", json.dumps(ok, ensure_ascii=False))
        page.click("#snapshotLoadBtn")
        self.wait_for_tracks(page, 4)
        self.assertFalse(page.locator("#blockedBanner").is_visible())
        for url in requests:
            self.assertTrue(url.startswith("file://"), url)
        self.assertEqual(errors, [])

    def test_16_same_minute_mixed_command_types_keep_counter_per_type(self):
        _ctx, page, requests, errors = self.new_page()
        page.goto(INDEX.as_uri(), wait_until="load")
        res = page.evaluate(
            """() => {
                const build = window.CommandCenterMobile.buildCommand;
                const scan = window.CommandCenterMobile.scanSensitiveText;
                const d1 = new Date('2030-02-01T09:30:05+09:00');
                const d1b = new Date('2030-02-01T09:30:55+09:00');
                const d2 = new Date('2030-02-01T09:31:00+09:00');
                const base = { target: 'ALL', assignee: '', mergeRef: '', detail: '' };
                const cmd = (type, extra) => Object.assign({}, base, { type: type }, extra || {});
                const a1 = build(cmd('STATUS_CHECK'), d1);
                const b1 = build(cmd('PAUSE_ALL'), d1b);
                const a2 = build(cmd('STATUS_CHECK'), d1b);
                const b2 = build(cmd('PAUSE_ALL'), d1b);
                const a3 = build(cmd('STATUS_CHECK'), d1b);
                const n1 = build(cmd('STATUS_CHECK'), d2);
                const b3 = build(cmd('PAUSE_ALL'), d2);
                const rows = [a1, b1, a2, b2, a3, n1, b3];
                return {
                    ok: rows.every(r => r.ok),
                    ids: rows.map(r => r.row.msg_id),
                    dedups: rows.map(r => r.row.dedup_key),
                    scanCounts: rows.map(r => scan(r.row.msg_id).length + scan(r.row.dedup_key).length),
                    unique: new Set(rows.map(r => r.row.msg_id)).size
                };
            }"""
        )
        self.assertTrue(res["ok"])
        self.assertEqual(
            res["ids"],
            [
                "USER-MSG-20300201-0930-STATUS_CHECK",
                "USER-MSG-20300201-0930-PAUSE_ALL",
                "USER-MSG-20300201-0930-STATUS_CHECK-2",
                "USER-MSG-20300201-0930-PAUSE_ALL-2",
                "USER-MSG-20300201-0930-STATUS_CHECK-3",
                "USER-MSG-20300201-0931-STATUS_CHECK",
                "USER-MSG-20300201-0931-PAUSE_ALL",
            ],
        )
        self.assertEqual(
            res["dedups"],
            [
                "user-msg-20300201-0930-status_check",
                "user-msg-20300201-0930-pause_all",
                "user-msg-20300201-0930-status_check-2",
                "user-msg-20300201-0930-pause_all-2",
                "user-msg-20300201-0930-status_check-3",
                "user-msg-20300201-0931-status_check",
                "user-msg-20300201-0931-pause_all",
            ],
        )
        self.assertEqual(res["unique"], 7)
        self.assertEqual(res["scanCounts"], [0, 0, 0, 0, 0, 0, 0])
        for url in requests:
            self.assertTrue(url.startswith("file://"), url)
        self.assertEqual(errors, [])

    def test_17_compact_chained_word_sk_still_blocks_nested_secret(self):
        _ctx, page, requests, errors = self.new_page()
        page.goto(INDEX.as_uri(), wait_until="load")
        scan = "t => window.CommandCenterMobile.scanSensitiveText(t).map(f => f.kind)"
        redact = "t => window.CommandCenterMobile.redactSensitive(t)"

        # PKL3 T-43 / PKL2 P3-07: a word ending in "sk-" right before a space-split secret.
        # The compact pass glues them ("disk-sk-<token>") and the greedy regex first matches
        # "sk-sk-<token>" from inside "disk-". Rejecting that match must not skip the real
        # nested "sk-" / "AIza" / "AKIA" token (multi-space and newline variants included).
        chained = [
            "disk- sk- AbCdEf0123456789xyzXYZ01",
            "task- sk- 12345678901234567890",
            "ask- sk- AbCdEf0123456789xyzXYZ01",
            "risk- sk- 12345678901234567890",
            "mask- sk- AbCdEf0123456789xyzXYZ01",
            "disk- sk-    AbCdEf0123456789xyzXYZ01",
            "disk-\nsk- AbCdEf0123456789xyzXYZ01",
            "disk- sk- sk- AbCdEf0123456789xyzXYZ01",
            "disk- AIza Sy" + "A" * 33,
            "task- AIza Sy" + "A" * 33,
            "disk- AKIA IOSFODNN7EXAMPLE",
            "보고서: disk- sk- AbCdEf0123456789xyzXYZ01 확인",
        ]
        for text in chained:
            self.assertIn("api-key", page.evaluate(scan, text), repr(text))
            self.assertEqual(page.evaluate(redact, text), "[차단:api-key]", repr(text))

        # Word-only look-alikes stay clean after the retry change (T-36 / P3-05 regression).
        benign = [
            "disk- usage monitor 1234567890",
            "task- 20261222deadlinetracking",
            "mask- ABCDEFGHIJKLMNOPQRST",
            "risk- 0123456789abcdefghij",
            "ask- 0123456789abcdefghij",
            "desk- abcdefghij0123456789",
            "disk- disk- disk- ",
        ]
        for text in benign:
            self.assertEqual(page.evaluate(scan, text), [], repr(text))
            self.assertEqual(page.evaluate(redact, text), text, repr(text))

        # Integration: the chained form blocks the snapshot and never renders the raw token.
        bad = json.loads(self._sample_text)
        bad["messages"][0]["text"] = "disk- sk- AbCdEf0123456789xyzXYZ01"
        page.fill("#snapshotInput", json.dumps(bad, ensure_ascii=False))
        page.click("#snapshotLoadBtn")
        self.assertTrue(page.locator("#blockedBanner").is_visible())
        self.assertIn("API 키 의심", page.inner_text("#blockedBanner"))
        self.assertEqual(page.locator(".track-card").count(), 0)
        self.assertNotIn("AbCdEf0123456789", page.inner_text("body"))

        bad2 = json.loads(self._sample_text)
        bad2["tracks"][0]["note"] = "disk- AKIA IOSFODNN7EXAMPLE"
        page.fill("#snapshotInput", json.dumps(bad2, ensure_ascii=False))
        page.click("#snapshotLoadBtn")
        self.assertTrue(page.locator("#blockedBanner").is_visible())
        self.assertNotIn("IOSFODNN7EXAMPLE", page.inner_text("body"))

        # Integration: ordinary "disk- usage..." prose still loads normally.
        ok = json.loads(self._sample_text)
        ok["tracks"][0]["note"] = "disk- usage monitor 1234567890"
        ok["messages"][0]["text"] = "task- 20261222deadlinetracking"
        page.fill("#snapshotInput", json.dumps(ok, ensure_ascii=False))
        page.click("#snapshotLoadBtn")
        self.wait_for_tracks(page, 4)
        self.assertFalse(page.locator("#blockedBanner").is_visible())
        self.assertIn("disk- usage monitor 1234567890", page.inner_text("body"))

        # Performance: 500k "disk- " stays linear after the rejected-match retry.
        perf = page.evaluate(
            """() => {
                const scan = window.CommandCenterMobile.scanSensitiveText;
                const text = 'disk- '.repeat(83333);
                const t0 = performance.now();
                const findings = scan(text);
                const ms = performance.now() - t0;
                return { len: text.length, count: findings.length, ms: ms };
            }"""
        )
        self.assertEqual(perf["len"], 499998)
        self.assertEqual(perf["count"], 0)
        self.assertLess(perf["ms"], 500, perf)

        for url in requests:
            self.assertTrue(url.startswith("file://"), url)
        self.assertEqual(errors, [])

    def test_18_unicode_cf_format_chars_normalized(self):
        _ctx, page, requests, errors = self.new_page()
        page.goto(INDEX.as_uri(), wait_until="load")
        scan = "t => window.CommandCenterMobile.scanSensitiveText(t).map(f => f.kind)"
        redact = "t => window.CommandCenterMobile.redactSensitive(t)"

        # PKL3 T-42 / PKL2 O-06: every Unicode Format character (\p{Cf}) is stripped before
        # scanning, not only the 27 explicitly listed code points.
        res = page.evaluate(
            """() => {
                const scan = window.CommandCenterMobile.scanSensitiveText;
                const redact = window.CommandCenterMobile.redactSensitive;
                const cfRe = /\\p{Cf}/u;
                const failures = [];
                let cfCount = 0;
                for (let cp = 0; cp <= 0x10FFFF; cp++) {
                    if (cp >= 0xD800 && cp <= 0xDFFF) continue;
                    const ch = String.fromCodePoint(cp);
                    if (!cfRe.test(ch)) continue;
                    cfCount++;
                    const stripped = redact('a' + ch + 'b');
                    const ghp = scan('ghp_ABCDEFGH' + ch + 'IJKLMNOPQRSTUVWX123456').map(f => f.kind);
                    const sk = scan('sk-AbCdEf0123' + ch + '456789xyzXYZ01').map(f => f.kind);
                    if (stripped !== 'ab' || ghp.indexOf('github-token') < 0 || sk.indexOf('api-key') < 0) {
                        failures.push(cp);
                    }
                }
                return { cfCount: cfCount, failures: failures };
            }"""
        )
        self.assertGreaterEqual(res["cfCount"], 160)
        self.assertEqual(res["failures"], [])

        # Sampled Cf characters named by the reviewers (Arabic signs, tags, deprecated operators).
        cf_extra = [0x0600, 0x0605, 0x06DD, 0x070F, 0x0890, 0x0891, 0x08E2, 0x110BD, 0x13439, 0x1343F,
                    0x1BCA0, 0x1D173, 0x1D17A, 0x206A, 0x206F, 0xFFF9, 0xFFFA, 0xFFFB, 0xE0001,
                    0xE0020, 0xE007F]
        for cp in cf_extra:
            ch = chr(cp)
            self.assertIn("api-key", page.evaluate(scan, "AIzaSyA1234567890" + ch + "ABCDEFGHIJKLMNOP"), hex(cp))
            self.assertEqual(page.evaluate(redact, "a" + ch + "b"), "ab", hex(cp))

        # Explicit-list characters that are not Cf (CGJ, Braille blank, Hangul filler, U+2065) remain.
        for cp in (0x034F, 0x2800, 0x3164, 0x2065):
            self.assertEqual(page.evaluate(redact, "a" + chr(cp) + "b"), "ab", hex(cp))

        # Integration: a Cf-split GitHub token blocks the snapshot and the raw token is not shown.
        bad = json.loads(self._sample_text)
        bad["messages"][0]["text"] = "토큰 ghp_ABCDEFGH\u206aIJKLMNOPQRSTUVWX123456"
        page.fill("#snapshotInput", json.dumps(bad, ensure_ascii=False))
        page.click("#snapshotLoadBtn")
        self.assertTrue(page.locator("#blockedBanner").is_visible())
        self.assertIn("GitHub 토큰 의심", page.inner_text("#blockedBanner"))
        self.assertEqual(page.locator(".track-card").count(), 0)
        self.assertNotIn("ABCDEFGH", page.inner_text("body"))

        # Integration: Cf characters inside ordinary prose are dropped and the snapshot loads.
        ok = json.loads(self._sample_text)
        ok["tracks"][0]["note"] = "disk- usage\u206a monitor 1234567890"
        page.fill("#snapshotInput", json.dumps(ok, ensure_ascii=False))
        page.click("#snapshotLoadBtn")
        self.wait_for_tracks(page, 4)
        self.assertFalse(page.locator("#blockedBanner").is_visible())

        for url in requests:
            self.assertTrue(url.startswith("file://"), url)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
