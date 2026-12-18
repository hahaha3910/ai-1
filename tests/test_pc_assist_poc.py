from lab.pc_assist.observer_poc import (
    ObservationSession,
    SyntheticUIElement,
    SyntheticWindowSnapshot,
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
    after = SyntheticWindowSnapshot(
        window_id="win-notepad-1",
        window_title="신청 폼",
        elements=[
            SyntheticUIElement("e1", "이름", "Edit", "홍길동 010-1234-5678 test@example.com"),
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

    # Password field is redacted; phone/email/OTP are masked
    e1_change = [c for c in res["changed_elements"] if c["element_id"] == "e1"][0]
    assert "010-1234-5678" not in e1_change["after"]
    assert "test@example.com" not in e1_change["after"]
    assert "[REDACTED:PHONE]" in e1_change["after"]
    assert "[REDACTED:EMAIL]" in e1_change["after"]

    assert all("newSecret999!" not in str(c) for c in res["changed_elements"])
    assert any("[REDACTED:OTP]" in line and "530105" not in line for line in res["added_ocr_lines"])


def test_blocked_when_stop_active():
    session = _base_session(stop_active=True)
    snap = SyntheticWindowSnapshot("win-notepad-1", "창")
    res = compare_synthetic_snapshots(session, snap, snap, now_ts=1010.0)
    assert res["status"] == "BLOCKED"
    assert res["reason"] == "STOP_ACTIVE"


def test_blocked_without_consent_or_indicator():
    snap = SyntheticWindowSnapshot("win-notepad-1", "창")
    res1 = compare_synthetic_snapshots(_base_session(consent_granted=False), snap, snap, now_ts=1010.0)
    assert res1["status"] == "BLOCKED" and res1["reason"] == "CONSENT_REQUIRED"

    res2 = compare_synthetic_snapshots(_base_session(indicator_visible=False), snap, snap, now_ts=1010.0)
    assert res2["status"] == "BLOCKED" and res2["reason"] == "INDICATOR_REQUIRED"


def test_blocked_when_session_expired():
    snap = SyntheticWindowSnapshot("win-notepad-1", "창")
    res = compare_synthetic_snapshots(_base_session(ttl_sec=60), snap, snap, now_ts=1061.0)
    assert res["status"] == "BLOCKED"
    assert res["reason"] == "SESSION_EXPIRED"


def test_blocked_when_unselected_window():
    snap = SyntheticWindowSnapshot("win-other-bank", "은행 창")
    res = compare_synthetic_snapshots(_base_session(), snap, snap, now_ts=1010.0)
    assert res["status"] == "BLOCKED"
    assert res["reason"] == "UNSELECTED_WINDOW"


def test_mask_rrn_card_and_tokens():
    raw = "주민 040325-3123456 카드 1234-5678-9012-3456 토큰 ghp_abcdefghij123456"
    masked = mask_sensitive_text(raw)
    assert "040325-3123456" not in masked
    assert "1234-5678-9012-3456" not in masked
    assert "ghp_abcdefghij123456" not in masked
    assert "[REDACTED:RRN]" in masked
    assert "[REDACTED:CARD]" in masked
    assert "[REDACTED:TOKEN]" in masked
