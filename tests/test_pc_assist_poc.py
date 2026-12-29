import dataclasses
import hashlib
import math
from pathlib import Path
from types import MappingProxyType

# HARDEN-01: stdlib unittest.TestCase 기반으로 이식한 동등 테스트.
# pytest 없이 `python3 -m unittest discover` 가 실제 수집·실행한다.
import os
import shutil
import tempfile
import unittest
from unittest import mock

import lab.pc_assist.observer_poc as observer_poc
from lab.pc_assist.observer_poc import (
    EgressGate,
    MAX_ADDED_OCR_LINES,
    MAX_CHANGED_ELEMENTS,
    MAX_PAYLOAD_BYTES,
    ObservationSession,
    SyntheticUIElement,
    SyntheticWindowSnapshot,
    _enforce_output_contract,
    _fit_payload_within_limit,
    _get_default_work_dir,
    _safe_json_bytes,
    _to_plain,
    compare_synthetic_snapshots,
    deliver_egress_payload,
    is_stop_active,
    mask_sensitive_text,
    observe_and_prepare_egress,
    prepare_egress_payload,
)


def _base_session(**overrides) -> ObservationSession:
    params = dict(
        session_id="sess-001",
        selected_window_id="win-notepad-1",
        selected_window_title="창",
        consent_granted=True,
        indicator_visible=True,
        created_at_ts=1000.0,
        ttl_sec=300,
        stop_active=False,
    )
    params.update(overrides)
    return ObservationSession(**params)


def _sample_observation():
    session = _base_session(selected_window_title="메모")
    before = SyntheticWindowSnapshot(
        window_id="win-notepad-1",
        window_title="메모",
        elements=[SyntheticUIElement("e1", "내용", "Edit", "")],
        ocr_lines=[],
        pixel_hash="hash-before",
    )
    after = SyntheticWindowSnapshot(
        window_id="win-notepad-1",
        window_title="메모",
        elements=[SyntheticUIElement("e1", "내용", "Edit", "새 글 내용")],
        ocr_lines=["추가된 안내 줄"],
        pixel_hash="hash-after",
    )
    res = compare_synthetic_snapshots(session, before, after, now_ts=1010.0)
    assert res["status"] == "OK"
    return session, res


class PcAssistPocTests(unittest.TestCase):
    """tests/test_pc_assist_poc.py 37건의 stdlib unittest 동등 이식 (HARDEN-01).

    기존 pytest 전용 함수 테스트를 pytest 의존 없이 수집·실행되도록
    TestCase 기반으로 옮겼다. 검증 항목과 수는 1:1로 같다.
    """

    def setUp(self):
        self._saved_env = dict(os.environ)
        self._tmpdir = tempfile.mkdtemp(prefix="pc-assist-poc-")
        self.addCleanup(shutil.rmtree, self._tmpdir, True)
        self.tmp_path = Path(self._tmpdir)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._saved_env)


    def test_observe_and_mask_success(self):
        session = _base_session(selected_window_title="신청 폼")
        before = SyntheticWindowSnapshot(
            window_id="win-notepad-1",
            window_title="신청 폼",
            elements=[
                SyntheticUIElement("e1", "이름", "Edit", ""),
                SyntheticUIElement("e2", "비밀번호", "Edit", "mySecret123!", is_password=True),
            ],
            ocr_lines=["신청서를 작성하세요"],
            pixel_hash="hash-before",
            local_image_bytes=b"FAKE_PNG_BYTES_LOCAL_ONLY",
        )
        sample_phone = "010-" + "1234-5678"
        sample_email = "test@" + "example.com"
        after = SyntheticWindowSnapshot(
            window_id="win-notepad-1",
            window_title="신청 폼",
            elements=[
                SyntheticUIElement("e1", "이름", "Edit", f"홍길동 {sample_phone} {sample_email}"),
                SyntheticUIElement("e2", "비밀번호", "Edit", "newSecret999!", is_password=True),
            ],
            ocr_lines=["신청서를 작성하세요", "접수 완료 · 인증번호: 530105"],
            pixel_hash="hash-after",
            local_image_bytes=b"FAKE_PNG_BYTES_LOCAL_ONLY_2",
        )

        res = compare_synthetic_snapshots(session, before, after, now_ts=1050.0)
        assert res["status"] == "OK"
        assert res["cost_krw"] == 0
        assert res["external_image_sent"] is False
        assert res["image_bytes"] is None
        assert res["pixel_changed"] is True
        assert res["untrusted_ui_text"] is True

        e1_change = [c for c in res["changed_elements"] if c["element_id"] == "e1"][0]
        assert sample_phone not in e1_change["after"]
        assert sample_email not in e1_change["after"]
        assert "[REDACTED:PHONE]" in e1_change["after"]
        assert "[REDACTED:EMAIL]" in e1_change["after"]

        assert all("newSecret999!" not in str(c) for c in res["changed_elements"])
        assert any("[REDACTED:OTP]" in line and "530105" not in line for line in res["added_ocr_lines"])



    def test_blocked_when_stop_active_and_fail_open_types(self):
        snap = SyntheticWindowSnapshot("win-notepad-1", "창")
        for bad_stop in (True, 0, None, "", "False"):
            res = compare_synthetic_snapshots(_base_session(stop_active=bad_stop), snap, snap, now_ts=1010.0)  # type: ignore[arg-type]
            assert res["status"] == "BLOCKED"
            assert res["reason"] == "STOP_ACTIVE"



    def test_stop_file_and_realtime_recheck(self):
        stop_file = self.tmp_path / "STOP"
        stop_file.write_text("STOP", encoding="utf-8")
        snap = SyntheticWindowSnapshot("win-notepad-1", "창")

        res = compare_synthetic_snapshots(_base_session(work_dir=str(self.tmp_path)), snap, snap, now_ts=1010.0)
        assert res["status"] == "BLOCKED" and res["reason"] == "STOP_ACTIVE"

        # Simulate STOP turning active mid-observation (first check False, second check True)
        calls = {"n": 0}

        def flip_stop() -> bool:
            calls["n"] += 1
            return calls["n"] >= 2

        res2 = compare_synthetic_snapshots(_base_session(stop_checker=flip_stop), snap, snap, now_ts=1010.0)
        assert res2["status"] == "BLOCKED" and res2["reason"] == "STOP_ACTIVE"



    def test_blocked_without_consent_or_indicator_strict_bool(self):
        snap = SyntheticWindowSnapshot("win-notepad-1", "창")
        for bad_val in (False, "False", 1, None):
            res1 = compare_synthetic_snapshots(_base_session(consent_granted=bad_val), snap, snap, now_ts=1010.0)  # type: ignore[arg-type]
            assert res1["status"] == "BLOCKED" and res1["reason"] == "CONSENT_REQUIRED"

            res2 = compare_synthetic_snapshots(_base_session(indicator_visible=bad_val), snap, snap, now_ts=1010.0)  # type: ignore[arg-type]
            assert res2["status"] == "BLOCKED" and res2["reason"] == "INDICATOR_REQUIRED"



    def test_blocked_ttl_boundaries_and_clock_skew(self):
        snap = SyntheticWindowSnapshot("win-notepad-1", "창")
        # now == expiry -> BLOCKED
        res_eq = compare_synthetic_snapshots(_base_session(ttl_sec=60), snap, snap, now_ts=1060.0)
        assert res_eq["status"] == "BLOCKED" and res_eq["reason"] == "SESSION_EXPIRED"

        # Clock skew (now < created_at_ts) -> BLOCKED
        res_skew = compare_synthetic_snapshots(_base_session(), snap, snap, now_ts=999.0)
        assert res_skew["status"] == "BLOCKED" and res_skew["reason"] == "CLOCK_SKEW_BLOCKED"

        # Invalid TTLs (0, negative, > MAX, NaN, inf, bool) -> BLOCKED
        for bad_ttl in (0, -10, 999999, math.nan, math.inf, True):
            res_ttl = compare_synthetic_snapshots(_base_session(ttl_sec=bad_ttl), snap, snap, now_ts=1010.0)  # type: ignore[arg-type]
            assert res_ttl["status"] == "BLOCKED" and res_ttl["reason"] == "INVALID_TTL"



    def test_blocked_when_unselected_or_sensitive_or_changed_window(self):
        snap_other = SyntheticWindowSnapshot("win-other-bank", "은행 창")
        res = compare_synthetic_snapshots(_base_session(), snap_other, snap_other, now_ts=1010.0)
        assert res["status"] == "BLOCKED" and res["reason"] == "UNSELECTED_WINDOW"

        snap_cert = SyntheticWindowSnapshot("win-notepad-1", "공동인증서 암호 입력")
        res_cert = compare_synthetic_snapshots(_base_session(), snap_cert, snap_cert, now_ts=1010.0)
        assert res_cert["status"] == "BLOCKED" and res_cert["reason"] == "SENSITIVE_WINDOW_BLOCKED"

        snap_b = SyntheticWindowSnapshot("win-notepad-1", "신청 폼")
        snap_a_title = SyntheticWindowSnapshot("win-notepad-1", "다른 창 제목")
        form_session = _base_session(selected_window_title="신청 폼")
        assert compare_synthetic_snapshots(form_session, snap_b, snap_a_title, now_ts=1010.0)["reason"] == "WINDOW_STATE_CHANGED"

        snap_unfocused = SyntheticWindowSnapshot("win-notepad-1", "신청 폼", is_focused=False)
        assert compare_synthetic_snapshots(form_session, snap_b, snap_unfocused, now_ts=1010.0)["reason"] == "UNFOCUSED_WINDOW"

        snap_overlay = SyntheticWindowSnapshot("win-notepad-1", "신청 폼", has_overlay=True)
        assert compare_synthetic_snapshots(form_session, snap_b, snap_overlay, now_ts=1010.0)["reason"] == "OVERLAY_DETECTED"

        # Empty window_id and None input -> BLOCKED (never raise)
        assert compare_synthetic_snapshots(_base_session(selected_window_id=""), snap_b, snap_b, now_ts=1010.0)["reason"] == "INVALID_WINDOW_ID"
        assert compare_synthetic_snapshots(form_session, None, snap_b, now_ts=1010.0)["reason"] == "INVALID_INPUT"  # type: ignore[arg-type]



    def test_mask_hangul_adjacent_and_extended_patterns(self):
        # P0-2: Hangul-adjacent tokens must NOT bypass \b
        s_phone = "010-" + "1234-5678"
        s_email = "test@" + "example.com"
        s_akia = "AKIA" + "IOSFODNN7EXAMPLE"
        s_ghp = "github_pat_" + "1234567890abcd"
        hangul_cases = [
            ("주민번호는040325-3123456입니다", "040325-3123456", "[REDACTED:RRN]"),
            ("외국인0403255123456입니다", "0403255123456", "[REDACTED:RRN]"),
            ("카드번호1234-5678-9012-3456입니다", "1234-5678-9012-3456", "[REDACTED:CARD]"),
            ("아멕스1234-567890-12345입니다", "1234-567890-12345", "[REDACTED:CARD]"),
            (f"연락처{s_phone}입니다", s_phone, "[REDACTED:PHONE]"),
            ("유선02-123-4567과 +82-10-1234-5678입니다", "02-123-4567", "[REDACTED:PHONE]"),
            (f"메일{s_email}입니다", s_email, "[REDACTED:EMAIL]"),
            ("토큰sk-abcdefgh1234입니다", "sk-abcdefgh1234", "[REDACTED:TOKEN]"),
            (f"깃허브{s_ghp}입니다", s_ghp, "[REDACTED:TOKEN]"),
            (f"키{s_akia}입니다", s_akia, "[REDACTED:TOKEN]"),
            ("구글ya29.a0AfH6SMB123456입니다", "ya29.a0AfH6SMB123456", "[REDACTED:TOKEN]"),
            ("헤더Bearer eyJhbGciOiJIUzI1NiJ9.payload1234.sig5678입니다", "eyJhbGciOiJIUzI1NiJ9", "[REDACTED:TOKEN]"),
            ("계좌번호: 110-123-456789입니다", "110-123-456789", "[REDACTED:ACCOUNT]"),
            ("인증 번호: 53 01 05", "53 01 05", "[REDACTED:OTP]"),
            ("OTP: 123456789", "123456789", "[REDACTED:OTP]"),
        ]
        for raw, secret, tag in hangul_cases:
            masked = mask_sensitive_text(raw)
            assert secret not in masked, f"Secret leaked in: {masked}"
            assert tag in masked, f"Expected {tag} in: {masked}"



    def test_p0_1_plaintext_and_ocr_passwords_and_no_pin_overmasking(self):
        session = _base_session(selected_window_title="로그인")
        before = SyntheticWindowSnapshot(
            window_id="win-notepad-1",
            window_title="로그인",
            elements=[
                SyntheticUIElement("passwordBox", "입력", "PasswordBox", "oldSecret1"),
                SyntheticUIElement("e_plain", "일반칸", "Edit", ""),
                SyntheticUIElement("e_ship", "Shipping Address", "Edit", "Busan"),
            ],
            ocr_lines=["안내"],
        )
        after = SyntheticWindowSnapshot(
            window_id="win-notepad-1",
            window_title="로그인",
            elements=[
                SyntheticUIElement("passwordBox", "입력", "Edit", "newSecret2"),
                SyntheticUIElement("e_plain", "일반칸", "Edit", "비밀번호: hunter2! 보안문자 530105"),
                SyntheticUIElement("e_ship", "Shipping Address", "Edit", "Busan Gijang"),
            ],
            ocr_lines=["안내", "password: hunter2!", "비밀 번호 : pass999"],
        )
        res = compare_synthetic_snapshots(session, before, after, now_ts=1010.0)
        assert res["status"] == "OK"
        dump = str(res)
        for leaked in ("oldSecret1", "newSecret2", "hunter2!", "530105", "pass999"):
            assert leaked not in dump
        # "Shipping" must NOT be over-masked by "pin"
        ship_change = [c for c in res["changed_elements"] if c["element_id"] == "e_ship"][0]
        assert ship_change["after"] == "Busan Gijang"



    def test_p1_particles_english_is_and_no_false_positive_words(self):
        # P1-1: Korean particles (는/가/를) & English "is" must mask actual secret value
        cases = [
            ("비밀번호는 abc12345", "abc12345", "[REDACTED:PASSWORD]"),
            ("비밀번호가 hunter2!", "hunter2!", "[REDACTED:PASSWORD]"),
            ("password is myPass99", "myPass99", "[REDACTED:PASSWORD]"),
            ("비번은 pass001", "pass001", "[REDACTED:PASSWORD]"),
            ("인증번호는 530105", "530105", "[REDACTED:OTP]"),
        ]
        for raw, secret, tag in cases:
            masked = mask_sensitive_text(raw)
            assert secret not in masked, f"Secret leaked in: {masked}"
            assert tag in masked, f"Expected {tag} in: {masked}"

        # Avoid false positives on ordinary words / instructional text
        assert "Secretary" in mask_sensitive_text("Secretary Kim")
        assert "암호화" in mask_sensitive_text("데이터 암호화 완료")
        assert "입력하세요" in mask_sensitive_text("비밀번호를 입력하세요")



    def test_p1_p2_financial_windows_env_stop_zerowidth_and_robustness(self):
        # P1-2: Financial/certificate windows (including no-space Korean banking)
        for title in ("금융인증서 비밀번호 입력", "국민은행 인터넷뱅킹", "신한은행 이체"):
            snap = SyntheticWindowSnapshot("win-notepad-1", title)
            res = compare_synthetic_snapshots(_base_session(), snap, snap, now_ts=1010.0)
            assert res["status"] == "BLOCKED" and res["reason"] == "SENSITIVE_WINDOW_BLOCKED"

        # P2: PC_ASSIST_STOP unknown non-empty values must fail-closed
        os.environ["PC_ASSIST_STOP"] = "STOP_NOW"
        snap_ok = SyntheticWindowSnapshot("win-notepad-1", "일반 메모")
        assert compare_synthetic_snapshots(_base_session(), snap_ok, snap_ok, now_ts=1010.0)["reason"] == "STOP_ACTIVE"
        os.environ["PC_ASSIST_STOP"] = "0"

        # P2: Zero-width / soft-hyphen bypass & 1588 / JSESSIONID / glpat-
        zw_phone = "010\u200b-\u00ad1234-5678"
        assert "1234" not in mask_sensitive_text(zw_phone)
        assert "[REDACTED:PHONE]" in mask_sensitive_text("고객센터 1588-1234")
        assert "ABCXYZ123" not in mask_sensitive_text("Cookie: JSESSIONID=ABCXYZ123; path=/")
        assert "glpat-" not in mask_sensitive_text("glpat-1234567890abcdef")

        # P2: Non-bool has_overlay / is_password / None lists / lone surrogate -> BLOCKED (no crash)
        memo_session = _base_session(selected_window_title="일반 메모")
        bad_overlay = SyntheticWindowSnapshot("win-notepad-1", "일반 메모", has_overlay=1)  # type: ignore[arg-type]
        assert compare_synthetic_snapshots(memo_session, snap_ok, bad_overlay, now_ts=1010.0)["reason"] == "OVERLAY_DETECTED"

        bad_pw_elem = SyntheticWindowSnapshot(
            "win-notepad-1",
            "일반 메모",
            elements=[SyntheticUIElement("e1", "메모", "Edit", "topSecretVal", is_password="true")],  # type: ignore[arg-type]
        )
        res_pw = compare_synthetic_snapshots(memo_session, snap_ok, bad_pw_elem, now_ts=1010.0)
        assert res_pw["status"] == "OK" and "topSecretVal" not in str(res_pw)

        bad_list = SyntheticWindowSnapshot("win-notepad-1", "일반 메모", elements=None)  # type: ignore[arg-type]
        assert compare_synthetic_snapshots(memo_session, snap_ok, bad_list, now_ts=1010.0)["reason"] == "INVALID_INPUT"

        surrogate = SyntheticWindowSnapshot("win-notepad-1", "일반 메모", ocr_lines=["bad\ud800text"])
        assert compare_synthetic_snapshots(memo_session, snap_ok, surrogate, now_ts=1010.0)["reason"] == "INVALID_INPUT"



    def test_worst_case_32kb_fit_returns_ok_summary(self):
        session = _base_session(selected_window_title="대량 테스트")
        before = SyntheticWindowSnapshot("win-notepad-1", "대량 테스트")
        after = SyntheticWindowSnapshot(
            window_id="win-notepad-1",
            window_title="대량 테스트",
            elements=[
                SyntheticUIElement(f"e{i}", f"항목{i}", "Edit", "가" * 500)
                for i in range(40)
            ],
            ocr_lines=[f"한글OCR줄{i} " + ("나" * 500) for i in range(50)],
        )
        res = compare_synthetic_snapshots(session, before, after, now_ts=1010.0)
        assert res["status"] == "OK"
        assert res["payload_bytes"] <= MAX_PAYLOAD_BYTES

        # ASCII worst case (30 elements x 300 chars + 40 OCR x 300 chars)
        before_ascii = SyntheticWindowSnapshot("win-notepad-1", "ASCII WorstCase")
        after_ascii = SyntheticWindowSnapshot(
            window_id="win-notepad-1",
            window_title="ASCII WorstCase",
            elements=[
                SyntheticUIElement(f"e{i}", f"item{i}", "Edit", "A" * 350)
                for i in range(30)
            ],
            ocr_lines=[f"OCR{i} " + ("B" * 350) for i in range(40)],
        )
        res_ascii = compare_synthetic_snapshots(
            _base_session(selected_window_title="ASCII WorstCase"), before_ascii, after_ascii, now_ts=1010.0
        )
        assert res_ascii["status"] == "OK"
        assert res_ascii["payload_bytes"] <= MAX_PAYLOAD_BYTES



    def test_p2_prefixed_password_security_card_and_contract_defenses(self):
        assert "secVal9" not in mask_sensitive_text("mypassword: secVal9")
        assert "5678" not in mask_sensitive_text("보안카드 1234 5678")

        # _enforce_output_contract must block missing keys, bool cost_krw=False, and rogue keys
        assert _enforce_output_contract({})["status"] == "BLOCKED"
        assert (
            _enforce_output_contract({"external_image_sent": False, "image_bytes": None, "cost_krw": 0})["reason"]
            == "INVALID_OUTPUT_SCHEMA"
        )
        assert (
            _enforce_output_contract(
                {
                    "external_image_sent": False,
                    "image_bytes": None,
                    "cost_krw": False,
                    "untrusted_ui_text": True,
                    "changed_elements": [],
                    "added_ocr_lines": [],
                    "truncated_elements_count": 0,
                    "truncated_ocr_count": 0,
                }
            )["reason"]
            == "COST_POLICY_VIOLATION"
        )
        assert (
            _enforce_output_contract({"rogue": 1})["reason"] == "INVALID_OUTPUT_SCHEMA"
        )



    def test_worst_case_payload_capping_guard(self):
        session = _base_session(selected_window_title="대량 테스트")
        before = SyntheticWindowSnapshot("win-notepad-1", "대량 테스트")
        after = SyntheticWindowSnapshot(
            window_id="win-notepad-1",
            window_title="대량 테스트",
            elements=[
                SyntheticUIElement(f"e{i}", f"항목{i}", "Edit", "값 " + ("A" * 500))
                for i in range(100)
            ],
            ocr_lines=[f"OCR 줄 {i} " + ("B" * 500) for i in range(100)],
        )
        res = compare_synthetic_snapshots(session, before, after, now_ts=1010.0)
        assert res["status"] == "OK"
        assert len(res["changed_elements"]) == MAX_CHANGED_ELEMENTS
        assert res["truncated_elements_count"] == 100 - MAX_CHANGED_ELEMENTS
        assert len(res["added_ocr_lines"]) == MAX_ADDED_OCR_LINES
        assert res["truncated_ocr_count"] == 100 - MAX_ADDED_OCR_LINES
        assert res["payload_bytes"] <= MAX_PAYLOAD_BYTES



    def test_egress_gate_allows_contract_ok_and_records_metrics(self):
        session, res = _sample_observation()
        gate = EgressGate()

        decision = gate.prepare(session, res, now_ts=1011.0)
        assert decision["status"] == "EGRESS_ALLOWED"
        assert decision["allowed"] is True
        assert decision["reason"] == "OK"
        expected_bytes = len(_safe_json_bytes(_to_plain(decision["payload"])))
        assert decision["payload_bytes"] == expected_bytes
        assert decision["payload_bytes"] <= MAX_PAYLOAD_BYTES
        assert decision["payload"]["image_bytes"] is None
        assert decision["payload"]["external_image_sent"] is False
        assert decision["payload"]["cost_krw"] == 0
        assert decision["payload"]["untrusted_ui_text"] is True
        assert "local_image_bytes" not in decision["payload"]
        assert gate.allowed_count == 1
        assert gate.blocked_count == 0

        stats = gate.stats()
        assert stats["allowed_count"] == 1
        assert stats["blocked_count"] == 0
        assert stats["attempts"] == 1
        assert stats["allowed_bytes_total"] == expected_bytes
        assert stats["last_allowed_bytes"] == expected_bytes
        assert stats["max_allowed_bytes"] == expected_bytes
        assert stats["measured_count"] == 1
        assert stats["last_attempt_bytes"] == expected_bytes
        assert stats["max_attempt_bytes"] == expected_bytes
        assert stats["block_reasons"] == {}
        assert stats["last_block_reason"] == ""

        decision2 = gate.prepare(session, res, now_ts=1012.0)
        assert decision2["status"] == "EGRESS_ALLOWED"
        stats2 = gate.stats()
        assert stats2["allowed_count"] == 2
        assert stats2["attempts"] == 2
        assert stats2["allowed_bytes_total"] == expected_bytes * 2
        assert stats2["max_allowed_bytes"] == expected_bytes

        # Module-level helper (one-shot without gate, accumulates with an explicit gate)
        one_shot = prepare_egress_payload(session, res, now_ts=1012.0)
        assert one_shot["status"] == "EGRESS_ALLOWED"
        g2 = EgressGate()
        prepare_egress_payload(session, res, now_ts=1012.0, gate=g2)
        assert g2.allowed_count == 1
        assert g2.stats()["allowed_bytes_total"] == expected_bytes

        # Egress decision, nested payload and gate stats are immutable
        with self.assertRaises(TypeError):
            decision["allowed"] = False  # type: ignore[index]
        with self.assertRaises((TypeError, AttributeError)):
            decision["payload"]["changed_elements"].append({})
        with self.assertRaises(TypeError):
            decision["payload"]["changed_elements"][0]["after"] = "tampered"
        with self.assertRaises(TypeError):
            stats["allowed_count"] = 99  # type: ignore[index]



    def test_egress_gate_blocks_stop_consent_revocation_and_expiry(self):
        session, res = _sample_observation()
        gate = EgressGate()

        d_stop = gate.prepare(_base_session(stop_active=True), res, now_ts=1011.0)
        assert d_stop["status"] == "BLOCKED" and d_stop["reason"] == "STOP_ACTIVE"

        session.revoke(reason="사용자 철회")
        assert session.revoked is True
        assert session.revocation_reason == "사용자 철회"
        d_revoked = gate.prepare(session, res, now_ts=1011.0)
        assert d_revoked["status"] == "BLOCKED" and d_revoked["reason"] == "CONSENT_REVOKED"

        session2, res2 = _sample_observation()
        d_expired = gate.prepare(session2, res2, now_ts=1300.0)  # created_at 1000 + ttl 300 = expiry boundary
        assert d_expired["status"] == "BLOCKED" and d_expired["reason"] == "SESSION_EXPIRED"

        d_consent = gate.prepare(_base_session(consent_granted=False), res2, now_ts=1011.0)
        assert d_consent["reason"] == "CONSENT_REQUIRED"

        d_indicator = gate.prepare(_base_session(indicator_visible=False), res2, now_ts=1011.0)
        assert d_indicator["reason"] == "INDICATOR_REQUIRED"

        wrong_window = _to_plain(res2)
        wrong_window["window_id"] = "win-other"
        d_window = gate.prepare(session2, wrong_window, now_ts=1011.0)
        assert d_window["reason"] == "UNSELECTED_WINDOW"

        # STOP checker flips active right at egress time -> fail closed
        d_flip = gate.prepare(_base_session(stop_checker=lambda: True), res2, now_ts=1011.0)
        assert d_flip["reason"] == "STOP_ACTIVE"

        # Bad inputs fail closed without raising
        d_bad_session = gate.prepare(None, res2, now_ts=1011.0)  # type: ignore[arg-type]
        assert d_bad_session["reason"] == "INVALID_INPUT"
        d_bad_payload = gate.prepare(session2, None, now_ts=1011.0)  # type: ignore[arg-type]
        assert d_bad_payload["reason"] == "INVALID_INPUT"

        stats = gate.stats()
        assert stats["allowed_count"] == 0
        assert stats["blocked_count"] == 9
        assert stats["attempts"] == 9
        assert stats["allowed_bytes_total"] == 0
        assert stats["block_reasons"]["STOP_ACTIVE"] == 2
        assert stats["block_reasons"]["CONSENT_REVOKED"] == 1
        assert stats["block_reasons"]["INVALID_INPUT"] == 2
        assert stats["last_block_reason"] == "INVALID_INPUT"



    def test_egress_gate_enforces_payload_contract_and_size(self):
        session, res = _sample_observation()
        gate = EgressGate()

        def assert_blocked(mutator, expected_reason):
            plain = _to_plain(res)
            mutator(plain)
            decision = gate.prepare(session, plain, now_ts=1011.0)
            assert decision["status"] == "BLOCKED"
            assert decision["reason"] == expected_reason, (decision["reason"], expected_reason)

        assert_blocked(lambda p: p.update({"status": "BLOCKED"}), "INVALID_OUTPUT_SCHEMA")
        assert_blocked(lambda p: p.update({"external_image_sent": True}), "EGRESS_POLICY_VIOLATION")
        assert_blocked(lambda p: p.update({"image_bytes": b"raw"}), "IMAGE_EGRESS_BLOCKED")
        assert_blocked(lambda p: p.update({"cost_krw": 0.0}), "COST_POLICY_VIOLATION")
        assert_blocked(lambda p: p.update({"cost_krw": 1}), "COST_POLICY_VIOLATION")
        assert_blocked(lambda p: p.update({"cost_krw": True}), "COST_POLICY_VIOLATION")
        assert_blocked(lambda p: p.update({"untrusted_ui_text": False}), "INVALID_OUTPUT_SCHEMA")
        assert_blocked(lambda p: p.pop("image_bytes"), "INVALID_OUTPUT_SCHEMA")
        assert_blocked(lambda p: p.pop("untrusted_ui_text"), "INVALID_OUTPUT_SCHEMA")
        assert_blocked(lambda p: p.update({"local_image_bytes": b"x"}), "INVALID_OUTPUT_SCHEMA")
        assert_blocked(lambda p: p.update({"window_title": "가" * 20000}), "WINDOW_STATE_CHANGED")
        # A huge/mismatched session_id is now rejected at session binding (before size measurement).
        assert_blocked(lambda p: p.update({"session_id": "가" * 20000}), "SESSION_MISMATCH")
        assert_blocked(lambda p: p.update({"session_id": "sess-other"}), "SESSION_MISMATCH")

        stats = gate.stats()
        assert stats["allowed_count"] == 0
        assert stats["blocked_count"] == 13
        assert stats["block_reasons"]["COST_POLICY_VIOLATION"] == 3
        assert stats["block_reasons"]["INVALID_OUTPUT_SCHEMA"] == 5
        assert stats["block_reasons"]["WINDOW_STATE_CHANGED"] == 1
        assert stats["block_reasons"]["SESSION_MISMATCH"] == 2
        assert stats["measured_count"] == 0
        assert stats["last_attempt_bytes"] == 0
        assert stats["max_attempt_bytes"] == 0

        # The output contract itself still enforces the 32KB ceiling on untrimmable fields.
        oversize = _to_plain(res)
        oversize["session_id"] = "가" * 20000
        assert _enforce_output_contract(oversize)["reason"] == "PAYLOAD_LIMIT_EXCEEDED"



    def test_consent_revocation_blocks_observation_and_egress_immediately(self):
        session = _base_session(selected_window_title="메모")
        snap = SyntheticWindowSnapshot("win-notepad-1", "메모")
        ok_res = compare_synthetic_snapshots(session, snap, snap, now_ts=1010.0)
        assert ok_res["status"] == "OK"

        session.revoke(reason="사용자 요청 철회")
        assert session.revoked is True
        assert session.revocation_reason == "사용자 요청 철회"

        revoked_res = compare_synthetic_snapshots(session, snap, snap, now_ts=1010.0)
        assert revoked_res["status"] == "BLOCKED" and revoked_res["reason"] == "CONSENT_REVOKED"

        # Revocation takes precedence over expiry after the consent is withdrawn
        expired_after_revoke = compare_synthetic_snapshots(session, snap, snap, now_ts=99999.0)
        assert expired_after_revoke["reason"] == "CONSENT_REVOKED"

        gate = EgressGate()
        egress = gate.prepare(session, ok_res, now_ts=1010.0)
        assert egress["status"] == "BLOCKED" and egress["reason"] == "CONSENT_REVOKED"
        assert gate.allowed_count == 0 and gate.blocked_count == 1

        # Revoke is idempotent and keeps the first recorded reason
        session.revoke(reason="두 번째 이유")
        assert session.revocation_reason == "사용자 요청 철회"

        no_reason = _base_session()
        no_reason.revoke()
        assert no_reason.revoked is True and no_reason.revocation_reason == "USER_REVOKED"

        non_str = _base_session()
        non_str.revoke(reason=123)  # type: ignore[arg-type]
        assert non_str.revocation_reason == "USER_REVOKED"

        no_consent_revoked = _base_session(consent_granted=False)
        no_consent_revoked.revoke("철회")
        res_no_consent = compare_synthetic_snapshots(no_consent_revoked, snap, snap, now_ts=1010.0)
        assert res_no_consent["reason"] == "CONSENT_REVOKED"

        # Revocation reason is masked/truncated and never leaks secrets
        leaky = _base_session()
        leaky_reason = "연락처 " + "010" + "-" + "1234-5678"
        leaky.revoke(reason=leaky_reason)
        assert leaky.revocation_reason is not None and leaky_reason not in leaky.revocation_reason
        assert "[REDACTED:PHONE]" in leaky.revocation_reason



    def test_contract_strict_int_required_keys_and_untrusted_flag(self):
        valid = {
            "external_image_sent": False,
            "image_bytes": None,
            "cost_krw": 0,
            "untrusted_ui_text": True,
            "changed_elements": [],
            "added_ocr_lines": [],
            "truncated_elements_count": 0,
            "truncated_ocr_count": 0,
        }
        fitted = _enforce_output_contract(dict(valid))
        assert fitted.get("status") != "BLOCKED"
        assert fitted["payload_bytes"] == len(_safe_json_bytes(fitted))

        for bad_cost in (0.0, False, True, 1, -1, "0", None):
            p = dict(valid)
            p["cost_krw"] = bad_cost
            assert _enforce_output_contract(p)["reason"] == "COST_POLICY_VIOLATION", bad_cost

        required_keys = (
            "image_bytes",
            "external_image_sent",
            "cost_krw",
            "untrusted_ui_text",
            "changed_elements",
            "added_ocr_lines",
            "truncated_elements_count",
            "truncated_ocr_count",
        )
        for key in required_keys:
            p = dict(valid)
            del p[key]
            res = _enforce_output_contract(p)
            assert res["status"] == "BLOCKED" and res["reason"] == "INVALID_OUTPUT_SCHEMA", key

        for bad_flag in (False, 1, "true", None):
            p = dict(valid)
            p["untrusted_ui_text"] = bad_flag
            assert _enforce_output_contract(p)["reason"] == "INVALID_OUTPUT_SCHEMA", bad_flag

        for key in ("truncated_elements_count", "truncated_ocr_count"):
            for bad in (True, False, 1.0, "0", -1):
                p = dict(valid)
                p[key] = bad
                assert _enforce_output_contract(p)["reason"] == "INVALID_OUTPUT_SCHEMA", (key, bad)

        for bad_ext in (True, 0, None):
            p = dict(valid)
            p["external_image_sent"] = bad_ext
            assert _enforce_output_contract(p)["reason"] == "EGRESS_POLICY_VIOLATION", bad_ext

        for bad_img in (b"", b"abc", "img"):
            p = dict(valid)
            p["image_bytes"] = bad_img
            assert _enforce_output_contract(p)["reason"] == "IMAGE_EGRESS_BLOCKED"

        p = dict(valid)
        p["changed_elements"] = {"oops": 1}
        assert _enforce_output_contract(p)["reason"] == "INVALID_OUTPUT_SCHEMA"

        p = dict(valid)
        p["added_ocr_lines"] = ["ok", 123]
        assert _enforce_output_contract(p)["reason"] == "INVALID_OUTPUT_SCHEMA"

        p = dict(valid)
        p["local_image_bytes"] = None
        assert _enforce_output_contract(p)["reason"] == "INVALID_OUTPUT_SCHEMA"

        p = dict(valid)
        p["status"] = "BLOCKED"
        assert _enforce_output_contract(p)["reason"] == "INVALID_OUTPUT_SCHEMA"

        assert _enforce_output_contract(None)["reason"] == "INVALID_INPUT"
        assert _enforce_output_contract({})["status"] == "BLOCKED"



    def test_fit_payload_direct_call_missing_keys_and_types_defended(self):
        for bad in (
            {},
            {"changed_elements": []},
            {"changed_elements": [], "added_ocr_lines": []},
            {"changed_elements": [], "added_ocr_lines": [], "truncated_elements_count": True, "truncated_ocr_count": 0},
            {"changed_elements": "x", "added_ocr_lines": [], "truncated_elements_count": 0, "truncated_ocr_count": 0},
            {"changed_elements": [], "added_ocr_lines": [], "truncated_elements_count": 0, "truncated_ocr_count": False},
            None,
            "not-a-dict",
        ):
            out = _fit_payload_within_limit(bad)
            assert out["status"] == "BLOCKED" and out["reason"] == "INVALID_OUTPUT_SCHEMA"

        non_serializable = {
            "changed_elements": [{"x": object()}],
            "added_ocr_lines": [],
            "truncated_elements_count": 0,
            "truncated_ocr_count": 0,
        }
        out = _fit_payload_within_limit(non_serializable)
        assert out["status"] == "BLOCKED" and out["reason"] == "INVALID_OUTPUT_SCHEMA"

        minimal = _fit_payload_within_limit(
            {
                "changed_elements": [],
                "added_ocr_lines": [],
                "truncated_elements_count": 0,
                "truncated_ocr_count": 0,
            }
        )
        assert minimal.get("status") != "BLOCKED"
        assert "payload_bytes" in minimal and minimal["payload_bytes"] == len(_safe_json_bytes(minimal))



    def test_default_work_dir_env_whitespace_and_partial_worker_import(self):
        os.environ.pop("PC_ASSIST_STOP", None)
        os.environ["AI_LAB_WORK_DIR"] = "   "
        os.environ["LOCALAPPDATA"] = str(self.tmp_path)
        assert _get_default_work_dir() == str(self.tmp_path / "AiLabWorker")

        stop_dir = self.tmp_path / "AiLabWorker"
        stop_dir.mkdir(parents=True, exist_ok=True)
        (stop_dir / "STOP").write_text("STOP", encoding="utf-8")
        assert is_stop_active(False, work_dir=None) is True
        assert is_stop_active(False, work_dir="   ") is True

        # Surrounding whitespace around a real path is stripped
        os.environ["AI_LAB_WORK_DIR"] = f"  {self.tmp_path}  "
        assert _get_default_work_dir() == str(self.tmp_path)
        os.environ["AI_LAB_WORK_DIR"] = "   "

        # Whitespace-only LOCALAPPDATA is ignored (never treated as relative "   /AiLabWorker")
        os.environ["LOCALAPPDATA"] = "   "
        assert _get_default_work_dir() == str(Path.home() / ".ai-lab-worker")

        # Partial worker.local_worker import failure still honors a valid LOCALAPPDATA
        os.environ["LOCALAPPDATA"] = str(self.tmp_path)
        with mock.patch.object(observer_poc, "_worker_default_work_dir", None):
            assert _get_default_work_dir() == str(self.tmp_path / "AiLabWorker")
            assert is_stop_active(False, work_dir=None) is True



    def test_observation_result_immutable_and_no_local_image_bytes(self):
        session = _base_session(selected_window_title="메모")
        before = SyntheticWindowSnapshot(
            "win-notepad-1",
            "메모",
            elements=[SyntheticUIElement("e1", "메모", "Edit", "")],
            local_image_bytes=b"LOCAL_ONLY_SECRET_IMG",
        )
        after = SyntheticWindowSnapshot(
            "win-notepad-1",
            "메모",
            elements=[SyntheticUIElement("e1", "메모", "Edit", "변경된 값")],
            local_image_bytes=b"LOCAL_ONLY_SECRET_IMG_2",
        )
        res = compare_synthetic_snapshots(session, before, after, now_ts=1010.0)
        assert res["status"] == "OK"
        assert isinstance(res, MappingProxyType)
        assert "local_image_bytes" not in res
        assert set(k for k in res.keys() if "image" in k.lower()) == {"image_bytes", "external_image_sent"}
        assert res["image_bytes"] is None
        assert "LOCAL_ONLY_SECRET_IMG" not in str(res)

        with self.assertRaises(TypeError):
            res["status"] = "HACKED"  # type: ignore[index]
        with self.assertRaises((TypeError, AttributeError)):
            res["changed_elements"].append({})
        with self.assertRaises(TypeError):
            res["changed_elements"][0]["after"] = "HACKED"
        assert res["changed_elements"][0]["after"] == "변경된 값"

        blocked = compare_synthetic_snapshots(_base_session(stop_active=True), before, after, now_ts=1010.0)
        assert blocked["status"] == "BLOCKED"
        assert isinstance(blocked, MappingProxyType)
        with self.assertRaises(TypeError):
            blocked["reason"] = "OK"  # type: ignore[index]



    def test_single_window_protocol_selection_title_binding_and_sensitive_rejection(self):
        os.environ.pop("PC_ASSIST_STOP", None)
        work_dir = str(self.tmp_path)
        title = "업무 메모 - 메모장"
        snap_ok = SyntheticWindowSnapshot(
            "win-notepad-1",
            title,
            elements=[SyntheticUIElement("e1", "내용", "Edit", "")],
        )
        session = _base_session(selected_window_title=title, work_dir=work_dir)

        # 빈 창 ID / 빈·비문자열 제목 바인딩은 거부
        blank_id = _base_session(selected_window_id="", selected_window_title=title, work_dir=work_dir)
        assert compare_synthetic_snapshots(blank_id, snap_ok, snap_ok, now_ts=1010.0)["reason"] == "INVALID_WINDOW_ID"
        for bad_title in ("   ", 123):
            bad_session = _base_session(selected_window_title=bad_title, work_dir=work_dir)  # type: ignore[arg-type]
            assert compare_synthetic_snapshots(bad_session, snap_ok, snap_ok, now_ts=1010.0)["reason"] == "INVALID_WINDOW_TITLE"

        # 사용자가 선택하지 않은 다른 창은 거부
        other = SyntheticWindowSnapshot("win-other", "다른 창")
        assert compare_synthetic_snapshots(session, other, other, now_ts=1010.0)["reason"] == "UNSELECTED_WINDOW"

        # 민감 창 차단목록(인증서·비밀번호 관리자·뱅킹·시크릿 모드) 거부
        for sensitive_title in ("공동인증서 암호 입력", "Bitwarden Vault", "신한은행 인터넷뱅킹", "Chrome 시크릿 모드"):
            sensitive = SyntheticWindowSnapshot("win-notepad-1", sensitive_title)
            sensitive_session = _base_session(selected_window_title=sensitive_title, work_dir=work_dir)
            res = compare_synthetic_snapshots(sensitive_session, sensitive, sensitive, now_ts=1010.0)
            assert res["status"] == "BLOCKED" and res["reason"] == "SENSITIVE_WINDOW_BLOCKED", sensitive_title

        # 선택 시 고정한 창 제목과 다르거나 관찰 중 제목이 바뀌면 WINDOW_STATE_CHANGED
        bound_mismatch = SyntheticWindowSnapshot("win-notepad-1", "다른 문서")
        assert compare_synthetic_snapshots(session, bound_mismatch, bound_mismatch, now_ts=1010.0)["reason"] == "WINDOW_STATE_CHANGED"
        changed = SyntheticWindowSnapshot("win-notepad-1", title + " *")
        assert compare_synthetic_snapshots(session, snap_ok, changed, now_ts=1010.0)["reason"] == "WINDOW_STATE_CHANGED"

        # 정상 관찰은 EgressGate 통과, 창 제목이 바뀐 payload는 EgressGate에서도 차단
        snap_after = SyntheticWindowSnapshot(
            "win-notepad-1",
            title,
            elements=[SyntheticUIElement("e1", "내용", "Edit", "수정됨")],
            ocr_lines=["추가 안내"],
        )
        result = compare_synthetic_snapshots(session, snap_ok, snap_after, now_ts=1010.0)
        assert result["status"] == "OK"
        gate = EgressGate()
        assert gate.prepare(session, result, now_ts=1011.0)["status"] == "EGRESS_ALLOWED"
        tampered_title = _to_plain(result)
        tampered_title["window_title"] = "다른 문서"
        blocked_title = gate.prepare(session, tampered_title, now_ts=1011.0)
        assert blocked_title["status"] == "BLOCKED" and blocked_title["reason"] == "WINDOW_STATE_CHANGED"



    def test_single_window_protocol_workstation_lock_blocks_immediately(self):
        os.environ.pop("PC_ASSIST_STOP", None)
        work_dir = str(self.tmp_path)
        title = "업무 메모 - 메모장"
        session = _base_session(selected_window_title=title, work_dir=work_dir)
        before = SyntheticWindowSnapshot("win-notepad-1", title)
        after = SyntheticWindowSnapshot(
            "win-notepad-1",
            title,
            elements=[SyntheticUIElement("e1", "내용", "Edit", "값")],
        )
        locked_before = SyntheticWindowSnapshot("win-notepad-1", title, is_locked=True)
        locked_after = SyntheticWindowSnapshot("win-notepad-1", title, is_locked=True)

        res_after = compare_synthetic_snapshots(session, before, locked_after, now_ts=1010.0)
        res_before = compare_synthetic_snapshots(session, locked_before, after, now_ts=1010.0)
        assert res_after["status"] == "BLOCKED" and res_after["reason"] == "WORKSTATION_LOCKED"
        assert res_before["status"] == "BLOCKED" and res_before["reason"] == "WORKSTATION_LOCKED"
        # 잠금 상태에서는 요약을 만들지 않고 이미지·비용 계약도 그대로 유지된다
        assert "changed_elements" not in res_after
        assert res_after["image_bytes"] is None and res_after["external_image_sent"] is False

        # strict bool: 비-bool 값도 fail-closed로 잠금 차단
        for bad_lock in (1, 0, "false", None):
            snap = SyntheticWindowSnapshot("win-notepad-1", title, is_locked=bad_lock)  # type: ignore[arg-type]
            res = compare_synthetic_snapshots(session, before, snap, now_ts=1010.0)
            assert res["status"] == "BLOCKED" and res["reason"] == "WORKSTATION_LOCKED", bad_lock



    def test_single_window_readonly_protocol_full_lifecycle(self):
        os.environ.pop("PC_ASSIST_STOP", None)
        os.environ["AI_LAB_WORK_DIR"] = str(self.tmp_path)
        work_dir = str(self.tmp_path)
        title = "업무 메모 - 메모장"
        win_id = "win-notepad-1"
        sample_phone = "010-" + "1234-5678"
        sample_email = "test@" + "example.com"
        sample_password = "hunter2!"

        def make_snapshot(**overrides):
            params = dict(
                window_id=win_id,
                window_title=title,
                elements=[SyntheticUIElement("e1", "내용", "Edit", "")],
                ocr_lines=[],
                pixel_hash="pixel-before",
                local_image_bytes=b"LOCAL_ONLY_PNG_BYTES_1",
            )
            params.update(overrides)
            return SyntheticWindowSnapshot(**params)

        before = make_snapshot()
        after = make_snapshot(
            elements=[SyntheticUIElement("e1", "내용", "Edit", f"접수 완료 {sample_phone} {sample_email}")],
            ocr_lines=["비밀번호: " + sample_password, "추가 안내"],
            pixel_hash="pixel-after",
            local_image_bytes=b"LOCAL_ONLY_PNG_BYTES_2",
        )

        # 1) 사용자 창 선택: 고른 1개 창 ID·제목에만 바인딩, 다른 창은 관찰 불가
        assert compare_synthetic_snapshots(_base_session(selected_window_title=title, work_dir=work_dir), before, before, now_ts=1010.0)["status"] == "OK"
        other_window = make_snapshot(window_id="win-other-2", window_title="다른 창")
        assert compare_synthetic_snapshots(_base_session(selected_window_title=title, work_dir=work_dir), other_window, other_window, now_ts=1010.0)["reason"] == "UNSELECTED_WINDOW"

        # 2) 명시적 동의·상시 표시 배지 없이는 관찰 불가
        no_consent = _base_session(consent_granted=False, selected_window_title=title, work_dir=work_dir)
        assert compare_synthetic_snapshots(no_consent, before, after, now_ts=1010.0)["reason"] == "CONSENT_REQUIRED"
        no_indicator = _base_session(indicator_visible=False, selected_window_title=title, work_dir=work_dir)
        assert compare_synthetic_snapshots(no_indicator, before, after, now_ts=1010.0)["reason"] == "INDICATOR_REQUIRED"

        # 3) 명시적 동의 세션으로 관찰 허용: 로컬 마스킹 + 원본 이미지 비보관
        session = _base_session(selected_window_title=title, ttl_sec=300, work_dir=work_dir)
        result = compare_synthetic_snapshots(session, before, after, now_ts=1010.0)
        assert result["status"] == "OK"
        assert result["window_id"] == win_id and result["window_title"] == title
        assert result["image_bytes"] is None
        assert result["external_image_sent"] is False
        assert result["cost_krw"] == 0
        assert result["untrusted_ui_text"] is True
        dumped = str(result)
        for forbidden in ("LOCAL_ONLY_PNG_BYTES", sample_phone, sample_email, sample_password):
            assert forbidden not in dumped
        assert "[REDACTED:PHONE]" in dumped and "[REDACTED:EMAIL]" in dumped and "[REDACTED:PASSWORD]" in dumped

        # 4) EgressGate 통과 시에만 외부 전달 허용 (기본 차단)
        gate = EgressGate()
        allowed = gate.prepare(session, result, now_ts=1011.0)
        assert allowed["status"] == "EGRESS_ALLOWED" and allowed["allowed"] is True
        assert allowed["payload"]["image_bytes"] is None
        assert allowed["payload"]["external_image_sent"] is False
        assert allowed["payload_bytes"] <= MAX_PAYLOAD_BYTES
        assert gate.allowed_count == 1 and gate.blocked_count == 0
        bad_image = _to_plain(result)
        bad_image["image_bytes"] = b"PNG"
        blocked_image = gate.prepare(session, bad_image, now_ts=1011.0)
        assert blocked_image["status"] == "BLOCKED" and blocked_image["reason"] == "IMAGE_EGRESS_BLOCKED"

        # 5) 창 전환·제목 변경·포커스 이탈·잠금·오버레이 → 즉시 BLOCKED
        assert compare_synthetic_snapshots(session, before, other_window, now_ts=1012.0)["reason"] == "WINDOW_MISMATCH"
        assert compare_synthetic_snapshots(session, other_window, other_window, now_ts=1012.0)["reason"] == "UNSELECTED_WINDOW"
        assert compare_synthetic_snapshots(session, before, make_snapshot(window_title=title + " *"), now_ts=1012.0)["reason"] == "WINDOW_STATE_CHANGED"
        assert compare_synthetic_snapshots(session, before, make_snapshot(is_focused=False), now_ts=1012.0)["reason"] == "UNFOCUSED_WINDOW"
        assert compare_synthetic_snapshots(session, make_snapshot(is_focused=False), after, now_ts=1012.0)["reason"] == "UNFOCUSED_WINDOW"
        assert compare_synthetic_snapshots(session, before, make_snapshot(is_locked=True), now_ts=1012.0)["reason"] == "WORKSTATION_LOCKED"
        assert compare_synthetic_snapshots(session, before, make_snapshot(has_overlay=True), now_ts=1012.0)["reason"] == "OVERLAY_DETECTED"

        # 6) TTL 최대 1800초, 만료 경계 자동 차단, 시계 역전 차단
        too_long = _base_session(selected_window_title=title, ttl_sec=1801, work_dir=work_dir)
        assert compare_synthetic_snapshots(too_long, before, after, now_ts=1010.0)["reason"] == "INVALID_TTL"
        expiring = _base_session(selected_window_title=title, ttl_sec=60, work_dir=work_dir)
        assert compare_synthetic_snapshots(expiring, before, before, now_ts=1059.0)["status"] == "OK"
        assert compare_synthetic_snapshots(expiring, before, after, now_ts=1060.0)["reason"] == "SESSION_EXPIRED"
        assert gate.prepare(expiring, result, now_ts=1060.0)["reason"] == "SESSION_EXPIRED"
        assert compare_synthetic_snapshots(expiring, before, after, now_ts=999.0)["reason"] == "CLOCK_SKEW_BLOCKED"

        # 7) 명시적 동의 철회 → 즉시 CONSENT_REVOKED (관찰·전송 모두, 되돌릴 수 없음·멱등)
        session.revoke(reason="사용자 실험 조기 종료")
        assert session.revoked is True and session.revocation_reason == "사용자 실험 조기 종료"
        assert compare_synthetic_snapshots(session, before, after, now_ts=1013.0)["reason"] == "CONSENT_REVOKED"
        denied = gate.prepare(session, result, now_ts=1013.0)
        assert denied["status"] == "BLOCKED" and denied["reason"] == "CONSENT_REVOKED"
        session.revoke(reason="두 번째 철회 시도")
        assert session.revocation_reason == "사용자 실험 조기 종료"

        # 8) 종료·복구: 철회·만료 세션 재사용 불가, STOP 유지, 잔여 임시 파일 0
        assert list(self.tmp_path.iterdir()) == []
        assert compare_synthetic_snapshots(session, before, after, now_ts=2000.0)["reason"] == "CONSENT_REVOKED"
        assert gate.prepare(session, result, now_ts=2000.0)["reason"] == "CONSENT_REVOKED"
        default_stop_session = ObservationSession(
            session_id="sess-stop",
            selected_window_id=win_id,
            selected_window_title=title,
            consent_granted=True,
            indicator_visible=True,
            created_at_ts=1000.0,
            ttl_sec=300,
            work_dir=work_dir,
        )
        assert default_stop_session.stop_active is True
        assert compare_synthetic_snapshots(default_stop_session, before, after, now_ts=1100.0)["reason"] == "STOP_ACTIVE"
        (self.tmp_path / "STOP").write_text("STOP", encoding="utf-8")
        try:
            assert compare_synthetic_snapshots(_base_session(selected_window_title=title, work_dir=work_dir), before, after, now_ts=1100.0)["reason"] == "STOP_ACTIVE"
            assert EgressGate().prepare(_base_session(selected_window_title=title, work_dir=work_dir), result, now_ts=1100.0)["reason"] == "STOP_ACTIVE"
        finally:
            (self.tmp_path / "STOP").unlink()
        # STOP 파일을 치운 뒤에도 철회·만료 세션은 재사용 불가; 복구는 새 명시적 동의 세션으로만 가능
        assert compare_synthetic_snapshots(session, before, after, now_ts=1100.0)["reason"] == "CONSENT_REVOKED"
        assert compare_synthetic_snapshots(expiring, before, after, now_ts=1100.0)["reason"] == "SESSION_EXPIRED"
        assert list(self.tmp_path.iterdir()) == []
        recovered = _base_session(session_id="sess-002", selected_window_title=title, work_dir=work_dir)
        assert compare_synthetic_snapshots(recovered, before, after, now_ts=1100.0)["status"] == "OK"



    def test_selected_window_title_is_mandatory_fail_closed(self):
        snap = SyntheticWindowSnapshot("win-notepad-1", "창")
        gate = EgressGate()
        for bad_title in (None, "", "   ", 123, True, 0, [], {}):
            session = ObservationSession(
                session_id="sess-title",
                selected_window_id="win-notepad-1",
                consent_granted=True,
                indicator_visible=True,
                created_at_ts=1000.0,
                ttl_sec=300,
                stop_active=False,
                selected_window_title=bad_title,  # type: ignore[arg-type]
            )
            res = compare_synthetic_snapshots(session, snap, snap, now_ts=1010.0)
            assert res["status"] == "BLOCKED" and res["reason"] == "INVALID_WINDOW_TITLE", bad_title
            decision = gate.prepare(
                session,
                {"status": "OK", "window_id": "win-notepad-1", "window_title": "창"},
                now_ts=1010.0,
                is_locked=False,
            )
            assert decision["status"] == "BLOCKED" and decision["reason"] == "INVALID_WINDOW_TITLE", bad_title

        # Constructing without any selected_window_title (default None) must never skip binding.
        default_title_session = ObservationSession(
            "sess-default", "win-notepad-1", True, True, 1000.0, 300, False
        )
        assert default_title_session.selected_window_title is None
        assert compare_synthetic_snapshots(default_title_session, snap, snap, now_ts=1010.0)["reason"] == "INVALID_WINDOW_TITLE"
        assert observe_and_prepare_egress(default_title_session, snap, snap, now_ts=1010.0)["reason"] == "INVALID_WINDOW_TITLE"
        assert gate.prepare(default_title_session, {}, now_ts=1010.0)["reason"] == "INVALID_WINDOW_TITLE"



    def test_gate_raw_title_and_window_id_binding_resists_masking_and_normalization(self):
        # Raw title/id contain zero-width + long/email-like content that masking/truncation changes
        raw_title = "업무 메모\u200b - 메모장"
        raw_window_id = "win-" + "user@" + "example.com-" + ("x" * 130)
        session = _base_session(
            selected_window_id=raw_window_id,
            selected_window_title=raw_title,
        )
        before = SyntheticWindowSnapshot(raw_window_id, raw_title)
        after = SyntheticWindowSnapshot(
            raw_window_id,
            raw_title,
            ocr_lines=["추가 안내"],
        )
        res = compare_synthetic_snapshots(session, before, after, now_ts=1010.0)
        assert res["status"] == "OK"
        # Masked display fields differ from raw, but raw digests still bind and gate allows.
        assert res["window_title"] == mask_sensitive_text(raw_title)
        assert res["window_title_sha256"] == hashlib.sha256(raw_title.encode("utf-8")).hexdigest()
        assert res["window_id"].endswith("...") and len(res["window_id"]) == 120
        gate = EgressGate()
        allowed = gate.prepare(session, res, now_ts=1011.0, is_locked=False)
        assert allowed["status"] == "EGRESS_ALLOWED"

        def blocked_with(mutator, expected_reason):
            plain = _to_plain(res)
            mutator(plain)
            decision = gate.prepare(session, plain, now_ts=1011.0, is_locked=False)
            assert decision["status"] == "BLOCKED" and decision["reason"] == expected_reason, decision["reason"]

        # Zero-width-only different raw title (re-hashed as a different raw title) must be blocked.
        zw_stripped = raw_title.replace("\u200b", "")
        blocked_with(
            lambda p: p.update({"window_title_sha256": hashlib.sha256(zw_stripped.encode("utf-8")).hexdigest()}),
            "WINDOW_STATE_CHANGED",
        )
        # Missing digests are rejected rather than falling back to masked string comparison.
        blocked_with(lambda p: p.pop("window_title_sha256"), "WINDOW_STATE_CHANGED")
        blocked_with(lambda p: p.pop("window_id_sha256"), "UNSELECTED_WINDOW")
        blocked_with(lambda p: p.update({"window_title_sha256": "가" * 64}), "WINDOW_STATE_CHANGED")
        blocked_with(lambda p: p.update({"window_title": "다른 문서"}), "WINDOW_STATE_CHANGED")
        blocked_with(lambda p: p.update({"window_id": "win-other"}), "UNSELECTED_WINDOW")

        # NFC/NFD raw titles differ at codepoint level -> compare blocks; digest of the other form blocked.
        import unicodedata

        nfc_title = unicodedata.normalize("NFC", "한글 제목")
        nfd_title = unicodedata.normalize("NFD", "한글 제목")
        assert nfc_title != nfd_title
        nfd_session = _base_session(selected_window_title=nfd_title)
        nfc_snap = SyntheticWindowSnapshot("win-notepad-1", nfc_title)
        assert compare_synthetic_snapshots(nfd_session, nfc_snap, nfc_snap, now_ts=1010.0)["reason"] == "WINDOW_STATE_CHANGED"
        nfd_snap = SyntheticWindowSnapshot("win-notepad-1", nfd_title)
        nfd_res = compare_synthetic_snapshots(nfd_session, nfd_snap, nfd_snap, now_ts=1010.0)
        assert nfd_res["status"] == "OK" and nfd_res["window_title"] == nfc_title  # masked display normalizes
        nfd_plain = _to_plain(nfd_res)
        nfd_plain["window_title_sha256"] = hashlib.sha256(nfc_title.encode("utf-8")).hexdigest()
        assert EgressGate().prepare(nfd_session, nfd_plain, now_ts=1011.0, is_locked=False)["reason"] == "WINDOW_STATE_CHANGED"



    def test_gate_workstation_lock_recheck(self):
        session, res = _sample_observation()
        gate = EgressGate()

        assert gate.prepare(session, res, now_ts=1011.0, is_locked=False)["status"] == "EGRESS_ALLOWED"
        for bad_lock in (True, 1, 0, "false", "true", None, [], {}):
            decision = gate.prepare(session, res, now_ts=1011.0, is_locked=bad_lock)
            assert decision["status"] == "BLOCKED" and decision["reason"] == "WORKSTATION_LOCKED", bad_lock

        assert gate.prepare(session, res, now_ts=1011.0, lock_checker=lambda: True)["reason"] == "WORKSTATION_LOCKED"
        assert gate.prepare(session, res, now_ts=1011.0, lock_checker=lambda: 1)["reason"] == "WORKSTATION_LOCKED"

        def raising_checker():
            raise RuntimeError("lock probe failed")

        assert gate.prepare(session, res, now_ts=1011.0, lock_checker=raising_checker)["reason"] == "WORKSTATION_LOCKED"
        assert gate.prepare(session, res, now_ts=1011.0, lock_checker=lambda: False)["status"] == "EGRESS_ALLOWED"

        # Live lock flips while the gate is processing (entry False -> final recheck True).
        calls = {"n": 0}

        def flip_lock():
            calls["n"] += 1
            return calls["n"] >= 2

        assert gate.prepare(session, res, now_ts=1011.0, lock_checker=flip_lock)["reason"] == "WORKSTATION_LOCKED"
        assert calls["n"] == 2

        # Session-level live checker is honored as well.
        locked_session = _base_session(selected_window_title="메모", lock_checker=lambda: True)
        assert gate.prepare(locked_session, res, now_ts=1011.0)["reason"] == "WORKSTATION_LOCKED"

        # Fail-closed: no live lock signal AND no unlocked-observation evidence for this session.
        unobserved = _base_session(selected_window_title="메모")
        assert gate.prepare(unobserved, res, now_ts=1011.0)["reason"] == "WORKSTATION_LOCKED"

        # Backward-compatible normal path: the same session observed unlocked via compare -> allowed.
        assert gate.prepare(session, res, now_ts=1011.0)["status"] == "EGRESS_ALLOWED"



    def test_session_immutability_revocation_and_ttl_and_no_raw_image_retention(self):
        session = _base_session(selected_window_title="창")
        snap = SyntheticWindowSnapshot("win-notepad-1", "창")
        assert compare_synthetic_snapshots(session, snap, snap, now_ts=1010.0)["status"] == "OK"

        session.revoke("철회")
        assert session.revoked is True and session.revocation_reason == "철회"
        assert isinstance(session.revoked_at_ts, float)

        # dataclasses.replace() cannot drop the revocation cell or rewrite any session field.
        # 3.13 raises TypeError where 3.11/3.12 raise ValueError. The message check keeps this
        # strict: the call must be refused because the field is protected, not for another reason.
        replace_errors = (ValueError, TypeError)
        with self.assertRaisesRegex(replace_errors, "init=False"):
            dataclasses.replace(session, _revocation={})
        with self.assertRaisesRegex(replace_errors, "init=False"):
            dataclasses.replace(session, _revocation={"revoked": False})
        with self.assertRaisesRegex(replace_errors, "init=False"):
            dataclasses.replace(session, consent_granted=True)
        with self.assertRaisesRegex(replace_errors, "init=False"):
            dataclasses.replace(session, ttl_sec=1800)
        with self.assertRaises(TypeError):
            dataclasses.replace(session)
        with self.assertRaises(TypeError):
            ObservationSession(
                session_id="forged",
                selected_window_id="win-notepad-1",
                consent_granted=True,
                indicator_visible=True,
                created_at_ts=1000.0,
                stop_active=False,
                selected_window_title="창",
                _revocation={},  # type: ignore[call-arg]
            )

        # Frozen fields and the internal revocation cell cannot be tampered with.
        with self.assertRaises(dataclasses.FrozenInstanceError):
            session.ttl_sec = 9999  # type: ignore[misc]
        with self.assertRaises(dataclasses.FrozenInstanceError):
            session._revocation = {}  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            session._revocation._revoked = False  # type: ignore[attr-defined]
        with self.assertRaises(AttributeError):
            session._revocation.revoked = False  # type: ignore[attr-defined]
        with self.assertRaises(TypeError):
            session._revocation["revoked"] = False  # type: ignore[index]
        assert session.revoked is True
        # Even reflection-level replacement of the internal cell fails closed (session nonce mismatch).
        object.__setattr__(session, "_revocation", observer_poc._RevocationState())
        assert session.revoked is True and session.revocation_reason is None
        assert compare_synthetic_snapshots(session, snap, snap, now_ts=1010.0)["reason"] == "CONSENT_REVOKED"
        object.__setattr__(session, "_revocation", {})
        assert session.revoked is True
        assert compare_synthetic_snapshots(session, snap, snap, now_ts=1010.0)["reason"] == "CONSENT_REVOKED"

        # An expired session cannot be extended in place via replace().
        expiring = _base_session(selected_window_title="창", ttl_sec=60)
        assert compare_synthetic_snapshots(expiring, snap, snap, now_ts=1060.0)["reason"] == "SESSION_EXPIRED"
        with self.assertRaisesRegex((ValueError, TypeError), "init=False"):
            dataclasses.replace(expiring, ttl_sec=1800)
        with self.assertRaisesRegex((ValueError, TypeError), "init=False"):
            dataclasses.replace(expiring, created_at_ts=1059.0)
        assert compare_synthetic_snapshots(expiring, snap, snap, now_ts=1060.0)["reason"] == "SESSION_EXPIRED"

        # Original image bytes are never retained on snapshots (constructor-only legacy arg).
        snap_img = SyntheticWindowSnapshot("win-notepad-1", "창", local_image_bytes=b"RAW_IMAGE_BYTES_JSON")
        assert not hasattr(snap_img, "local_image_bytes")
        assert "local_image_bytes" not in [f.name for f in dataclasses.fields(snap_img)]
        assert "RAW_IMAGE_BYTES_JSON" not in repr(snap_img)
        res_img = compare_synthetic_snapshots(_base_session(selected_window_title="창"), snap_img, snap_img, now_ts=1010.0)
        assert res_img["status"] == "OK" and "RAW_IMAGE_BYTES_JSON" not in str(res_img)
        # Observation evidence stores digests only.
        obs_repr = repr(expiring._observation)
        assert "한글" not in obs_repr and "win-notepad" not in obs_repr



    def test_revoke_and_stop_race_during_compare_and_gate(self):
        snap = SyntheticWindowSnapshot("win-notepad-1", "창")
        holder: dict[str, ObservationSession] = {}

        def revoke_then_false() -> bool:
            holder["s"].revoke("관찰 중 철회")
            return False

        race_session = _base_session(selected_window_title="창", stop_checker=revoke_then_false)
        holder["s"] = race_session
        res_race = compare_synthetic_snapshots(race_session, snap, snap, now_ts=1010.0)
        assert res_race["status"] == "BLOCKED" and res_race["reason"] == "CONSENT_REVOKED"

        # Revocation triggered mid-compare (after validation) is caught by the pre-return recheck.
        class RevokeOnAccessSnapshot(SyntheticWindowSnapshot):
            def __getattribute__(self, name: str):
                if name == "ocr_lines":
                    holder["s2"].revoke("본문 처리 중 철회")
                return object.__getattribute__(self, name)

        session_mid = _base_session(selected_window_title="창")
        holder["s2"] = session_mid
        before_mid = SyntheticWindowSnapshot("win-notepad-1", "창")
        after_mid = RevokeOnAccessSnapshot("win-notepad-1", "창", ocr_lines=["추가"])
        res_mid = compare_synthetic_snapshots(session_mid, before_mid, after_mid, now_ts=1010.0)
        assert res_mid["status"] == "BLOCKED" and res_mid["reason"] == "CONSENT_REVOKED"

        # Gate: payload read triggers revoke during contract processing -> final recheck blocks.
        session_gate, res_gate = _sample_observation()
        plain = _to_plain(res_gate)

        class RevokeOnPayloadRead(dict):
            def get(self, key, default=None):
                if key == "window_id":
                    session_gate.revoke("전송 직전 철회")
                return super().get(key, default)

        gate = EgressGate()
        decision_revoked = gate.prepare(session_gate, RevokeOnPayloadRead(plain), now_ts=1011.0, is_locked=False)
        assert decision_revoked["status"] == "BLOCKED" and decision_revoked["reason"] == "CONSENT_REVOKED"
        assert gate.allowed_count == 0

        # Gate: STOP flips active after the entry validation -> final recheck blocks with STOP_ACTIVE.
        stop_calls = {"n": 0}

        def stop_after_first() -> bool:
            stop_calls["n"] += 1
            return stop_calls["n"] >= 2

        stop_session = _base_session(selected_window_title="메모", stop_checker=stop_after_first)
        decision_stop = gate.prepare(stop_session, res_gate, now_ts=1011.0, is_locked=False)
        assert decision_stop["status"] == "BLOCKED" and decision_stop["reason"] == "STOP_ACTIVE"
        assert gate.allowed_count == 0



    def test_single_egress_chokepoint_seal_and_delivery(self):
        session = _base_session(selected_window_title="메모")
        before = SyntheticWindowSnapshot("win-notepad-1", "메모", elements=[SyntheticUIElement("e1", "내용", "Edit", "")])
        after = SyntheticWindowSnapshot(
            "win-notepad-1",
            "메모",
            elements=[SyntheticUIElement("e1", "내용", "Edit", "새 값")],
            ocr_lines=["추가 줄"],
        )

        # Direct compare output is not deliverable: no gate seal exists yet.
        raw_summary = compare_synthetic_snapshots(session, before, after, now_ts=1010.0)
        assert raw_summary["status"] == "OK" and "egress_seal" not in raw_summary
        no_delivery: list[bytes] = []
        assert deliver_egress_payload(session, raw_summary, no_delivery.append, now_ts=1011.0)["reason"] == "EGRESS_NOT_ALLOWED"
        assert no_delivery == []

        # Single compare->egress chokepoint returns a sealed EGRESS_ALLOWED decision.
        gate = EgressGate()
        decision = observe_and_prepare_egress(session, before, after, now_ts=1010.0, gate=gate, is_locked=False)
        assert decision["status"] == "EGRESS_ALLOWED" and decision["allowed"] is True
        seal = decision["egress_seal"]
        assert isinstance(seal, str) and len(seal) == 64
        expected_bytes = _safe_json_bytes(_to_plain(decision["payload"]))
        assert decision["payload_bytes"] == len(expected_bytes)
        assert decision["payload_sha256"] == hashlib.sha256(expected_bytes).hexdigest()
        assert gate.allowed_count == 1

        delivered: list[bytes] = []
        result = deliver_egress_payload(session, decision, delivered.append, now_ts=1011.0, is_locked=False)
        assert result["status"] == "DELIVERED" and result["delivered"] is True
        assert result["delivered_bytes"] == len(expected_bytes)
        assert delivered == [expected_bytes]
        assert result["cost_krw"] == 0 and result["image_bytes"] is None and result["external_image_sent"] is False
        assert isinstance(result, MappingProxyType)

        # Forged / tampered / unsealed decisions never reach the sink.
        forged_calls: list[bytes] = []
        fake_unsealed = _to_plain(decision)
        fake_unsealed.pop("egress_seal")
        assert deliver_egress_payload(session, fake_unsealed, forged_calls.append, now_ts=1011.0)["reason"] == "INVALID_EGRESS_SEAL"
        fake_zero = _to_plain(decision)
        fake_zero["egress_seal"] = "0" * 64
        assert deliver_egress_payload(session, fake_zero, forged_calls.append, now_ts=1011.0)["reason"] == "INVALID_EGRESS_SEAL"
        fake_tampered = _to_plain(decision)
        fake_tampered["payload"] = _to_plain(fake_tampered["payload"])
        fake_tampered["payload"]["added_ocr_lines"] = ["변조 줄"]
        assert deliver_egress_payload(session, fake_tampered, forged_calls.append, now_ts=1011.0)["reason"] == "INVALID_EGRESS_SEAL"
        fake_nonascii = _to_plain(decision)
        fake_nonascii["egress_seal"] = "가" * 64
        assert deliver_egress_payload(session, fake_nonascii, forged_calls.append, now_ts=1011.0)["reason"] == "INVALID_EGRESS_SEAL"
        assert deliver_egress_payload(session, None, forged_calls.append, now_ts=1011.0)["reason"] == "INVALID_INPUT"  # type: ignore[arg-type]
        assert deliver_egress_payload(session, decision, None, now_ts=1011.0)["reason"] == "INVALID_INPUT"  # type: ignore[arg-type]
        assert forged_calls == []

        # A validly sealed decision for another window cannot be replayed with this session.
        other = _base_session(session_id="sess-other", selected_window_id="win-other-9", selected_window_title="다른 창")
        other_before = SyntheticWindowSnapshot("win-other-9", "다른 창")
        other_after = SyntheticWindowSnapshot("win-other-9", "다른 창", ocr_lines=["다른 줄"])
        other_decision = observe_and_prepare_egress(other, other_before, other_after, now_ts=1010.0, is_locked=False)
        assert other_decision["status"] == "EGRESS_ALLOWED"
        replay_calls: list[bytes] = []
        replay = deliver_egress_payload(session, other_decision, replay_calls.append, now_ts=1011.0, is_locked=False)
        # The seal is bound to the issuing session instance, so a cross-session decision fails
        # seal verification before any window comparison.
        assert replay["status"] == "BLOCKED" and replay["reason"] == "INVALID_EGRESS_SEAL"
        assert replay_calls == []

        # Revoke / lock / expiry after the gate decision blocks delivery without calling the sink.
        s2 = _base_session(selected_window_title="메모")
        d2 = observe_and_prepare_egress(s2, before, after, now_ts=1010.0, is_locked=False)
        assert d2["status"] == "EGRESS_ALLOWED"
        s2.revoke("배달 직전 철회")
        calls2: list[bytes] = []
        assert deliver_egress_payload(s2, d2, calls2.append, now_ts=1011.0, is_locked=False)["reason"] == "CONSENT_REVOKED"
        assert calls2 == []

        s3 = _base_session(selected_window_title="메모")
        d3 = observe_and_prepare_egress(s3, before, after, now_ts=1010.0, is_locked=False)
        calls3: list[bytes] = []
        assert deliver_egress_payload(s3, d3, calls3.append, now_ts=1011.0, is_locked=True)["reason"] == "WORKSTATION_LOCKED"
        assert deliver_egress_payload(s3, d3, calls3.append, now_ts=1011.0, lock_checker=lambda: True)["reason"] == "WORKSTATION_LOCKED"
        assert deliver_egress_payload(s3, d3, calls3.append, now_ts=1300.0, is_locked=False)["reason"] == "SESSION_EXPIRED"
        assert calls3 == []

        # A blocked observation never yields a deliverable decision.
        blocked = observe_and_prepare_egress(
            _base_session(selected_window_title="메모", stop_active=True), before, after, now_ts=1010.0
        )
        assert blocked["status"] == "BLOCKED" and blocked["reason"] == "STOP_ACTIVE"



    def test_output_contract_digest_field_types(self):
        valid = {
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
            for bad in (123, None, [], "abc", "Z" * 64, "0" * 63, "가" * 64):
                payload = dict(valid)
                payload[key] = bad
                assert _enforce_output_contract(payload)["reason"] == "INVALID_OUTPUT_SCHEMA", (key, bad)
            payload = dict(valid)
            payload[key] = "0" * 64
            assert _enforce_output_contract(payload).get("status") != "BLOCKED", key



    def test_egress_session_binding_payload_session_id_strict_check(self):
        session = _base_session(selected_window_title="메모")
        before = SyntheticWindowSnapshot("win-notepad-1", "메모")
        after = SyntheticWindowSnapshot("win-notepad-1", "메모", ocr_lines=["추가"])
        res = compare_synthetic_snapshots(session, before, after, now_ts=1010.0)
        assert res["status"] == "OK" and res["session_id"] == "sess-001"
        gate = EgressGate()
        assert gate.prepare(session, res, now_ts=1011.0, is_locked=False)["status"] == "EGRESS_ALLOWED"

        def blocked(payload, reason="SESSION_MISMATCH"):
            decision = gate.prepare(session, payload, now_ts=1011.0, is_locked=False)
            assert decision["status"] == "BLOCKED" and decision["reason"] == reason, decision["reason"]
            return decision

        plain = _to_plain(res)
        plain["session_id"] = "sess-other"
        blocked(plain)
        plain = _to_plain(res)
        plain.pop("session_id")
        blocked(plain)
        plain = _to_plain(res)
        plain["session_id"] = None
        blocked(plain)
        plain = _to_plain(res)
        plain["session_id"] = res["session_id"] + " "
        blocked(plain)
        plain = _to_plain(res)
        plain["session_id"] = 123
        blocked(plain)

        # Blank/whitespace session_id never passes the gate even with its own summary.
        blank_sid = _base_session(session_id="   ", selected_window_title="메모")
        blank_res = compare_synthetic_snapshots(blank_sid, before, after, now_ts=1010.0)
        d_blank = EgressGate().prepare(blank_sid, blank_res, now_ts=1011.0, is_locked=False)
        assert d_blank["status"] == "BLOCKED" and d_blank["reason"] == "SESSION_MISMATCH"

        # Non-ASCII session ids compare byte-wise (no Unicode compare_digest TypeError) and bind.
        korean_sid = _base_session(session_id="세션-가", selected_window_title="메모")
        k_res = compare_synthetic_snapshots(korean_sid, before, after, now_ts=1010.0)
        assert k_res["status"] == "OK" and k_res["session_id"] == "세션-가"
        assert EgressGate().prepare(korean_sid, k_res, now_ts=1011.0, is_locked=False)["status"] == "EGRESS_ALLOWED"
        k_other = _to_plain(k_res)
        k_other["session_id"] = "세션-나"
        assert EgressGate().prepare(korean_sid, k_other, now_ts=1011.0, is_locked=False)["reason"] == "SESSION_MISMATCH"



    def test_observe_and_prepare_egress_rejects_session_id_mismatch(self):
        session = _base_session(selected_window_title="메모")
        before = SyntheticWindowSnapshot("win-notepad-1", "메모")
        after = SyntheticWindowSnapshot("win-notepad-1", "메모", ocr_lines=["추가"])
        real_compare = observer_poc.compare_synthetic_snapshots

        def forged_compare(s, b, a, now_ts=None):
            out = _to_plain(real_compare(s, b, a, now_ts=now_ts))
            out["session_id"] = "sess-forged"
            return out

        with mock.patch.object(observer_poc, "compare_synthetic_snapshots", forged_compare):
            decision = observer_poc.observe_and_prepare_egress(session, before, after, now_ts=1010.0, is_locked=False)
            assert decision["status"] == "BLOCKED" and decision["reason"] == "SESSION_MISMATCH"



    def test_egress_seal_session_instance_binding_and_one_time_consumption(self):
        session = _base_session(selected_window_title="메모")
        before = SyntheticWindowSnapshot("win-notepad-1", "메모")
        after = SyntheticWindowSnapshot("win-notepad-1", "메모", ocr_lines=["추가 줄"])
        decision = observe_and_prepare_egress(session, before, after, now_ts=1010.0, is_locked=False)
        assert decision["status"] == "EGRESS_ALLOWED"
        assert decision["egress_seq"] == 1
        seal = decision["egress_seal"]

        # Fresh session B with identical parameters/session_id (0 observations) cannot use A's decision.
        session_b = _base_session(selected_window_title="메모")
        calls_b: list[bytes] = []
        db = deliver_egress_payload(session_b, decision, calls_b.append, now_ts=1011.0, is_locked=False)
        assert db["status"] == "BLOCKED" and db["reason"] == "INVALID_EGRESS_SEAL"
        assert calls_b == []

        # Even if B observes the same window first, A's decision stays bound to A's instance nonce.
        assert compare_synthetic_snapshots(session_b, before, after, now_ts=1010.0)["status"] == "OK"
        db2 = deliver_egress_payload(session_b, decision, calls_b.append, now_ts=1011.0, is_locked=False)
        assert db2["status"] == "BLOCKED" and db2["reason"] == "INVALID_EGRESS_SEAL"
        assert calls_b == []

        # Different session_id instance also rejected.
        session_d = _base_session(session_id="sess-002", selected_window_title="메모")
        calls_d: list[bytes] = []
        assert deliver_egress_payload(session_d, decision, calls_d.append, now_ts=1011.0, is_locked=False)["reason"] == "INVALID_EGRESS_SEAL"
        assert calls_d == []

        # New expired session C (same parameters) rejects with INVALID_EGRESS_SEAL, sink 0.
        session_c = _base_session(selected_window_title="메모", ttl_sec=60)
        calls_c: list[bytes] = []
        assert deliver_egress_payload(session_c, decision, calls_c.append, now_ts=1200.0, is_locked=False)["reason"] == "INVALID_EGRESS_SEAL"
        assert calls_c == []

        # First delivery on A succeeds exactly once.
        calls_a: list[bytes] = []
        first = deliver_egress_payload(session, decision, calls_a.append, now_ts=1011.0, is_locked=False)
        assert first["status"] == "DELIVERED" and first["delivered"] is True
        assert len(calls_a) == 1
        assert session.egress_issued_count == 1 and session.egress_consumed_count == 1

        # Replay of the same decision (or a copied mapping with the same seal) is blocked.
        replay = deliver_egress_payload(session, decision, calls_a.append, now_ts=1012.0, is_locked=False)
        assert replay["status"] == "BLOCKED" and replay["reason"] == "EGRESS_REPLAY_BLOCKED"
        copied = _to_plain(decision)
        copied["payload"] = _to_plain(decision["payload"])
        replay2 = deliver_egress_payload(session, copied, calls_a.append, now_ts=1012.0, is_locked=False)
        assert replay2["status"] == "BLOCKED" and replay2["reason"] == "EGRESS_REPLAY_BLOCKED"
        assert len(calls_a) == 1

        # Tampering egress_seq (or dropping it) invalidates the seal.
        tampered_seq = _to_plain(decision)
        tampered_seq["egress_seq"] = 2
        assert deliver_egress_payload(session, tampered_seq, calls_a.append, now_ts=1012.0, is_locked=False)["reason"] == "INVALID_EGRESS_SEAL"
        for bad_seq in (None, True, 0, "1"):
            bad_seq_decision = _to_plain(decision)
            bad_seq_decision["egress_seq"] = bad_seq
            assert deliver_egress_payload(session, bad_seq_decision, calls_a.append, now_ts=1012.0, is_locked=False)["reason"] == "INVALID_EGRESS_SEAL"
        missing_seq = _to_plain(decision)
        missing_seq.pop("egress_seq")
        assert deliver_egress_payload(session, missing_seq, calls_a.append, now_ts=1012.0, is_locked=False)["reason"] == "INVALID_EGRESS_SEAL"
        assert len(calls_a) == 1

        # A fresh gate approval issues a new sequence/seal that is again deliverable once.
        gate = EgressGate()
        res2 = compare_synthetic_snapshots(session, before, after, now_ts=1012.0)
        decision2 = gate.prepare(session, res2, now_ts=1012.0, is_locked=False)
        assert decision2["status"] == "EGRESS_ALLOWED" and decision2["egress_seq"] == 2
        assert decision2["egress_seal"] != seal
        calls2: list[bytes] = []
        assert deliver_egress_payload(session, decision2, calls2.append, now_ts=1013.0, is_locked=False)["status"] == "DELIVERED"
        assert deliver_egress_payload(session, decision2, calls2.append, now_ts=1013.0, is_locked=False)["reason"] == "EGRESS_REPLAY_BLOCKED"
        assert len(calls2) == 1

        # Blocked delivery attempts (lock/revoked/expired) do not consume the seal; it stays deliverable.
        s3 = _base_session(selected_window_title="메모")
        d3 = observe_and_prepare_egress(s3, before, after, now_ts=1010.0, is_locked=False)
        assert d3["status"] == "EGRESS_ALLOWED"
        calls3: list[bytes] = []
        assert deliver_egress_payload(s3, d3, calls3.append, now_ts=1011.0, is_locked=True)["reason"] == "WORKSTATION_LOCKED"
        assert calls3 == []
        assert deliver_egress_payload(s3, d3, calls3.append, now_ts=1011.0, is_locked=False)["status"] == "DELIVERED"
        assert len(calls3) == 1
        assert deliver_egress_payload(s3, d3, calls3.append, now_ts=1012.0, is_locked=False)["reason"] == "EGRESS_REPLAY_BLOCKED"
        assert len(calls3) == 1

        # Egress ledger is read-only and frozen with the session.
        with self.assertRaises(dataclasses.FrozenInstanceError):
            session._egress = observer_poc._EgressState()  # type: ignore[misc]
        with self.assertRaises(AttributeError):
            session._egress._consumed = frozenset()  # type: ignore[attr-defined]
        with self.assertRaises(AttributeError):
            session._egress._issued_seq = 0  # type: ignore[attr-defined]
        with self.assertRaises(AttributeError):
            del session._egress._consumed  # type: ignore[attr-defined]
        # Replacing the ledger cell via reflection fails closed: no issuance/consumption possible.
        object.__setattr__(session, "_egress", observer_poc._EgressState())
        assert session._consume_egress_seal(decision2["egress_seal"]) is False
        assert session._issue_egress_seq() is None
        assert session.egress_issued_count == 0 and session.egress_consumed_count == 0



    def test_gate_lock_signals_are_anded_l06(self):
        title = "메모"
        before = SyntheticWindowSnapshot("win-notepad-1", title)
        after = SyntheticWindowSnapshot("win-notepad-1", title, ocr_lines=["추가"])

        def mk_session(**kwargs):
            return _base_session(selected_window_title=title, **kwargs)

        def raising_checker():
            raise RuntimeError("lock probe failed")

        gate = EgressGate()

        # 1) explicit is_locked=False must NOT override a locked session.lock_checker.
        session_locked = mk_session(lock_checker=lambda: True)
        res = compare_synthetic_snapshots(session_locked, before, after, now_ts=1010.0)
        assert res["status"] == "OK"
        d1 = gate.prepare(session_locked, res, now_ts=1011.0, is_locked=False)
        assert d1["status"] == "BLOCKED" and d1["reason"] == "WORKSTATION_LOCKED"
        d1b = gate.prepare(session_locked, res, now_ts=1011.0, is_locked=False, lock_checker=lambda: False)
        assert d1b["status"] == "BLOCKED" and d1b["reason"] == "WORKSTATION_LOCKED"

        # 2) explicit is_locked=False must NOT override a locked explicit lock_checker.
        session = mk_session()
        res2 = compare_synthetic_snapshots(session, before, after, now_ts=1010.0)
        assert gate.prepare(session, res2, now_ts=1011.0, is_locked=False, lock_checker=lambda: True)["reason"] == "WORKSTATION_LOCKED"

        # 3) non-bool / raising / non-callable session checker blocks even with is_locked=False.
        for bad_checker in (lambda: 1, lambda: "false", lambda: None, raising_checker, True, "checker"):
            s_bad = mk_session(lock_checker=bad_checker)
            r_bad = compare_synthetic_snapshots(s_bad, before, after, now_ts=1010.0)
            assert r_bad["status"] == "OK"
            d_bad = gate.prepare(s_bad, r_bad, now_ts=1011.0, is_locked=False)
            assert d_bad["status"] == "BLOCKED" and d_bad["reason"] == "WORKSTATION_LOCKED", bad_checker

        # 4) All supplied signals must be strictly False to allow (AND).
        s_ok = mk_session(lock_checker=lambda: False)
        r_ok = compare_synthetic_snapshots(s_ok, before, after, now_ts=1010.0)
        assert gate.prepare(s_ok, r_ok, now_ts=1011.0, is_locked=False, lock_checker=lambda: False)["status"] == "EGRESS_ALLOWED"
        assert gate.prepare(_base_session(selected_window_title=title), res2, now_ts=1011.0, is_locked=False)["status"] == "EGRESS_ALLOWED"
        # explicit lock_checker False + session checker False + is_locked False all together -> allowed
        assert gate.prepare(s_ok, r_ok, now_ts=1011.0, is_locked=False, lock_checker=lambda: False)["status"] == "EGRESS_ALLOWED"

        # 5) A checker flipping locked after prepare blocks delivery even with is_locked=False.
        state = {"locked": False}
        s_del = mk_session(lock_checker=lambda: state["locked"])
        r_del = compare_synthetic_snapshots(s_del, before, after, now_ts=1010.0)
        dec = gate.prepare(s_del, r_del, now_ts=1011.0, is_locked=False)
        assert dec["status"] == "EGRESS_ALLOWED"
        state["locked"] = True
        calls: list[bytes] = []
        d_locked = deliver_egress_payload(s_del, dec, calls.append, now_ts=1012.0, is_locked=False)
        assert d_locked["status"] == "BLOCKED" and d_locked["reason"] == "WORKSTATION_LOCKED"
        state["locked"] = False
        d_explicit = deliver_egress_payload(s_del, dec, calls.append, now_ts=1012.0, is_locked=False, lock_checker=lambda: True)
        assert d_explicit["status"] == "BLOCKED" and d_explicit["reason"] == "WORKSTATION_LOCKED"
        assert calls == []
        # Once unlocked, the still-unconsumed decision can be delivered.
        assert deliver_egress_payload(s_del, dec, calls.append, now_ts=1012.0, is_locked=False)["status"] == "DELIVERED"
        assert len(calls) == 1



    def test_selected_window_title_control_and_format_only_rejected(self):
        gate = EgressGate()
        bad_titles = ["\x00\x01\x02", "\u200b\u200d\ufeff", "\u00ad\u2060", "\u3000\u200b \t\n", "\u202e\u200e", " \u200b\u3000"]
        for title in bad_titles:
            snap = SyntheticWindowSnapshot("win-notepad-1", title)
            session = _base_session(selected_window_title=title)
            res = compare_synthetic_snapshots(session, snap, snap, now_ts=1010.0)
            assert res["status"] == "BLOCKED" and res["reason"] == "INVALID_WINDOW_TITLE", repr(title)
            ok, reason = session.validate("win-notepad-1", now_ts=1010.0)
            assert ok is False and reason == "INVALID_WINDOW_TITLE", repr(title)
            assert gate.prepare(session, {}, now_ts=1010.0)["reason"] == "INVALID_WINDOW_TITLE", repr(title)
            assert observe_and_prepare_egress(session, snap, snap, now_ts=1010.0)["reason"] == "INVALID_WINDOW_TITLE", repr(title)

        # A title with visible content plus zero-width/control chars is still valid at observe-time
        # (raw codepoint equality is still required by binding).
        visible = "메\u200b모\x00"
        v_snap = SyntheticWindowSnapshot("win-notepad-1", visible)
        v_session = _base_session(selected_window_title=visible)
        v_res = compare_synthetic_snapshots(v_session, v_snap, v_snap, now_ts=1010.0)
        assert v_res["status"] == "OK"
        assert gate.prepare(v_session, v_res, now_ts=1011.0, is_locked=False)["status"] == "EGRESS_ALLOWED"



    def test_deliver_egress_uses_hmac_compare_digest_for_digest_checks(self):
        session = _base_session(selected_window_title="메모")
        before = SyntheticWindowSnapshot("win-notepad-1", "메모")
        after = SyntheticWindowSnapshot("win-notepad-1", "메모", ocr_lines=["추가"])
        decision = observe_and_prepare_egress(session, before, after, now_ts=1010.0, is_locked=False)
        assert decision["status"] == "EGRESS_ALLOWED"

        calls = {"n": 0}
        real_cmp = observer_poc.hmac.compare_digest

        def counting_cmp(left, right):
            calls["n"] += 1
            return real_cmp(left, right)

        with mock.patch.object(observer_poc.hmac, "compare_digest", counting_cmp):
            delivered: list[bytes] = []
            out = deliver_egress_payload(session, decision, delivered.append, now_ts=1011.0, is_locked=False)
            assert out["status"] == "DELIVERED" and len(delivered) == 1
            # seal + payload_sha256 + session_id + window_id_sha256 + window_title_sha256
            assert calls["n"] >= 5

            res2 = compare_synthetic_snapshots(session, before, after, now_ts=1010.0)
            d2 = EgressGate().prepare(session, res2, now_ts=1012.0, is_locked=False)
            assert d2["status"] == "EGRESS_ALLOWED"
            bad_sha = _to_plain(d2)
            bad_sha["payload_sha256"] = "0" * 64
            assert deliver_egress_payload(session, bad_sha, delivered.append, now_ts=1013.0, is_locked=False)["reason"] == "INVALID_EGRESS_SEAL"
            missing_sha = _to_plain(d2)
            missing_sha.pop("payload_sha256")
            assert deliver_egress_payload(session, missing_sha, delivered.append, now_ts=1013.0, is_locked=False)["reason"] == "INVALID_EGRESS_SEAL"
            bad_bytes = _to_plain(d2)
            bad_bytes["payload_bytes"] = True
            assert deliver_egress_payload(session, bad_bytes, delivered.append, now_ts=1013.0, is_locked=False)["reason"] == "INVALID_EGRESS_SEAL"
            assert len(delivered) == 1


if __name__ == "__main__":
    unittest.main()
