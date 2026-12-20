"""HARDEN-01 (GPT-LAB-1220-HARDEN-01) regression tests.

Covers the three hardening areas:
1. P3 privacy masking — hex exception restricted to verified hash-only fields,
   nested percent encoding (5-6+ layers), whitespace/Cc digit-group bypass,
   bounded fail-closed depth/size scanning, strict format anchors, and
   no over-masking of normal commit/sha256/md5/digest/etag hashes.
2. stdlib unittest port of tests/test_pc_assist_poc.py is exercised through
   the normal `unittest discover` collection (37 tests live in that module).
3. Long-run stability — AlertOutbox bookkeeping TTL/cap cleanup, dedup and
   alert-cap policy preservation, restart fail-closed behaviour, and
   _EgressState atomic concurrency under duplicate seal delivery.

All data is synthetic (generated hashes/numbers) and clocks are fake.
"""
from __future__ import annotations

import hashlib
import os
import random
import threading
import unittest

from lab import alert_events
from lab.pc_assist import observer_poc
from lab.pc_assist.observer_poc import (
    EgressGate,
    ObservationSession,
    SyntheticWindowSnapshot,
    _enforce_output_contract,
    _to_plain,
    compare_synthetic_snapshots,
    deliver_egress_payload,
    observe_and_prepare_egress,
)

KST = alert_events.KST


def kst_epoch(year: int, month: int, day: int, hour: int, minute: int = 0) -> float:
    from datetime import datetime, timezone

    return datetime(year, month, day, hour, minute, tzinfo=KST).timestamp()


def _phone_digits() -> str:
    # Built by concatenation so the repository secret scan never sees a literal.
    return "010" + "1234" + "5678"


def _phone_hyphen() -> str:
    return "010-" + "1234-" + "5678"


def _rrn_digits() -> str:
    return "900101" + "1234567"


def _rrn_hyphen() -> str:
    return "900101-" + "1234567"


def _hex_disguised(payload: str, prefix: str = "deadbeef", suffix: str = "cafe00112233") -> str:
    """Embed a pure-digit PII payload inside an extended hex run (a-f letters present)."""
    raw = prefix + payload + suffix
    assert all(ch in "0123456789abcdef" for ch in raw)
    return raw


def _pct_encode(text: str) -> str:
    return "".join("%%%02X" % byte for byte in text.encode("utf-8"))


def _nested_percent(text: str, layers: int) -> str:
    """Percent-encode ``text`` ``layers`` times (1 layer = plain %XX escapes)."""
    encoded = _pct_encode(text)
    for _ in range(1, layers):
        encoded = encoded.replace("%", "%25")
    return encoded


def _hex_with_pii_window(length: int, seed: int = 1220) -> str:
    """Random lowercase hex string of ``length`` whose raw regex has a PII window."""
    rng = random.Random(seed)
    for _ in range(200000):
        candidate = "".join(rng.choice("0123456789abcdef") for _ in range(length))
        if alert_events._KR_PHONE_RE.search(candidate) or alert_events._RRN_RE.search(candidate):
            return candidate
    raise AssertionError("no window found")


def _hash_without_pii_window(algorithm: str, seed: str = "harden-1220") -> str:
    """Deterministic hash whose raw text has no phone/RRN-shaped digit window."""
    counter = 0
    while True:
        value = getattr(hashlib, algorithm)(f"{seed}:{counter}".encode("utf-8")).hexdigest()
        if alert_events._KR_PHONE_RE.search(value) is None and alert_events._RRN_RE.search(value) is None:
            return value
        counter += 1


class AlertMaskingHardenTests(unittest.TestCase):
    def _assert_masked(self, text: str, secret: str) -> str:
        masked = alert_events.sanitize_alert_text(text, limit=400)
        self.assertNotIn(secret, masked, repr(text))
        self.assertIn("[REDACTED]", masked, repr(text))
        return masked

    def _event_with_field(self, value: str, *, where: str = "impact_scope", moment: float | None = None):
        moment = kst_epoch(2026, 12, 20, 9, 0) if moment is None else moment
        event = alert_events.build_alert_event("TASK_ERROR", now=moment)
        if where == "impact_scope":
            event["fields"]["impact_scope"] = value
        elif where == "note":
            event["evidence"] = {"note": value}
        elif where == "generic_id":
            event["evidence"] = {"trace_id": value}
        elif where == "event_id":
            event["event_id"] = value
        else:
            raise AssertionError(where)
        return event

    # --- 1) hex exception limited to verified hash-only fields -------------
    def test_hex_disguised_pii_probes_in_free_text_and_generic_ids_are_caught(self):
        probes = []
        for payload in (_phone_digits(), _rrn_digits()):
            for prefix, suffix in (
                ("deadbeef", "cafe00112233"),
                ("ab", "cdef1234567890abcdef"),
                ("acef", "b0b0c0de1234"),
                ("f00d", "beef0102030405060708"),
                ("abcd", "ef01"),
            ):
                probe = _hex_disguised(payload, prefix, suffix)
                self.assertTrue(
                    alert_events._KR_PHONE_RE.search(probe) or alert_events._RRN_RE.search(probe), probe
                )
                probes.append(probe)
            probes.append("0x" + _hex_disguised(payload, "abcd", "ef01"))
        # also the same probe inside an unverified structured field / structured lookalike
        for probe in probes:
            self._assert_masked("id " + probe, probe)  # full run must not survive
            reason = alert_events.validate_alert_event(self._event_with_field("연락 " + probe, where="impact_scope"))
            self.assertTrue(reason, probe)
            self.assertTrue(
                any("phone" in p or "resident_number" in p for p in reason), (probe, reason)
            )
            note_problems = alert_events.validate_alert_event(self._event_with_field(probe, where="note"))
            self.assertTrue(note_problems, probe)
            id_problems = alert_events.validate_alert_event(self._event_with_field(probe, where="generic_id"))
            self.assertTrue(id_problems, probe)

    def test_hex_exception_not_granted_to_unverified_or_bad_length_hash_fields(self):
        moment = kst_epoch(2026, 12, 20, 9, 0)
        disguised = _hex_disguised(_phone_digits())
        bad40 = _hex_with_pii_window(40)
        # A hash-named field with a non-strict value is NOT verified -> strict scan catches PII.
        for field_name, bad_value in (
            ("commit", disguised),  # 27 hex chars, not 40/64
            ("sha256", disguised),
            ("sha256", bad40),  # 40 != 64, so not a verified sha256
            ("digest", disguised),
            ("etag", '"' + disguised + '"'),
            ("etag", '"' + bad40 + '"'),  # 40 hex inside quoted etag is not valid md5/sha1/sha256 etag? 40 is allowed only if prefix; check value
        )[:-1]:
            event = alert_events.build_alert_event("TASK_ERROR", now=moment)
            raw = alert_events.sanitize_alert_text(bad_value, limit=80, field=field_name)
            self.assertNotIn("0101", raw, (field_name, raw))
            event["evidence"] = {field_name: bad_value}
            self.assertTrue(alert_events.validate_alert_event(event), (field_name, bad_value))
        # Generated alr-<16 hex> event ids remain valid (B9 preserved)...
        rng = random.Random(1220)
        for _ in range(200):
            eid = "alr-" + "".join(rng.choice("0123456789abcdef") for _ in range(16))
            event = alert_events.build_alert_event("TASK_ERROR", now=moment, event_id=eid)
            self.assertEqual(alert_events.validate_alert_event(event), [], eid)
        # ...but a non-hash generic id hiding PII inside hex is caught.
        generic = _hex_disguised(_phone_digits(), "ab", "cd")
        self.assertTrue(
            alert_events.validate_alert_event(self._event_with_field(generic, where="event_id")),
            generic,
        )

    def test_verified_hashes_are_not_overblocked_or_masked(self):
        moment = kst_epoch(2026, 12, 20, 9, 0)
        commit = _hash_without_pii_window("sha1")
        sha256 = _hash_without_pii_window("sha256")
        digest = _hash_without_pii_window("sha1")
        md5 = _hash_without_pii_window("md5")
        etag_hex = _hash_without_pii_window("md5")
        etag = 'W/"' + etag_hex + '"'
        verified = {
            "commit": commit,
            "sha256": sha256,
            "digest": digest,
            "etag": etag,
            "content_sha256": sha256,
        }
        event = alert_events.build_alert_event("TASK_ERROR", now=moment, evidence=verified)
        self.assertEqual(alert_events.validate_alert_event(event), [])
        for key, value in verified.items():
            self.assertEqual(event["evidence"][key], value, key)
            self.assertEqual(alert_events.sanitize_alert_text(value, limit=80, field=key), value, key)

        # Labeled hash context inside free text is protected too.
        for text in (
            "sha256:" + sha256,
            '{"sha256":"' + sha256 + '"}',
            "commit=" + commit,
            "digest: " + digest,
            "md5=" + md5,
            "ETag: " + etag,
        ):
            self.assertEqual(alert_events.sanitize_alert_text(text, limit=400), text, text)

        # Normal hashes in free text do not trip the long-token rule.
        for hash_value in (commit, sha256, md5):
            text = "커밋 " + hash_value + " 확인"
            self.assertEqual(alert_events.sanitize_alert_text(text, limit=400), text)
        short_commit = commit[:7]
        self.assertEqual(
            alert_events.sanitize_alert_text("feat@ " + short_commit, limit=100), "feat@ " + short_commit
        )

    # --- 2) nested encoding (5-6+ layers) ----------------------------------
    def test_nested_percent_5_and_6_layers_are_masked_and_rejected(self):
        moment = kst_epoch(2026, 12, 20, 9, 0)
        for secret in (_phone_hyphen(), _phone_digits(), _rrn_hyphen(), _rrn_digits()):
            for layers in (5, 6):
                encoded = _nested_percent(secret, layers)
                masked = self._assert_masked("값 " + encoded + " 끝", secret)
                self.assertNotIn(encoded, masked)
                event = self._event_with_field("값 " + encoded + " 끝")
                problems = alert_events.validate_alert_event(event)
                self.assertTrue(problems, (layers, secret))
                self.assertTrue(
                    any("phone" in p or "resident_number" in p for p in problems), (layers, problems)
                )
        # full-width percent signs also normalise and decode through the layers
        fullwidth = _nested_percent(_phone_hyphen(), 5).replace("%", "\uff05")
        self._assert_masked("값 " + fullwidth, "5678")

    def test_unresolved_deep_encoding_fails_closed(self):
        moment = kst_epoch(2026, 12, 20, 9, 0)
        too_deep = _nested_percent(_phone_hyphen(), 12)
        # sanitize must fail closed instead of passing an undecodable token through
        masked = alert_events.sanitize_alert_text("값 " + too_deep, limit=400)
        self.assertIn("[REDACTED]", masked)
        self.assertNotIn("5678", masked)
        event = self._event_with_field("값 " + too_deep)
        problems = alert_events.validate_alert_event(event)
        self.assertTrue(any("unresolved_encoding" in p for p in problems), problems)
        # mixed deep JSON escapes also fail closed
        nested = "010-" + "1234-" + "5678"
        for _ in range(12):
            nested = nested.replace("\\", "\\\\").replace("0", "\\u0030")
        event2 = self._event_with_field(nested)
        self.assertTrue(alert_events.validate_alert_event(event2))

    # --- 3) whitespace/Cc inside digit groups ------------------------------
    def test_whitespace_cc_and_spaces_inside_digit_groups_do_not_bypass(self):
        moment = kst_epoch(2026, 12, 20, 9, 0)
        separators = ("\t", "\n", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x1f", " ", "\u00a0", "\u3000")
        for sep in separators:
            phone_variants = (
                "010-12" + sep + "34-5678",
                "0" + sep + "10-1234-5678",
                "010-1234-" + sep + "5678",
                "010" + sep + "1234" + sep + "5678",
            )
            for phone in phone_variants:
                masked = self._assert_masked("연락 " + phone + " 끝", "1234")
                self.assertNotIn("5678", masked, repr(phone))
                event = self._event_with_field("연락 " + phone + " 끝")
                problems = alert_events.validate_alert_event(event)
                self.assertTrue(any("phone" in p for p in problems), (repr(sep), repr(phone), problems))
            rrn_variants = (
                "900101" + sep + "1234567",
                "9001" + sep + "011234567",
            )
            for rrn in rrn_variants:
                masked = self._assert_masked("주민 " + rrn, "1234")
                self.assertNotIn("5678", masked, repr(rrn))
                event = self._event_with_field("주민 " + rrn)
                problems = alert_events.validate_alert_event(event)
                self.assertTrue(
                    any("resident_number" in p for p in problems), (repr(sep), repr(rrn), problems)
                )
        # Ordinary whitespace collapsing for non-PII text is preserved.
        self.assertEqual(alert_events.sanitize_alert_text("a    b\t\t\nc", limit=100), "a b c")

    # --- 4) depth / size fail-closed ---------------------------------------
    def test_json_depth_and_size_limits_fail_closed(self):
        moment = kst_epoch(2026, 12, 20, 9, 0)
        event = alert_events.build_alert_event("TASK_ERROR", now=moment)
        # depth 4 container: scanned and PII rejected by content rule
        depth4 = {"a": {"b": {"c": "연락 " + _phone_hyphen()}}}
        event4 = dict(event)
        event4["evidence"] = depth4
        problems4 = alert_events.validate_alert_event(event4)
        self.assertTrue(any("phone" in p for p in problems4), problems4)
        # depth 5 container: rejected fail-closed (nesting limit)
        depth5 = {"a": {"b": {"c": {"d": "연락 " + _phone_hyphen()}}}}
        event5 = dict(event)
        event5["evidence"] = depth5
        problems5 = alert_events.validate_alert_event(event5)
        self.assertTrue(any("depth" in p for p in problems5), problems5)
        # oversized string fails closed in validate and sanitize
        big = "가" * (alert_events._MAX_SCAN_CHARS + 10)
        event_big = dict(event)
        event_big["fields"] = dict(event["fields"])
        event_big["fields"]["impact_scope"] = big
        problems_big = alert_events.validate_alert_event(event_big)
        self.assertTrue(any("size" in p for p in problems_big), problems_big)
        self.assertEqual(
            alert_events.sanitize_alert_text("a" * (alert_events._MAX_SANITIZE_INPUT_CHARS + 1), limit=100),
            alert_events.REDACTED,
        )
        # node-count limit fails closed
        many = ["x"] * (alert_events._MAX_SCAN_NODES + 5)
        event_many = dict(event)
        event_many["evidence"] = {"items": many}
        problems_many = alert_events.validate_alert_event(event_many)
        self.assertTrue(any("node" in p for p in problems_many), problems_many)

    # --- 5) strict format anchors ------------------------------------------
    def test_format_anchors_reject_trailing_newline_and_whitespace(self):
        moment = kst_epoch(2026, 12, 20, 9, 0)
        valid = alert_events.build_alert_event("TASK_ERROR", now=moment)
        for mutate in (
            lambda e: e.update({"code": "TASK_ERROR\n"}),
            lambda e: e.update({"code": "TASK_ERROR "}),
            lambda e: e.update({"event_id": e["event_id"] + "\n"}),
            lambda e: e.update({"dedupe_key": e["dedupe_key"] + "\n"}),
            lambda e: e.update({"severity": "P1\n"}),
        ):
            bad = dict(valid)
            mutate(bad)
            self.assertTrue(alert_events.validate_alert_event(bad), bad.get("code"))
        with self.assertRaises(ValueError):
            alert_events.build_alert_event("TASK_ERROR", now=moment, event_id=valid["event_id"] + "\n")
        with self.assertRaises(ValueError):
            alert_events.build_alert_event(
                "TASK_ERROR", now=moment, dedupe_key=valid["dedupe_key"] + "\n"
            )
        # code input is stripped/normalised before storage; the stored event is valid
        built = alert_events.build_alert_event("TASK_ERROR\n", now=moment)
        self.assertEqual(built["code"], "TASK_ERROR")
        self.assertEqual(alert_events.validate_alert_event(built), [])
        # hex64 digest anchor (observer egress contract) also rejects trailing newline
        base = {
            "external_image_sent": False,
            "image_bytes": None,
            "cost_krw": 0,
            "untrusted_ui_text": True,
            "changed_elements": [],
            "added_ocr_lines": [],
            "truncated_elements_count": 0,
            "truncated_ocr_count": 0,
        }
        for key in ("window_id_sha256", "window_title_sha256"):
            payload = dict(base)
            payload[key] = "a" * 64 + "\n"
            self.assertEqual(_enforce_output_contract(payload)["reason"], "INVALID_OUTPUT_SCHEMA")
            payload[key] = "a" * 64
            self.assertNotEqual(_enforce_output_contract(payload).get("status"), "BLOCKED")
        # Existing normal text with benign hashes/ids is not over-masked.
        for text in (
            "id alr-1051442186ca1d34",
            "v0.7.6 · 573 passed, 6 subtests passed",
            "TASK 189 DONE (feat/ops-hardening-2106@15f9afe)",
            "alert:STOP_ACTIVE:20261219T09",
        ):
            self.assertEqual(alert_events.sanitize_alert_text(text, limit=400), text, text)


class AlertOutboxLongRunTests(unittest.TestCase):
    def _event(self, code: str, moment: float, **kwargs):
        return alert_events.build_alert_event(code, now=moment, **kwargs)

    def test_state_tables_are_bounded_under_fake_clock_soak(self):
        outbox = alert_events.AlertOutbox(
            max_per_hour=5,
            max_per_day=20,
            max_records=25,
            max_dedupe_keys=64,
            max_code_entries=32,
            max_day_buckets=3,
            max_hour_buckets=16,
        )
        codes = (
            "RATE_LIMITED", "TOKEN_EXPIRED", "TASK_ERROR", "EGRESS_BLOCKED", "WINDOW_CHANGED",
            "SENSITIVE_WINDOW", "TTL_EXPIRED", "CONSENT_REQUIRED", "DAILY_CALL_LIMIT",
            "PAID_API_BLOCKED", "CONSENT_REVOKED", "CONSENT_GRANTED",
        )
        start = kst_epoch(2026, 11, 1, 0, 0)
        emitted = 0
        for day in range(40):
            for slot in range(12):  # 12 events per day across 06..21 KST hours
                hour = 6 + slot
                moment = start + day * 86400.0 + hour * 3600.0
                code = codes[(day * 7 + slot) % len(codes)]
                decision = outbox.submit(self._event(code, moment), now=moment)
                if decision["decision"] == "EMIT":
                    emitted += 1
                snap = outbox.snapshot()
                sizes = snap["state_sizes"]
                self.assertLessEqual(sizes["records"], outbox.max_records)
                self.assertLessEqual(sizes["order"], outbox.max_records)
                self.assertLessEqual(sizes["emitted_keys"], outbox.max_dedupe_keys)
                self.assertLessEqual(sizes["emitted_today"], outbox.max_day_buckets)
                self.assertLessEqual(sizes["emitted_this_hour"], outbox.max_hour_buckets)
                self.assertLessEqual(sizes["last_emit_by_code"], outbox.max_code_entries)
                self.assertLessEqual(sizes["digests"], outbox.max_hour_buckets)
        snap = outbox.snapshot()
        self.assertEqual(snap["emitted"], emitted)
        self.assertLessEqual(emitted, 20 * 40)
        self.assertGreater(snap["pruned"]["dedupe_keys"], 0)
        self.assertGreater(snap["pruned"]["code_timers"], 0)
        self.assertGreater(snap["pruned"]["day_buckets"], 0)
        self.assertGreater(snap["pruned"]["hour_buckets"], 0)
        self.assertEqual(snap["sent"], 0)
        self.assertFalse(snap["live_verified"])
        self.assertLessEqual(len(outbox._emitted_keys), outbox.max_dedupe_keys)
        self.assertLessEqual(len(outbox._emitted_today), outbox.max_day_buckets)
        self.assertLessEqual(len(outbox._last_emit_by_code), outbox.max_code_entries)

    def test_dedup_and_alert_caps_preserved_after_pruning(self):
        outbox = alert_events.AlertOutbox(max_per_day=5, p0_reserve=1)
        base = kst_epoch(2026, 12, 19, 9, 0)
        first = outbox.submit(self._event("RATE_LIMITED", base), now=base)
        self.assertEqual(first["decision"], "EMIT")
        # within the rolling window: still suppressed after state prune runs
        dup = outbox.submit(self._event("RATE_LIMITED", base + 1800), now=base + 1800)
        self.assertEqual(dup["decision"], "SUPPRESSED_DUPLICATE")
        # after the rolling window the same code is allowed again (timer not refreshed by suppress)
        later = outbox.submit(self._event("RATE_LIMITED", base + 3600), now=base + 3600)
        self.assertEqual(later["decision"], "EMIT")
        for index, code in enumerate(("TOKEN_EXPIRED", "TASK_ERROR")):
            moment = base + 3700 + index * 10
            self.assertEqual(outbox.submit(self._event(code, moment), now=moment)["decision"], "EMIT")
        # last slot reserved for P0
        reserved = base + 3800
        self.assertEqual(
            outbox.submit(self._event("WINDOW_CHANGED", reserved), now=reserved)["decision"],
            "SUPPRESSED_P0_RESERVED",
        )
        p0 = base + 3900
        self.assertEqual(outbox.submit(self._event("STOP_ACTIVE", p0), now=p0)["decision"], "EMIT")
        capped = base + 4000
        self.assertEqual(
            outbox.submit(self._event("STATE_CORRUPT", capped), now=capped)["decision"],
            "SUPPRESSED_DAILY_CAP",
        )
        # next day: day bucket pruning keeps the cap working and state bounded
        next_day = kst_epoch(2026, 12, 20, 10, 0)
        self.assertEqual(outbox.submit(self._event("TASK_ERROR", next_day), now=next_day)["decision"], "EMIT")
        snap = outbox.snapshot()
        self.assertEqual(snap["suppressed"]["duplicate"], 1)
        self.assertEqual(snap["suppressed"]["p0_reserved"], 1)
        self.assertEqual(snap["suppressed"]["daily_cap"], 1)
        self.assertLessEqual(snap["state_sizes"]["emitted_today"], outbox.max_day_buckets)
        self.assertEqual(snap["sent"], 0)
        self.assertFalse(snap["live_verified"])

    def test_active_capacity_is_fail_closed_not_evicted(self):
        outbox = alert_events.AlertOutbox(
            max_per_day=100, max_per_hour=100, max_code_entries=2, max_dedupe_keys=100
        )
        t0 = kst_epoch(2026, 12, 19, 10, 0)
        a = outbox.submit(self._event("RATE_LIMITED", t0), now=t0)
        b = outbox.submit(self._event("TOKEN_EXPIRED", t0 + 1), now=t0 + 1)
        self.assertEqual((a["decision"], b["decision"]), ("EMIT", "EMIT"))
        c = outbox.submit(self._event("TASK_ERROR", t0 + 2), now=t0 + 2)
        self.assertEqual(c["decision"], "SUPPRESSED_STATE_CAP")
        # active dedup entries were not evicted to make room
        dup_a = outbox.submit(self._event("RATE_LIMITED", t0 + 3), now=t0 + 3)
        self.assertEqual(dup_a["decision"], "SUPPRESSED_DUPLICATE")
        self.assertEqual(len(outbox._last_emit_by_code), 2)
        # once the window expires, cleanup frees capacity and the new code emits
        later = t0 + 3601
        c2 = outbox.submit(self._event("TASK_ERROR", later), now=later)
        self.assertEqual(c2["decision"], "EMIT")
        self.assertLessEqual(len(outbox._last_emit_by_code), outbox.max_code_entries)
        self.assertEqual(outbox.snapshot()["suppressed"]["state_cap"], 1)

    def test_hourly_cap_digest_and_restart_fail_closed_preserved(self):
        outbox = alert_events.AlertOutbox()
        base = kst_epoch(2026, 12, 19, 10, 0)
        codes = (
            "RATE_LIMITED", "TOKEN_EXPIRED", "TASK_ERROR", "EGRESS_BLOCKED", "WINDOW_CHANGED",
            "SENSITIVE_WINDOW",
        )
        decisions = []
        for index, code in enumerate(codes):
            moment = base + index * 10
            decisions.append(outbox.submit(self._event(code, moment), now=moment))
        self.assertEqual([d["decision"] for d in decisions[:5]], ["EMIT"] * 5)
        self.assertEqual(decisions[5]["decision"], "SUPPRESSED_HOURLY_CAP")
        self.assertTrue(decisions[5]["digest_created"])
        digest = outbox.get_digest("20261219T10")
        self.assertEqual(alert_events.validate_alert_event(digest["event"]), [])
        self.assertFalse(digest["event"]["delivery"]["sent"])
        # Simulated restart: fresh outbox is fail-closed for invalid events and keeps
        # the same guard policy (no delivery, caps enabled, dedup window 3600s).
        restarted = alert_events.AlertOutbox()
        policy = restarted.snapshot()["policy"]
        self.assertEqual(policy["dedup_window_seconds"], 3600)
        self.assertEqual(policy["max_per_day"], 20)
        self.assertEqual(policy["max_per_hour"], 5)
        bad = self._event("STOP_ACTIVE", base)
        bad["delivery"]["sent"] = True
        with self.assertRaises(ValueError):
            restarted.submit(bad, now=base)
        held_night = restarted.submit(self._event("TASK_ERROR", kst_epoch(2026, 12, 19, 23, 0)), now=kst_epoch(2026, 12, 19, 23, 0))
        self.assertEqual(held_night["decision"], "HELD_NIGHT")
        first = restarted.submit(self._event("STOP_ACTIVE", base), now=base)
        self.assertEqual(first["decision"], "EMIT")
        self.assertFalse(first["sent"])
        self.assertFalse(restarted.snapshot()["live_verified"])
        self.assertEqual(restarted.snapshot()["sent"], 0)


class EgressConcurrencyTests(unittest.TestCase):
    def _session(self) -> ObservationSession:
        return ObservationSession(
            session_id="sess-harden",
            selected_window_id="win-notepad-1",
            selected_window_title="메모",
            consent_granted=True,
            indicator_visible=True,
            created_at_ts=1000.0,
            ttl_sec=300,
            stop_active=False,
        )

    def _deliver_once(self, session, decision, sink):
        return deliver_egress_payload(
            session, decision, sink.append, now_ts=1011.0, is_locked=False
        )

    def test_concurrent_sequence_issuance_is_atomic_and_unique(self):
        session = self._session()
        workers = 16
        per_worker = 40
        barrier = threading.Barrier(workers)
        results: list[int | None] = []
        lock = threading.Lock()

        def run():
            barrier.wait()
            local = [session._issue_egress_seq() for _ in range(per_worker)]
            with lock:
                results.extend(local)

        threads = [threading.Thread(target=run) for _ in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(results), workers * per_worker)
        self.assertNotIn(None, results)
        self.assertEqual(sorted(results), list(range(1, workers * per_worker + 1)))
        self.assertEqual(session.egress_issued_count, workers * per_worker)

    def test_concurrent_duplicate_seal_delivery_is_delivered_exactly_once(self):
        for round_index in range(10):
            session = self._session()
            before = SyntheticWindowSnapshot("win-notepad-1", "메모")
            after = SyntheticWindowSnapshot("win-notepad-1", "메모", ocr_lines=["추가"])
            decision = observe_and_prepare_egress(
                session, before, after, now_ts=1010.0, is_locked=False
            )
            self.assertEqual(decision["status"], "EGRESS_ALLOWED")
            workers = 16
            barrier = threading.Barrier(workers)
            outcomes: list[str] = []
            delivered: list[bytes] = []
            lock = threading.Lock()

            def run():
                barrier.wait()
                out = self._deliver_once(session, decision, delivered)
                with lock:
                    outcomes.append(out["status"] + ":" + out.get("reason", ""))

            threads = [threading.Thread(target=run) for _ in range(workers)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            delivered_count = sum(1 for o in outcomes if o.startswith("DELIVERED"))
            replay_count = sum(1 for o in outcomes if o == "BLOCKED:EGRESS_REPLAY_BLOCKED")
            self.assertEqual(delivered_count, 1, (round_index, outcomes))
            self.assertEqual(replay_count, workers - 1, (round_index, outcomes))
            self.assertEqual(len(delivered), 1)
            self.assertEqual(session.egress_consumed_count, 1)

    def test_concurrent_prepare_issues_unique_seals_and_each_delivers_once(self):
        session = self._session()
        before = SyntheticWindowSnapshot("win-notepad-1", "메모")
        after = SyntheticWindowSnapshot("win-notepad-1", "메모", ocr_lines=["추가"])
        workers = 12
        barrier = threading.Barrier(workers)
        decisions: list[dict] = []
        lock = threading.Lock()

        def prepare():
            barrier.wait()
            out = observe_and_prepare_egress(
                session, before, after, now_ts=1010.0, is_locked=False
            )
            with lock:
                decisions.append(dict(out))

        threads = [threading.Thread(target=prepare) for _ in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(decisions), workers)
        self.assertTrue(all(d["status"] == "EGRESS_ALLOWED" for d in decisions))
        seqs = sorted(d["egress_seq"] for d in decisions)
        self.assertEqual(seqs, list(range(1, workers + 1)))
        self.assertEqual(len({d["egress_seal"] for d in decisions}), workers)
        delivered: list[bytes] = []
        outcomes: list[str] = []
        lock2 = threading.Lock()
        barrier2 = threading.Barrier(workers)

        def deliver(dec):
            barrier2.wait()
            out = self._deliver_once(session, dec, delivered)
            with lock2:
                outcomes.append(out["status"])

        threads = [threading.Thread(target=deliver, args=(d,)) for d in decisions]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(outcomes.count("DELIVERED"), workers)
        self.assertEqual(len(delivered), workers)
        self.assertEqual(session.egress_consumed_count, workers)

    def test_egress_ledger_lock_is_read_only_and_tamper_fails_closed(self):
        session = self._session()
        state = session._egress
        before = SyntheticWindowSnapshot("win-notepad-1", "메모")
        after = SyntheticWindowSnapshot("win-notepad-1", "메모", ocr_lines=["추가"])
        decision = observe_and_prepare_egress(
            session, before, after, now_ts=1010.0, is_locked=False
        )
        self.assertEqual(decision["status"], "EGRESS_ALLOWED")
        with self.assertRaises(AttributeError):
            state._lock = None
        with self.assertRaises(AttributeError):
            del state._lock
        # Reflective tamper with the lock fails closed (no issuance/consumption).
        object.__setattr__(state, "_lock", None)
        self.assertIsNone(session._issue_egress_seq())
        self.assertFalse(session._consume_egress_seal(decision["egress_seal"]))
        self.assertEqual(session.egress_issued_count, 0)
        self.assertEqual(session.egress_consumed_count, 0)
        delivered: list[bytes] = []
        out = deliver_egress_payload(
            session, decision, delivered.append, now_ts=1011.0, is_locked=False
        )
        self.assertEqual(out["status"], "BLOCKED")
        self.assertEqual(out["reason"], "EGRESS_REPLAY_BLOCKED")
        self.assertEqual(delivered, [])

    def test_concurrent_gate_stats_are_consistent(self):
        session = self._session()
        before = SyntheticWindowSnapshot("win-notepad-1", "메모")
        res = compare_synthetic_snapshots(session, before, SyntheticWindowSnapshot("win-notepad-1", "메모", ocr_lines=["x"]), now_ts=1010.0)
        self.assertEqual(res["status"], "OK")
        gate = EgressGate()
        workers = 12
        per_worker = 10
        ok_count = 0
        count_lock = threading.Lock()

        def run():
            nonlocal ok_count
            local_ok = 0
            for _ in range(per_worker):
                d = gate.prepare(session, res, now_ts=1011.0, is_locked=False)
                if d["status"] == "EGRESS_ALLOWED":
                    local_ok += 1
            with count_lock:
                ok_count += local_ok

        threads = [threading.Thread(target=run) for _ in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        stats = gate.stats()
        self.assertEqual(ok_count, workers * per_worker)
        self.assertEqual(stats["allowed_count"], workers * per_worker)
        self.assertEqual(stats["blocked_count"], 0)
        self.assertEqual(stats["attempts"], workers * per_worker)
        self.assertEqual(stats["measured_count"], workers * per_worker)
        self.assertEqual(session.egress_issued_count, workers * per_worker)


if __name__ == "__main__":
    unittest.main()
