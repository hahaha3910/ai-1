#!/usr/bin/env python3
"""STUDIO-MVP-01 키보드 초점 E2E (Playwright Chromium headless, 로컬 전용).

실제 키 입력으로 초점 이동을 확인한다. 합성 데이터만 사용하고 외부 요청은 0건이어야 한다.
실행: python tools/e2e_keyboard.py [--out 결과.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from e2e_browser import PROJECT_ROOT, start_server  # noqa: E402

ACTIVE = "() => { const e = document.activeElement; return e.id || e.getAttribute('aria-label') || e.tagName; }"
STEP_INDEX = "() => Array.prototype.indexOf.call(document.getElementById('stepper').children, document.activeElement)"


def run() -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    checks: list[dict[str, Any]] = []

    def check(name: str, got: Any, want: Any) -> None:
        checks.append({"name": name, "ok": got == want, "detail": f"got={got!r} want={want!r}"})

    httpd, port = start_server(PROJECT_ROOT)
    base = f"http://127.0.0.1:{port}"
    requests: list[str] = []
    errors: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_default_timeout(5000)
            page.on("request", lambda r: requests.append(r.url))
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/index.html")
            key = page.keyboard.press
            active = lambda: page.evaluate(ACTIVE)  # noqa: E731
            step = lambda: page.evaluate(STEP_INDEX)  # noqa: E731

            # 본문 바로가기: 첫 Tab → Enter → 본문
            key("Tab")
            check("skip_link_first", page.evaluate("() => document.activeElement.className"), "skip")
            key("Enter")
            check("skip_link_to_main", active(), "main")

            # 단계 표시: 화살표·Home·End·순환, 초점만 이동
            page.locator("#stepper button").nth(0).focus()
            key("ArrowRight")
            check("arrow_right", step(), 1)
            key("End")
            check("end", step(), 8)
            key("ArrowRight")
            check("arrow_right_wraps", step(), 0)
            key("ArrowLeft")
            check("arrow_left_wraps", step(), 8)
            key("Home")
            check("home", step(), 0)
            check("arrows_do_not_switch_step", page.locator("#panel-step1").is_visible(), True)
            key("Tab")
            check("tab_moves_forward", step(), 1)
            key("Shift+Tab")
            check("shift_tab_moves_back", step(), 0)
            key("ArrowRight")
            key("Enter")
            check("enter_opens_step", active(), "h-step2")
            page.locator("#stepper button").nth(2).focus()
            key("Space")
            check("space_opens_step", active(), "h-step3")
            page.locator("#panel-step3 [data-prev]").focus()
            key("Enter")
            check("prev_focuses_heading", active(), "h-step2")

            # 입력 오류 → 오류 영역
            page.locator("#panel-step2 [data-next]").focus()
            key("Enter")
            check("invalid_focuses_errors", active(), "s2-errors")
            check("invalid_shows_message", bool(page.inner_text("#s2-errors").strip()), True)

            # 근거 삭제: 가운데 → 마지막 → 남은 하나
            page.locator("#stepper button").nth(0).click()
            page.locator("#s1-evidence-input").focus()
            for t in ("가", "나", "다"):
                page.keyboard.insert_text(t)
                key("Enter")
            check("add_keeps_input_focus", active(), "s1-evidence-input")
            page.locator("#s1-evidence-list button").nth(1).focus()
            key("Enter")
            check("delete_middle", active(), "관찰 근거 2 삭제")
            key("Enter")
            check("delete_last_item", active(), "관찰 근거 1 삭제")
            key("Space")
            check("delete_only_item", active(), "h-step1")

            # 요구사항 삭제
            page.locator("#stepper button").nth(4).click()
            page.locator("#s5-req-add").focus()
            key("Enter")
            page.locator("#s5-req-add").focus()
            key("Enter")
            page.locator("#s5-req-body button").nth(1).focus()
            key("Enter")
            check("req_delete_stays_in_list", page.evaluate("() => !!document.activeElement.closest('#s5-req-body')"), True)

            # 업무 배정(역할 배정 기능이 있을 때만)
            if page.locator("#s5-asg-add").count():
                for i in range(2):
                    page.locator("#s5-asg-add").focus()
                    key("Enter")
                    check(f"asg_add_focuses_owner_{i}", active(), f"s5-asg-{i}-owner")
                page.locator("#s5-asg-1-delete").focus()
                key("Enter")
                check("asg_delete_last_to_neighbor", active(), "s5-asg-0-delete")
                key("Enter")
                check("asg_delete_only_to_heading", active(), "h-step5")

            # 스크롤 상자
            page.click("#btn-example-p1")
            page.locator("#stepper button").nth(7).click()
            page.click("#s8-auto-run")
            page.locator("#stepper button").nth(8).click()
            box = page.locator("#s9-summary-md")
            page.wait_for_timeout(200)
            box.focus()
            check("summary_box_focusable", active(), "s9-summary-md")
            if box.evaluate("e => e.scrollHeight > e.clientHeight"):
                key("End")
                page.wait_for_timeout(400)
                check("summary_box_scrolls_by_key", box.evaluate("e => e.scrollTop > 0"), True)

            check("zero_external_requests", [u for u in requests if not u.startswith((base, "data:", "blob:"))], [])
            check("no_page_errors", errors, [])
            browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
    failed = [c for c in checks if not c["ok"]]
    return {"schema": "studio-mvp-01-e2e-keyboard/1", "syntheticOnly": True, "ok": not failed,
            "passed": len(checks) - len(failed), "failed": len(failed), "checks": checks}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out")
    args = parser.parse_args()
    result = run()
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"KEYBOARD {'PASS' if result['ok'] else 'FAIL'} - {result['passed']} passed / {result['failed']} failed")
    for c in result["checks"]:
        if not c["ok"]:
            print("FAIL", c["name"], c["detail"])
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
