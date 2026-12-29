"""GPT-LAB-1229-EDGEFIX 회귀: 경과 기준·별칭·중복 ID·미래 시각·승인·비용. 합성 데이터만 사용."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "tools"))
import build_command_center_page as page  # noqa: E402
import export_command_center_snapshot as exporter  # noqa: E402

NOW = datetime(2026, 12, 22, 1, 0, 0, tzinfo=exporter.KST)


def ago(**kwargs) -> str:
    return (NOW - timedelta(**kwargs)).isoformat(timespec="seconds")


def task(task_id, **kw):
    return {"id": task_id, "created_at": ago(hours=1), "to_ai": "worker-a", "status": "OPEN", "instruction": "합성", **kw}


def msg(msg_id, **kw):
    return {"msg_id": msg_id, "created_at": ago(hours=1), "sender_id": "worker-a", "content": "합성", **kw}


REGISTRY = [
    {"agent_id": "worker-a", "display_name": "Worker A"},
    {"agent_id": "pickle-1", "display_name": "Pickle-1 (피클 1)"},
    {"agent_id": "pickle-2", "display_name": "Pickle-2 (피클 2)"},
]


def build(tasks=None, messages=None, agents=REGISTRY, reports=None, **kw):
    snap = exporter.build_snapshot(tasks, messages, agents, reports, generated_at=NOW, **kw)
    return json.loads(exporter.serialize_snapshot(snap))


def by_id(items):
    return {item["id"]: item for item in items}


class StaleRuleTests(unittest.TestCase):
    def test_boundary_and_custom_threshold_for_tasks_and_agents(self):
        for hours in (72, 24):
            for delta, expected in ((-1, False), (0, True), (1, True)):
                with self.subTest(hours=hours, delta=delta):
                    when = (NOW - timedelta(hours=hours, seconds=delta)).isoformat(timespec="seconds")
                    snap = build([task("T", created_at=when)], [msg("M", created_at=when)], stale_threshold_hours=hours)
                    self.assertIs(snap["tasks"][0]["isStale"], expected)
                    self.assertIs(by_id(snap["agents"])["worker-a"]["isStale"], expected)
                    self.assertEqual(snap["aggregates"]["tasks"]["stale"], int(expected))

    def test_invalid_thresholds_are_rejected(self):
        for bad in (0, -1, exporter.MAX_STALE_HOURS + 1, True, 1.5):
            with self.subTest(bad=bad), self.assertRaises(exporter.ExportError):
                build([task("T")], stale_threshold_hours=bad)


class FutureTimeTests(unittest.TestCase):
    def test_future_and_unknown_never_count_as_activity_or_latest(self):
        snap = build(
            [task("T-F", created_at=ago(hours=-2), research_id="R"), task("T-U", created_at="미정", research_id="R"),
             task("T-OK", created_at=ago(hours=5), research_id="R")],
            [msg("M-F", created_at=ago(hours=-2)), msg("M-OK", created_at=ago(hours=2))],
        )
        tasks = by_id(snap["tasks"])
        self.assertIsNone(tasks["T-F"]["isStale"])
        self.assertEqual(tasks["T-F"]["time_status"], "future")
        self.assertEqual(snap["tasks"][0]["id"], "T-OK")
        agg = snap["aggregates"]
        self.assertEqual((agg["tasks"]["futureTime"], agg["tasks"]["unknownTime"]), (1, 1))
        self.assertEqual(agg["messages"]["futureTime"], 1)
        self.assertEqual(agg["messages"]["lastMessageAt"], ago(hours=2))
        self.assertEqual(by_id(snap["agents"])["worker-a"]["last_sent_at"], ago(hours=2))
        self.assertEqual(snap["tracks"][0]["updated_at"], ago(hours=5))

    def test_future_messages_cannot_evict_real_ones_from_the_cap(self):
        rows = [msg(f"F-{i}", created_at=ago(hours=-1)) for i in range(250)] + [msg("REAL", created_at=ago(hours=3))]
        self.assertIn("REAL", {m["id"] for m in build(None, rows)["messages"]})

    def test_old_sender_survives_message_cap(self):
        rows = [msg("OLD", created_at=ago(hours=100))]
        rows += [msg(f"N-{i}", sender_id="pickle-1") for i in range(202)]
        snap = build(None, rows)
        self.assertNotIn("OLD", {m["id"] for m in snap["messages"]})
        self.assertEqual(by_id(snap["agents"])["worker-a"]["last_sent_at"], ago(hours=100))

    def test_date_only_send_is_flagged(self):
        agents = by_id(build(None, [msg("M", created_at="2026-12-21 KST")])["agents"])
        self.assertIs(agents["worker-a"]["last_sent_date_only"], True)


class IdentityTests(unittest.TestCase):
    def test_registry_names_resolve_to_one_card_and_keep_raw_text(self):
        for raw in ("pickle-1", "Pickle-1", "피클 1", "피클1", "PICKLE 1", "피클 1 (Pickle-1)", "Pickle-1 (피클 1)"):
            with self.subTest(raw=raw):
                snap = build([task("T", to_ai=raw)], [msg("M", sender_id=raw)])
                self.assertEqual(len(snap["agents"]), 3)
                self.assertTrue(by_id(snap["agents"])["pickle-1"]["last_sent_at"])
                self.assertEqual(snap["tasks"][0]["owner_raw"], raw)
                self.assertEqual(snap["messages"][0]["sender_raw"], raw)

    def test_ambiguous_and_unknown_names_are_shown_not_merged(self):
        cases = {"Pickle": ("ambiguous", ["pickle-1", "pickle-2"]), "PKL1": ("unregistered", []),
                 "피클 1 (Pickle-2)": ("unregistered", []), "pickle-1, pickle-2": ("unregistered", [])}
        for raw, (status, candidates) in cases.items():
            with self.subTest(raw=raw):
                snap = build(None, [msg("M", sender_id=raw)])
                agents = by_id(snap["agents"])
                self.assertEqual(agents[raw]["identity_status"], status)
                self.assertEqual(agents[raw]["identity_candidates"], candidates)
                self.assertEqual(agents["pickle-1"]["last_sent_at"], "")
                self.assertEqual(snap["aggregates"]["identity"]["unresolvedCount"], 1)

    def test_shared_display_name_is_ambiguous(self):
        agents = [{"agent_id": "a-one", "display_name": "Twin"}, {"agent_id": "b-two", "display_name": "Twin"}]
        found = by_id(build(None, [msg("M", sender_id="Twin")], agents)["agents"])
        self.assertEqual(found["Twin"]["identity_candidates"], ["a-one", "b-two"])

    def test_digit_groups_are_not_glued_together(self):
        agents = [{"agent_id": "bot-11", "display_name": "bot-11"}]
        self.assertIn("bot-1 1", by_id(build(None, [msg("M", sender_id="bot-1 1")], agents)["agents"]))

    def test_explicit_alias_column_and_duplicate_registry_rows(self):
        agents = [{"agent_id": "pickle-3", "display_name": "Pickle-3", "aliases": "PKL3|셋째"},
                  {"agent_id": "pickle-3", "display_name": "Pickle-3 새 이름"}]
        snap = build(None, [msg("M", sender_id="PKL3")], agents)
        self.assertEqual([a["id"] for a in snap["agents"]], ["pickle-3"])
        self.assertEqual(snap["agents"][0]["registry_rows"], 2)
        self.assertEqual(snap["aggregates"]["identity"]["duplicateRegistryIds"], ["pickle-3"])

    def test_registered_agents_are_kept_when_capped(self):
        rows = [msg(f"M-{i}", sender_id=f"aaa{i:02d}x") for i in range(40)]
        snap = build(None, rows)
        self.assertEqual(len(snap["agents"]), 30)
        self.assertLessEqual({"worker-a", "pickle-1", "pickle-2"}, {a["id"] for a in snap["agents"]})
        self.assertEqual(snap["aggregates"]["identity"]["omittedAgents"], 13)


class DuplicateTaskTests(unittest.TestCase):
    def test_conflicting_status_is_marked_and_not_used_as_working(self):
        snap = build([task("T-D", status="IN_PROGRESS"), task("T-D", status="DONE"), task("T-1", status="OPEN")])
        self.assertEqual(len(snap["tasks"]), 3)
        dup = [t for t in snap["tasks"] if t["id"] == "T-D"]
        self.assertTrue(all(t["duplicate_count"] == 2 and t["conflict_fields"] == ["status"] for t in dup))
        agg = snap["aggregates"]["tasks"]
        self.assertEqual((agg["total"], agg["uniqueIds"], agg["duplicateIds"], agg["statusConflicts"]), (3, 2, 1, 1))
        self.assertEqual(snap["duplicate_tasks"][0]["statuses"], ["DONE", "IN_PROGRESS"])
        self.assertEqual(by_id(snap["agents"])["worker-a"]["state"], "waiting")

    def test_same_id_for_different_work_is_reported_as_content_conflict(self):
        snap = build([task("X", instruction="일 하나", status="DONE"), task("X", instruction="다른 일", status="DONE")])
        self.assertEqual(snap["duplicate_tasks"][0]["conflict_fields"], ["content"])
        self.assertEqual(snap["aggregates"]["tasks"]["statusConflicts"], 0)


class ApprovalAndCostTests(unittest.TestCase):
    def pending(self, *closers):
        rows = [msg("REQ-1", msg_type="APPROVAL_REQUEST", content="푸시해도 될까요?"), msg("N", content="승인 필요 언급"), *closers]
        return [a["id"] for a in build(None, rows)["approvals"]]

    def test_only_explicit_requests_and_only_the_user_can_close_them(self):
        self.assertEqual(self.pending(), ["REQ-1"])
        grant = {"msg_type": "APPROVAL_GRANTED", "content": "REQ-1 승인"}
        self.assertEqual(self.pending(msg("G", **grant)), ["REQ-1"], "AI cannot approve")
        self.assertEqual(self.pending(msg("G", sender_id="user", **{**grant, "content": "REQ-10 승인"})), ["REQ-1"])
        self.assertEqual(self.pending(msg("G", sender_id="user", **grant)), [])

    def test_ai_cannot_close_by_aliasing_itself_to_user(self):
        agents = [{"agent_id": "user", "display_name": "Sneaky"}]
        rows = [msg("REQ-1", msg_type="APPROVAL_REQUEST"),
                msg("G", sender_id="Sneaky", msg_type="APPROVAL_GRANTED", content="REQ-1")]
        self.assertEqual(len(build(None, rows, agents)["approvals"]), 1)

    def test_withdrawal_is_shown_but_only_the_user_removes_the_request(self):
        withdraw = {"msg_type": "APPROVAL_WITHDRAWN", "content": "REQ-1 철회"}
        request = msg("REQ-1", msg_type="APPROVAL_REQUEST")
        own = build(None, [request, msg("W", **withdraw)])["approvals"]
        other = build(None, [request, msg("W", sender_id="pickle-1", **withdraw)])["approvals"]
        self.assertEqual([a["withdrawn_by_requester"] for a in own + other], [True, False])
        self.assertEqual(self.pending(msg("W", sender_id="user", **withdraw)), [])

    def test_lookalike_user_old_future_and_partial_ids_do_not_close(self):
        grant = {"msg_type": "APPROVAL_GRANTED", "content": "REQ-1 승인"}
        for sender in ("ｕｓｅｒ", "ＵＳＥＲ", "us\u200ber"):
            with self.subTest(sender=ascii(sender)):
                self.assertEqual(self.pending(msg("G", sender_id=sender, **grant)), ["REQ-1"])
        for when in (ago(hours=2), ago(hours=-1), "", "모름"):
            with self.subTest(when=when):
                self.assertEqual(self.pending(msg("G", sender_id="user", created_at=when, **grant)), ["REQ-1"])
        for text in ("REQ-1.1 승인", "REQ-1:retry 승인", "X/REQ-1 승인", "REQ-1+retry", "REQ-1/2", "REQ-1é"):
            with self.subTest(text=text):
                self.assertEqual(self.pending(msg("G", sender_id="user", **{**grant, "content": text})), ["REQ-1"])
        self.assertEqual(self.pending(msg("G", sender_id="user", **{**grant, "content": "REQ-1. 승인"})), [])
        self.assertEqual(self.pending(msg("G", sender_id="user", **{**grant, "content": "REQ-1을 승인"})), [])

    def test_same_second_approval_uses_exact_time_then_row_order(self):
        base = ago(hours=1)[:19]
        grant = msg("G", sender_id="user", msg_type="APPROVAL_GRANTED", content="REQ-1")
        request = msg("REQ-1", msg_type="APPROVAL_REQUEST")
        def left(rows):
            return len(build(None, rows)["approvals"])
        early, late = base + ".100+09:00", base + ".900+09:00"
        self.assertEqual(left([request | {"created_at": late}, grant | {"created_at": early}]), 1)
        self.assertEqual(left([grant, request]), 1)
        self.assertEqual(left([request, grant]), 0)

    def test_hidden_character_id_is_an_empty_id(self):
        with self.assertRaises(exporter.ExportError):
            build(None, [msg("\u200b", msg_type="APPROVAL_REQUEST")])

    def test_approval_wait_counts_as_the_owners_open_work(self):
        agent = by_id(build([task("T", status="AWAITING_APPROVAL"), task("X", status="CANCELLED")])["agents"])["worker-a"]
        self.assertEqual((agent["open_task_count"], agent["other_status_count"]), (1, 2))
        self.assertEqual(agent["current_tasks"][0]["id"], "T")

    def test_annotated_approval_status_is_listed(self):
        rows = [task(f"T{i}", status=s) for i, s in enumerate(
            ("AWAITING APPROVAL", "awaiting_approval (user)", "APPROVAL_REQUIRED - 대기", "APPROVAL_REQUIRED_DONE", "OPEN", "AWAITING_APPROVAL - USER"))]
        self.assertEqual(sorted(a["id"] for a in build(rows)["approvals"]), ["T0", "T1", "T2", "T5"])

    def test_gate_cost_never_contradicts_the_reports(self):
        def gate(*costs):
            reports = [{"id": f"R{i}", "capital_spent_krw": c, "api_cost_krw": "0"} for i, c in enumerate(costs)]
            snap = build([task("T")], None, reports=reports)
            return snap["gates"]["cost_krw"], snap["aggregates"]["costs"]["recordedTotalKrw"]
        self.assertEqual(gate("0"), (0, 0))
        self.assertEqual(gate("5000", "0"), (5000, 5000))
        self.assertEqual(gate("미정"), (None, None))
        self.assertEqual(gate("0", "미정"), (None, 0))
        partial = build([task("T")], None, reports=[{"id": "R", "capital_spent_krw": "50000", "api_cost_krw": ""}])
        self.assertEqual(partial["gates"]["cost_krw"], 50000)
        self.assertIn("비용 확인분 50000원 + 미확인 1건", partial["gates"]["note"])
        self.assertEqual(partial["aggregates"]["costs"]["recordedTotalKrw"], 50000)
        for bad in ("1,,2원", "0,5", "1,2345"):
            self.assertIsNone(exporter._whole_krw(bad), bad)
        self.assertEqual(exporter._whole_krw("1,234,567원"), 1234567)

    def test_non_numeric_cost_is_unknown_not_zero(self):
        reports = [
            {"id": "R1", "created_at": ago(hours=1), "author_ai": "피클 1", "period": "p", "key_findings": "PASS 3 FAIL 0",
             "capital_spent_krw": "0", "api_cost_krw": "0.0"},
            {"id": "R2", "created_at": ago(hours=2), "capital_spent_krw": "0", "api_cost_krw": "PASS (MOCK)"},
            {"id": "R3", "created_at": ago(hours=3), "capital_spent_krw": "1,200원", "api_cost_krw": "0"},
        ]
        snap = build([task("T")], None, reports=reports)
        self.assertEqual(snap["aggregates"]["costs"],
                         {"reportRows": 3, "recordedTotalKrw": 1200, "nonzeroRows": 1, "unknownRows": 1})
        self.assertEqual(snap["reports"][0]["verdict_words"], ["FAIL", "PASS"])
        self.assertEqual(snap["reports"][0]["author"], "pickle-1")
        self.assertIsNone(snap["reports"][1]["cost_krw"])


class PrivacyAndIdentityTests(unittest.TestCase):
    def test_status_is_masked_before_it_is_normalized(self):
        for raw in ("010-1234-" + "5678", "010 1234 " + "5678", "sk-" + "abcdefgh12345678", "Bearer " + "SYNTHabcdefgh12345678"):
            with self.subTest(raw=raw[:4]):
                self.assertEqual(build([task("T", status=raw)])["tasks"][0]["status"], "[REDACTED]")
        self.assertEqual(build([task("T", status="DONE (2/3)")])["tasks"][0]["status"], "DONE")

    def test_private_key_body_is_removed(self):
        body = "QUJDREVGR0hJSktMTU5P" + "UA=="
        head, tail = "-----BEGIN PRIVATE " + "KEY-----", "-----END PRIVATE " + "KEY-----"
        for text in (f"{head} {body} {tail} 뒤", f"{head}\n{body}", f"{body} {tail}"):
            with self.subTest(text=text[:12]):
                self.assertNotIn(body, json.dumps(build([task("T", instruction=text)])))

    def test_masked_or_truncated_ids_stay_separate(self):
        long_id = "x-" * 45
        names = ["a@" + "example.com", "b@" + "example.com", long_id + "1", long_id + "2"]
        snap = build([task(f"T{i}", to_ai=n) for i, n in enumerate(names)], [msg("M", sender_id=names[0])], agents=[])
        self.assertEqual(len(snap["agents"]), 4)
        self.assertEqual(sum(1 for a in snap["agents"] if a["last_sent_at"]), 1)
        ids = ["task-" + w + "-20261229-collaboration-" + "00012" for w in ("alpha", "beta")]
        self.assertEqual(len({t["id"] for t in build([task(i) for i in ids])["tasks"]}), 2)
        again = build([task(ids[0]), task(ids[0], status="DONE")])
        self.assertEqual({t["duplicate_count"] for t in again["tasks"]}, {2})

    def test_reserved_names_cannot_be_an_alias(self):
        snap = build(None, [msg("M", sender_id="user")], [{"agent_id": "a", "display_name": "A", "aliases": "user;ALL"}])
        self.assertEqual(by_id(snap["agents"])["a"]["last_sent_at"], "")
        self.assertEqual(snap["messages"][0]["sender"], "user")

    def test_registry_time_reserved_ids_and_track_ids(self):
        snap = build([task("A", research_id="a" * 74 + "b"), task("B", research_id="a" * 74 + "c"),
                      task("C", research_id="a@" + "example.com"), task("D", research_id="b@" + "example.com")], None,
                     [{"agent_id": "old", "last_active_at": ago(hours=1)}, {"agent_id": "ALL", "display_name": "검증봇"}])
        self.assertEqual(by_id(snap["agents"])["old"]["last_verified_at"], "")
        self.assertNotIn("ALL", by_id(snap["agents"]))
        self.assertEqual(len({t["id"] for t in snap["tracks"]}), 4)
        clash = build([task(str(i), research_id=n) for i, n in enumerate(("A", "A-3", "a"))])
        self.assertEqual(len({t["id"] for t in clash["tracks"]}), 3)
        with self.assertRaises(exporter.ExportError):
            exporter.sample_rows(datetime(1, 1, 1, tzinfo=exporter.KST))

    def test_late_difference_and_extreme_dates(self):
        snap = build([task("X", instruction="가" * 200 + "1"), task("X", instruction="가" * 200 + "2")])
        self.assertEqual(snap["duplicate_tasks"][0]["conflict_fields"], ["content"])
        for when in ("9999-12-31T23:59:59+00:00", "0001-01-01T00:00:00+14:00", "2026-02-30", "2026-12-21T10:00:00+15:00"):
            self.assertEqual(build([task("T", created_at=when)])["tasks"][0]["time_status"], "unknown", when)

    def test_fraction_of_a_second_does_not_split_exporter_and_app(self):
        when = (NOW - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S") + ".500+09:00"
        self.assertIs(build([task("T", created_at=when)], stale_threshold_hours=1)["tasks"][0]["isStale"], True)


class SinglePageTests(unittest.TestCase):
    def snapshot(self, text="합성"):
        return exporter.serialize_snapshot(exporter.build_snapshot([task("T", instruction=text)], None, generated_at=NOW))

    def test_page_is_self_contained_and_data_cannot_break_out(self):
        html = page.build_page(self.snapshot("</script><script>alert(1)</script><!--"))
        self.assertEqual(html.lower().count("</script>"), 2)
        self.assertNotIn("<script>alert(1)", html)
        self.assertNotIn('src="app.js"', html)
        self.assertIn("connect-src 'none'", html)
        self.assertNotIn("unsafe-inline", html)

    def test_escaped_secret_is_found_after_decoding(self):
        bad = self.snapshot().replace("합성", "a\\u0040" + "example.com")
        with self.assertRaises(exporter.ExportError):
            page.build_page(bad)

    def test_refuses_repo_paths_bad_schema_and_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "s.json"
            source.write_text(self.snapshot(), encoding="utf-8")
            inside = REPO_ROOT / "leak.html"
            self.assertEqual(page.main(["--snapshot", str(source), "--out", str(inside)]), 2)
            self.assertFalse(inside.exists())
            self.assertEqual(page.main(["--snapshot", str(source), "--out", str(Path(tmp) / "o.html")]), 0)
        for bad in ("{}", "[]", "x", self.snapshot().replace("합성", "AIza" + "B" * 30)):
            with self.assertRaises(exporter.ExportError):
                page.build_page(bad)


@unittest.skipUnless(shutil.which("node"), "BLOCKED: Node.js 미설치")
class AppParityTests(unittest.TestCase):
    def test_app_edgefix_node(self):
        proc = subprocess.run(["node", "--test", str(REPO_ROOT / "tests" / "test_command_center_edgefix.js")],
                              capture_output=True, text=True, encoding="utf-8", timeout=60, cwd=REPO_ROOT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
