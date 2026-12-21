"""Offline CLI for the QUALITY-04 explicit preference profile (0 KRW, STOP=TRUE).

Examples::

    python3 -m lab.quality04.cli --form --project syn-demo-project
    python3 -m lab.quality04.cli --example --media video --situation ... \
        --subject ... --usage ... --purpose ... --application ...
    python3 -m lab.quality04.cli --synthetic-report
    python3 -m lab.quality04.cli --verify
"""
from __future__ import annotations

import argparse
import json
from typing import Any, Sequence

from lab.errors import ValidationError

from . import SAFETY, evaluation, schema, synthetic
from .profile import PreferenceStore

CLI_VERSION = "quality-04-cli/1"


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def _error(code: str, message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "code": code,
        "message": message,
        "stop_locked": True,
        "cost_krw": 0,
        "network_calls": 0,
    }


def _verify() -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    form = schema.build_input_form("syn-verify-project")
    checks.append(
        {
            "name": "form_has_five_domains",
            "pass": len(form["sections"]) == 5
            and [section["domain"] for section in form["sections"]] == list(schema.DOMAINS),
        }
    )
    checks.append(
        {
            "name": "example_context_fields_complete",
            "pass": [item["field"] for item in form["example_request"]["required_context_fields"]]
            == ["situation", "subject", "usage", "purpose", "application"]
            and [item["label"] for item in form["example_request"]["required_context_fields"]]
            == ["상황", "대상", "사용처", "목적", "활용법"],
        }
    )
    report = synthetic.run_synthetic_evaluation()
    checks.append(
        {
            "name": "synthetic_evaluation_all_passed",
            "pass": report["summary"]["all_passed"] is True
            and report["summary"]["cases"] == 3
            and report["summary"]["cases_failed"] == 0,
            "detail": report["summary"],
        }
    )
    store = PreferenceStore()
    record = store.record_selection(
        project_id="syn-verify-project",
        domain="design_style",
        option_id="clean_minimal",
        polarity="prefer",
        reason_code="clarity",
        at=synthetic.T0,
        data_origin=schema.ORIGIN_SYNTHETIC,
    )
    restored = PreferenceStore.from_json(store.to_json())
    checks.append(
        {
            "name": "store_json_roundtrip",
            "pass": restored.get(record["record_id"], project_id="syn-verify-project")
            == record,
        }
    )
    checks.append(
        {
            "name": "safety_constants",
            "pass": SAFETY["stop_locked"] is True
            and SAFETY["cost_krw"] == 0
            and SAFETY["network_enabled"] is False
            and SAFETY["real_pc_control"] is False
            and SAFETY["personal_data_collection"] is False,
        }
    )
    checks.append(
        {
            "name": "evaluation_weights_documented",
            "pass": evaluation.PREFER_WEIGHT == 10 and evaluation.AVOID_WEIGHT == -15,
        }
    )
    return {
        "schema": CLI_VERSION,
        "ok": all(item["pass"] for item in checks),
        "checks": checks,
        "passed": sum(1 for item in checks if item["pass"]),
        "total": len(checks),
        "stop_locked": True,
        "cost_krw": 0,
        "network_calls": 0,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m lab.quality04.cli",
        description="QUALITY-04 explicit preference profile — offline diagnostics",
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--form", action="store_true", help="print the choice-based input form")
    group.add_argument(
        "--example", action="store_true", help="validate a concrete example request"
    )
    group.add_argument(
        "--synthetic-report",
        action="store_true",
        help="run the 3 synthetic comparison cases + isolation check",
    )
    group.add_argument("--verify", action="store_true", help="run offline self-checks")
    parser.add_argument("--project", default="syn-demo-project")
    parser.add_argument("--task", default="")
    parser.add_argument("--media", default="", choices=("",) + schema.MEDIA_TYPES)
    parser.add_argument("--situation", default=None)
    parser.add_argument("--subject", default=None)
    parser.add_argument("--usage", default=None)
    parser.add_argument("--purpose", default=None)
    parser.add_argument("--application", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.form:
            payload = schema.build_input_form(args.project, task_id=args.task)
            payload["ok"] = True
            _emit(payload)
            return 0
        if args.example:
            context = {
                "situation": args.situation,
                "subject": args.subject,
                "usage": args.usage,
                "purpose": args.purpose,
                "application": args.application,
            }
            payload = schema.build_example_request(
                args.media, context, project_id=args.project
            )
            payload["ok"] = True
            _emit(payload)
            return 0
        if args.synthetic_report:
            report = synthetic.run_synthetic_evaluation()
            report["ok"] = bool(report["summary"]["all_passed"])
            _emit(report)
            return 0 if report["summary"]["all_passed"] else 1
        if args.verify:
            payload = _verify()
            _emit(payload)
            return 0 if payload["ok"] else 1
    except ValidationError as exc:
        text = str(exc)
        code = text.split(":", 1)[0] if ":" in text else "VALIDATION_ERROR"
        _emit(_error(code, text))
        return 2
    _emit(_error("NO_COMMAND", "choose one of --form/--example/--synthetic-report/--verify"))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
