import math
from pathlib import Path

from lab.pc_assist.observer_poc import (
    MAX_ADDED_OCR_LINES,
    MAX_CHANGED_ELEMENTS,
    MAX_PAYLOAD_BYTES,
    ObservationSession,
    SyntheticUIElement,
    SyntheticWindowSnapshot,
    _enforce_output_contract,
    compare_synthetic_snapshots,
    mask_sensitive_text,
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
    assert _enforce_output_contract({"external_image_sent": False, "image_bytes": None, "cost_krw": 0})["reason"] == "INVALID_INPUT"
    assert (
        _enforce_output_contract(
            {
                "external_image_sent": False,
                "image_bytes": None,
                "cost_krw": False,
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
