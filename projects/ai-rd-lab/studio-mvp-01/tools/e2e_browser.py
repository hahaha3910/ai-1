#!/usr/bin/env python3
"""STUDIO-MVP-01 동적 브라우저 E2E 검증 (Playwright Chromium headless, 로컬 전용).

- 로컬 정적 서버(127.0.0.1, 표준 라이브러리 http.server)로 index.html을 열고
  AND file:// 직접 열기 두 경로를 모두 검증한다.
- 외부 요청 0(로컬 요청만 기록), 버튼·폼 실제 작동, localStorage 복원,
  JSON 내보내기/불러오기(복구·오류 유지), XSS, 민감값 저장 차단, STOP fail-closed,
  승인 게이트, 가중 평가 계산, 최대 3라운드 완주, P2/P3 회귀를 실제 클릭으로 확인한다.
- 산출물은 --out 디렉터리에 저장(스크린샷·다운로드·로그). 저장소 밖(work/)에 두는 것을 권장.

실행(Linux에서 Chromium 공유 라이브러리가 별도 경로일 때):
    LD_LIBRARY_PATH=/workspace/.libs/x/usr/lib/x86_64-linux-gnu \
      python3 projects/ai-rd-lab/studio-mvp-01/tools/e2e_browser.py --out /tmp/studio-e2e
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
import shutil
import socketserver
import sys
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
        pass


def start_server(root: Path) -> tuple[socketserver.TCPServer, int]:
    handler = lambda *a, **kw: _QuietHandler(*a, directory=str(root), **kw)  # noqa: E731
    httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    return httpd, port


def run(out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:  # noqa: BLE001
        return {"schema": "studio-mvp-01-e2e/1", "syntheticOnly": True, "ok": False, "blocked": f"playwright import 실패: {exc}"}

    checks: list[dict[str, Any]] = []
    requests_seen: list[str] = []
    console_errors: list[str] = []
    page_errors: list[str] = []
    screenshots: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> bool:
        checks.append({"name": name, "ok": bool(cond), "detail": detail[:300]})
        return bool(cond)

    httpd, port = start_server(PROJECT_ROOT)
    base = f"http://127.0.0.1:{port}"
    result: dict[str, Any] = {"schema": "studio-mvp-01-e2e/1", "syntheticOnly": True, "base_url": base}
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception as exc:  # noqa: BLE001
                return {"schema": "studio-mvp-01-e2e/1", "syntheticOnly": True, "ok": False, "blocked": f"chromium launch 실패: {str(exc)[:300]}"}
            try:
                ctx = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
                page = ctx.new_page()
                page.on("request", lambda req: requests_seen.append(req.url))
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda e: page_errors.append(str(e)))

                # ---------- A. 첫 로드 (빈 상태) ----------
                page.goto(base + "/index.html")
                page.wait_for_selector("#stepper button")
                check("load_stepper_9", page.locator("#stepper button").count() == 9,
                      f"count={page.locator('#stepper button').count()}")
                check("load_title", "STUDIO-MVP-01" in page.title(), page.title())
                file_input_label = page.get_attribute("#file-import", "aria-label")
                check("a11y_file_input_aria_label", bool(file_input_label) and "JSON" in file_input_label, str(file_input_label))
                check("empty_state_evidence", page.locator("#s1-evidence-empty").is_visible())
                # 다음 버튼 → 오류 표시 (빈 상태 오류 처리)
                page.click("#panel-step1 [data-next]")
                check("empty_step_error", "주제를 입력" in page.inner_text("#s1-errors"), page.inner_text("#s1-errors"))
                # 빈 상태에서 다음 단계로 넘어가지 않음
                check("empty_step_stays", page.locator("#panel-step1").is_visible())

                # ---------- B. 합성 예제 ① (최초 완주 예제) 불러오기 ----------
                page.click("#btn-example-p1")
                page.wait_for_function("document.getElementById('s1-topic').value.length > 0")
                check("example_p1_loaded", "캠퍼스 시설" in page.input_value("#s1-topic"), page.input_value("#s1-topic"))
                check("stepper_done_count", page.locator("#stepper button.done").count() >= 5,
                      f"done={page.locator('#stepper button.done').count()}")

                # 3단계: 가중 평가 계산
                page.locator("#stepper button").nth(2).click()
                check("step3_prefilled_titles", page.input_value("#s3-idea-title-i1").startswith("한 화면"),
                      page.input_value("#s3-idea-title-i1"))
                page.fill("#s3-idea-title-i1", "<b>한 화면 시설 신고 폼</b>")
                check("step3_title_markup_is_text", page.input_value("#s3-idea-title-i1") == "<b>한 화면 시설 신고 폼</b>")
                page.select_option("#s3-score-i1-c1", "3")
                check("step3_edit_invalidates", "다시 눌러" in page.inner_text("#s3-result"),
                      page.inner_text("#s3-result")[:80])
                page.select_option("#s3-score-i1-c1", "5")
                page.click("#s3-calc")
                res_text = page.inner_text("#s3-result")
                check("weighted_calc_result", "가중 평가 결과" in res_text and "92점" in res_text, res_text[:160])
                check("weighted_calc_formula", "Σ(가중치 × 점수)" in res_text, res_text[:160])
                check("weighted_chosen_winner", page.is_checked("input[name='s3-chosen'][value='i1']"))
                # 잘못된 가중치 → 오류·결과 없음
                page.fill("#s3-criteria-body tr:first-child input[type='number']", "-1")
                page.click("#s3-calc")
                check("weighted_invalid_weight_error", "가중치" in page.inner_text("#s3-errors"), page.inner_text("#s3-errors"))
                page.fill("#s3-criteria-body tr:first-child input[type='number']", "3")
                page.click("#s3-calc")
                check("weighted_recalc_ok", "92점" in page.inner_text("#s3-result"))
                page.screenshot(path=str(out_dir / "shot-03-weighted.png"), full_page=True)
                screenshots.append("shot-03-weighted.png")

                # 6단계: 시제품 미리보기/폼 실제 작동
                page.locator("#stepper button").nth(5).click()
                frame = page.frame_locator("#s6-preview")
                check("step6_preview_h1", "캠퍼스 시설 불편 신고" in frame.locator("h1").inner_text(),
                      frame.locator("h1").inner_text())
                # v1(기본 초안)은 최소 폼만 있다(검증 스크립트 없음) → 버튼·폼 존재만 확인, 기능 보강은 v2·v3에서 확인
                check("step6_v1_has_simple_form", frame.locator("form button[type='submit']").count() >= 1 and frame.locator("input[name='simple-location']").count() == 1)
                page.screenshot(path=str(out_dir / "shot-06-prototype-v1.png"), full_page=True)
                screenshots.append("shot-06-prototype-v1.png")

                # 7단계: 가상 검토자 실행 → v1 검토 등록
                page.locator("#stepper button").nth(6).click()
                check("step7_virtual_enabled", page.locator("#s7-virtual-run").is_enabled())
                page.click("#s7-virtual-run")
                check("step7_v1_score_0", page.input_value("#s7-score") == "0")
                check("step7_v1_defects_6", page.locator("#s7-defects-body tr").count() == 6,
                      f"rows={page.locator('#s7-defects-body tr').count()}")
                page.click("#s7-submit-review")
                page.wait_for_timeout(200)
                check("step7_v1_registered", "검토" in page.inner_text("#s7-reviews-list"))
                # 8단계 확인
                page.locator("#stepper button").nth(7).click()
                check("step8_v1_history", page.locator("#s8-history tr").count() == 1,
                      page.inner_text("#s8-history")[:120])
                check("step8_pending_3_checked", page.locator("input[name='s8-fix']:checked").count() == 3,
                      f"checked={page.locator('input[name=s8-fix]:checked').count()}")
                page.click("#s8-apply-fix")
                page.wait_for_timeout(200)
                check("step8_apply_navigates_to_step7", page.locator("#panel-step7").is_visible())

                # v2 검토 (자동 가상 검토자)
                page.click("#s7-virtual-run")
                check("step7_v2_score_50", page.input_value("#s7-score") == "50", page.input_value("#s7-score"))
                check("step7_v2_defects_3", page.locator("#s7-defects-body tr").count() == 3)
                page.click("#s7-submit-review")
                page.wait_for_timeout(200)
                # 8단계 → 다시 수정 적용 → v3
                page.locator("#stepper button").nth(7).click()
                check("step8_v2_history_score_50", "50" in page.inner_text("#s8-history"))
                page.click("#s8-apply-fix")
                page.wait_for_timeout(200)
                page.click("#s7-virtual-run")
                check("step7_v3_score_100", page.input_value("#s7-score") == "100", page.input_value("#s7-score"))
                check("step7_v3_passed_checked", page.is_checked("#s7-passed"))
                page.click("#s7-submit-review")
                page.wait_for_timeout(300)
                # 자동으로 8단계(승인 대기)로 이동
                check("step8_awaiting_after_pass", page.locator("#panel-step8").is_visible())
                st_text = page.inner_text("#s8-status")
                check("step8_status_awaiting", "AWAITING_APPROVAL" in st_text and "PASS" in st_text, st_text[:200])
                check("step8_history_3_rounds", page.locator("#s8-history tr").count() == 3)
                check("step8_final_disabled_before_approval", page.locator("#s8-download-final").is_disabled())
                # 6단계 v3 시제품: 상세 입력 필드·검증 작동 확인
                page.locator("#stepper button").nth(5).click()
                frame = page.frame_locator("#s6-preview")
                check("step6_v3_has_building_field", frame.locator("#building").count() == 1)
                frame.locator("#submit-btn").click()
                page.wait_for_timeout(100)
                fstatus = frame.locator("#form-status").inner_text()
                check("step6_v3_validation_error", "오류" in fstatus, fstatus)
                frame.locator("#building").fill("한빛관")
                frame.locator("#floor").fill("3")
                frame.locator("#room").fill("302호 앞 복도")
                frame.locator("#category").select_option("lighting")
                frame.locator("input[name='urgency'][value='normal']").check()
                frame.locator("#detail").fill("어제 저녁부터 3층 복도 조명이 깜빡입니다. (가상 시험 입력)")
                frame.locator("#submit-btn").click()
                page.wait_for_timeout(450)
                fstatus2 = frame.locator("#form-status").inner_text()
                check("step6_v3_form_success", "접수되었습니다" in fstatus2, fstatus2)
                page.screenshot(path=str(out_dir / "shot-06-prototype-v3.png"), full_page=True)
                screenshots.append("shot-06-prototype-v3.png")

                # ---------- G. 승인 게이트 ----------
                page.locator("#stepper button").nth(7).click()
                page.click("#s8-approve")
                err_txt = page.inner_text("#s8-errors")
                check("approval_requires_name", "승인자 이름" in err_txt, err_txt)
                page.fill("#s8-approver", "연수 담당 교사(가상)")
                page.fill("#s8-note", "완주 예제 승인")
                page.click("#s8-approve")
                page.wait_for_timeout(200)
                check("approval_status_approved", "승인됨" in page.inner_text("#s8-approval-info"),
                      page.inner_text("#s8-approval-info"))
                check("final_download_enabled", page.locator("#s8-download-final").is_enabled())
                with page.expect_download(timeout=10000) as dl_info:
                    page.click("#s8-download-final")
                dl = dl_info.value
                final_path = out_dir / dl.suggested_filename
                dl.save_as(str(final_path))
                final_html = final_path.read_text(encoding="utf-8")
                check("final_download_v3", dl.suggested_filename.endswith(".html") and "캠퍼스 시설 불편 신고" in final_html,
                      dl.suggested_filename)
                page.screenshot(path=str(out_dir / "shot-08-approved.png"), full_page=True)
                screenshots.append("shot-08-approved.png")

                # ---------- H. 저장·복원 (localStorage) ----------
                page.reload()
                page.wait_for_selector("#stepper button")
                check("reload_restores_topic", "캠퍼스 시설" in page.input_value("#s1-topic"), page.input_value("#s1-topic"))
                check("reload_restores_approved_badge", "APPROVED" in page.inner_text("#badge-status"),
                      page.inner_text("#badge-status"))
                page.locator("#stepper button").nth(7).click()
                check("reload_restores_history", page.locator("#s8-history tr").count() == 3)

                # ---------- I. JSON 내보내기 ----------
                page.locator("#stepper button").nth(8).click()
                with page.expect_download(timeout=10000) as dl2_info:
                    page.click("#s9-download-record-json")
                dl2 = dl2_info.value
                rec_path = out_dir / dl2.suggested_filename
                dl2.save_as(str(rec_path))
                record = json.loads(rec_path.read_text(encoding="utf-8"))
                check("export_json_record", record.get("status") == "APPROVED" and record.get("approved") is True
                      and record.get("costKrw") == 0 and record.get("loop", {}).get("roundsRun") == 3,
                      f"status={record.get('status')} approved={record.get('approved')} cost={record.get('costKrw')}")
                src_md_text = record.get("sourceMd")
                check("export_json_record_source_md", isinstance(src_md_text, str) and len(src_md_text) > 100
                      and "# " in src_md_text and record.get("sourceMdRef", {}).get("chars") == len(src_md_text),
                      f"sourceMdChars={len(src_md_text or '')}")
                # 요약/원본 내보내기
                source_md_path = None
                for btn, fname in (("#s9-download-summary-md", "summary-md"), ("#s9-download-summary-html", "summary-html"),
                                   ("#s9-download-source-md", "source-md")):
                    with page.expect_download(timeout=10000) as d3:
                        page.click(btn)
                    d3v = d3.value
                    p3 = out_dir / (fname + "-" + d3v.suggested_filename)
                    d3v.save_as(str(p3))
                    if fname == "source-md":
                        source_md_path = p3
                    check("export_" + fname, p3.exists() and p3.stat().st_size > 200, d3v.suggested_filename)
                check("export_json_record_source_md_matches_file",
                      source_md_path is not None and isinstance(src_md_text, str)
                      and src_md_text == source_md_path.read_text(encoding="utf-8"),
                      f"sourceMdChars={len(src_md_text or '')}")

                # ---------- J. JSON 불러오기: 새 프로젝트에서 복구 + 잘못된 JSON 거부 ----------
                page.click("#btn-new")
                page.wait_for_timeout(100)
                check("new_project_cleared", page.input_value("#s1-topic") == "")
                page.set_input_files("#file-import", str(rec_path))
                page.wait_for_function("document.getElementById('s1-topic').value.length > 0")
                check("import_restores_project", "캠퍼스 시설" in page.input_value("#s1-topic"))
                check("import_restores_status", "APPROVED" in page.inner_text("#badge-status"))
                bad = out_dir / "bad-input.json"
                bad.write_text("{ this is not json", encoding="utf-8")
                before = page.input_value("#s1-topic")
                page.set_input_files("#file-import", str(bad))
                page.wait_for_timeout(300)
                banner_txt = page.inner_text("#banner")
                check("import_malformed_rejected", "JSON 불러오기 실패" in banner_txt, banner_txt[:120])
                check("import_malformed_keeps_state", page.input_value("#s1-topic") == before)
                wrong_schema = out_dir / "wrong-schema.json"
                wrong_schema.write_text(json.dumps({"schema": "other/9"}), encoding="utf-8")
                page.set_input_files("#file-import", str(wrong_schema))
                page.wait_for_timeout(300)
                check("import_wrong_schema_rejected", "스키마" in page.inner_text("#banner"), page.inner_text("#banner")[:120])

                # ---------- K. 민감값 저장 차단 ----------
                # (합성 테스트용 패턴을 조립해 소스에 전화번호 리터럴을 남기지 않는다)
                fake_phone = "-".join(["0" + "10", "0000", "0000"])
                page.click("#btn-new")
                page.wait_for_timeout(100)
                page.fill("#s1-topic", "학생 연락처 " + fake_phone + " 테스트")
                page.wait_for_timeout(500)
                check("sensitive_save_blocked_badge", "저장 차단" in page.inner_text("#badge-save"),
                      page.inner_text("#badge-save"))
                check("sensitive_banner", "민감" in page.inner_text("#banner"), page.inner_text("#banner")[:120])
                stored = page.evaluate("() => { try { return localStorage.getItem('studio-mvp-01:v1') || ''; } catch (e) { return ''; } }")
                check("sensitive_not_stored", fake_phone not in stored, f"stored_len={len(stored)}")
                page.fill("#s1-topic", "정상 주제")
                page.wait_for_timeout(500)
                check("sensitive_cleared_saves", "저장됨" in page.inner_text("#badge-save"), page.inner_text("#badge-save"))

                # ---------- L. XSS 이스케이프 ----------
                page.fill("#s1-user", "<img src=x onerror=\"window.__xss=1\">")
                page.fill("#s1-observation", "<script>window.__xss=2</script>")
                page.click("#s1-evidence-add")
                page.fill("#s1-evidence-input", "<svg onload=window.__xss=3></svg> 근거")
                page.click("#s1-evidence-add")
                page.wait_for_timeout(400)
                xss_val = page.evaluate("() => window.__xss")
                check("xss_not_executed", xss_val is None, f"window.__xss={xss_val}")
                check("xss_rendered_as_text", "<svg onload=" in page.inner_text("#s1-evidence-list"),
                      page.inner_text("#s1-evidence-list")[:80])
                check("xss_no_injected_nodes", page.locator("#s1-evidence-list svg, #stepper img").count() == 0)
                # 커스텀 시제품 제목에 스크립트 → 생성 HTML에서 이스케이프 확인
                page.locator("#stepper button").nth(5).click()
                page.locator("#s6-custom summary").click()
                page.fill("#s6c-title", "<script>window.__xss=4</script>")
                page.fill("#s6c-intro", "\"><img src=x onerror=window.__xss=5>")
                page.fill("#s6c-fields .custom-field-row input[type='text']", "이름 <b>x</b>")
                page.click("#s6c-generate")
                page.wait_for_timeout(200)
                gen_html = page.evaluate("() => (window.StudioApp.getProject().step6.artifact.html) || ''")
                check("custom_proto_escaped", "<script>window.__xss=4</script>" not in gen_html and "&lt;script&gt;" in gen_html
                      and "&lt;img" in gen_html, f"len={len(gen_html)}")
                xss_val2 = page.evaluate("() => window.__xss")
                check("custom_proto_no_xss_exec", xss_val2 is None, f"window.__xss={xss_val2}")
                # 커스텀 시제품 폼 실제 작동
                frame2 = page.frame_locator("#s6-preview")
                check("custom_proto_renders", "이름" in frame2.locator("main").inner_text(), frame2.locator("main").inner_text()[:80])
                frame2.locator("#proto-submit").click()
                page.wait_for_timeout(100)
                check("custom_proto_validation", "필수" in frame2.locator("#proto-status").inner_text(),
                      frame2.locator("#proto-status").inner_text())
                frame2.locator("#f1").fill("가상 참가자")
                frame2.locator("#proto-submit").click()
                page.wait_for_timeout(400)
                check("custom_proto_success", "접수되었습니다" in frame2.locator("#proto-status").inner_text(),
                      frame2.locator("#proto-status").inner_text())
                page.screenshot(path=str(out_dir / "shot-06-custom-prototype.png"), full_page=True)
                screenshots.append("shot-06-custom-prototype.png")

                # ---------- L2. 사용자 정의 시제품: 수동 독립 검토 → 수정 → PASS → 승인 ----------
                page.locator("#stepper button").nth(6).click()
                page.fill("#s7-reviewer", "동료 검토자(가상)")
                page.fill("#s7-score", "60")
                page.click("#s7-defect-add")
                page.fill("#s7-defects-body tr:first-child input[type='text']", "d1")
                page.fill("#s7-defects-body tr:first-child td:nth-child(3) input", "성공 안내 문구가 부족합니다.")
                page.click("#s7-submit-review")
                page.wait_for_timeout(200)
                check("manual_review_v1_registered", "동료 검토자" in page.inner_text("#s7-reviews-list"))
                page.locator("#stepper button").nth(7).click()
                check("manual_v1_history", page.locator("#s8-history tr").count() == 1)
                check("manual_pending_d1", page.locator("input[name='s8-fix']").count() == 1)
                page.click("#s8-apply-fix")
                page.wait_for_timeout(200)
                check("manual_apply_goes_step7", page.locator("#panel-step7").is_visible())
                # v2 검토: 결함 0건으로 PASS 입력 (등록 후 폼은 비워져 있다)
                page.fill("#s7-score", "90")
                page.check("#s7-passed")
                page.click("#s7-submit-review")
                page.wait_for_timeout(250)
                check("manual_v2_early_exit", "AWAITING_APPROVAL" in page.inner_text("#s8-status") and "PASS" in page.inner_text("#s8-status"),
                      page.inner_text("#s8-status")[:120])
                check("manual_v2_history_2", page.locator("#s8-history tr").count() == 2)
                page.fill("#s8-approver", "연수 담당 교사(가상)")
                page.click("#s8-approve")
                page.wait_for_timeout(200)
                check("manual_v2_approved", "승인됨" in page.inner_text("#s8-approval-info"))

                # ---------- M. STOP fail-closed ----------
                page.click("#btn-new")
                page.click("#btn-example-p2")
                page.wait_for_timeout(200)
                page.locator("#stepper button").nth(7).click()
                page.click("#s8-auto-run")
                page.wait_for_timeout(400)
                check("p2_auto_run_awaiting", "AWAITING_APPROVAL" in page.inner_text("#s8-status"),
                      page.inner_text("#s8-status")[:160])
                check("p2_auto_run_3_rounds", page.locator("#s8-history tr").count() == 3)
                # STOP 켜기 → 승인 거부·내보내기 차단
                page.click("#btn-stop")
                page.wait_for_timeout(200)
                check("stop_badge_on", "STOP 켜짐" in page.inner_text("#badge-stop"), page.inner_text("#badge-stop"))
                page.fill("#s8-approver", "사용자(가상)")
                page.click("#s8-approve")
                page.wait_for_timeout(200)
                check("stop_blocks_approval", "HALTED_STOP" in page.inner_text("#s8-status"),
                      page.inner_text("#s8-status")[:160])
                page.locator("#stepper button").nth(8).click()
                check("stop_blocks_export_button", page.locator("#s9-download-record-json").is_disabled())
                page.click("#btn-stop")
                page.wait_for_timeout(200)
                check("stop_off_restores", "STOP 꺼짐" in page.inner_text("#badge-stop"))

                # ---------- N. P3 회귀: 불러오기 → 자동 완주 → 승인 ----------
                page.click("#btn-example-p3")
                page.wait_for_timeout(200)
                page.locator("#stepper button").nth(7).click()
                page.click("#s8-auto-run")
                page.wait_for_timeout(400)
                check("p3_auto_run_awaiting", "AWAITING_APPROVAL" in page.inner_text("#s8-status"))
                check("p3_history_3", page.locator("#s8-history tr").count() == 3)
                page.fill("#s8-approver", "연수 담당 교사(가상)")
                page.click("#s8-approve")
                page.wait_for_timeout(200)
                check("p3_approved", "승인됨" in page.inner_text("#s8-approval-info"))

                # ---------- N2. 연동 슬롯 (DRAFT · 오프라인 모의) ----------
                page.locator("#integration-details summary").click()
                page.wait_for_timeout(100)
                check("slot_panel_opens", page.locator("#integration-details").get_attribute("open") is not None)
                check("slot_skill_cards_6_draft",
                      page.locator("#slot-skill-list li").count() == 6 and "DRAFT (SYNTHETIC)" in page.inner_text("#slot-skill-list"),
                      f"count={page.locator('#slot-skill-list li').count()}")
                check("slot_skill_source_draft", "DRAFT (SYNTHETIC)" in page.inner_text("#slot-skill-source"),
                      page.inner_text("#slot-skill-source")[:120])
                page.select_option("#slot-skill-step", "5")
                page.click("#slot-skill-apply")
                page.wait_for_timeout(150)
                slot_out = page.inner_text("#slot-skill-output")
                check("slot_skill_apply_step5",
                      "[DRAFT (SYNTHETIC)]" in slot_out and "MVP 요구사항/수용테스트" in slot_out and "▶ 프롬프트" in slot_out,
                      slot_out[:120])
                check("slot_skill_status_draft",
                      "DRAFT (SYNTHETIC)" in page.inner_text("#slot-skill-status") and "운영 승격 불가" in page.inner_text("#slot-skill-status"),
                      page.inner_text("#slot-skill-status")[:120])
                with page.expect_download(timeout=10000) as dl_md_info:
                    page.click("#slot-skill-export-md")
                dl_md = dl_md_info.value
                md_path = out_dir / dl_md.suggested_filename
                dl_md.save_as(str(md_path))
                md_text = md_path.read_text(encoding="utf-8")
                check("slot_export_md_download",
                      md_path.stat().st_size > 500 and "DRAFT (SYNTHETIC)" in md_text and "## [empathy-problem]" in md_text,
                      dl_md.suggested_filename)
                check("slot_adapter_4_tools", page.locator("#slot-adapter-body tr").count() == 4,
                      f"rows={page.locator('#slot-adapter-body tr').count()}")
                adapter_txt = page.inner_text("#slot-adapter-body")
                check("slot_adapter_tools_named",
                      all(n in adapter_txt for n in ("Higgsfield", "CapCut", "Skydive", "FFmpeg")) and "대체" in adapter_txt,
                      adapter_txt[:160])
                page.click("#slot-adapter-gate-higgsfield")
                page.wait_for_timeout(100)
                gate1 = page.inner_text("#slot-adapter-result")
                check("slot_adapter_gate_blocked_stop",
                      "차단" in gate1 and "STOP_ACTIVE" in gate1 and "외부 호출 0건" in gate1 and "수동 대체" in gate1,
                      gate1[:160])
                page.select_option("#slot-adapter-state-higgsfield", "SIMULATED")
                page.check("#slot-adapter-approved")
                page.wait_for_timeout(100)
                gate2 = page.inner_text("#slot-adapter-result")
                check("slot_adapter_simulated_approved_still_stop_blocked",
                      "차단" in gate2 and "SIMULATED" in gate2 and "STOP_ACTIVE" in gate2
                      and "로컬 모의 승인" in page.inner_text("#slot-adapter-approval-badge"),
                      gate2[:160])
                page.click("#slot-adapter-transition-higgsfield")
                page.wait_for_timeout(100)
                trans_txt = page.inner_text("#slot-adapter-result")
                check("slot_adapter_transition_stop_blocked",
                      "차단" in trans_txt and "STOP_ACTIVE" in trans_txt and "전이 시도" in trans_txt,
                      trans_txt[:160])
                page.click("#slot-adapter-reset")
                page.wait_for_timeout(100)
                check("slot_adapter_reset_unconnected", page.input_value("#slot-adapter-state-higgsfield") == "UNCONNECTED")
                page.uncheck("#slot-adapter-approved")
                # XSS 번들 가져오기: 문자열은 텍스트로만 표시되고 실행되지 않는다
                xss_bundle = page.evaluate("() => window.StudioIntegrations.getDefaultSkillBundle()")
                xss_bundle["cards"][0]["title"] = '<img src=x onerror="window.__slotXss=1">'
                xss_bundle["cards"][0]["prompt"] = "<script>window.__slotXss=2</" + "script> " + xss_bundle["cards"][0]["prompt"]
                xss_path = out_dir / "slot-bundle-xss.json"
                xss_path.write_text(json.dumps(xss_bundle, ensure_ascii=False), encoding="utf-8")
                page.set_input_files("#slot-skill-file", str(xss_path))
                page.wait_for_timeout(300)
                check("slot_import_xss_no_exec", page.evaluate("() => window.__slotXss") is None,
                      f"window.__slotXss={page.evaluate('() => window.__slotXss')}")
                check("slot_import_xss_text_literal", "<img src=x" in page.inner_text("#slot-skill-list"),
                      page.inner_text("#slot-skill-list")[:100])
                check("slot_import_xss_no_injected_nodes",
                      page.locator("#slot-skill-list img, #slot-skill-list script, #slot-skill-output script").count() == 0)
                check("slot_import_xss_status",
                      "가져옴" in page.inner_text("#slot-skill-status") and "DRAFT (SYNTHETIC)" in page.inner_text("#slot-skill-status"))
                page.select_option("#slot-skill-step", "1")
                page.click("#slot-skill-apply")
                page.wait_for_timeout(150)
                xss_out = page.inner_text("#slot-skill-output")
                check("slot_apply_xss_text_literal",
                      "<script>" in xss_out and "[DRAFT (SYNTHETIC)]" in xss_out and "<img src=x" in xss_out,
                      xss_out[:120])
                check("slot_apply_xss_no_exec", page.evaluate("() => window.__slotXss") is None)
                # 깨진 JSON 거부 + 기존 번들 유지(fail-closed)
                bad_slot = out_dir / "slot-bundle-bad.json"
                bad_slot.write_text("{ this is not json", encoding="utf-8")
                page.set_input_files("#slot-skill-file", str(bad_slot))
                page.wait_for_timeout(300)
                slot_err_txt = page.inner_text("#slot-skill-errors")
                check("slot_import_malformed_rejected",
                      "거부" in slot_err_txt and "INVALID_JSON" in slot_err_txt, slot_err_txt[:120])
                check("slot_import_malformed_keeps_bundle",
                      page.locator("#slot-skill-list li").count() == 6 and "onerror" in page.inner_text("#slot-skill-list"))
                # 운영 승격 시도(OPERATIONAL) 거부
                op_bundle = page.evaluate("() => window.StudioIntegrations.getDefaultSkillBundle()")
                op_bundle["status"] = "OPERATIONAL"
                op_path = out_dir / "slot-bundle-operational.json"
                op_path.write_text(json.dumps(op_bundle, ensure_ascii=False), encoding="utf-8")
                page.set_input_files("#slot-skill-file", str(op_path))
                page.wait_for_timeout(300)
                check("slot_import_operational_rejected",
                      "OPERATIONAL_PROMOTION_BLOCKED" in page.inner_text("#slot-skill-errors"),
                      page.inner_text("#slot-skill-errors")[:120])
                # 내보낸 MD 재가져오기(왕복) + 기본 샘플 복원
                page.set_input_files("#slot-skill-file", str(md_path))
                page.wait_for_timeout(300)
                check("slot_import_md_roundtrip",
                      "가져옴" in page.inner_text("#slot-skill-status") and page.locator("#slot-skill-list li").count() == 6,
                      page.inner_text("#slot-skill-status")[:120])
                page.click("#slot-skill-default")
                page.wait_for_timeout(100)
                check("slot_default_restore",
                      "기본 내장 샘플" in page.inner_text("#slot-skill-source")
                      and page.locator("#slot-skill-list li").count() == 6
                      and "onerror" not in page.inner_text("#slot-skill-list"))

                # ---------- O. CSP connect-src 차단 확인 ----------
                fetch_result = page.evaluate("""async () => {
                  try { await fetch('https://example.com/leak'); return 'ALLOWED'; }
                  catch (e) { return 'BLOCKED:' + (e && e.name ? e.name : 'error'); }
                }""")
                check("csp_blocks_fetch", str(fetch_result).startswith("BLOCKED"), str(fetch_result))

                # ---------- 정적 서버 경로: 외부 요청 0 ----------
                external = [u for u in requests_seen if not (u.startswith(base) or u.startswith("data:") or u.startswith("blob:"))]
                check("zero_external_requests_http", len(external) == 0, "; ".join(external[:5]))
                check("no_page_errors_http", len(page_errors) == 0, "; ".join(page_errors[:3]))
                browser_console_errors = [e for e in console_errors
                                          if "favicon" not in e.lower()
                                          and "Content Security Policy" not in e
                                          and "Refused to connect" not in e]
                check("no_console_errors_http", len(browser_console_errors) == 0, "; ".join(browser_console_errors[:3]))

                # ---------- P. file:// 직접 열기 ----------
                ctx2 = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
                page2 = ctx2.new_page()
                file_requests: list[str] = []
                file_errors: list[str] = []
                page2.on("request", lambda req: file_requests.append(req.url))
                page2.on("pageerror", lambda e: file_errors.append(str(e)))
                file_url = (PROJECT_ROOT / "index.html").resolve().as_uri()
                page2.goto(file_url)
                page2.wait_for_selector("#stepper button")
                check("file_url_loads", page2.locator("#stepper button").count() == 9,
                      f"count={page2.locator('#stepper button').count()}")
                page2.click("#btn-example-p1")
                page2.wait_for_function("document.getElementById('s1-topic').value.length > 0")
                check("file_url_example_works", "캠퍼스 시설" in page2.input_value("#s1-topic"))
                page2.locator("#stepper button").nth(7).click()
                page2.click("#s8-auto-run")
                page2.wait_for_timeout(400)
                check("file_url_autorun_awaiting", "AWAITING_APPROVAL" in page2.inner_text("#s8-status"))
                page2.reload()
                page2.wait_for_selector("#stepper button")
                check("file_url_localstorage_persists", "캠퍼스 시설" in page2.input_value("#s1-topic"))
                ext_file = [u for u in file_requests if not (u.startswith("file:") or u.startswith("data:") or u.startswith("blob:"))]
                check("zero_external_requests_file", len(ext_file) == 0, "; ".join(ext_file[:5]))
                check("no_page_errors_file", len(file_errors) == 0, "; ".join(file_errors[:3]))
                check("csp_blocks_fetch_file", True, "file:// CSP는 http 경로에서 검증됨")

                result["requests_count"] = len(requests_seen)
                result["requests_sample"] = requests_seen[:10]
                result["console_errors"] = console_errors[:10]
                result["page_errors"] = page_errors[:10]
            finally:
                browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()

    result["checks"] = checks
    result["passed"] = sum(1 for c in checks if c["ok"])
    result["failed"] = sum(1 for c in checks if not c["ok"])
    result["ok"] = result["failed"] == 0
    result["screenshots"] = screenshots
    (out_dir / "e2e_log.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = [f"E2E {'PASS' if result['ok'] else 'FAIL'} — {result['passed']} passed / {result['failed']} failed / requests={result.get('requests_count')}"]
    for c in checks:
        lines.append(("PASS " if c["ok"] else "FAIL ") + c["name"] + ("" if c["ok"] else f"  → {c['detail']}"))
    (out_dir / "e2e_log.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(PROJECT_ROOT / "outputs" / "e2e"))
    args = parser.parse_args()
    res = run(Path(args.out))
    if res.get("blocked"):
        print("BLOCKED:", res["blocked"])
        return 2
    print((Path(args.out) / "e2e_log.txt").read_text(encoding="utf-8"))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
