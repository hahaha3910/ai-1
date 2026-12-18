import math
from pathlib import Path
from types import MappingProxyType

import pytest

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
    is_stop_active,
    mask_sensitive_text,
    prepare_egress_payload,
)


def _base_session(**overrides) -> ObservationSession:
    params = dict(
        session_id="sess-001",
        selected_window_id="win-notepad-1",
        consent_granted=True,
        indicator_visible=True,
        created_at_ts=1000.0,
        ttl_sec=300,
        stop_active=False,
    )
    params.update(overrides)
    return ObservationSession(**params)


def test_observe_and_mask_success():
    session = _base_session()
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


def test_blocked_when_stop_active_and_fail_open_types():
    snap = SyntheticWindowSnapshot("win-notepad-1", "창")
    for bad_stop in (True, 0, None, "", "False"):
        res = compare_synthetic_snapshots(_base_session(stop_active=bad_stop), snap, snap, now_ts=1010.0)  # type: ignore[arg-type]
        assert res["status"] == "BLOCKED"
        assert res["reason"] == "STOP_ACTIVE"


def test_stop_file_and_realtime_recheck(tmp_path: Path):
    stop_file = tmp_path / "STOP"
    stop_file.write_text("STOP", encoding="utf-8")
    snap = SyntheticWindowSnapshot("win-notepad-1", "창")

    res = compare_synthetic_snapshots(_base_session(work_dir=str(tmp_path)), snap, snap, now_ts=1010.0)
    assert res["status"] == "BLOCKED" and res["reason"] == "STOP_ACTIVE"

    # Simulate STOP turning active mid-observation (first check False, second check True)
    calls = {"n": 0}

    def flip_stop() -> bool:
        calls["n"] += 1
        return calls["n"] >= 2

    res2 = compare_synthetic_snapshots(_base_session(stop_checker=flip_stop), snap, snap, now_ts=1010.0)
    assert res2["status"] == "BLOCKED" and res2["reason"] == "STOP_ACTIVE"


def test_blocked_without_consent_or_indicator_strict_bool():
    snap = SyntheticWindowSnapshot("win-notepad-1", "창")
    for bad_val in (False, "False", 1, None):
        res1 = compare_synthetic_snapshots(_base_session(consent_granted=bad_val), snap, snap, now_ts=1010.0)  # type: ignore[arg-type]
        assert res1["status"] == "BLOCKED" and res1["reason"] == "CONSENT_REQUIRED"

        res2 = compare_synthetic_snapshots(_base_session(indicator_visible=bad_val), snap, snap, now_ts=1010.0)  # type: ignore[arg-type]
        assert res2["status"] == "BLOCKED" and res2["reason"] == "INDICATOR_REQUIRED"


def test_blocked_ttl_boundaries_and_clock_skew():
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


def test_blocked_when_unselected_or_sensitive_or_changed_window():
    snap_other = SyntheticWindowSnapshot("win-other-bank", "은행 창")
    res = compare_synthetic_snapshots(_base_session(), snap_other, snap_other, now_ts=1010.0)
    assert res["status"] == "BLOCKED" and res["reason"] == "UNSELECTED_WINDOW"

    snap_cert = SyntheticWindowSnapshot("win-notepad-1", "공동인증서 암호 입력")
    res_cert = compare_synthetic_snapshots(_base_session(), snap_cert, snap_cert, now_ts=1010.0)
    assert res_cert["status"] == "BLOCKED" and res_cert["reason"] == "SENSITIVE_WINDOW_BLOCKED"

    snap_b = SyntheticWindowSnapshot("win-notepad-1", "신청 폼")
    snap_a_title = SyntheticWindowSnapshot("win-notepad-1", "다른 창 제목")
    assert compare_synthetic_snapshots(_base_session(), snap_b, snap_a_title, now_ts=1010.0)["reason"] == "WINDOW_STATE_CHANGED"

    snap_unfocused = SyntheticWindowSnapshot("win-notepad-1", "신청 폼", is_focused=False)
    assert compare_synthetic_snapshots(_base_session(), snap_b, snap_unfocused, now_ts=1010.0)["reason"] == "UNFOCUSED_WINDOW"

    snap_overlay = SyntheticWindowSnapshot("win-notepad-1", "신청 폼", has_overlay=True)
    assert compare_synthetic_snapshots(_base_session(), snap_b, snap_overlay, now_ts=1010.0)["reason"] == "OVERLAY_DETECTED"

    # Empty window_id and None input -> BLOCKED (never raise)
    assert compare_synthetic_snapshots(_base_session(selected_window_id=""), snap_b, snap_b, now_ts=1010.0)["reason"] == "INVALID_WINDOW_ID"
    assert compare_synthetic_snapshots(_base_session(), None, snap_b, now_ts=1010.0)["reason"] == "INVALID_INPUT"  # type: ignore[arg-type]


def test_mask_hangul_adjacent_and_extended_patterns():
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


def test_p0_1_plaintext_and_ocr_passwords_and_no_pin_overmasking():
    session = _base_session()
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


def test_p1_particles_english_is_and_no_false_positive_words():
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


def test_p1_p2_financial_windows_env_stop_zerowidth_and_robustness(monkeypatch):
    # P1-2: Financial/certificate windows (including no-space Korean banking)
    for title in ("금융인증서 비밀번호 입력", "국민은행 인터넷뱅킹", "신한은행 이체"):
        snap = SyntheticWindowSnapshot("win-notepad-1", title)
        res = compare_synthetic_snapshots(_base_session(), snap, snap, now_ts=1010.0)
        assert res["status"] == "BLOCKED" and res["reason"] == "SENSITIVE_WINDOW_BLOCKED"

    # P2: PC_ASSIST_STOP unknown non-empty values must fail-closed
    monkeypatch.setenv("PC_ASSIST_STOP", "STOP_NOW")
    snap_ok = SyntheticWindowSnapshot("win-notepad-1", "일반 메모")
    assert compare_synthetic_snapshots(_base_session(), snap_ok, snap_ok, now_ts=1010.0)["reason"] == "STOP_ACTIVE"
    monkeypatch.setenv("PC_ASSIST_STOP", "0")

    # P2: Zero-width / soft-hyphen bypass & 1588 / JSESSIONID / glpat-
    zw_phone = "010\u200b-\u00ad1234-5678"
    assert "1234" not in mask_sensitive_text(zw_phone)
    assert "[REDACTED:PHONE]" in mask_sensitive_text("고객센터 1588-1234")
    assert "ABCXYZ123" not in mask_sensitive_text("Cookie: JSESSIONID=ABCXYZ123; path=/")
    assert "glpat-" not in mask_sensitive_text("glpat-1234567890abcdef")

    # P2: Non-bool has_overlay / is_password / None lists / lone surrogate -> BLOCKED (no crash)
    bad_overlay = SyntheticWindowSnapshot("win-notepad-1", "일반 메모", has_overlay=1)  # type: ignore[arg-type]
    assert compare_synthetic_snapshots(_base_session(), snap_ok, bad_overlay, now_ts=1010.0)["reason"] == "OVERLAY_DETECTED"

    bad_pw_elem = SyntheticWindowSnapshot(
        "win-notepad-1",
        "일반 메모",
        elements=[SyntheticUIElement("e1", "메모", "Edit", "topSecretVal", is_password="true")],  # type: ignore[arg-type]
    )
    res_pw = compare_synthetic_snapshots(_base_session(), snap_ok, bad_pw_elem, now_ts=1010.0)
    assert res_pw["status"] == "OK" and "topSecretVal" not in str(res_pw)

    bad_list = SyntheticWindowSnapshot("win-notepad-1", "일반 메모", elements=None)  # type: ignore[arg-type]
    assert compare_synthetic_snapshots(_base_session(), snap_ok, bad_list, now_ts=1010.0)["reason"] == "INVALID_INPUT"

    surrogate = SyntheticWindowSnapshot("win-notepad-1", "일반 메모", ocr_lines=["bad\ud800text"])
    assert compare_synthetic_snapshots(_base_session(), snap_ok, surrogate, now_ts=1010.0)["reason"] == "INVALID_INPUT"


def test_worst_case_32kb_fit_returns_ok_summary():
    session = _base_session()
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
    res_ascii = compare_synthetic_snapshots(session, before_ascii, after_ascii, now_ts=1010.0)
    assert res_ascii["status"] == "OK"
    assert res_ascii["payload_bytes"] <= MAX_PAYLOAD_BYTES


def test_p2_prefixed_password_security_card_and_contract_defenses():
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


def test_worst_case_payload_capping_guard():
    session = _base_session()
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


def _sample_observation():
    session = _base_session()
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


def test_egress_gate_allows_contract_ok_and_records_metrics():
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
    with pytest.raises(TypeError):
        decision["allowed"] = False  # type: ignore[index]
    with pytest.raises((TypeError, AttributeError)):
        decision["payload"]["changed_elements"].append({})
    with pytest.raises(TypeError):
        decision["payload"]["changed_elements"][0]["after"] = "tampered"
    with pytest.raises(TypeError):
        stats["allowed_count"] = 99  # type: ignore[index]


def test_egress_gate_blocks_stop_consent_revocation_and_expiry():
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


def test_egress_gate_enforces_payload_contract_and_size():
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
    assert_blocked(lambda p: p.update({"window_title": "가" * 20000}), "PAYLOAD_LIMIT_EXCEEDED")

    stats = gate.stats()
    assert stats["allowed_count"] == 0
    assert stats["blocked_count"] == 11
    assert stats["block_reasons"]["COST_POLICY_VIOLATION"] == 3
    assert stats["block_reasons"]["INVALID_OUTPUT_SCHEMA"] == 5
    assert stats["block_reasons"]["PAYLOAD_LIMIT_EXCEEDED"] == 1
    assert stats["measured_count"] == 1
    assert stats["last_attempt_bytes"] > MAX_PAYLOAD_BYTES
    assert stats["max_attempt_bytes"] == stats["last_attempt_bytes"]


def test_consent_revocation_blocks_observation_and_egress_immediately():
    session = _base_session()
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


def test_contract_strict_int_required_keys_and_untrusted_flag():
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


def test_fit_payload_direct_call_missing_keys_and_types_defended():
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


def test_default_work_dir_env_whitespace_and_partial_worker_import(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("PC_ASSIST_STOP", raising=False)
    monkeypatch.setenv("AI_LAB_WORK_DIR", "   ")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert _get_default_work_dir() == str(tmp_path / "AiLabWorker")

    stop_dir = tmp_path / "AiLabWorker"
    stop_dir.mkdir(parents=True, exist_ok=True)
    (stop_dir / "STOP").write_text("STOP", encoding="utf-8")
    assert is_stop_active(False, work_dir=None) is True
    assert is_stop_active(False, work_dir="   ") is True

    # Surrounding whitespace around a real path is stripped
    monkeypatch.setenv("AI_LAB_WORK_DIR", f"  {tmp_path}  ")
    assert _get_default_work_dir() == str(tmp_path)
    monkeypatch.setenv("AI_LAB_WORK_DIR", "   ")

    # Whitespace-only LOCALAPPDATA is ignored (never treated as relative "   /AiLabWorker")
    monkeypatch.setenv("LOCALAPPDATA", "   ")
    assert _get_default_work_dir() == str(Path.home() / ".ai-lab-worker")

    # Partial worker.local_worker import failure still honors a valid LOCALAPPDATA
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(observer_poc, "_worker_default_work_dir", None)
    assert _get_default_work_dir() == str(tmp_path / "AiLabWorker")
    assert is_stop_active(False, work_dir=None) is True


def test_observation_result_immutable_and_no_local_image_bytes():
    session = _base_session()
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

    with pytest.raises(TypeError):
        res["status"] = "HACKED"  # type: ignore[index]
    with pytest.raises((TypeError, AttributeError)):
        res["changed_elements"].append({})
    with pytest.raises(TypeError):
        res["changed_elements"][0]["after"] = "HACKED"
    assert res["changed_elements"][0]["after"] == "변경된 값"

    blocked = compare_synthetic_snapshots(_base_session(stop_active=True), before, after, now_ts=1010.0)
    assert blocked["status"] == "BLOCKED"
    assert isinstance(blocked, MappingProxyType)
    with pytest.raises(TypeError):
        blocked["reason"] = "OK"  # type: ignore[index]
