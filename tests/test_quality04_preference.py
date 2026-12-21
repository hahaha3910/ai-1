"""QUALITY-04 explicit preference profile tests (synthetic fixtures only).

All records in these tests are fictional fixtures.  No real user preference
data is embedded; phone/email-like strings are assembled at runtime so the
repository secret scan never sees a literal.
"""
from __future__ import annotations

import ast
import contextlib
import copy
import io
import json
import unittest
from pathlib import Path
from unittest import mock

from lab.errors import ConflictError, NotFoundError, ValidationError
from lab.quality04 import SAFETY, evaluation, schema, synthetic
from lab.quality04.cli import main as cli_main
from lab.quality04.profile import PreferenceStateError, PreferenceStore

REPO_ROOT = Path(__file__).resolve().parents[1]
PKG_DIR = REPO_ROOT / "lab" / "quality04"
DOC_PATH = REPO_ROOT / "docs" / "QUALITY_04_PREFERENCE_PROFILE.md"
CHANGELOG_PATH = REPO_ROOT / "CHANGELOG.md"

T0 = "2026-12-21T10:00:00+09:00"
T1 = "2026-12-21T10:05:00+09:00"
T2 = "2026-12-21T10:10:00+09:00"
T3 = "2026-12-21T10:15:00+09:00"
T4 = "2026-12-21T10:20:00+09:00"
T5 = "2026-12-21T10:25:00+09:00"

PROJECT_A = "syn-test-alpha"
PROJECT_B = "syn-test-beta"


def _email() -> str:
    return "demo" + "@" + "example" + ".test"


def _phone() -> str:
    return "010" + "-" + "1234" + "-" + "5678"


def _rrn() -> str:
    return "900101" + "-" + "1234567"


def _url() -> str:
    return "https" + "://" + "example.test/path"


def _mention() -> str:
    return "문의 " + "@" + "someone"


def _long_token() -> str:
    return "A1b2C3d4E5f6" * 4


def _context(**overrides: str) -> dict[str, str]:
    base = {
        "situation": "새 학기 오리엔테이션 안내 화면",
        "subject": "처음 방문한 신입 구성원",
        "usage": "행사장 입구의 세로형 안내 패널",
        "purpose": "첫 방문자가 절차를 바로 이해하도록",
        "application": "안내문 초안의 문장과 배치를 다듬을 때 비교",
    }
    base.update(overrides)
    return base


def _candidates() -> list[dict]:
    return [
        {
            "candidate_id": "cand-one",
            "base_score": 70,
            "attributes": {
                "design_style": ["clean_minimal"],
                "readability": ["bullet_first"],
            },
        },
        {
            "candidate_id": "cand-two",
            "base_score": 72,
            "attributes": {
                "design_style": ["structured_grid"],
                "readability": ["short_sentences"],
            },
        },
    ]


def _run_cli(argv: list[str]) -> tuple[int, dict]:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = cli_main(argv)
    return code, json.loads(buffer.getvalue())


class SchemaCatalogTests(unittest.TestCase):
    def test_domains_cover_task_198_axes(self):
        self.assertEqual(
            [schema.DOMAIN_LABELS[d] for d in schema.DOMAINS],
            ["디자인 스타일", "가독성", "기능 완성도", "영상 연출", "영상 일관성"],
        )

    def test_option_sets_are_unique_and_labeled(self):
        for domain in schema.DOMAINS:
            options = schema.OPTION_SETS[domain]
            self.assertGreaterEqual(len(options), 3)
            keys = [key for key, _ in options]
            self.assertEqual(len(keys), len(set(keys)))
            for key, label in options:
                self.assertRegex(key, r"^[a-z0-9_]+$")
                self.assertTrue(label.strip())
                self.assertEqual(schema.option_label(domain, key), label)

    def test_reason_codes_and_polarities(self):
        codes = [code for code, _ in schema.REASON_CODES]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertIn("other_text", codes)
        self.assertEqual(schema.POLARITIES, ("prefer", "avoid"))
        self.assertEqual(schema.CONFIRMATION_STATES, ("CONFIRMED", "HYPOTHESIS"))
        self.assertEqual(schema.DATA_ORIGINS, ("user_explicit_selection", "synthetic_fixture"))

    def test_input_form_structure(self):
        form = schema.build_input_form(PROJECT_A, task_id="task-one")
        self.assertEqual(form["schema"], schema.FORM_SCHEMA)
        self.assertEqual(form["project_id"], PROJECT_A)
        self.assertEqual(form["task_id"], "task-one")
        self.assertTrue(form["explicit_only"])
        self.assertFalse(form["inference_allowed"])
        self.assertEqual(len(form["sections"]), 5)
        self.assertEqual([s["domain"] for s in form["sections"]], list(schema.DOMAINS))
        for section in form["sections"]:
            self.assertTrue(section["multi_select"])
            self.assertEqual(
                [o["option_id"] for o in section["options"]],
                [key for key, _ in schema.OPTION_SETS[section["domain"]]],
            )
            self.assertEqual(
                [p["polarity"] for p in section["polarity_choices"]], ["prefer", "avoid"]
            )
            self.assertEqual(
                [r["reason_code"] for r in section["reason_code_choices"]],
                [code for code, _ in schema.REASON_CODES],
            )
            self.assertEqual(
                section["reason_text"]["max_chars"], schema.REASON_TEXT_MAX_CHARS
            )
        self.assertTrue(form["confirmation_policy"]["user_confirmed_required"])
        self.assertTrue(form["confirmation_policy"]["apply_requires_project_approval"])
        self.assertEqual(form["confirmation_policy"]["unconfirmed_state"], "HYPOTHESIS")
        self.assertTrue(form["safety"]["stop_locked"])
        self.assertEqual(form["safety"]["cost_krw"], 0)
        self.assertFalse(form["safety"]["network_enabled"])

    def test_input_form_includes_example_request_fields(self):
        form = schema.build_input_form(PROJECT_A)
        example = form["example_request"]
        self.assertEqual(
            [item["media_type"] for item in example["media_types"]],
            ["video", "text", "image", "ui"],
        )
        self.assertEqual(
            [item["label"] for item in example["media_types"]],
            ["영상", "글", "이미지", "UI"],
        )
        self.assertEqual(
            [item["field"] for item in example["required_context_fields"]],
            ["situation", "subject", "usage", "purpose", "application"],
        )
        self.assertEqual(
            [item["label"] for item in example["required_context_fields"]],
            ["상황", "대상", "사용처", "목적", "활용법"],
        )
        self.assertIn("아무거나", example["placeholder_values_rejected"])

    def test_input_form_validates_project_and_task_id(self):
        for bad in ("", "A", "BadUpper", "한글", "a b", "a" * 33, None, 123):
            with self.subTest(project=bad):
                with self.assertRaises(ValidationError):
                    schema.build_input_form(bad)  # type: ignore[arg-type]
        with self.assertRaises(ValidationError):
            schema.build_input_form(PROJECT_A, task_id="Bad Task")

    def test_example_request_accepts_all_media_types(self):
        for media in schema.MEDIA_TYPES:
            with self.subTest(media=media):
                result = schema.build_example_request(
                    media, _context(), project_id=PROJECT_A
                )
                self.assertEqual(result["schema"], schema.EXAMPLE_REQUEST_SCHEMA)
                self.assertEqual(result["media_type"], media)
                self.assertEqual(result["media_label"], schema.MEDIA_TYPE_LABELS[media])
                self.assertTrue(result["concrete"])
                self.assertEqual(result["missing_fields"], [])
                self.assertEqual(result["project_id"], PROJECT_A)
                self.assertEqual(result["cost_krw"], 0)
                self.assertEqual(result["network_calls"], 0)
                self.assertTrue(result["stop_locked"])
                self.assertEqual(result["context_labels"]["purpose"], "목적")

    def test_example_request_requires_each_field(self):
        for name in schema.EXAMPLE_CONTEXT_FIELD_NAMES:
            with self.subTest(field=name):
                context = _context()
                del context[name]
                with self.assertRaises(ValidationError) as caught:
                    schema.build_example_request("video", context)
                self.assertIn("EXAMPLE_FIELD_MISSING", str(caught.exception))
        with self.assertRaises(ValidationError):
            schema.build_example_request("video", _context(situation=None))  # type: ignore[arg-type]
        with self.assertRaises(ValidationError):
            schema.build_example_request("text", "not-a-mapping")  # type: ignore[arg-type]

    def test_example_request_rejects_placeholders(self):
        for value in ("", "-", "없음", "아무거나", "적당히", "기타", "미정", "TBD", "  "):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    schema.build_example_request("ui", _context(purpose=value))

    def test_example_request_rejects_short_and_long_values(self):
        with self.assertRaises(ValidationError):
            schema.build_example_request("image", _context(subject="가"))
        with self.assertRaises(ValidationError):
            schema.build_example_request("image", _context(subject="가" * 121))

    def test_example_request_rejects_personal_data(self):
        for value in (_email(), _phone(), _rrn(), _url(), _mention(), _long_token()):
            with self.subTest(value=value[:12]):
                with self.assertRaises(ValidationError) as caught:
                    schema.build_example_request("video", _context(usage=value))
                self.assertIn("PERSONAL_DATA_BLOCKED", str(caught.exception))

    def test_example_request_rejects_unknown_media_and_field(self):
        with self.assertRaises(ValidationError):
            schema.build_example_request("podcast", _context())
        with self.assertRaises(ValidationError):
            schema.build_example_request("video", _context(extra="추가 필드"))

    def test_example_request_missing_helper(self):
        self.assertEqual(schema.example_request_missing("video", _context()), [])
        broken = _context(subject="")
        broken.pop("usage")
        self.assertEqual(
            schema.example_request_missing("video", broken), ["subject", "usage"]
        )
        with self.assertRaises(ValidationError):
            schema.example_request_missing("bad", _context())

    def test_example_request_normalizes_whitespace(self):
        result = schema.build_example_request(
            "text", _context(situation="  새학기\n오리엔테이션   안내  ")
        )
        self.assertEqual(result["context"]["situation"], "새학기 오리엔테이션 안내")

    def test_reason_text_validation(self):
        self.assertEqual(schema.validate_reason_text(""), "")
        self.assertEqual(schema.validate_reason_text(None), "")
        self.assertEqual(schema.validate_reason_text("  짧고  분명해서 "), "짧고 분명해서")
        with self.assertRaises(ValidationError):
            schema.validate_reason_text("가" * 121)
        with self.assertRaises(ValidationError):
            schema.validate_reason_text("줄바꿈이\n들어감")
        with self.assertRaises(ValidationError):
            schema.validate_reason_text(_email())
        with self.assertRaises(ValidationError):
            schema.validate_reason_text(123)  # type: ignore[arg-type]

    def test_detect_personal_data_clean_text(self):
        self.assertEqual(schema.detect_personal_data("여백이 넉넉해서 읽기 편해요"), [])
        self.assertEqual(schema.detect_personal_data(""), [])
        self.assertEqual(schema.detect_personal_data(None), [])
        self.assertIn("email", schema.detect_personal_data(_email()))
        self.assertIn("phone", schema.detect_personal_data(_phone()))
        self.assertIn("rrn", schema.detect_personal_data(_rrn()))
        self.assertIn("url", schema.detect_personal_data(_url()))
        self.assertIn("mention", schema.detect_personal_data(_mention()))
        self.assertIn("long_token", schema.detect_personal_data(_long_token()))

    def test_expires_at_validation(self):
        self.assertEqual(schema.validate_expires_at(""), "")
        self.assertEqual(schema.validate_expires_at(None), "")
        self.assertEqual(schema.validate_expires_at(T5), T5)
        with self.assertRaises(ValidationError):
            schema.validate_expires_at("2026-12-21T10:00:00")
        with self.assertRaises(ValidationError):
            schema.validate_expires_at("not-a-date")
        with self.assertRaises(ValidationError):
            schema.validate_expires_at(123)  # type: ignore[arg-type]

    def test_validators_reject_unknown_values(self):
        with self.assertRaises(ValidationError):
            schema.validate_domain("font")
        with self.assertRaises(ValidationError):
            schema.validate_option("design_style", "short_sentences")
        with self.assertRaises(ValidationError):
            schema.validate_polarity("neutral")
        with self.assertRaises(ValidationError):
            schema.validate_reason_code("because")


class RecordSelectionTests(unittest.TestCase):
    def setUp(self):
        self.store = PreferenceStore()

    def _record(self, **overrides):
        kwargs = dict(
            project_id=PROJECT_A,
            domain="design_style",
            option_id="clean_minimal",
            polarity="prefer",
            reason_code="clarity",
            reason_text="여백이 넓어 보기 편해요",
            at=T0,
        )
        kwargs.update(overrides)
        return self.store.record_selection(**kwargs)

    def test_explicit_selection_record_fields(self):
        record = self._record()
        self.assertRegex(record["record_id"], r"^pref-[0-9a-f]{12}$")
        self.assertEqual(record["schema"], schema.RECORD_SCHEMA)
        self.assertEqual(record["project_id"], PROJECT_A)
        self.assertEqual(record["task_id"], "")
        self.assertEqual(record["confirmation"], schema.CONFIRMED)
        self.assertTrue(record["user_confirmed"])
        self.assertEqual(record["confirmed_at"], T0)
        self.assertEqual(record["created_at"], T0)
        self.assertEqual(record["updated_at"], T0)
        self.assertEqual(record["version"], 1)
        self.assertTrue(record["active"])
        self.assertFalse(record["withdrawn"])
        self.assertEqual(record["withdrawn_at"], "")
        self.assertEqual(record["data_origin"], schema.ORIGIN_USER)
        self.assertFalse(record["synthetic"])
        self.assertFalse(record["shared"])
        self.assertEqual(len(record["history"]), 1)
        self.assertEqual(record["history"][0]["action"], "create")
        self.assertEqual(record["history"][0]["version"], 1)
        self.assertEqual(record["history"][0]["snapshot"]["option_id"], "clean_minimal")

    def test_unconfirmed_selection_is_hypothesis(self):
        record = self._record(user_confirmed=False)
        self.assertEqual(record["confirmation"], schema.HYPOTHESIS)
        self.assertEqual(record["confirmed_at"], "")
        self.assertFalse(record["user_confirmed"])
        self.assertEqual(record["history"][0]["snapshot"]["confirmation"], "HYPOTHESIS")

    def test_default_reason_code(self):
        record = self.store.record_selection(
            project_id=PROJECT_A,
            domain="readability",
            option_id="short_sentences",
            polarity="prefer",
            at=T0,
        )
        self.assertEqual(record["reason_code"], "clarity")
        self.assertEqual(record["reason_text"], "")

    def test_record_rejects_bad_enum_values(self):
        bad_calls = [
            {"domain": "font"},
            {"option_id": "short_sentences"},
            {"polarity": "neutral"},
            {"reason_code": "because"},
            {"data_origin": "inferred_from_chat"},
            {"data_origin": None},
            {"user_confirmed": "yes"},
            {"shared": 1},
            {"expires_at": "tomorrow"},
            {"project_id": "Bad Project"},
            {"task_id": "Bad Task"},
            {"record_id": "bad-id"},
        ]
        for override in bad_calls:
            with self.subTest(override=override):
                with self.assertRaises((ValidationError, ConflictError)):
                    self._record(**override)

    def test_record_rejects_personal_data_in_reason_text(self):
        with self.assertRaises(ValidationError):
            self._record(reason_text=_phone())

    def test_record_duplicate_active_blocked(self):
        self._record()
        with self.assertRaises(ConflictError) as caught:
            self._record()
        self.assertIn("DUPLICATE_PREFERENCE", str(caught.exception))
        self.assertEqual(len(self.store.list_records(PROJECT_A)), 1)

    def test_record_opposite_polarity_conflict(self):
        self._record()
        with self.assertRaises(ConflictError) as caught:
            self._record(polarity="avoid")
        self.assertIn("CONFLICTING_POLARITY", str(caught.exception))

    def test_same_option_allowed_in_other_projects_and_tasks(self):
        first = self._record()
        second = self._record(project_id=PROJECT_B)
        third = self._record(task_id="task-one")
        self.assertEqual(len({first["record_id"], second["record_id"], third["record_id"]}), 3)

    def test_record_returns_copy_not_internal(self):
        record = self._record()
        record["option_id"] = "bold_high_contrast"
        record["history"].append({"version": 99})
        stored = self.store.get(record["record_id"], project_id=PROJECT_A)
        self.assertEqual(stored["option_id"], "clean_minimal")
        self.assertEqual(len(stored["history"]), 1)

    def test_record_with_expiry_and_custom_id(self):
        record = self._record(
            record_id="pref-0123456789ab", expires_at=T5, data_origin="synthetic_fixture"
        )
        self.assertEqual(record["record_id"], "pref-0123456789ab")
        self.assertEqual(record["expires_at"], T5)
        self.assertEqual(record["data_origin"], schema.ORIGIN_SYNTHETIC)
        self.assertTrue(record["synthetic"])
        with self.assertRaises(ConflictError):
            self._record(record_id="pref-0123456789ab", option_id="soft_muted")

    def test_record_cap_fails_closed(self):
        with mock.patch.object(schema, "MAX_RECORDS_PER_STORE", 1):
            self._record()
            with self.assertRaises(ConflictError) as caught:
                self._record(option_id="soft_muted")
            self.assertIn("STORE_FULL", str(caught.exception))

    def test_default_clock_is_used_without_at(self):
        store = PreferenceStore(clock=lambda: T2)
        record = store.record_selection(
            project_id=PROJECT_A,
            domain="readability",
            option_id="large_type",
            polarity="prefer",
        )
        self.assertEqual(record["created_at"], T2)
        with self.assertRaises(ValidationError):
            store.record_selection(
                project_id=PROJECT_A,
                domain="readability",
                option_id="plain_terms",
                polarity="prefer",
                at="naive-time",
            )


class HistoryRevisionTests(unittest.TestCase):
    def setUp(self):
        self.store = PreferenceStore()
        self.record = self.store.record_selection(
            project_id=PROJECT_A,
            domain="design_style",
            option_id="clean_minimal",
            polarity="prefer",
            reason_code="clarity",
            at=T0,
        )
        self.rid = self.record["record_id"]

    def test_get_and_history_return_copies(self):
        fetched = self.store.get(self.rid, project_id=PROJECT_A)
        fetched["version"] = 99
        self.assertEqual(self.store.get(self.rid, project_id=PROJECT_A)["version"], 1)
        history = self.store.history(self.rid, project_id=PROJECT_A)
        history.clear()
        self.assertEqual(len(self.store.history(self.rid, project_id=PROJECT_A)), 1)

    def test_confirm_hypothesis_promotes_with_version_bump(self):
        hypothesis = self.store.record_selection(
            project_id=PROJECT_A,
            domain="readability",
            option_id="bullet_first",
            polarity="prefer",
            user_confirmed=False,
            at=T0,
        )
        promoted = self.store.confirm_hypothesis(
            hypothesis["record_id"], project_id=PROJECT_A, at=T1
        )
        self.assertEqual(promoted["confirmation"], schema.CONFIRMED)
        self.assertTrue(promoted["user_confirmed"])
        self.assertEqual(promoted["confirmed_at"], T1)
        self.assertEqual(promoted["version"], 2)
        self.assertEqual(
            [entry["action"] for entry in promoted["history"]], ["create", "confirm"]
        )
        self.assertEqual(promoted["history"][0]["snapshot"]["confirmation"], "HYPOTHESIS")

    def test_confirm_hypothesis_requires_explicit_confirmation(self):
        hypothesis = self.store.record_selection(
            project_id=PROJECT_A,
            domain="readability",
            option_id="bullet_first",
            polarity="prefer",
            user_confirmed=False,
            at=T0,
        )
        with self.assertRaises(ValidationError):
            self.store.confirm_hypothesis(
                hypothesis["record_id"], project_id=PROJECT_A, user_confirmed=False
            )
        with self.assertRaises(PreferenceStateError):
            self.store.confirm_hypothesis(self.rid, project_id=PROJECT_A, at=T1)

    def test_confirm_withdrawn_raises(self):
        hypothesis = self.store.record_selection(
            project_id=PROJECT_A,
            domain="readability",
            option_id="bullet_first",
            polarity="prefer",
            user_confirmed=False,
            at=T0,
        )
        self.store.withdraw(hypothesis["record_id"], project_id=PROJECT_A, at=T1)
        with self.assertRaises(PreferenceStateError):
            self.store.confirm_hypothesis(hypothesis["record_id"], project_id=PROJECT_A)

    def test_revise_keeps_version_history(self):
        revised = self.store.revise(
            self.rid,
            project_id=PROJECT_A,
            changes={"option_id": "soft_muted", "polarity": "avoid", "reason_code": "aesthetics"},
            at=T2,
        )
        self.assertEqual(revised["version"], 2)
        self.assertEqual(revised["option_id"], "soft_muted")
        self.assertEqual(revised["polarity"], "avoid")
        self.assertEqual(revised["reason_code"], "aesthetics")
        self.assertEqual(revised["created_at"], T0)
        self.assertEqual(revised["updated_at"], T2)
        self.assertEqual(len(revised["history"]), 2)
        self.assertEqual(revised["history"][0]["snapshot"]["option_id"], "clean_minimal")
        self.assertEqual(revised["history"][1]["action"], "revise")
        self.assertEqual(revised["history"][1]["version"], 2)
        self.assertEqual(
            revised["history"][1]["changed_fields"],
            ["option_id", "polarity", "reason_code"],
        )

    def test_revise_reason_text_and_expiry(self):
        revised = self.store.revise(
            self.rid,
            project_id=PROJECT_A,
            changes={"reason_text": "차분한 색이 좋아요", "expires_at": T5},
            at=T1,
        )
        self.assertEqual(revised["reason_text"], "차분한 색이 좋아요")
        self.assertEqual(revised["expires_at"], T5)
        self.assertEqual(revised["version"], 2)

    def test_revise_without_confirmation_demotes_to_hypothesis(self):
        revised = self.store.revise(
            self.rid,
            project_id=PROJECT_A,
            changes={"option_id": "soft_muted"},
            at=T1,
            user_confirmed=False,
        )
        self.assertEqual(revised["confirmation"], schema.HYPOTHESIS)
        self.assertEqual(revised["confirmed_at"], "")
        self.assertFalse(revised["user_confirmed"])

    def test_revise_validation_errors(self):
        cases = [
            {},
            {"domain": "readability"},
            {"project_id": PROJECT_B},
            {"option_id": "nonsense"},
            {"polarity": "neutral"},
            {"reason_code": "because"},
            {"reason_text": "가" * 121},
            {"expires_at": "tomorrow"},
            {"task_id": "Bad Task"},
            {"option_id": "clean_minimal"},  # identical value = no change
        ]
        for changes in cases:
            with self.subTest(changes=changes):
                with self.assertRaises(ValidationError):
                    self.store.revise(self.rid, project_id=PROJECT_A, changes=changes, at=T2)
        with self.assertRaises(ValidationError):
            self.store.revise(self.rid, project_id=PROJECT_A, changes="nope", at=T2)  # type: ignore[arg-type]
        with self.assertRaises(ValidationError):
            self.store.revise(
                self.rid, project_id=PROJECT_A, changes={"option_id": "soft_muted"},
                at=T2, user_confirmed="yes",  # type: ignore[arg-type]
            )

    def test_revise_checks_conflicts(self):
        self.store.record_selection(
            project_id=PROJECT_A,
            domain="design_style",
            option_id="soft_muted",
            polarity="prefer",
            at=T0,
        )
        with self.assertRaises(ConflictError):
            self.store.revise(
                self.rid, project_id=PROJECT_A, changes={"option_id": "soft_muted"}, at=T1
            )
        with self.assertRaises(ConflictError):
            self.store.revise(
                self.rid,
                project_id=PROJECT_A,
                changes={"option_id": "soft_muted", "polarity": "avoid"},
                at=T1,
            )

    def test_revise_can_move_task_scope(self):
        revised = self.store.revise(
            self.rid, project_id=PROJECT_A, changes={"task_id": "task-one"}, at=T1
        )
        self.assertEqual(revised["task_id"], "task-one")
        self.assertEqual(revised["version"], 2)

    def test_withdraw_sets_state_and_history(self):
        withdrawn = self.store.withdraw(
            self.rid, project_id=PROJECT_A, at=T3, reason_code="trust"
        )
        self.assertFalse(withdrawn["active"])
        self.assertTrue(withdrawn["withdrawn"])
        self.assertEqual(withdrawn["withdrawn_at"], T3)
        self.assertEqual(withdrawn["updated_at"], T3)
        self.assertEqual(withdrawn["version"], 2)
        self.assertEqual(withdrawn["confirmation"], schema.CONFIRMED)
        last = withdrawn["history"][-1]
        self.assertEqual(last["action"], "withdraw")
        self.assertEqual(last["reason_code"], "trust")
        self.assertEqual(last["snapshot"]["withdrawn"], True)
        self.assertEqual(last["snapshot"]["withdrawn_at"], T3)
        with self.assertRaises(PreferenceStateError):
            self.store.withdraw(self.rid, project_id=PROJECT_A, at=T4)
        with self.assertRaises(PreferenceStateError):
            self.store.revise(
                self.rid, project_id=PROJECT_A, changes={"option_id": "soft_muted"}, at=T4
            )

    def test_withdraw_rejects_bad_reason_code(self):
        with self.assertRaises(ValidationError):
            self.store.withdraw(self.rid, project_id=PROJECT_A, at=T1, reason_code="because")
        self.assertTrue(self.store.get(self.rid, project_id=PROJECT_A)["active"])

    def test_delete_removes_record_and_leaves_content_free_tombstone(self):
        tombstone = self.store.delete(self.rid, project_id=PROJECT_A, at=T4)
        self.assertEqual(
            tombstone,
            {
                "record_id": self.rid,
                "project_id": PROJECT_A,
                "deleted_at": T4,
                "last_version": 1,
                "history_entries": 1,
            },
        )
        with self.assertRaises(NotFoundError):
            self.store.get(self.rid, project_id=PROJECT_A)
        with self.assertRaises(NotFoundError):
            self.store.history(self.rid, project_id=PROJECT_A)
        with self.assertRaises(NotFoundError):
            self.store.delete(self.rid, project_id=PROJECT_A, at=T4)
        self.assertEqual([t["record_id"] for t in self.store.tombstones(PROJECT_A)], [self.rid])
        self.assertEqual(self.store.tombstones(PROJECT_B), [])
        self.assertNotIn("clean_minimal", json.dumps(tombstone))

    def test_invalid_record_id_raises_not_found(self):
        for bad in ("", "nope", "pref-ZZZZZZZZZZZZ", None, 12):
            with self.subTest(bad=bad):
                with self.assertRaises(NotFoundError):
                    self.store.get(bad, project_id=PROJECT_A)  # type: ignore[arg-type]


class ProjectIsolationTests(unittest.TestCase):
    def setUp(self):
        self.store = PreferenceStore()
        self.a = self.store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="clean_minimal",
            polarity="prefer", at=T0,
        )
        self.b = self.store.record_selection(
            project_id=PROJECT_B, domain="design_style", option_id="structured_grid",
            polarity="prefer", at=T0,
        )
        self.store.approve_project(PROJECT_A, at=T1)
        self.store.approve_project(PROJECT_B, at=T1)

    def test_list_records_only_own_project(self):
        ids_a = {r["record_id"] for r in self.store.list_records(PROJECT_A)}
        ids_b = {r["record_id"] for r in self.store.list_records(PROJECT_B)}
        self.assertEqual(ids_a, {self.a["record_id"]})
        self.assertEqual(ids_b, {self.b["record_id"]})
        self.assertTrue(ids_a.isdisjoint(ids_b))

    def test_cross_project_get_history_and_mutation_raise_not_found(self):
        with self.assertRaises(NotFoundError):
            self.store.get(self.a["record_id"], project_id=PROJECT_B)
        with self.assertRaises(NotFoundError):
            self.store.history(self.a["record_id"], project_id=PROJECT_B)
        with self.assertRaises(NotFoundError):
            self.store.revise(
                self.a["record_id"], project_id=PROJECT_B,
                changes={"option_id": "soft_muted"}, at=T2,
            )
        with self.assertRaises(NotFoundError):
            self.store.withdraw(self.a["record_id"], project_id=PROJECT_B, at=T2)
        with self.assertRaises(NotFoundError):
            self.store.delete(self.a["record_id"], project_id=PROJECT_B, at=T2)

    def test_active_for_application_project_scoped(self):
        ctx_a = self.store.active_for_application(PROJECT_A, at=T2)
        ctx_b = self.store.active_for_application(PROJECT_B, at=T2)
        self.assertEqual([i["record_id"] for i in ctx_a["items"]], [self.a["record_id"]])
        self.assertEqual([i["record_id"] for i in ctx_b["items"]], [self.b["record_id"]])
        self.assertEqual(ctx_a["status"], "APPLICABLE")

    def test_task_scope_isolation(self):
        project_level = self.store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="large_type",
            polarity="prefer", at=T0,
        )
        task_a = self.store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="short_sentences",
            polarity="prefer", task_id="task-a", at=T0,
        )
        task_b = self.store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="plain_terms",
            polarity="prefer", task_id="task-b", at=T0,
        )
        ctx_a = self.store.active_for_application(PROJECT_A, task_id="task-a", at=T2)
        ids_a = {i["record_id"] for i in ctx_a["items"]}
        self.assertIn(self.a["record_id"], ids_a)
        self.assertIn(project_level["record_id"], ids_a)
        self.assertIn(task_a["record_id"], ids_a)
        self.assertNotIn(task_b["record_id"], ids_a)
        self.assertTrue(
            any(e["record_id"] == task_b["record_id"] and e["reason"] == "TASK_SCOPE_MISMATCH"
                for e in ctx_a["excluded"])
        )
        ctx_b = self.store.active_for_application(PROJECT_A, task_id="task-b", at=T2)
        ids_b = {i["record_id"] for i in ctx_b["items"]}
        self.assertNotIn(task_a["record_id"], ids_b)
        self.assertIn(task_b["record_id"], ids_b)
        # project-wide application (no task) excludes every task-scoped record
        ctx_none = self.store.active_for_application(PROJECT_A, at=T2)
        ids_none = {i["record_id"] for i in ctx_none["items"]}
        self.assertEqual(ids_none, {self.a["record_id"], project_level["record_id"]})
        # admin listing with task filter = project-level + that task
        listed = {
            r["record_id"]
            for r in self.store.list_records(PROJECT_A, task_id="task-a")
        }
        self.assertNotIn(task_b["record_id"], listed)
        self.assertIn(task_a["record_id"], listed)

    def test_shared_record_excluded_by_default(self):
        shared = self.store.record_selection(
            project_id=PROJECT_A, domain="video_direction", option_id="measured_pacing",
            polarity="prefer", shared=True, at=T0,
        )
        ctx = self.store.active_for_application(PROJECT_A, at=T2)
        self.assertNotIn(shared["record_id"], {i["record_id"] for i in ctx["items"]})
        self.assertTrue(
            any(e["record_id"] == shared["record_id"] and e["reason"] == "SHARED_OPT_IN_REQUIRED"
                for e in ctx["excluded"])
        )
        opted = self.store.active_for_application(PROJECT_A, at=T2, include_shared=True)
        self.assertIn(shared["record_id"], {i["record_id"] for i in opted["items"]})
        listed = {r["record_id"] for r in self.store.list_records(PROJECT_A, include_shared=False)}
        self.assertNotIn(shared["record_id"], listed)

    def test_evaluation_never_uses_other_project_preferences(self):
        self.store.record_selection(
            project_id=PROJECT_B, domain="readability", option_id="bullet_first",
            polarity="prefer", at=T0,
        )
        candidates = _candidates()
        result_a = evaluation.evaluate_candidates(self.store, PROJECT_A, candidates, at=T2)
        result_b = evaluation.evaluate_candidates(self.store, PROJECT_B, candidates, at=T2)
        self.assertEqual(
            {entry["record_id"] for entry in result_a["applied_preferences"]},
            {self.a["record_id"]},
        )
        self.assertTrue(
            all(entry["record_id"] != self.a["record_id"]
                for entry in result_b["applied_preferences"])
        )
        self.assertNotIn(self.a["record_id"], result_b["preference_versions"])

    def test_list_records_filters(self):
        hypothesis = self.store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="bullet_first",
            polarity="prefer", user_confirmed=False, at=T0,
        )
        self.store.withdraw(self.a["record_id"], project_id=PROJECT_A, at=T3)
        self.assertEqual(len(self.store.list_records(PROJECT_A)), 2)
        active_only = self.store.list_records(PROJECT_A, include_inactive=False)
        self.assertEqual([r["record_id"] for r in active_only], [hypothesis["record_id"]])
        confirmed_only = self.store.list_records(
            PROJECT_A, include_inactive=False, include_hypotheses=False
        )
        self.assertEqual([r["record_id"] for r in confirmed_only], [])
        # listings are copies
        listed = self.store.list_records(PROJECT_A)
        listed[0]["option_id"] = "changed"
        self.assertNotEqual(self.store.list_records(PROJECT_A)[0]["option_id"], "changed")


class ApprovalApplicationTests(unittest.TestCase):
    def setUp(self):
        self.store = PreferenceStore()
        self.confirmed = self.store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="clean_minimal",
            polarity="prefer", at=T0,
        )
        self.hypothesis = self.store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="bullet_first",
            polarity="prefer", user_confirmed=False, at=T0,
        )

    def test_application_awaits_approval_by_default(self):
        ctx = self.store.active_for_application(PROJECT_A, at=T1)
        self.assertFalse(ctx["approved"])
        self.assertEqual(ctx["status"], "AWAITING_APPROVAL")
        self.assertEqual(ctx["items"], [])
        self.assertTrue(
            any(e["record_id"] == self.confirmed["record_id"]
                and e["reason"] == "AWAITING_PROJECT_APPROVAL" for e in ctx["excluded"])
        )
        self.assertTrue(
            any(e["record_id"] == self.hypothesis["record_id"]
                and e["reason"] == "HYPOTHESIS_NOT_CONFIRMED" for e in ctx["excluded"])
        )

    def test_approve_project_enables_application(self):
        approval = self.store.approve_project(PROJECT_A, at=T1, note="합성 검토 승인")
        self.assertTrue(approval["approved"])
        self.assertEqual(approval["approved_at"], T1)
        self.assertEqual(approval["note"], "합성 검토 승인")
        ctx = self.store.active_for_application(PROJECT_A, at=T2)
        self.assertTrue(ctx["approved"])
        self.assertEqual(ctx["status"], "APPLICABLE")
        self.assertEqual([i["record_id"] for i in ctx["items"]], [self.confirmed["record_id"]])
        self.assertEqual(ctx["schema"], "quality-04-application-context/1")
        self.assertTrue(ctx["stop_locked"])
        self.assertEqual(ctx["cost_krw"], 0)
        self.assertEqual(ctx["network_calls"], 0)

    def test_revoke_project_approval_blocks_again(self):
        self.store.approve_project(PROJECT_A, at=T1)
        revoked = self.store.revoke_project_approval(PROJECT_A, at=T2, note="보류")
        self.assertFalse(revoked["approved"])
        self.assertEqual(revoked["approved_at"], "")
        ctx = self.store.active_for_application(PROJECT_A, at=T3)
        self.assertEqual(ctx["status"], "AWAITING_APPROVAL")
        self.assertEqual(ctx["items"], [])

    def test_approval_note_blocks_personal_data(self):
        with self.assertRaises(ValidationError):
            self.store.approve_project(PROJECT_A, at=T1, note=_email())
        self.assertFalse(self.store.project_approval(PROJECT_A)["approved"])

    def test_expired_preference_excluded(self):
        expiring = self.store.record_selection(
            project_id=PROJECT_A, domain="video_direction", option_id="fast_cuts",
            polarity="prefer", expires_at=T3, at=T0,
        )
        self.store.approve_project(PROJECT_A, at=T1)
        before = self.store.active_for_application(PROJECT_A, at=T2)
        self.assertIn(expiring["record_id"], {i["record_id"] for i in before["items"]})
        boundary = self.store.active_for_application(PROJECT_A, at=T3)
        self.assertNotIn(expiring["record_id"], {i["record_id"] for i in boundary["items"]})
        self.assertTrue(
            any(e["record_id"] == expiring["record_id"] and e["reason"] == "EXPIRED"
                for e in boundary["excluded"])
        )

    def test_malformed_expiry_is_fail_closed(self):
        self.store.approve_project(PROJECT_A, at=T1)
        payload = json.loads(self.store.to_json())
        payload["records"][0]["expires_at"] = "not-a-date"
        # P2/F-01: from_json re-validates records and rejects a malformed expiry.
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(payload))
        # Defense in depth: the expiry predicate itself stays fail-closed.
        record = self.store.get(self.confirmed["record_id"], project_id=PROJECT_A)
        self.assertTrue(PreferenceStore._is_expired({**record, "expires_at": "not-a-date"}, T2))

    def test_withdrawn_preference_excluded(self):
        self.store.approve_project(PROJECT_A, at=T1)
        self.store.withdraw(self.confirmed["record_id"], project_id=PROJECT_A, at=T2)
        ctx = self.store.active_for_application(PROJECT_A, at=T3)
        self.assertEqual(ctx["status"], "EMPTY")
        self.assertEqual(ctx["items"], [])
        self.assertTrue(
            any(e["record_id"] == self.confirmed["record_id"] and e["reason"] == "WITHDRAWN"
                for e in ctx["excluded"])
        )

    def test_approval_is_project_scoped(self):
        self.store.approve_project(PROJECT_A, at=T1)
        self.assertFalse(self.store.project_approval(PROJECT_B)["approved"])
        other = self.store.record_selection(
            project_id=PROJECT_B, domain="design_style", option_id="soft_muted",
            polarity="prefer", at=T0,
        )
        ctx_b = self.store.active_for_application(PROJECT_B, at=T2)
        self.assertEqual(ctx_b["status"], "AWAITING_APPROVAL")
        self.assertNotIn(other["record_id"], {i["record_id"] for i in ctx_b["items"]})


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.store = PreferenceStore()
        self.candidates = _candidates()
        self.prefer = self.store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="structured_grid",
            polarity="prefer", at=T0,
        )
        self.avoid = self.store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="bullet_first",
            polarity="avoid", at=T0,
        )
        self.store.approve_project(PROJECT_A, at=T1)

    def test_candidate_validation(self):
        bad = [
            "not-a-list",
            [],
            [{"candidate_id": "Bad Id", "base_score": 50, "attributes": {}}],
            [{"candidate_id": "cand-ok", "base_score": True, "attributes": {}}],
            [{"candidate_id": "cand-ok", "base_score": 101, "attributes": {}}],
            [{"candidate_id": "cand-ok", "base_score": 50, "attributes": {"font": ["x"]}}],
            [{"candidate_id": "cand-ok", "base_score": 50,
              "attributes": {"design_style": ["short_sentences"]}}],
            [{"candidate_id": "cand-ok", "base_score": 50, "attributes": []}],
            [
                {"candidate_id": "cand-ok", "base_score": 50, "attributes": {}},
                {"candidate_id": "cand-ok", "base_score": 60, "attributes": {}},
            ],
        ]
        for item in bad:
            with self.subTest(item=str(item)[:60]):
                with self.assertRaises(ValidationError):
                    evaluation.evaluate_candidates(self.store, PROJECT_A, item, at=T2)

    def test_baseline_evaluation_ranking(self):
        result = evaluation.evaluate_candidates(
            self.store, PROJECT_A, self.candidates, at=T2, use_preferences=False
        )
        self.assertEqual(result["schema"], evaluation.EVAL_SCHEMA)
        self.assertEqual(result["mode"], "baseline")
        self.assertEqual(result["status"], "BASELINE")
        self.assertEqual(result["ranking"], ["cand-two", "cand-one"])
        self.assertEqual(result["recommendation"], "cand-two")
        self.assertEqual(result["applied_preferences"], [])
        self.assertEqual([r["rank"] for r in result["rows"]], [1, 2])
        self.assertTrue(result["stop_locked"])
        self.assertEqual(result["cost_krw"], 0)
        self.assertEqual(result["network_calls"], 0)

    def test_evaluation_applies_weights(self):
        result = evaluation.evaluate_candidates(self.store, PROJECT_A, self.candidates, at=T2)
        self.assertEqual(result["status"], "APPLICABLE")
        self.assertEqual(len(result["applied_preferences"]), 2)
        scores = {row["candidate_id"]: row["final_score"] for row in result["rows"]}
        # cand-two: 72 + 10 = 82 (prefer structured_grid); cand-one: 70 - 15 = 55 (avoid bullet_first)
        self.assertEqual(scores["cand-two"], 82.0)
        self.assertEqual(scores["cand-one"], 55.0)
        self.assertEqual(result["ranking"], ["cand-two", "cand-one"])
        self.assertEqual(result["recommendation"], "cand-two")
        self.assertEqual(
            result["preference_versions"],
            {self.prefer["record_id"]: 1, self.avoid["record_id"]: 1},
        )
        self.assertEqual(result["data_origins"], [schema.ORIGIN_USER])
        self.assertEqual(
            {entry["polarity"] for entry in result["applied_preferences"]},
            {"prefer", "avoid"},
        )
        rows = {row["candidate_id"]: row for row in result["rows"]}
        self.assertEqual(rows["cand-two"]["adjustment"], 10)
        self.assertEqual(rows["cand-one"]["adjustment"], -15)
        self.assertEqual(len(rows["cand-two"]["matched_prefer"]), 1)
        self.assertEqual(len(rows["cand-one"]["matched_avoid"]), 1)

    def test_evaluation_before_approval_equals_baseline(self):
        store = PreferenceStore()
        store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="structured_grid",
            polarity="prefer", at=T0,
        )
        baseline = evaluation.evaluate_candidates(
            store, PROJECT_A, self.candidates, at=T2, use_preferences=False
        )
        gated = evaluation.evaluate_candidates(store, PROJECT_A, self.candidates, at=T2)
        self.assertEqual(gated["status"], "AWAITING_APPROVAL")
        self.assertEqual(gated["applied_preferences"], [])
        self.assertEqual(gated["ranking"], baseline["ranking"])
        self.assertEqual(gated["rows"], baseline["rows"])

    def test_evaluation_excludes_hypothesis(self):
        store = PreferenceStore()
        store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="structured_grid",
            polarity="prefer", user_confirmed=False, at=T0,
        )
        store.approve_project(PROJECT_A, at=T1)
        result = evaluation.evaluate_candidates(store, PROJECT_A, self.candidates, at=T2)
        self.assertEqual(result["status"], "EMPTY")
        self.assertEqual(result["applied_preferences"], [])
        self.assertEqual(result["ranking"], ["cand-two", "cand-one"])

    def test_evaluation_empty_status(self):
        store = PreferenceStore()
        store.approve_project(PROJECT_A, at=T1)
        result = evaluation.evaluate_candidates(store, PROJECT_A, self.candidates, at=T2)
        self.assertEqual(result["status"], "EMPTY")
        self.assertEqual(result["ranking"], ["cand-two", "cand-one"])

    def test_evaluation_scoped_by_task(self):
        store = PreferenceStore()
        store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="structured_grid",
            polarity="prefer", at=T0,
        )
        store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="clean_minimal",
            polarity="prefer", task_id="task-x", at=T0,
        )
        store.approve_project(PROJECT_A, at=T1)
        plain = evaluation.evaluate_candidates(store, PROJECT_A, self.candidates, at=T2)
        scoped = evaluation.evaluate_candidates(
            store, PROJECT_A, self.candidates, task_id="task-x", at=T2
        )
        self.assertEqual(len(plain["applied_preferences"]), 1)
        self.assertEqual(plain["preference_versions"][self.prefer["record_id"]], 1)
        self.assertEqual(len(scoped["applied_preferences"]), 2)
        scores = {row["candidate_id"]: row["final_score"] for row in scoped["rows"]}
        self.assertEqual(scores["cand-one"], 80.0)
        self.assertEqual(scores["cand-two"], 82.0)

    def test_apply_success(self):
        result = evaluation.evaluate_candidates(self.store, PROJECT_A, self.candidates, at=T2)
        applied = evaluation.apply_evaluation_result(self.store, result, at=T2)
        self.assertTrue(applied["applied"])
        self.assertEqual(applied["code"], evaluation.CODE_APPLIED)
        self.assertEqual(applied["ranking"], result["ranking"])
        self.assertEqual(applied["recommendation"], "cand-two")
        self.assertTrue(applied["stop_locked"])
        self.assertEqual(applied["cost_krw"], 0)
        self.assertEqual(applied["network_calls"], 0)

    def test_apply_baseline_result(self):
        baseline = evaluation.evaluate_candidates(
            self.store, PROJECT_A, self.candidates, at=T2, use_preferences=False
        )
        applied = evaluation.apply_evaluation_result(self.store, baseline, at=T3)
        self.assertTrue(applied["applied"])
        self.assertEqual(applied["code"], evaluation.CODE_APPLIED)

    def test_withdraw_blocks_old_result_immediately(self):
        result = evaluation.evaluate_candidates(self.store, PROJECT_A, self.candidates, at=T2)
        self.store.withdraw(self.prefer["record_id"], project_id=PROJECT_A, at=T3)
        check = evaluation.validate_evaluation_result(self.store, result, at=T3)
        self.assertFalse(check["valid"])
        self.assertIn(evaluation.CODE_WITHDRAWN, check["reasons"])
        self.assertEqual(check["blocked_record_ids"], [self.prefer["record_id"]])
        applied = evaluation.apply_evaluation_result(self.store, result, at=T3)
        self.assertFalse(applied["applied"])
        self.assertEqual(applied["code"], evaluation.CODE_WITHDRAWN)
        self.assertEqual(applied["blocked_record_ids"], [self.prefer["record_id"]])
        self.assertEqual(applied["ranking"], [])
        fresh = evaluation.evaluate_candidates(self.store, PROJECT_A, self.candidates, at=T3)
        self.assertEqual(len(fresh["applied_preferences"]), 1)
        self.assertNotIn(self.prefer["record_id"], fresh["preference_versions"])

    def test_revise_blocks_old_result(self):
        result = evaluation.evaluate_candidates(self.store, PROJECT_A, self.candidates, at=T2)
        self.store.revise(
            self.prefer["record_id"], project_id=PROJECT_A,
            changes={"polarity": "avoid"}, at=T3,
        )
        applied = evaluation.apply_evaluation_result(self.store, result, at=T3)
        self.assertFalse(applied["applied"])
        self.assertEqual(applied["code"], evaluation.CODE_REVISED)
        fresh = evaluation.evaluate_candidates(self.store, PROJECT_A, self.candidates, at=T3)
        scores = {row["candidate_id"]: row["final_score"] for row in fresh["rows"]}
        self.assertEqual(scores["cand-two"], 72 - 15)
        self.assertEqual(fresh["preference_versions"][self.prefer["record_id"]], 2)

    def test_delete_blocks_old_result(self):
        result = evaluation.evaluate_candidates(self.store, PROJECT_A, self.candidates, at=T2)
        self.store.delete(self.avoid["record_id"], project_id=PROJECT_A, at=T3)
        check = evaluation.validate_evaluation_result(self.store, result, at=T3)
        self.assertIn(evaluation.CODE_DELETED, check["reasons"])
        applied = evaluation.apply_evaluation_result(self.store, result, at=T3)
        self.assertEqual(applied["code"], evaluation.CODE_DELETED)
        self.assertIn(self.avoid["record_id"], applied["blocked_record_ids"])

    def test_expiry_blocks_old_result(self):
        store = PreferenceStore()
        expiring = store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="structured_grid",
            polarity="prefer", expires_at=T3, at=T0,
        )
        store.approve_project(PROJECT_A, at=T1)
        result = evaluation.evaluate_candidates(store, PROJECT_A, self.candidates, at=T2)
        self.assertTrue(evaluation.apply_evaluation_result(store, result, at=T2)["applied"])
        late = evaluation.apply_evaluation_result(store, result, at=T3)
        self.assertFalse(late["applied"])
        self.assertEqual(late["code"], evaluation.CODE_EXPIRED)
        self.assertEqual(late["blocked_record_ids"], [expiring["record_id"]])

    def test_revoked_approval_blocks_old_result(self):
        result = evaluation.evaluate_candidates(self.store, PROJECT_A, self.candidates, at=T2)
        self.store.revoke_project_approval(PROJECT_A, at=T3, note="보류")
        applied = evaluation.apply_evaluation_result(self.store, result, at=T3)
        self.assertFalse(applied["applied"])
        self.assertEqual(applied["code"], evaluation.CODE_APPROVAL_REVOKED)

    def test_demoted_hypothesis_blocks_old_result(self):
        result = evaluation.evaluate_candidates(self.store, PROJECT_A, self.candidates, at=T2)
        self.store.revise(
            self.prefer["record_id"], project_id=PROJECT_A,
            changes={"option_id": "soft_muted"}, at=T3, user_confirmed=False,
        )
        check = evaluation.validate_evaluation_result(self.store, result, at=T3)
        self.assertIn(evaluation.CODE_REVISED, check["reasons"])
        self.assertFalse(check["valid"])

    def test_unconfirmed_only_record_blocks_apply(self):
        store = PreferenceStore()
        record = store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="structured_grid",
            polarity="prefer", at=T0,
        )
        store.approve_project(PROJECT_A, at=T1)
        result = evaluation.evaluate_candidates(store, PROJECT_A, self.candidates, at=T2)
        # Tamper the result to pretend the record was confirmed -> must fail closed.
        tampered = json.loads(json.dumps(result))
        tampered["applied_preferences"] = [
            {"record_id": record["record_id"], "version": 1, "domain": "design_style",
             "option_id": "structured_grid", "polarity": "prefer"}
        ]
        # Demote the record via revise instead of delete -> status becomes HYPOTHESIS
        store.revise(
            record["record_id"], project_id=PROJECT_A,
            changes={"reason_code": "speed"}, at=T3, user_confirmed=False,
        )
        applied = evaluation.apply_evaluation_result(store, tampered, at=T3)
        self.assertFalse(applied["applied"])
        self.assertIn(
            applied["code"],
            {evaluation.CODE_REVISED, evaluation.CODE_UNCONFIRMED},
        )

    def test_invalid_result_is_blocked(self):
        for bad in (
            None,
            {},
            {"schema": "other/1"},
            {"schema": evaluation.EVAL_SCHEMA, "project_id": "Bad Project",
             "applied_preferences": []},
            {"schema": evaluation.EVAL_SCHEMA, "project_id": PROJECT_A,
             "applied_preferences": "nope"},
        ):
            with self.subTest(bad=str(bad)[:40]):
                applied = evaluation.apply_evaluation_result(self.store, bad, at=T3)  # type: ignore[arg-type]
                self.assertFalse(applied["applied"])
                self.assertEqual(applied["code"], evaluation.CODE_RESULT_INVALID)

    def test_invalid_applied_entry_is_blocked(self):
        result = evaluation.evaluate_candidates(self.store, PROJECT_A, self.candidates, at=T2)
        result["applied_preferences"] = [{"version": 1}, "nope"]
        check = evaluation.validate_evaluation_result(self.store, result, at=T3)
        self.assertFalse(check["valid"])
        self.assertIn(evaluation.CODE_RESULT_INVALID, check["reasons"])

    def test_compare_results(self):
        baseline = evaluation.evaluate_candidates(
            self.store, PROJECT_A, self.candidates, at=T2, use_preferences=False
        )
        after = evaluation.evaluate_candidates(self.store, PROJECT_A, self.candidates, at=T2)
        comparison = evaluation.compare_results(baseline, after)
        self.assertEqual(comparison["before_ranking"], ["cand-two", "cand-one"])
        self.assertEqual(comparison["after_ranking"], ["cand-two", "cand-one"])
        self.assertFalse(comparison["ranking_changed"])
        self.assertEqual(comparison["score_changes"]["cand-one"]["delta"], -15.0)
        self.assertEqual(comparison["score_changes"]["cand-two"]["delta"], 10.0)
        self.assertEqual(
            evaluation.compare_results(baseline, baseline)["score_changes"], {}
        )

    def test_evaluation_does_not_mutate_store(self):
        before = self.store.to_json()
        evaluation.evaluate_candidates(self.store, PROJECT_A, self.candidates, at=T2)
        self.assertEqual(self.store.to_json(), before)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.store = PreferenceStore()
        self.record = self.store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="clean_minimal",
            polarity="prefer", reason_text="단순한 구성이 읽기 쉬워요", at=T0,
        )
        self.store.approve_project(PROJECT_A, at=T1, note="합성 승인")
        self.tombstone = self.store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="large_type",
            polarity="prefer", at=T0,
        )
        self.store.delete(self.tombstone["record_id"], project_id=PROJECT_A, at=T2)

    def test_json_roundtrip_preserves_state(self):
        payload = self.store.to_json()
        restored = PreferenceStore.from_json(payload)
        self.assertEqual(restored.to_dict(), self.store.to_dict())
        self.assertEqual(restored.to_json(), payload)
        self.assertEqual(
            restored.get(self.record["record_id"], project_id=PROJECT_A), self.record
        )
        self.assertEqual(restored.project_approval(PROJECT_A)["approved"], True)
        self.assertEqual(
            restored.tombstones(PROJECT_A)[0]["record_id"], self.tombstone["record_id"]
        )

    def test_roundtrip_then_continue_operations(self):
        restored = PreferenceStore.from_json(self.store.to_json())
        revised = restored.revise(
            self.record["record_id"], project_id=PROJECT_A,
            changes={"option_id": "soft_muted"}, at=T3,
        )
        self.assertEqual(revised["version"], 2)
        self.assertEqual(len(revised["history"]), 2)
        new_record = restored.record_selection(
            project_id=PROJECT_A, domain="video_direction", option_id="fast_cuts",
            polarity="prefer", at=T3,
        )
        self.assertNotEqual(new_record["record_id"], self.record["record_id"])

    def test_from_json_rejects_malformed_payloads(self):
        good = json.loads(self.store.to_json())
        bad_payloads = [
            "not-json",
            json.dumps([]),
            json.dumps({**good, "schema": "other/1"}),
            json.dumps({**good, "records": "nope"}),
            json.dumps({**good, "tombstones": []}),
            json.dumps({**good, "project_approvals": []}),
            json.dumps({**good, "sequence": -1}),
            json.dumps({**good, "sequence": "1"}),
            json.dumps({**good, "records": [{**good["records"][0], "schema": "x"}]}),
            json.dumps({**good, "records": [{**good["records"][0], "record_id": "bad"}]}),
            json.dumps({**good, "records": [{**good["records"][0], "project_id": "Bad"}]}),
            json.dumps({**good, "records": [good["records"][0], good["records"][0]]}),
            json.dumps({**good, "tombstones": {"pref-000000000000": {"record_id": "x"}}}),
            json.dumps({**good, "project_approvals": {PROJECT_A: {"project_id": "x"}}}),
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload[:50]):
                with self.assertRaises(ValidationError):
                    PreferenceStore.from_json(payload)

    def test_serialized_state_has_no_personal_data(self):
        restored_record = self.store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="bullet_first",
            polarity="prefer", reason_text="짧게 끊어 읽을 수 있어서", at=T3,
        )
        payload = self.store.to_json()
        self.assertEqual(schema.detect_personal_data(payload), [])
        self.assertIn("짧게 끊어 읽을 수 있어서", payload)
        self.assertEqual(
            restored_record["data_origin"], schema.ORIGIN_USER
        )


class SyntheticEvaluationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = synthetic.run_synthetic_evaluation()

    def test_summary_all_passed(self):
        summary = self.report["summary"]
        self.assertEqual(self.report["schema"], synthetic.REPORT_SCHEMA)
        self.assertEqual(summary["cases"], 3)
        self.assertEqual(summary["cases_passed"], 3)
        self.assertEqual(summary["cases_failed"], 0)
        self.assertGreaterEqual(summary["checks"], 25)
        self.assertEqual(summary["checks"], summary["checks_passed"])
        self.assertTrue(summary["isolation_passed"])
        self.assertTrue(summary["all_passed"])
        self.assertEqual(summary["cost_krw"], 0)
        self.assertEqual(summary["network_calls"], 0)
        self.assertTrue(summary["stop_locked"])

    def test_no_real_user_data_markers(self):
        self.assertFalse(self.report["contains_real_user_data"])
        self.assertEqual(self.report["data_origin"], schema.ORIGIN_SYNTHETIC)
        self.assertEqual([case["case_id"] for case in self.report["cases"]], [
            "case-1-record-apply", "case-2-revise-reevaluate", "case-3-withdraw-delete"
        ])
        for case in self.report["cases"]:
            self.assertEqual(case["data_origin"], schema.ORIGIN_SYNTHETIC)
            self.assertTrue(case["project_id"].startswith("syn-"))
            self.assertTrue(case["passed"])

    def test_report_is_reproducible(self):
        again = synthetic.run_synthetic_evaluation()
        self.assertEqual(
            json.dumps(self.report, sort_keys=True, ensure_ascii=False),
            json.dumps(again, sort_keys=True, ensure_ascii=False),
        )

    def test_case1_measurements(self):
        case = self.report["cases"][0]
        m = case["measurements"]
        self.assertEqual(m["baseline_ranking"][0], "cand-clean-story")
        self.assertEqual(m["after_ranking"][0], "cand-grid-guide")
        self.assertEqual(m["before_approval_status"], "AWAITING_APPROVAL")
        self.assertEqual(m["baseline_scores"]["cand-clean-story"], 74.0)
        self.assertEqual(m["after_scores"]["cand-grid-guide"], 90)
        self.assertEqual(m["preference_delta"]["cand-grid-guide"]["delta"], 20.0)
        self.assertEqual(m["applied_preference_count"], 2)
        self.assertEqual(m["apply_code"], "APPLIED")

    def test_case2_measurements(self):
        case = self.report["cases"][1]
        m = case["measurements"]
        self.assertEqual(m["v1_ranking"][0], "cand-fast-cuts")
        self.assertEqual(m["v2_ranking"][0], "cand-measured")
        self.assertEqual(m["history_versions"], [1, 2])
        self.assertEqual(m["old_result_apply_code"], "PREFERENCE_REVISED")
        self.assertEqual(m["new_result_apply_code"], "APPLIED")
        self.assertTrue(m["ranking_changed"])

    def test_case3_measurements(self):
        case = self.report["cases"][2]
        m = case["measurements"]
        self.assertEqual(m["before_ranking"][0], "cand-soft-cards")
        self.assertEqual(m["after_withdraw_ranking"][0], "cand-high-contrast")
        self.assertEqual(m["withdraw_apply_code"], "PREFERENCE_WITHDRAWN")
        self.assertEqual(m["delete_apply_code"], "PREFERENCE_DELETED")
        self.assertEqual(m["final_status"], "EMPTY")
        self.assertTrue(m["final_equals_baseline"])
        self.assertEqual(m["final_ranking"], m["baseline_ranking"])

    def test_isolation_check(self):
        isolation = self.report["isolation_check"]
        self.assertTrue(isolation["passed"])
        self.assertEqual(isolation["cross_project_leaks"], [])
        self.assertTrue(all(check["pass"] for check in isolation["checks"]))

    def test_synthetic_fixtures_use_only_catalog_options(self):
        fixtures = (
            synthetic.CASE1_CANDIDATES
            + synthetic.CASE2_CANDIDATES
            + synthetic.CASE3_CANDIDATES
            + synthetic.ISOLATION_CANDIDATES
        )
        for candidate in fixtures:
            for domain, options in candidate["attributes"].items():
                for option in options:
                    self.assertIn(option, dict(schema.OPTION_SETS[domain]))
            self.assertGreaterEqual(candidate["base_score"], 0)
            self.assertLessEqual(candidate["base_score"], 100)


class CliTests(unittest.TestCase):
    def test_form_command(self):
        code, payload = _run_cli(["--form", "--project", PROJECT_A])
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["schema"], schema.FORM_SCHEMA)
        self.assertEqual(payload["project_id"], PROJECT_A)
        self.assertEqual(len(payload["sections"]), 5)

    def test_example_command_success(self):
        code, payload = _run_cli(
            [
                "--example", "--media", "image", "--project", PROJECT_A,
                "--situation", "동아리 모집 포스터",
                "--subject", "1학년 신입생",
                "--usage", "교내 게시판과 인스타그램",
                "--purpose", "모집 요강을 한눈에 보여 주려고",
                "--application", "포스터 문구와 배치 비교에 사용",
            ]
        )
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["media_type"], "image")
        self.assertEqual(payload["context"]["purpose"], "모집 요강을 한눈에 보여 주려고")
        self.assertEqual(payload["cost_krw"], 0)
        self.assertTrue(payload["stop_locked"])

    def test_example_command_missing_field_fails_closed(self):
        code, payload = _run_cli(
            ["--example", "--media", "video", "--situation", "강의 오프닝",
             "--subject", "수강생", "--usage", "강의 첫 화면", "--purpose", "이해 돕기"]
        )
        self.assertEqual(code, 2)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], "EXAMPLE_FIELD_MISSING")
        self.assertTrue(payload["stop_locked"])
        self.assertEqual(payload["cost_krw"], 0)

    def test_example_command_placeholder_rejected(self):
        code, payload = _run_cli(
            ["--example", "--media", "text", "--situation", "안내문",
             "--subject", "아무거나", "--usage", "게시판", "--purpose", "안내",
             "--application", "문장 다듬기"]
        )
        self.assertEqual(code, 2)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], "EXAMPLE_FIELD_NOT_CONCRETE")

    def test_example_command_bad_media_rejected_by_parser(self):
        with self.assertRaises(SystemExit) as caught:
            _run_cli(["--example", "--media", "podcast"])
        self.assertEqual(caught.exception.code, 2)

    def test_synthetic_report_command(self):
        code, payload = _run_cli(["--synthetic-report"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["summary"]["all_passed"])
        self.assertEqual(payload["summary"]["cases"], 3)
        self.assertFalse(payload["contains_real_user_data"])

    def test_verify_command(self):
        code, payload = _run_cli(["--verify"])
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["passed"], payload["total"])
        names = {check["name"] for check in payload["checks"]}
        self.assertIn("synthetic_evaluation_all_passed", names)
        self.assertIn("example_context_fields_complete", names)
        self.assertIn("safety_constants", names)

    def test_no_command_returns_2(self):
        code, payload = _run_cli([])
        self.assertEqual(code, 2)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["code"], "NO_COMMAND")


class SafetyBoundaryTests(unittest.TestCase):
    ALLOWED_IMPORTS = {
        "__future__", "argparse", "copy", "dataclasses", "datetime", "hashlib",
        "json", "re", "typing", "unicodedata", "lab",
    }
    FORBIDDEN_CALLS = {"open", "eval", "exec", "compile", "__import__", "input"}
    FORBIDDEN_ATTRS = {"system", "popen", "Popen", "urlopen", "socket", "connect", "run"}

    def _package_sources(self):
        return sorted(PKG_DIR.glob("*.py"))

    def test_safety_constants(self):
        self.assertEqual(
            SAFETY,
            {
                "stop_locked": True,
                "cost_krw": 0,
                "network_enabled": False,
                "real_pc_control": False,
                "personal_data_collection": False,
                "inference_allowed": False,
            },
        )

    def test_ast_import_whitelist(self):
        files = self._package_sources()
        self.assertGreaterEqual(len(files), 5)
        for path in files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertIn(alias.name.split(".")[0], self.ALLOWED_IMPORTS, path.name)
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        continue
                    self.assertIn((node.module or "").split(".")[0], self.ALLOWED_IMPORTS, path.name)

    def test_no_forbidden_calls_or_attributes(self):
        for path in self._package_sources():
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    func = node.func
                    if isinstance(func, ast.Name):
                        self.assertNotIn(func.id, self.FORBIDDEN_CALLS, path.name)
                    elif isinstance(func, ast.Attribute):
                        self.assertNotIn(func.attr, self.FORBIDDEN_ATTRS, path.name)

    def test_no_network_or_process_references(self):
        for path in self._package_sources():
            text = path.read_text(encoding="utf-8")
            for needle in ("http://", "https://", "urllib", "socket", "subprocess", "requests"):
                self.assertNotIn(needle, text, f"{path.name}: {needle}")

    def test_package_sources_contain_no_personal_data(self):
        for path in self._package_sources():
            text = path.read_text(encoding="utf-8")
            self.assertEqual(schema.detect_personal_data(text), [], path.name)
        self.assertEqual(schema.detect_personal_data(json.dumps(self.report_safe())), [])
        self.assertEqual(schema.detect_personal_data(synthetic.run_synthetic_evaluation()), [])

    def report_safe(self):
        return synthetic.run_synthetic_evaluation()["summary"]


class P2P3HardeningRegressionTests(unittest.TestCase):
    """Regression tests for PKL3-RP-067 P2 (F-01~F-04) and P3 (F-05~F-08) findings."""

    def _store_with_record(self, *, user_confirmed=True, **record_kwargs):
        store = PreferenceStore()
        kwargs = dict(
            project_id=PROJECT_A,
            domain="design_style",
            option_id="structured_grid",
            polarity="prefer",
            user_confirmed=user_confirmed,
            at=T0,
        )
        kwargs.update(record_kwargs)
        record = store.record_selection(**kwargs)
        store.approve_project(PROJECT_A, at=T0)
        return store, record

    # --- F-01: from_json state re-validation ---
    def test_from_json_blocks_hypothesis_promotion_tamper(self):
        store, record = self._store_with_record(user_confirmed=False)
        payload = json.loads(store.to_json())
        payload["records"][0].update(
            {"confirmation": schema.CONFIRMED, "user_confirmed": True, "confirmed_at": T1}
        )
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(payload))

    def test_from_json_blocks_withdraw_revival_tamper(self):
        store, record = self._store_with_record()
        store.withdraw(record["record_id"], project_id=PROJECT_A, at=T1)
        payload = json.loads(store.to_json())
        payload["records"][0].update({"withdrawn": False, "active": True, "withdrawn_at": ""})
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(payload))

    def test_from_json_blocks_version_rollback_and_snapshot_tamper(self):
        store, record = self._store_with_record()
        store.revise(record["record_id"], project_id=PROJECT_A,
                     changes={"option_id": "soft_muted"}, at=T1)
        payload = json.loads(store.to_json())
        rolled = json.loads(json.dumps(payload))
        rolled["records"][0]["version"] = 1
        rolled["records"][0]["option_id"] = "structured_grid"
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(rolled))
        # Editing the live record without updating its history snapshot is rejected too.
        snap = json.loads(json.dumps(payload))
        snap["records"][0]["option_id"] = "clean_minimal"
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(snap))
        # Editing the latest history snapshot to contradict the live record is rejected too.
        snap = json.loads(json.dumps(payload))
        snap["records"][0]["history"][1]["snapshot"]["option_id"] = "clean_minimal"
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(snap))
        # Editing a past history snapshot into an impossible state is rejected.
        past = json.loads(json.dumps(payload))
        past["records"][0]["history"][0]["snapshot"]["active"] = False
        past["records"][0]["history"][0]["snapshot"]["withdrawn"] = True
        past["records"][0]["history"][0]["snapshot"]["withdrawn_at"] = T0
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(past))

    def test_from_json_rejects_inconsistent_flags(self):
        store, record = self._store_with_record()
        base = json.loads(store.to_json())
        for mutate in (
            lambda r: r.update({"active": True, "withdrawn": True}),
            lambda r: r.update({"synthetic": True}),
            lambda r: r.update({"shared": "yes"}),
            lambda r: r.update({"version": 0}),
            lambda r: r.update({"version": "1"}),
            lambda r: r.update({"domain": "design_style", "option_id": "not-an-option"}),
        ):
            with self.subTest(mutate=mutate):
                payload = json.loads(json.dumps(base))
                mutate(payload["records"][0])
                with self.assertRaises(ValidationError):
                    PreferenceStore.from_json(json.dumps(payload))

    def test_from_json_drops_unrecognized_confirmation_fail_closed(self):
        for bad in ("confirmed", "TRUE", "", None, ["CONFIRMED"], "MAYBE"):
            with self.subTest(bad=repr(bad)):
                store, _ = self._store_with_record()
                payload = json.loads(store.to_json())
                payload["records"][0]["confirmation"] = bad
                restored = PreferenceStore.from_json(json.dumps(payload))
                res = evaluation.evaluate_candidates(restored, PROJECT_A, _candidates(), at=T1)
                self.assertEqual(res["status"], "EMPTY")
                self.assertEqual(res["applied_preferences"], [])

    # --- F-02: TTL check uses current time when at is omitted ---
    def test_apply_without_at_uses_current_time_for_ttl(self):
        now = {"t": T2}
        store = PreferenceStore(clock=lambda: now["t"])
        record = store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="structured_grid",
            polarity="prefer", expires_at=T3, at=T0,
        )
        store.approve_project(PROJECT_A, at=T0)
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        self.assertTrue(evaluation.validate_evaluation_result(store, result)["valid"])
        now["t"] = T3
        blocked = evaluation.apply_evaluation_result(store, result)
        self.assertFalse(blocked["applied"])
        self.assertEqual(blocked["code"], evaluation.CODE_EXPIRED)
        self.assertEqual(blocked["blocked_record_ids"], [record["record_id"]])

    # --- F-03: evaluation result integrity ---
    def test_stripped_applied_preferences_result_is_rejected(self):
        store, record = self._store_with_record()
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        store.withdraw(record["record_id"], project_id=PROJECT_A, at=T2)
        stripped = json.loads(json.dumps(result))
        stripped["applied_preferences"] = []
        stripped["preference_versions"] = {}
        applied = evaluation.apply_evaluation_result(store, stripped, at=T2)
        self.assertFalse(applied["applied"])
        self.assertEqual(applied["code"], evaluation.CODE_RESULT_INVALID)
        # Even if a tamperer recomputes the digest, mode/status/rows consistency blocks it.
        stripped["result_digest"] = evaluation._canonical_digest(stripped)
        applied2 = evaluation.apply_evaluation_result(store, stripped, at=T2)
        self.assertFalse(applied2["applied"])
        self.assertEqual(applied2["code"], evaluation.CODE_RESULT_INVALID)

    def test_tampered_result_fields_are_rejected(self):
        store, _record = self._store_with_record()
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        cases = {
            "ranking": lambda r: r.update({"ranking": ["cand-one", "cand-two"]}),
            "version_map": lambda r: r["preference_versions"].update(
                {next(iter(r["preference_versions"])): 2}
            ),
            "row_score": lambda r: r["rows"][0].update({"final_score": 99.0}),
            "mode": lambda r: r.update({"status": "EMPTY"}),
            "digest": lambda r: r.update({"result_digest": "0" * 64}),
        }
        for name, mutate in cases.items():
            with self.subTest(case=name):
                tampered = json.loads(json.dumps(result))
                mutate(tampered)
                check = evaluation.validate_evaluation_result(store, tampered, at=T1)
                self.assertFalse(check["valid"])
                self.assertIn(evaluation.CODE_RESULT_INVALID, check["reasons"])
                applied = evaluation.apply_evaluation_result(store, tampered, at=T1)
                self.assertFalse(applied["applied"])

    # --- F-04: expanded personal-data coverage ---
    def test_personal_data_variants_are_blocked(self):
        def joined(*parts):
            return "".join(parts)

        zwsp = "\u200b"
        variants = {
            "mobile_zwsp": joined("010", "-", "12", zwsp, "34", "-", "5678"),
            "mobile_paren": joined("010", ")", "1234", "-", "5678"),
            "mobile_5tail": joined("010", "-", "1234", "-", "56789"),
            "landline_051": joined("051", "-", "123", "-", "4567"),
            "landline_02": joined("02", "-", "123", "-", "4567"),
            "intl_mobile": joined("+", "82", "-", "10", "-", "1234", "-", "5678"),
            "rrn_foreign": joined("900101", "-", "5234567"),
            "account_a": joined("000", "-", "111", "-", "222333"),
            "account_b": joined("1234", "-", "56", "-", "789012"),
            "address": joined("테스트시 가상구 예시로 12", ", ", "101동 202호"),
            "url_www": joined("www", ".", "example", ".test"),
            "url_hxxp": joined("hxxp", "://", "example", ".test"),
            "snake_token": joined("sk_live_", "abcdef0123456789", "abcdef0123"),
        }
        for name, value in variants.items():
            with self.subTest(kind=name):
                self.assertTrue(schema.detect_personal_data(value), name)
                with self.assertRaises(ValidationError) as caught:
                    schema.build_example_request("video", _context(purpose=value))
                self.assertIn("PERSONAL_DATA_BLOCKED", str(caught.exception))
                with self.assertRaises(ValidationError):
                    schema.validate_reason_text(value)

    def test_personal_data_clean_text_has_no_false_positives(self):
        self.assertEqual(schema.detect_personal_data(_context()["purpose"]), [])
        self.assertEqual(schema.detect_personal_data("awaiting_approval_blocks_application"), [])
        self.assertEqual(schema.detect_personal_data("2026-12-21T10:00:00+09:00"), [])
        for value in _context().values():
            schema.build_example_request("ui", _context(situation=value))

    def test_from_json_roundtrip_after_all_transitions(self):
        store = PreferenceStore()
        hyp = store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="structured_grid",
            polarity="prefer", user_confirmed=False, at=T0, expires_at=T3,
        )
        other = store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="bullet_first",
            polarity="prefer", at=T0,
        )
        gone = store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="large_type",
            polarity="prefer", at=T0,
        )
        store.approve_project(PROJECT_A, at=T1, note="합성 승인")
        store.confirm_hypothesis(hyp["record_id"], project_id=PROJECT_A, at=T1)
        store.revise(hyp["record_id"], project_id=PROJECT_A,
                     changes={"option_id": "soft_muted"}, at=T2)
        store.revise(other["record_id"], project_id=PROJECT_A,
                     changes={"polarity": "avoid"}, at=T2, user_confirmed=False)
        store.confirm_hypothesis(other["record_id"], project_id=PROJECT_A, at=T2)
        store.withdraw(gone["record_id"], project_id=PROJECT_A, at=T3, reason_code="clarity")
        store.revoke_project_approval(PROJECT_A, at=T3, note="보류")
        store.delete(gone["record_id"], project_id=PROJECT_A, at=T3)
        payload = store.to_json()
        restored = PreferenceStore.from_json(payload)
        self.assertEqual(restored.to_json(), payload)
        self.assertEqual(restored.to_dict(), store.to_dict())

    # --- F-05: missing required keys reject with domain exception ---
    def test_from_json_missing_keys_raise_validation_error(self):
        store, _record = self._store_with_record()
        base = json.loads(store.to_json())
        for key in ("confirmation", "history", "version", "project_id", "active"):
            with self.subTest(key=key):
                payload = json.loads(json.dumps(base))
                del payload["records"][0][key]
                with self.assertRaises(ValidationError):
                    PreferenceStore.from_json(json.dumps(payload))
        for key in ("approved", "decided_at"):
            with self.subTest(approval_key=key):
                payload = json.loads(json.dumps(base))
                del payload["project_approvals"][PROJECT_A][key]
                with self.assertRaises(ValidationError):
                    PreferenceStore.from_json(json.dumps(payload))

    # --- F-06: strict boolean approval / confirmation ---
    def test_approve_project_rejects_non_boolean_without_approving(self):
        for value in ("false", "0", "yes", 1, 0, None):
            with self.subTest(value=repr(value)):
                store = PreferenceStore()
                record = store.approve_project(PROJECT_A, approved=value, at=T0)  # type: ignore[arg-type]
                self.assertIs(record["approved"], False)
                self.assertEqual(record["approved_at"], "")
                ctx = store.active_for_application(PROJECT_A, at=T1)
                self.assertEqual(ctx["status"], "AWAITING_APPROVAL")
        store = PreferenceStore()
        self.assertIs(store.approve_project(PROJECT_A, approved=True, at=T0)["approved"], True)

    def test_from_json_rejects_non_boolean_approval(self):
        store, _record = self._store_with_record()
        payload = json.loads(store.to_json())
        payload["project_approvals"][PROJECT_A]["approved"] = "yes"
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(payload))

    # --- F-07: strict identifier anchors (no trailing newline/whitespace) ---
    def test_identifiers_reject_trailing_newline_and_whitespace(self):
        store = PreferenceStore()
        with self.assertRaises(ValidationError):
            store.record_selection(
                project_id=PROJECT_A, domain="design_style", option_id="clean_minimal",
                polarity="prefer", record_id="pref-0123456789ab\n", at=T0,
            )
        with self.assertRaises(ValidationError):
            evaluation.validate_candidate({"candidate_id": "cand-a\n", "base_score": 1, "attributes": {}})
        for bad in (PROJECT_A + "\n", " " + PROJECT_A, PROJECT_A + " ", PROJECT_A + "\r"):
            with self.subTest(project=repr(bad)):
                with self.assertRaises(ValidationError):
                    schema.validate_project_id(bad)
        with self.assertRaises(ValidationError):
            schema.validate_task_id("task-one\n")

    # --- F-08: placeholder variants ---
    def test_placeholder_variants_are_rejected(self):
        for value in ("아무거나.", "아무거나요", "적당히!!", "없음 없음", "미정입니다", "테스트용", "TBD!"):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError) as caught:
                    schema.build_example_request("video", _context(subject=value))
                self.assertIn("EXAMPLE_FIELD_NOT_CONCRETE", str(caught.exception))
        # Concrete values that merely contain similar syllables still pass.
        concrete = schema.build_example_request("video", _context(subject="테스트 화면을 처음 보는 사용자"))
        self.assertEqual(concrete["context"]["subject"], "테스트 화면을 처음 보는 사용자")

    def test_cli_blocks_expanded_pii_and_placeholder_variant(self):
        def joined(*parts):
            return "".join(parts)

        code, payload = _run_cli([
            "--example", "--media", "text", "--situation", _context()["situation"],
            "--subject", _context()["subject"], "--usage", _context()["usage"],
            "--purpose", joined("051", "-", "123", "-", "4567"),
            "--application", _context()["application"],
        ])
        self.assertEqual(code, 2)
        self.assertEqual(payload["code"], "PERSONAL_DATA_BLOCKED")
        code2, payload2 = _run_cli([
            "--example", "--media", "text", "--situation", _context()["situation"],
            "--subject", "미정입니다", "--usage", _context()["usage"],
            "--purpose", _context()["purpose"], "--application", _context()["application"],
        ])
        self.assertEqual(code2, 2)
        self.assertEqual(payload2["code"], "EXAMPLE_FIELD_NOT_CONCRETE")


class ResidualP2P3HardeningTests(unittest.TestCase):
    """Regression tests for PKL3-RP-069 residual P2 (4) and P3 (9) findings."""

    def _store(self, **record_kwargs):
        store = PreferenceStore()
        kwargs = dict(
            project_id=PROJECT_A,
            domain="design_style",
            option_id="clean_minimal",
            polarity="prefer",
            at=T0,
        )
        kwargs.update(record_kwargs)
        record = store.record_selection(**kwargs)
        store.approve_project(PROJECT_A, at=T0)
        return store, record

    @staticmethod
    def _finalize(tampered: dict) -> dict:
        tampered["rows"] = sorted(
            tampered["rows"],
            key=lambda row: (-float(row["final_score"]), row["candidate_id"]),
        )
        for index, row in enumerate(tampered["rows"], 1):
            row["rank"] = index
        tampered["ranking"] = [row["candidate_id"] for row in tampered["rows"]]
        tampered["recommendation"] = tampered["ranking"][0]
        tampered["result_digest"] = evaluation._canonical_digest(tampered)
        return tampered

    def _assert_invalid(self, store, tampered):
        check = evaluation.validate_evaluation_result(store, tampered, at=T1)
        self.assertFalse(check["valid"])
        self.assertIn(evaluation.CODE_RESULT_INVALID, check["reasons"])
        applied = evaluation.apply_evaluation_result(store, tampered, at=T1)
        self.assertFalse(applied["applied"])
        self.assertEqual(applied["code"], evaluation.CODE_RESULT_INVALID)

    # --- F-01-R1: project_id is bound to the history snapshot ---
    def test_from_json_rejects_project_id_move(self):
        store, _ = self._store()
        store.approve_project(PROJECT_B, at=T0)
        payload = json.loads(store.to_json())
        payload["records"][0]["project_id"] = PROJECT_B
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(payload))

    # --- F-01-R3: data_origin / synthetic / record_id are bound too ---
    def test_from_json_rejects_record_metadata_tamper(self):
        store, _ = self._store(data_origin=schema.ORIGIN_SYNTHETIC)
        base = json.loads(store.to_json())
        for mutate in (
            lambda r: r.update({"data_origin": schema.ORIGIN_USER, "synthetic": False}),
            lambda r: r.update({"data_origin": schema.ORIGIN_USER}),
            lambda r: r.update({"record_id": "pref-" + "a" * 12}),
        ):
            with self.subTest(mutate=mutate):
                payload = json.loads(json.dumps(base))
                mutate(payload["records"][0])
                with self.assertRaises(ValidationError):
                    PreferenceStore.from_json(json.dumps(payload))

    # --- F-01-R2: approval decision history blocks 2-field revival ---
    def test_from_json_rejects_revoked_approval_reactivation(self):
        store, _ = self._store()
        store.revoke_project_approval(PROJECT_A, at=T1, note="보류")
        payload = json.loads(store.to_json())
        approval = payload["project_approvals"][PROJECT_A]
        approval["approved"] = True
        approval["approved_at"] = approval["decided_at"]
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(payload))

    def test_from_json_rejects_approval_history_tamper(self):
        store, _ = self._store()
        store.revoke_project_approval(PROJECT_A, at=T1, note="보류")
        base = json.loads(store.to_json())
        payload = json.loads(json.dumps(base))
        del payload["project_approvals"][PROJECT_A]["history"][-1]
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(payload))
        payload = json.loads(json.dumps(base))
        payload["project_approvals"][PROJECT_A]["history"][1]["decided_at"] = T0
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(payload))
        payload = json.loads(json.dumps(base))
        del payload["project_approvals"][PROJECT_A]["history"]
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(payload))

    def test_approval_history_roundtrip_preserves_decisions(self):
        store, _ = self._store()
        store.revoke_project_approval(PROJECT_A, at=T1, note="보류")
        store.approve_project(PROJECT_A, at=T2, note="재승인")
        payload = store.to_json()
        restored = PreferenceStore.from_json(payload)
        self.assertEqual(restored.to_json(), payload)
        approval = restored.project_approval(PROJECT_A)
        self.assertEqual([d["approved"] for d in approval["history"]], [True, False, True])
        self.assertIs(approval["approved"], True)

    # --- F-03-R1: applied entries are compared to the live store record ---
    def test_result_rejects_applied_polarity_mismatch(self):
        store = PreferenceStore()
        record = store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="clean_minimal",
            polarity="avoid", at=T0,
        )
        store.approve_project(PROJECT_A, at=T0)
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        self.assertEqual(result["ranking"], ["cand-two", "cand-one"])
        tampered = copy.deepcopy(result)
        tampered["applied_preferences"][0]["polarity"] = "prefer"
        for row in tampered["rows"]:
            row["matched_prefer"] = []
            row["matched_avoid"] = []
            row["adjustment"] = 0
            if row["candidate_id"] == "cand-one":
                row["matched_prefer"] = [{
                    "record_id": record["record_id"],
                    "domain": "design_style",
                    "option_id": "clean_minimal",
                }]
                row["adjustment"] = evaluation.PREFER_WEIGHT
            row["final_score"] = round(row["base_score"] + row["adjustment"], 2)
        self._assert_invalid(store, self._finalize(tampered))

    def test_result_rejects_applied_option_mismatch(self):
        store, record = self._store(option_id="structured_grid")
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        self.assertEqual(result["ranking"], ["cand-two", "cand-one"])
        tampered = copy.deepcopy(result)
        tampered["applied_preferences"][0]["option_id"] = "clean_minimal"
        for row in tampered["rows"]:
            row["matched_prefer"] = []
            row["matched_avoid"] = []
            row["adjustment"] = 0
            if row["candidate_id"] == "cand-one":
                row["matched_prefer"] = [{
                    "record_id": record["record_id"],
                    "domain": "design_style",
                    "option_id": "clean_minimal",
                }]
                row["adjustment"] = evaluation.PREFER_WEIGHT
            row["final_score"] = round(row["base_score"] + row["adjustment"], 2)
        self._assert_invalid(store, self._finalize(tampered))

    # --- F-03-R2 / R3 / R4: duplicate matches, dropped matches, base_score ---
    def test_result_rejects_duplicate_matched_entries(self):
        store, _ = self._store()
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        tampered = copy.deepcopy(result)
        ref = {
            "record_id": result["applied_preferences"][0]["record_id"],
            "domain": "design_style",
            "option_id": "clean_minimal",
        }
        for row in tampered["rows"]:
            if row["candidate_id"] == "cand-two":
                row["matched_prefer"] = [dict(ref) for _ in range(3)]
                row["adjustment"] = evaluation.PREFER_WEIGHT * 3
                row["final_score"] = round(row["base_score"] + row["adjustment"], 2)
        self._assert_invalid(store, self._finalize(tampered))

    def test_result_rejects_removed_match_and_base_score_tamper(self):
        store, _ = self._store()
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        removed = copy.deepcopy(result)
        for row in removed["rows"]:
            if row["candidate_id"] == "cand-one":
                row["matched_prefer"] = []
                row["adjustment"] = 0
                row["final_score"] = float(row["base_score"])
        self._assert_invalid(store, self._finalize(removed))
        inflated = copy.deepcopy(result)
        for row in inflated["rows"]:
            if row["candidate_id"] == "cand-two":
                row["base_score"] = 100
                row["final_score"] = round(100 + row["adjustment"], 2)
        self._assert_invalid(store, self._finalize(inflated))

    def test_result_rejects_dropped_applied_entry_and_missing_snapshot(self):
        store = PreferenceStore()
        store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="clean_minimal",
            polarity="prefer", at=T0,
        )
        store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="short_sentences",
            polarity="prefer", at=T0,
        )
        store.approve_project(PROJECT_A, at=T0)
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        self.assertEqual(len(result["applied_preferences"]), 2)
        dropped = copy.deepcopy(result)
        kept = dropped["applied_preferences"][0]
        dropped["applied_preferences"] = [kept]
        dropped["preference_versions"] = {kept["record_id"]: kept["version"]}
        dropped["rows"] = evaluation._build_rows(
            evaluation.validate_candidates(dropped["candidates"]),
            dropped["applied_preferences"],
        )
        self._assert_invalid(store, self._finalize(dropped))
        no_snapshot = copy.deepcopy(result)
        del no_snapshot["candidates"]
        no_snapshot["result_digest"] = evaluation._canonical_digest(no_snapshot)
        self._assert_invalid(store, no_snapshot)

    # --- F-04-R1 ~ R5: separator / parenthesis / bank / road-address variants ---
    def test_personal_data_blocks_spaced_and_unicode_separators(self):
        def joined(*parts):
            return "".join(parts)

        variants = {
            "spaced_hyphen_both": joined("010", " - ", "1234", " - ", "5678"),
            "spaced_hyphen_one": joined("010", " - ", "1234", "-", "5678"),
            "en_dash_mobile": joined("010", "\u2013", "1234", "\u2013", "5678"),
            "em_dash_mobile": joined("010", "\u2014", "1234", "\u2014", "5678"),
            "u2010_mobile": joined("010", "\u2010", "1234", "\u2010", "5678"),
            "middot_mobile": joined("010", "\u00b7", "1234", "\u00b7", "5678"),
            "slash_mobile": joined("010", "/", "1234", "/", "5678"),
            "rrn_dot": joined("900101", ".", "1234567"),
            "account_dots": joined("110", ".", "123", ".", "456789"),
        }
        for name, value in variants.items():
            with self.subTest(kind=name):
                self.assertTrue(schema.detect_personal_data(value), name)
                with self.assertRaises(ValidationError) as caught:
                    schema.build_example_request("video", _context(purpose=value))
                self.assertIn("PERSONAL_DATA_BLOCKED", str(caught.exception))

    def test_personal_data_blocks_parenthesized_international_and_bank_accounts(self):
        def joined(*parts):
            return "".join(parts)

        variants = {
            "intl_paren": joined("+1 ", "(415) ", "555", "-", "2671"),
            "bank_spaces": joined("신한은행 ", "110 ", "123 ", "456789"),
            "account_keyword_spaces": joined("계좌 ", "110 ", "123 ", "456789"),
        }
        for name, value in variants.items():
            with self.subTest(kind=name):
                self.assertTrue(schema.detect_personal_data(value), name)
                with self.assertRaises(ValidationError):
                    schema.validate_reason_text(value)

    def test_personal_data_blocks_road_address_variants(self):
        def joined(*parts):
            return "".join(parts)

        variants = {
            "nocity": joined("부산 기장군 ", "기장읍 기장대로 123"),
            "road_nocomma": joined("기장읍 ", "기장대로 123번길 4"),
        }
        for name, value in variants.items():
            with self.subTest(kind=name):
                self.assertIn("address", schema.detect_personal_data(value))
                with self.assertRaises(ValidationError):
                    schema.validate_reason_text(value)

    def test_personal_data_new_patterns_keep_clean_text_clear(self):
        for value in (
            "연구 활동 동향 보고서",
            "도구 화면을 고친다",
            "바로 3개 골라 줘",
            "이 방법으로 2번 진행",
            "v0.7.16 릴리스",
            "2026-12-21T10:00:00+09:00",
            "세로 1080x1920 15초 구성",
        ):
            self.assertEqual(schema.detect_personal_data(value), [], value)

    # --- F-08-R1: request-style placeholder variants ---
    def test_request_style_placeholder_variants_are_rejected(self):
        for value in (
            "아무거나 해주세요",
            "적당히 해줘",
            "상관없어요",
            "아무거나 입력",
            "기타 등등",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError) as caught:
                    schema.build_example_request("video", _context(subject=value))
                self.assertIn("EXAMPLE_FIELD_NOT_CONCRETE", str(caught.exception))
        for value in ("테스트 화면을 처음 보는 사용자", "기타 연주하는 사람", "상관없는 화면 구성"):
            with self.subTest(concrete=value):
                result = schema.build_example_request("video", _context(subject=value))
                self.assertEqual(result["context"]["subject"], value)


class ResidualP3FinalTests(unittest.TestCase):
    """Regression tests for PKL3-RP-070 residual P3 (8 items) and O-04 migration."""

    def _store(self, **record_kwargs):
        store = PreferenceStore()
        kwargs = dict(
            project_id=PROJECT_A,
            domain="design_style",
            option_id="clean_minimal",
            polarity="prefer",
            at=T0,
        )
        kwargs.update(record_kwargs)
        record = store.record_selection(**kwargs)
        store.approve_project(PROJECT_A, at=T0)
        return store, record

    @staticmethod
    def _refinalize(tampered: dict) -> dict:
        tampered["rows"] = sorted(
            tampered["rows"],
            key=lambda row: (-float(row["final_score"]), row["candidate_id"]),
        )
        for index, row in enumerate(tampered["rows"], 1):
            row["rank"] = index
        tampered["ranking"] = [row["candidate_id"] for row in tampered["rows"]]
        tampered["recommendation"] = tampered["ranking"][0] if tampered["ranking"] else ""
        tampered["result_digest"] = evaluation._canonical_digest(tampered)
        return tampered

    def _assert_result_invalid(self, store, tampered, *, at=T1):
        check = evaluation.validate_evaluation_result(store, tampered, at=at)
        self.assertFalse(check["valid"])
        self.assertIn(evaluation.CODE_RESULT_INVALID, check["reasons"])
        applied = evaluation.apply_evaluation_result(store, tampered, at=at)
        self.assertFalse(applied["applied"])
        self.assertEqual(applied["code"], evaluation.CODE_RESULT_INVALID)

    # --- B3-16: data_origins must match the applied records' provenance ---
    def test_result_rejects_data_origins_mismatch(self):
        store, _ = self._store(data_origin=schema.ORIGIN_SYNTHETIC)
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        self.assertEqual(result["data_origins"], [schema.ORIGIN_SYNTHETIC])
        self.assertTrue(evaluation.validate_evaluation_result(store, result, at=T1)["valid"])
        for origins in ([schema.ORIGIN_USER], []):
            with self.subTest(origins=origins):
                tampered = copy.deepcopy(result)
                tampered["data_origins"] = origins
                self._assert_result_invalid(store, self._refinalize(tampered))
        baseline = evaluation.evaluate_candidates(
            store, PROJECT_A, _candidates(), at=T1, use_preferences=False
        )
        self.assertEqual(baseline["data_origins"], [])
        self.assertTrue(evaluation.validate_evaluation_result(store, baseline, at=T1)["valid"])

    # --- B3-17: excluded must match the store's exclusions at evaluated_at ---
    def test_result_rejects_excluded_mismatch(self):
        store = PreferenceStore()
        hyp = store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="large_type",
            polarity="prefer", user_confirmed=False, at=T0,
        )
        store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="clean_minimal",
            polarity="prefer", at=T0,
        )
        store.approve_project(PROJECT_A, at=T0)
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        self.assertEqual(
            result["excluded"],
            [{"record_id": hyp["record_id"], "reason": "HYPOTHESIS_NOT_CONFIRMED"}],
        )
        self.assertTrue(evaluation.validate_evaluation_result(store, result, at=T1)["valid"])
        stripped = copy.deepcopy(result)
        stripped["excluded"] = []
        self._assert_result_invalid(store, self._refinalize(stripped))
        forged = copy.deepcopy(result)
        for item in forged["excluded"]:
            item["reason"] = "EXPIRED"
        self._assert_result_invalid(store, self._refinalize(forged))

    # --- B3-18: evaluated_at must be sane (not before records, not far future) ---
    def test_result_rejects_unreasonable_evaluated_at(self):
        store, _ = self._store()
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        for value in ("2020-01-01T00:00:00+09:00", "2099-01-01T00:00:00+09:00", T4):
            with self.subTest(evaluated_at=value):
                tampered = copy.deepcopy(result)
                tampered["evaluated_at"] = value
                self._assert_result_invalid(store, self._refinalize(tampered), at=T1)
        shifted = copy.deepcopy(result)
        shifted["evaluated_at"] = T2  # exactly +300s skew allowance
        self.assertTrue(
            evaluation.validate_evaluation_result(
                store, self._refinalize(shifted), at=T1
            )["valid"]
        )

    # --- B3-19: include_shared is bound outside the result body ---
    def test_result_include_shared_cannot_be_self_reported(self):
        store = PreferenceStore()
        store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="clean_minimal",
            polarity="prefer", at=T0,
        )
        store.record_selection(
            project_id=PROJECT_A, domain="readability", option_id="short_sentences",
            polarity="prefer", at=T0, shared=True,
        )
        store.approve_project(PROJECT_A, at=T0)
        isolated = evaluation.evaluate_candidates(
            store, PROJECT_A, _candidates(), at=T1, include_shared=False
        )
        opted_in = evaluation.evaluate_candidates(
            store, PROJECT_A, _candidates(), at=T1, include_shared=True
        )
        self.assertEqual(len(isolated["applied_preferences"]), 1)
        self.assertEqual(len(opted_in["applied_preferences"]), 2)
        self.assertTrue(evaluation.validate_evaluation_result(store, isolated, at=T1)["valid"])
        self.assertTrue(evaluation.validate_evaluation_result(store, opted_in, at=T1)["valid"])

        tampered = copy.deepcopy(isolated)
        tampered["include_shared"] = True
        ctx = store.active_for_application(PROJECT_A, at=T1, include_shared=True)
        tampered["applied_preferences"] = [
            {
                "record_id": item["record_id"],
                "version": item["version"],
                "domain": item["domain"],
                "option_id": item["option_id"],
                "polarity": item["polarity"],
            }
            for item in ctx["items"]
        ]
        tampered["preference_versions"] = {
            entry["record_id"]: entry["version"] for entry in tampered["applied_preferences"]
        }
        tampered["rows"] = evaluation._build_rows(
            evaluation.validate_candidates(tampered["candidates"]),
            tampered["applied_preferences"],
        )
        self._assert_result_invalid(store, self._refinalize(tampered))

        # External binding: explicit caller opt-in is required across instances;
        # a restored store has no receipt ledger for the old shared result.
        restored = PreferenceStore.from_json(store.to_json())
        self.assertFalse(
            evaluation.validate_evaluation_result(restored, opted_in, at=T1)["valid"]
        )
        self.assertTrue(
            evaluation.validate_evaluation_result(
                restored, opted_in, at=T1, include_shared=True
            )["valid"]
        )
        self.assertFalse(
            evaluation.validate_evaluation_result(
                store, opted_in, at=T1, include_shared=False
            )["valid"]
        )

    # --- C3-09 / C3-10 / C3-11: PII coverage ---
    def test_personal_data_blocks_road_address_spaced_dot_and_tilde_colon(self):
        def joined(*parts):
            return "".join(parts)

        road_addresses = [
            joined("부산 기장군 ", "기장대로 123"),
            joined("서울 강남구 ", "테헤란로 152"),
            joined("해운대구 ", "센텀중앙로 90"),
            joined("기장대로 ", "123"),
        ]
        for value in road_addresses:
            with self.subTest(address=value):
                self.assertIn("address", schema.detect_personal_data(value))
                with self.assertRaises(ValidationError) as caught:
                    schema.validate_reason_text(value)
                self.assertIn("PERSONAL_DATA_BLOCKED", str(caught.exception))
        spaced_dots = [
            joined("010", " . ", "1234", " . ", "5678"),
            joined("900101", " . ", "1234567"),
            joined("110", " . ", "123", " . ", "456789"),
        ]
        for value in spaced_dots:
            with self.subTest(spaced_dot=value[:6]):
                self.assertTrue(schema.detect_personal_data(value))
                with self.assertRaises(ValidationError):
                    schema.validate_reason_text(value)
        other_seps = [
            joined("010", "~", "1234", "~", "5678"),
            joined("010", ":", "1234", ":", "5678"),
        ]
        for value in other_seps:
            with self.subTest(sep=value[:5]):
                self.assertIn("phone", schema.detect_personal_data(value))
                with self.assertRaises(ValidationError):
                    schema.build_example_request("video", _context(purpose=value))
        for clean in (
            "바로 3개 골라 줘",
            "가로 1920 세로 1080",
            "이 방법으로 2번 진행",
            "10:00 - 11:00 진행",
            "2026-12-21T10:00:00+09:00",
            "v0.7.16 릴리스 노트",
        ):
            with self.subTest(clean=clean):
                self.assertEqual(schema.detect_personal_data(clean), [])

    # --- D3-04: request-style placeholder variants ---
    def test_request_style_placeholder_variants_blocked_extended(self):
        for value in (
            "아무거나 해",
            "아무거나 추천해주세요",
            "아무거나 좋아요",
            "적당히 해주면 돼요",
            "아무거나 괜찮아요",
            "아무거나 선택해주세요",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError) as caught:
                    schema.build_example_request("video", _context(subject=value))
                self.assertIn("EXAMPLE_FIELD_NOT_CONCRETE", str(caught.exception))
        for value in (
            "테스트 화면을 처음 보는 사용자",
            "기타 연주하는 사람",
            "상관없는 화면 구성",
            "적당히 큰 글자",
            "아무거나 해도 되는 디자인",
        ):
            with self.subTest(concrete=value):
                result = schema.build_example_request("video", _context(subject=value))
                self.assertEqual(result["context"]["subject"], value)

    # --- O-04: schema version /2 + legacy /1 payload migration ---
    def test_schema_v2_and_legacy_v1_payload_migration(self):
        self.assertTrue(schema.SCHEMA_VERSION.endswith("/2"))
        self.assertTrue(schema.RECORD_SCHEMA.endswith("/2"))
        self.assertIn("quality-04-preference-profile/1", schema.LEGACY_SCHEMA_VERSIONS)
        store, record = self._store()
        self.assertEqual(json.loads(store.to_json())["schema"], schema.SCHEMA_VERSION)

        def to_legacy(payload: dict) -> dict:
            legacy = copy.deepcopy(payload)
            legacy["schema"] = "quality-04-preference-profile/1"
            for item in legacy["records"]:
                item["schema"] = "quality-04-preference-record/1"
                for entry in item["history"]:
                    for key in ("record_id", "project_id", "data_origin", "synthetic"):
                        entry["snapshot"].pop(key, None)
            for approval in legacy["project_approvals"].values():
                approval.pop("history", None)
            return legacy

        legacy_payload = to_legacy(json.loads(store.to_json()))
        restored = PreferenceStore.from_json(json.dumps(legacy_payload))
        self.assertEqual(restored.to_json(), store.to_json())
        self.assertEqual(
            restored.get(record["record_id"], project_id=PROJECT_A)["history"][0]["snapshot"]["record_id"],
            record["record_id"],
        )

        # Multiple approval decisions collapse to the last decision on migration.
        store.revoke_project_approval(PROJECT_A, at=T1, note="보류")
        store.approve_project(PROJECT_A, at=T2, note="재승인")
        migrated = PreferenceStore.from_json(json.dumps(to_legacy(json.loads(store.to_json()))))
        approval = migrated.project_approval(PROJECT_A)
        self.assertIs(approval["approved"], True)
        self.assertEqual(
            approval["history"],
            [{"seq": 1, "approved": True, "decided_at": T2, "note": "재승인"}],
        )

        # /2 payloads with the same keys stripped are still rejected (tamper).
        tampered = json.loads(store.to_json())
        tampered["records"][0]["history"][0]["snapshot"].pop("record_id")
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(tampered))
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(
                json.dumps({**json.loads(store.to_json()), "schema": "quality-04-preference-profile/3"})
            )
        # A tampered /1 payload still fails closed after migration.
        bad_legacy = to_legacy(json.loads(store.to_json()))
        bad_legacy["records"][0]["history"][0]["snapshot"].pop("option_id", None)
        with self.assertRaises(ValidationError):
            PreferenceStore.from_json(json.dumps(bad_legacy))


class ResidualP3E404RoadBoundsTests(unittest.TestCase):
    """Regression tests for PKL3-RP-071 residual P3 (E4-04·E4-03·E4-07·C4-03·C4-04·F4-03)."""

    def _store(self, **record_kwargs):
        store = PreferenceStore()
        kwargs = dict(
            project_id=PROJECT_A,
            domain="design_style",
            option_id="clean_minimal",
            polarity="prefer",
            at=T0,
        )
        kwargs.update(record_kwargs)
        record = store.record_selection(**kwargs)
        store.approve_project(PROJECT_A, at=T0)
        return store, record

    @staticmethod
    def _refinalize(tampered: dict) -> dict:
        tampered["rows"] = sorted(
            tampered["rows"],
            key=lambda row: (-float(row["final_score"]), row["candidate_id"]),
        )
        for index, row in enumerate(tampered["rows"], 1):
            row["rank"] = index
        tampered["ranking"] = [row["candidate_id"] for row in tampered["rows"]]
        tampered["recommendation"] = tampered["ranking"][0] if tampered["ranking"] else ""
        tampered["result_digest"] = evaluation._canonical_digest(tampered)
        return tampered

    # --- E4-04 / E4-03: road addresses vs. noun + 로 particle prose ---
    def test_road_address_short_names_detected_and_prose_not_flagged(self):
        def joined(*parts):
            return "".join(parts)

        addresses = [
            joined("종로 ", "10"),
            joined("종로 ", "123-4"),
            joined("종로3가 ", "12"),
            joined("을지로 ", "100"),
            joined("퇴계로 ", "100"),
            joined("명동길 ", "23"),
            joined("반포대로 ", "5"),
            joined("남대문로 ", "5"),
            joined("부산 기장군 ", "기장대로 123"),
            joined("서울 강남구 ", "테헤란로 152"),
            joined("해운대구 ", "센텀중앙로 90"),
            joined("기장대로 ", "123"),
        ]
        for value in addresses:
            with self.subTest(address=value):
                self.assertIn("address", schema.detect_personal_data(value))
                with self.assertRaises(ValidationError) as caught:
                    schema.validate_reason_text(value)
                self.assertIn("PERSONAL_DATA_BLOCKED", str(caught.exception))
                with self.assertRaises(ValidationError):
                    schema.build_example_request("video", _context(purpose=value))

        prose = [
            "차례로 2개 배치",
            "결과로 3개의 시안 비교",
            "순서로 3가지를 정리",
            "정도로 5분 정도",
            "비율로 2등분",
            "규모로 3배 키우기",
            "임의로 2개 골라",
            "별도로 2장 준비",
            "각도로 45도 회전",
            "크기로 3단계",
            "종류로 2가지",
            "경로로 3번 접근",
            "그 결과로 2건을 정리",
            "비율로 2:1 분할",
            "가로 1920 세로 1080",
            "바로 3개 골라 줘",
            "이 방법으로 2번 진행",
            "1 - 2 - 3 단계로 설명",
        ]
        for value in prose:
            with self.subTest(prose=value):
                self.assertEqual(schema.detect_personal_data(value), [])
                self.assertEqual(schema.validate_reason_text(value), value)
        for value in prose[:4]:
            with self.subTest(note=value):
                result = schema.build_example_request("video", _context(purpose=value))
                self.assertEqual(result["context"]["purpose"], value)

    # --- E4-07: spaced tilde/colon phone separators ---
    def test_spaced_tilde_and_colon_phone_separators_blocked(self):
        def joined(*parts):
            return "".join(parts)

        phones = [
            joined("010", " ~ ", "1234", " ~ ", "5678"),
            joined("010", " : ", "1234", " : ", "5678"),
            joined("010 ", "~", " 1234 ", "~", " 5678"),
        ]
        for value in phones:
            with self.subTest(phone=value[:7]):
                self.assertIn("phone", schema.detect_personal_data(value))
                with self.assertRaises(ValidationError):
                    schema.validate_reason_text(value)
        for clean in (
            "10 : 30 ~ 11 : 30 회의",
            "09:00:00 ~ 18:00:00",
            "10:00~11:00 진행",
            "1 : 2 : 3 비율",
            "버전 0:7:16",
            "12:34:56 타임스탬프",
        ):
            with self.subTest(clean=clean):
                self.assertEqual(schema.detect_personal_data(clean), [])

    # --- F4-03: extra request-style placeholder variants ---
    def test_extra_request_style_placeholders_rejected(self):
        for value in (
            "아무거나 맘대로 해",
            "아무거나 추천 좀 해주세요",
            "아무거나 골라요",
            "아무거나 맘대로",
            "아무거나 좀 해",
            "아무거나 대충 해",
            "아무거나 마음대로 해",
            "아무거나 적당히 해",
            "아무거나 대충 골라줘",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError) as caught:
                    schema.build_example_request("video", _context(subject=value))
                self.assertIn("EXAMPLE_FIELD_NOT_CONCRETE", str(caught.exception))
        for value in (
            "테스트 화면을 처음 보는 사용자",
            "아무거나 해도 되는 디자인",
            "아무거나 추천하는 사람",
            "아무거나 골랐을 때 보이는 화면",
            "적당히 큰 글자",
        ):
            with self.subTest(concrete=value):
                result = schema.build_example_request("video", _context(subject=value))
                self.assertEqual(result["context"]["subject"], value)

    # --- C4-03: evaluated_at lower bound for results with no applied records ---
    def test_results_without_applied_records_reject_past_evaluated_at(self):
        store = PreferenceStore()
        store.approve_project(PROJECT_A, at=T0)
        empty = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        baseline = evaluation.evaluate_candidates(
            store, PROJECT_A, _candidates(), at=T1, use_preferences=False
        )
        awaiting_store = PreferenceStore()
        awaiting_store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="clean_minimal",
            polarity="prefer", user_confirmed=False, at=T0,
        )
        awaiting = evaluation.evaluate_candidates(
            awaiting_store, PROJECT_A, _candidates(), at=T1
        )
        for label, active_store, result in (
            ("EMPTY", store, empty),
            ("BASELINE", store, baseline),
            ("AWAITING_APPROVAL", awaiting_store, awaiting),
        ):
            self.assertTrue(
                evaluation.validate_evaluation_result(active_store, result, at=T1)["valid"],
                label,
            )
            for past in (
                "2019-01-01T00:00:00+09:00",
                "2020-01-01T00:00:00+09:00",
                "2026-12-21T09:59:59+09:00",
            ):
                with self.subTest(case=label, evaluated_at=past):
                    tampered = copy.deepcopy(result)
                    tampered["evaluated_at"] = past
                    check = evaluation.validate_evaluation_result(
                        active_store, self._refinalize(tampered), at=T1
                    )
                    self.assertFalse(check["valid"])
                    self.assertIn(evaluation.CODE_RESULT_INVALID, check["reasons"])
            with self.subTest(case=label, skew="300s"):
                skewed = copy.deepcopy(result)
                skewed["evaluated_at"] = T2  # exactly +300s from T1
                self.assertTrue(
                    evaluation.validate_evaluation_result(
                        active_store, self._refinalize(skewed), at=T1
                    )["valid"]
                )
            with self.subTest(case=label, skew="301s"):
                skewed = copy.deepcopy(result)
                skewed["evaluated_at"] = "2026-12-21T10:10:01+09:00"
                check = evaluation.validate_evaluation_result(
                    active_store, self._refinalize(skewed), at=T1
                )
                self.assertIn(evaluation.CODE_RESULT_INVALID, check["reasons"])

    # --- C4-04: naive ``at`` fails closed as RESULT_INVALID (no TypeError) ---
    def test_naive_at_fails_closed_without_type_error(self):
        store, _ = self._store()
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        naive_at = "2026-12-21T10:15:00"
        check = evaluation.validate_evaluation_result(store, result, at=naive_at)
        self.assertFalse(check["valid"])
        self.assertIn(evaluation.CODE_RESULT_INVALID, check["reasons"])
        applied = evaluation.apply_evaluation_result(store, result, at=naive_at)
        self.assertFalse(applied["applied"])
        self.assertEqual(applied["code"], evaluation.CODE_RESULT_INVALID)
        # Missing/naive offset on a result that also has an expiring record.
        store2, _ = self._store(expires_at=T2)
        result2 = evaluation.evaluate_candidates(store2, PROJECT_A, _candidates(), at=T1)
        check2 = evaluation.validate_evaluation_result(store2, result2, at=naive_at)
        self.assertFalse(check2["valid"])
        self.assertIn(evaluation.CODE_RESULT_INVALID, check2["reasons"])


class ResidualP3ZeroTests(unittest.TestCase):
    """Regression tests for PKL3-RP-072 residual P3 (A5-05·B5-04·E5-03·O5-03)."""

    @staticmethod
    def _refinalize(tampered: dict) -> dict:
        tampered["rows"] = sorted(
            tampered["rows"],
            key=lambda row: (-float(row["final_score"]), row["candidate_id"]),
        )
        for index, row in enumerate(tampered["rows"], 1):
            row["rank"] = index
        tampered["ranking"] = [row["candidate_id"] for row in tampered["rows"]]
        tampered["recommendation"] = tampered["ranking"][0] if tampered["ranking"] else ""
        tampered["result_digest"] = evaluation._canonical_digest(tampered)
        return tampered

    # --- A5-05: spaced counters and range hyphens after a noun + 로 particle ---
    def test_spaced_counter_and_range_prose_not_flagged_as_road_address(self):
        def joined(*parts):
            return "".join(parts)

        prose = [
            "무작위로 2 개 배치",
            "도구로 3 가지 비교",
            "재료로 2 장 준비",
            "회로 3 번 반복",
            "도로 2 차선",
            "먼길 2 시간",
            "별개로 2 개 준비",
            "단위로 2 개 측정",
            "무작위로 2-3개 배치",
            "신호로 2-3개 전송",
            "도구로 2-3개 비교",
            # No stopword covers these nouns, so the trailing boundary itself
            # (spaced counter / range / tilde) must reject the road match.
            "마무리로 2 개 배치",
            "마무리로 2 개를 배치",
            "마무리로 2-3개 배치",
            "마무리로 2 - 3 개 배치",
            "마무리로 2 ~ 3개 배치",
            "요약길 2 시간 일정",
            "예시길 2 차선 비교",
            # Attached counter prose stays clean.
            "무작위로 2개 배치",
            "도구로 3가지 비교",
            "종로 2개",
        ]
        for value in prose:
            with self.subTest(prose=value):
                self.assertEqual(schema.detect_personal_data(value), [])
                self.assertEqual(schema.validate_reason_text(value), value)
                result = schema.build_example_request("video", _context(purpose=value))
                self.assertEqual(result["context"]["purpose"], value)

    def test_real_road_addresses_still_detected_after_prose_boundary(self):
        def joined(*parts):
            return "".join(parts)

        addresses = [
            joined("종로 ", "10"),
            joined("종로 ", "123-4"),
            joined("종로3가 ", "12"),
            joined("강남대로 ", "123"),
            joined("세종로 ", "1"),
            joined("테헤란로 ", "152"),
            joined("을지로 ", "100"),
            joined("퇴계로 ", "100"),
            joined("명동길 ", "23"),
            joined("반포대로 ", "5"),
            joined("남대문로 ", "5"),
            joined("기장대로 ", "123"),
            joined("부산 기장군 ", "기장대로 123"),
            joined("서울 강남구 ", "테헤란로 152"),
            joined("해운대구 ", "센텀중앙로 90"),
            joined("을지로3가 ", "5"),
            joined("종로5가 ", "10"),
            joined("테헤란로 ", "152-3"),
            joined("강남대로 ", "123번길 45"),
            joined("테헤란로", "152"),
            joined("강남구테헤란로 ", "152"),
            joined("주소는 테헤란로 ", "152 입니다"),
        ]
        for value in addresses:
            with self.subTest(address=value):
                self.assertIn("address", schema.detect_personal_data(value))
                with self.assertRaises(ValidationError) as caught:
                    schema.validate_reason_text(value)
                self.assertIn("PERSONAL_DATA_BLOCKED", str(caught.exception))

    # --- B5-04: absolute evaluated_at floor for projects with no history ---
    def test_storeless_project_rejects_pre_epoch_evaluated_at(self):
        self.assertEqual(evaluation.MIN_EVALUATED_AT, "2026-01-01T00:00:00+09:00")
        store = PreferenceStore()
        awaiting = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        baseline = evaluation.evaluate_candidates(
            PreferenceStore(), PROJECT_A, _candidates(), at=T1, use_preferences=False
        )
        self.assertEqual(awaiting["status"], "AWAITING_APPROVAL")
        self.assertEqual(baseline["status"], "BASELINE")
        for label, result in (("AWAITING_APPROVAL", awaiting), ("BASELINE", baseline)):
            active_store = store if label == "AWAITING_APPROVAL" else PreferenceStore()
            self.assertTrue(
                evaluation.validate_evaluation_result(active_store, result, at=T1)["valid"],
                label,
            )
            for past in (
                "2019-01-01T00:00:00+09:00",
                "2020-01-01T09:00:00+09:00",
                "2025-12-31T23:59:59+09:00",
            ):
                with self.subTest(case=label, evaluated_at=past):
                    tampered = copy.deepcopy(result)
                    tampered["evaluated_at"] = past
                    check = evaluation.validate_evaluation_result(
                        active_store, self._refinalize(tampered), at=T1
                    )
                    self.assertFalse(check["valid"])
                    self.assertIn(evaluation.CODE_RESULT_INVALID, check["reasons"])
            with self.subTest(case=label, floor="exact"):
                at_floor = copy.deepcopy(result)
                at_floor["evaluated_at"] = evaluation.MIN_EVALUATED_AT
                self.assertTrue(
                    evaluation.validate_evaluation_result(
                        active_store, self._refinalize(at_floor), at=T1
                    )["valid"]
                )
            with self.subTest(case=label, skew="300s"):
                skewed = copy.deepcopy(result)
                skewed["evaluated_at"] = T2
                self.assertTrue(
                    evaluation.validate_evaluation_result(
                        active_store, self._refinalize(skewed), at=T1
                    )["valid"]
                )
            with self.subTest(case=label, skew="301s"):
                skewed = copy.deepcopy(result)
                skewed["evaluated_at"] = "2026-12-21T10:10:01+09:00"
                check = evaluation.validate_evaluation_result(
                    active_store, self._refinalize(skewed), at=T1
                )
                self.assertIn(evaluation.CODE_RESULT_INVALID, check["reasons"])

    # --- E5-03: request placeholder with combined filler prefix + complex ending ---
    def test_residual_request_placeholders_with_complex_endings_rejected(self):
        residual = [
            "아무거나 대충 추천해주세요",
            "아무거나 좀 정해줘",
            "아무거나 대충 선택해주세요",
            "아무거나 맘대로 정해줘",
            "아무거나 좀 추천해줘",
            "아무거나 마음대로 추천해줘",
            "아무거나 아무렇게나 추천해줘",
            "아무거나 대강 정해줘",
        ]
        for value in residual:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError) as caught:
                    schema.build_example_request("video", _context(subject=value))
                self.assertIn("EXAMPLE_FIELD_NOT_CONCRETE", str(caught.exception))
        concrete = [
            "테스트 화면을 처음 보는 사용자", "기타 연주하는 사람", "상관없는 화면 구성",
            "적당히 큰 글자", "아무거나 해도 되는 디자인", "아무거나 좋아하는 사용자",
            "아무거나 선택 가능한 화면", "적당히 해도 되는 구성", "아무거나 추천하는 사람",
            "아무거나 해주는 앱", "아무거나 골랐을 때 보이는 화면", "적당히 어두운 배경",
            "아무거나 해도 무방한 단순한 카드", "아무거나 입력 가능한 검색창",
            "그냥 단순한 카드", "빨리 이해되는 화면", "좀 더 큰 글자",
            "대충 그린 와이어프레임", "얼른 알아보는 안내판", "아무거나 그냥 두면 되는 화면",
            "아무거나 대충 그린 초안", "아무거나 좀 더 큰 글자", "아무거나 골라 담는 화면",
            "아무거나 해보는 사람", "아무거나 맘대로 만드는 앱", "아무거나 빨리 끝나는 화면",
        ]
        for value in concrete:
            with self.subTest(concrete=value):
                result = schema.build_example_request("video", _context(subject=value))
                self.assertEqual(result["context"]["subject"], value)

    # --- O5-03: empty string at is a caller error, only None means omitted ---
    def test_empty_string_at_fails_closed_while_none_uses_store_clock(self):
        store = PreferenceStore(clock=lambda: T1)
        record = store.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="clean_minimal",
            polarity="prefer", at=T0,
        )
        store.approve_project(PROJECT_A, at=T0)
        result = evaluation.evaluate_candidates(store, PROJECT_A, _candidates(), at=T1)
        self.assertTrue(evaluation.validate_evaluation_result(store, result)["valid"])
        self.assertTrue(evaluation.validate_evaluation_result(store, result, at=None)["valid"])
        for bad_at in ("", 0, False, [], {}):
            with self.subTest(at=repr(bad_at)):
                check = evaluation.validate_evaluation_result(store, result, at=bad_at)
                self.assertFalse(check["valid"])
                self.assertIn(evaluation.CODE_RESULT_INVALID, check["reasons"])
                applied = evaluation.apply_evaluation_result(store, result, at=bad_at)
                self.assertFalse(applied["applied"])
                self.assertEqual(applied["code"], evaluation.CODE_RESULT_INVALID)
        # An expiring record must still report RESULT_INVALID for at="", not EXPIRED.
        expiring = PreferenceStore(clock=lambda: T1)
        expiring.record_selection(
            project_id=PROJECT_A, domain="design_style", option_id="clean_minimal",
            polarity="prefer", expires_at=T3, at=T0,
        )
        expiring.approve_project(PROJECT_A, at=T0)
        expiring_result = evaluation.evaluate_candidates(
            expiring, PROJECT_A, _candidates(), at=T1
        )
        check = evaluation.validate_evaluation_result(expiring, expiring_result, at="")
        self.assertFalse(check["valid"])
        self.assertEqual(check["reasons"], [evaluation.CODE_RESULT_INVALID])
        applied = evaluation.apply_evaluation_result(expiring, expiring_result, at="")
        self.assertEqual(applied["code"], evaluation.CODE_RESULT_INVALID)
        self.assertTrue(evaluation.validate_evaluation_result(expiring, expiring_result)["valid"])


class DocAndChangelogTests(unittest.TestCase):
    def test_document_exists_with_required_sections(self):
        self.assertTrue(DOC_PATH.exists(), "docs/QUALITY_04_PREFERENCE_PROFILE.md missing")
        text = DOC_PATH.read_text(encoding="utf-8")
        for needle in (
            "QUALITY-04",
            "사용자 명시",
            "상황",
            "대상",
            "사용처",
            "목적",
            "활용법",
            "수정",
            "철회",
            "버전",
            "프로젝트",
            "격리",
            "합성",
            "HYPOTHESIS",
            "CONFIRMED",
            "AWAITING_APPROVAL",
            "STOP=TRUE",
            "0원",
            "미검증",
        ):
            self.assertIn(needle, text, f"missing section keyword: {needle}")

    def test_document_states_no_real_user_data(self):
        text = DOC_PATH.read_text(encoding="utf-8")
        self.assertIn("실제 개인 취향 데이터", text)
        self.assertIn("합성", text)
        self.assertEqual(schema.detect_personal_data(text), [])

    def test_changelog_mentions_quality04(self):
        text = CHANGELOG_PATH.read_text(encoding="utf-8")
        self.assertIn("QUALITY-04", text)
        self.assertIn("feat/quality-04-pref-1221", text)


if __name__ == "__main__":
    unittest.main()
