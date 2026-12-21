"""QUALITY-02 공통 비교 산출물용 가상 문제 3종 (오프라인·결정적 composer).

이 모듈은 외부 LLM/API 없이 0원으로 동작하는 시제품 생성기입니다.
각 문제는 다음을 제공합니다.

* ``Spec`` — 두 조건(조건 A/B)에 공통으로 주어지는 명세
* ``RubricEvaluator``용 ``Criterion`` 6개 — 독립 평가 기준
* ``composer(features)`` — 기능 집합에 따라 Markdown + HTML 산출물을 조합
* ``TemplateDrafter``(v1 초안) / ``FeatureFixer``(결함별 수정)
* ``oneshot()`` — 조건 A(일반 단일 AI 1회 초안): 평가/수정 없이 base + 일부 기능만 포함

모든 등장 기관·상호·메뉴·가격은 **가상 예시**입니다. 실제 전화번호·계정·통계·후기를
만들지 않습니다. 모든 기능은 표준 라이브러리만 사용합니다.
"""
from __future__ import annotations

import html as html_lib
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from quality_loop import (
    Artifact,
    Criterion,
    Defect,
    Evaluation,
    FixOutcome,
    RubricEvaluator,
    Spec,
)

FeatureSet = set[str]
Composer = Callable[[FeatureSet], Artifact]


# ---------------------------------------------------------------------------
# 공통 HTML 틀 / 유틸
# ---------------------------------------------------------------------------
def _page(title: str, css: str, body: str, script: str = "") -> str:
    safe_title = html_lib.escape(title)
    script_block = f"\n<script>\n{script}\n</script>" if script else ""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="ko">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{safe_title}</title>\n"
        f"<style>\n{css}\n</style>\n"
        "</head>\n"
        "<body>\n"
        f"{body}{script_block}\n"
        "</body>\n"
        "</html>\n"
    )


def _artifact(problem_id: str, features: FeatureSet, md: str, page: str) -> Artifact:
    return Artifact(
        content=md.strip() + "\n",
        html=page,
        metadata={"problem_id": problem_id, "features": sorted(features)},
    )


# ===========================================================================
# 문제 1: 캠퍼스 시설 불편 신고
# ===========================================================================
P1_ID = "problem-01-campus-facility-report"
P1_TITLE = "캠퍼스 시설 불편 신고 접수 안내 및 HTML 폼 (가상 문제)"

P1_FEATURES = [
    "scope_goal",
    "intake_fields",
    "privacy_anonymous",
    "process_sla",
    "validation_feedback",
    "accessibility_mobile",
]

P1_CHANGE_NOTES = {
    "scope_goal": "목적·대상(재학생·교직원)·신고 범위를 담은 안내 섹션 추가",
    "intake_fields": "위치(건물/층/호실)·시설 유형·긴급도·상세 설명·사진·연락처·익명 필드 표와 폼 추가",
    "privacy_anonymous": "익명 신고·최소 수집·제3자 미제공·보관/파기 안내 추가",
    "process_sla": "접수→담당 부서 배정→처리→완료 알림 4단계와 긴급도별 처리 기한 추가",
    "validation_feedback": "필수값 검증·성공/오류 안내·제출 중 버튼 비활성화(중복 제출 방지) 추가",
    "accessibility_mobile": "label 연결·건너뛰기 링크·포커스 표시·모바일 미디어쿼리 보강",
}


def _p1_field(
    label: str,
    fid: str,
    inner: str,
    *,
    a11y: bool,
    validate: bool,
    required: bool = False,
    hint: str = "",
) -> str:
    req_attr = " required" if (validate and required) else ""
    inner = inner.replace("__ID__", fid).replace("__REQ__", req_attr)
    if a11y:
        hint_id = f"{fid}-hint"
        described = f' aria-describedby="{hint_id}"' if hint else ""
        inner = inner.replace("__DESC__", described)
        hint_html = f'\n        <p class="hint" id="{hint_id}">{hint}</p>' if hint else ""
        star = " *" if required else " (선택)"
        return (
            f'      <div class="field">\n'
            f'        <label for="{fid}">{label}{star}</label>\n'
            f"        {inner}{hint_html}\n"
            f"      </div>"
        )
    inner = inner.replace("__DESC__", "")
    return (
        f'      <div class="field">\n'
        f'        <p class="label">{label}{" *" if required else " (선택)"}</p>\n'
        f"        {inner}\n"
        f"      </div>"
    )


def _p1_form_html(features: FeatureSet) -> str:
    has_fields = "intake_fields" in features
    a11y = "accessibility_mobile" in features
    validate = "validation_feedback" in features

    if not has_fields:
        return """
    <section class="card" id="report">
      <h2>불편 시설 신고</h2>
      <p>불편한 시설이 있으면 아래에 적어 주세요.</p>
      <form>
        <p>위치</p>
        <input type="text" name="simple-location">
        <p>내용</p>
        <textarea name="simple-detail"></textarea>
        <button type="submit">보내기</button>
      </form>
    </section>"""

    fields: list[str] = []
    fields.append(
        _p1_field(
            "건물",
            "building",
            '<input id="__ID__" name="building" type="text" placeholder="예: 한빛관" autocomplete="off"__REQ____DESC__>',
            a11y=a11y,
            validate=validate,
            required=True,
        )
    )
    fields.append(
        _p1_field(
            "층",
            "floor",
            '<input id="__ID__" name="floor" type="text" inputmode="numeric" placeholder="예: 3"__REQ____DESC__>',
            a11y=a11y,
            validate=validate,
            required=True,
        )
    )
    fields.append(
        _p1_field(
            "호실·구역",
            "room",
            '<input id="__ID__" name="room" type="text" placeholder="예: 302호 앞 복도"__REQ____DESC__>',
            a11y=a11y,
            validate=validate,
            required=True,
            hint="호실을 모르면 가까운 출입구나 층 안내판 기준으로 적어 주세요.",
        )
    )
    category = (
        '<select id="__ID__" name="category"__REQ____DESC__>\n'
        '          <option value="">선택해 주세요</option>\n'
        '          <option value="lighting">조명</option>\n'
        '          <option value="hvac">냉난방</option>\n'
        '          <option value="water">수도·배수</option>\n'
        '          <option value="wifi">무선 인터넷</option>\n'
        '          <option value="door">출입문·잠금장치</option>\n'
        '          <option value="elevator">엘리베이터</option>\n'
        '          <option value="other">기타</option>\n'
        "        </select>"
    )
    fields.append(
        _p1_field(
            "시설 유형",
            "category",
            category,
            a11y=a11y,
            validate=validate,
            required=True,
        )
    )
    req_attr = " required" if validate else ""
    urgency_radios = (
        '<div class="options" role="radiogroup" aria-label="긴급도">\n'
        '          <label class="opt"><input type="radio" name="urgency" value="urgent"__REQ__> 긴급</label>\n'
        '          <label class="opt"><input type="radio" name="urgency" value="normal"__REQ__> 보통</label>\n'
        '          <label class="opt"><input type="radio" name="urgency" value="low"__REQ__> 낮음</label>\n'
        "        </div>"
    ).replace("__REQ__", req_attr)
    if a11y:
        star = " *" if validate else " (선택)"
        fields.append(
            '      <fieldset class="field">\n'
            f"        <legend>긴급도{star}</legend>\n"
            f"        {urgency_radios}\n"
            "      </fieldset>"
        )
    else:
        fields.append(
            '      <div class="field">\n'
            '        <p class="label">긴급도 *</p>\n'
            f"        {urgency_radios}\n"
            "      </div>"
        )
    fields.append(
        _p1_field(
            "상세 설명",
            "detail",
            '<textarea id="__ID__" name="detail" rows="4" placeholder="언제부터 어떤 불편이 있었는지 적어 주세요."__REQ____DESC__></textarea>',
            a11y=a11y,
            validate=validate,
            required=True,
            hint="최소 10자 이상 적어 주세요.",
        )
    )
    fields.append(
        _p1_field(
            "사진 첨부",
            "photo",
            '<input id="__ID__" name="photo" type="file" accept="image/*"__REQ____DESC__>',
            a11y=a11y,
            validate=validate,
            required=False,
            hint="얼굴·학번 등 개인정보가 보이면 가린 뒤 올려 주세요. (최대 1장, 가상 시제품)",
        )
    )
    fields.append(
        _p1_field(
            "연락처",
            "contact",
            '<input id="__ID__" name="contact" type="tel" inputmode="tel" placeholder="처리 결과를 받을 연락처(선택)" autocomplete="off"__REQ____DESC__>',
            a11y=a11y,
            validate=validate,
            required=False,
            hint="익명으로 신고하면 연락처를 받지 않습니다.",
        )
    )
    anon_inner = '<input id="__ID__" name="anonymous" type="checkbox" value="yes"__REQ____DESC__>'
    if a11y:
        fields.append(
            '      <div class="field check">\n'
            f"        {anon_inner.replace('__ID__', 'anonymous').replace('__REQ__', '').replace('__DESC__', '')}\n"
            '        <label for="anonymous">익명으로 신고하기 (이름·연락처를 수집하지 않습니다)</label>\n'
            "      </div>"
        )
    else:
        fields.append(
            '      <div class="field check">\n'
            '        <p class="label">익명 신고</p>\n'
            f"        {anon_inner.replace('__ID__', 'anonymous').replace('__REQ__', '').replace('__DESC__', '')}\n"
            '        <span>익명으로 신고하기</span>\n'
            "      </div>"
        )

    status_html = (
        '\n        <div id="form-status" class="status" role="status" aria-live="polite"></div>'
        if validate
        else ""
    )
    return f"""
    <section class="card" id="report">
      <h2>불편 시설 신고서</h2>
      <p class="muted">* 표시는 필수 입력 항목입니다.</p>
      <form id="report-form" novalidate>
{chr(10).join(fields)}
        <div class="actions">
          <button id="submit-btn" type="submit">신고 접수</button>
        </div>{status_html}
      </form>
    </section>"""


_P1_CSS = """
* { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, -apple-system, "Apple SD Gothic Neo", "Malgun Gothic", sans-serif; color: #1f2933; background: #f5f7fa; line-height: 1.6; }
main { max-width: 760px; margin: 0 auto; padding: 24px 16px 48px; }
.hero, header:not(.hero) { max-width: 760px; margin: 0 auto; padding: 20px 16px 0; }
.card { background: #ffffff; border: 1px solid #d9e2ec; border-radius: 12px; padding: 24px; margin-bottom: 20px; }
h1 { font-size: 1.5rem; margin: 0 0 8px; }
h2 { font-size: 1.2rem; margin: 0 0 12px; }
.lead { color: #334e68; }
.muted, .hint { color: #52606d; font-size: 0.9rem; }
.field { margin-bottom: 16px; }
.label { font-weight: 600; margin: 0 0 6px; }
input[type="text"], input[type="tel"], select, textarea { width: 100%; padding: 10px 12px; border: 1px solid #9fb3c8; border-radius: 8px; font: inherit; background: #fff; }
.options { display: flex; flex-wrap: wrap; gap: 8px; }
.opt { display: inline-flex; align-items: center; gap: 6px; padding: 8px 12px; border: 1px solid #bcccdc; border-radius: 8px; }
.check { display: flex; align-items: center; gap: 8px; }
.actions { margin-top: 20px; }
button { background: #1f6feb; color: #ffffff; border: 0; border-radius: 8px; padding: 12px 20px; font: inherit; font-weight: 600; cursor: pointer; }
button:disabled { background: #8da2b5; cursor: not-allowed; }
.status { margin-top: 12px; min-height: 1.5em; font-weight: 600; color: #1a4d2e; }
.status.error { color: #8a1c1c; }
ol.steps li { margin-bottom: 6px; }
table { border-collapse: collapse; width: 100%; }
th, td { border: 1px solid #cbd5e1; padding: 8px; text-align: left; }
"""

_P1_A11Y_CSS = """
.skip { position: absolute; left: -9999px; top: 0; background: #1f6feb; color: #fff; padding: 8px 12px; }
.skip:focus { left: 8px; z-index: 10; }
:focus-visible { outline: 3px solid #0b3d91; outline-offset: 2px; }
input:focus-visible, select:focus-visible, textarea:focus-visible, button:focus-visible { outline: 3px solid #0b3d91; outline-offset: 2px; }
@media (max-width: 640px) {
  main { padding: 12px 10px 32px; }
  .card { padding: 16px; }
  button, .opt { min-height: 44px; }
  .options { flex-direction: column; align-items: stretch; }
}
"""

_P1_VAL_CSS = """
.invalid { border-color: #b42318 !important; }
"""

_P1_SCRIPT = """
(function () {
  var form = document.getElementById('report-form');
  var statusEl = document.getElementById('form-status');
  var btn = document.getElementById('submit-btn');
  var submitting = false;
  var requiredIds = ['building', 'floor', 'room', 'category', 'detail'];

  function setStatus(message, isError) {
    statusEl.textContent = message;
    statusEl.classList.toggle('error', !!isError);
  }

  form.addEventListener('submit', function (ev) {
    ev.preventDefault();
    if (submitting) { return; }
    var firstInvalid = null;
    requiredIds.forEach(function (id) {
      var el = document.getElementById(id);
      var empty = !el || !el.value || !el.value.trim();
      if (el) { el.classList.toggle('invalid', empty); }
      if (empty && !firstInvalid) { firstInvalid = el; }
    });
    var urgency = form.querySelector('input[name="urgency"]:checked');
    if (!urgency) {
      if (!firstInvalid) { firstInvalid = form.querySelector('input[name="urgency"]'); }
      setStatus('오류: 긴급도를 선택해 주세요.', true);
    }
    if (firstInvalid) {
      setStatus(statusEl.textContent || '오류: 필수 항목을 모두 입력해 주세요.', true);
      if (firstInvalid.focus) { firstInvalid.focus(); }
      return;
    }
    submitting = true;
    btn.disabled = true;
    btn.textContent = '제출 중…';
    setStatus('제출 중입니다…', false);
    window.setTimeout(function () {
      submitting = false;
      btn.disabled = false;
      btn.textContent = '신고 접수';
      setStatus('접수되었습니다. 가상 접수번호 HB-0000 (오프라인 시제품이라 실제 전송은 없습니다).', false);
    }, 300);
  });

  document.getElementById('anonymous').addEventListener('change', function (ev) {
    var contact = document.getElementById('contact');
    if (ev.target.checked) {
      contact.value = '';
      contact.disabled = true;
    } else {
      contact.disabled = false;
    }
  });
})();
"""


def p1_compose(features: FeatureSet) -> Artifact:
    md_parts: list[str] = ["# 캠퍼스 시설 불편 신고"]
    has = features.__contains__

    if has("scope_goal"):
        md_parts.append(
            "> 가상 시제품 안내: 이 문서와 HTML은 한빛대학교(가상)의 시설 신고 흐름을 설명하는 예시이며 실제 학교 시스템과 연결되지 않습니다.\n\n"
            "## 1. 목적과 대상\n"
            "- **목적**: 캠퍼스 시설 불편을 빠르게 접수하고 담당 부서가 처리 상태를 알 수 있도록 한다.\n"
            "- **대상**: 한빛대학교 재학생·교직원\n"
            "- **신고 범위**: 교내 건물의 조명, 냉난방, 수도·배수, 무선 인터넷, 출입문·잠금장치, 엘리베이터, 강의실·화장실 비품\n"
            "- **운영 원칙**: 접수 즉시 담당 부서를 지정하고, 처리 단계를 신고자에게 안내한다."
        )
    else:
        md_parts.append("불편한 시설이 있으면 아래 양식으로 적어 주세요.\n\n- 위치:\n- 내용:")

    if has("intake_fields"):
        md_parts.append(
            "## 2. 입력 항목\n"
            "| 항목 | 필수 | 설명 |\n|---|---|---|\n"
            "| 위치(건물) | 필수 | 예: 한빛관 |\n"
            "| 위치(층) | 필수 | 예: 3 |\n"
            "| 위치(호실·구역) | 필수 | 예: 302호 앞 복도 |\n"
            "| 시설 유형 | 필수 | 조명·냉난방·수도·무선 인터넷·출입문·엘리베이터·기타 |\n"
            "| 긴급도 | 필수 | 긴급·보통·낮음 |\n"
            "| 상세 설명 | 필수 | 10자 이상, 언제부터 어떤 불편이 있었는지 |\n"
            "| 사진 첨부 | 선택 | 1장, 개인정보가 보이면 가림 |\n"
            "| 연락처 | 선택 | 처리 결과 알림용, 익명 신고 시 수집하지 않음 |\n"
            "| 익명 신고 | 선택 | 체크 시 이름·연락처 미수집 |"
        )

    if has("process_sla"):
        md_parts.append(
            "## 3. 접수·처리 절차와 처리 기한\n"
            "1. **접수**: 신고서 제출 시 접수번호를 발급한다.\n"
            "2. **담당 부서 배정**: 시설 유형에 따라 시설관리팀 또는 정보전산팀에 배정한다.\n"
            "3. **처리**: 담당자가 현장 확인 후 조치하고 처리 상태를 갱신한다.\n"
            "4. **완료 알림**: 완료 시 접수 화면과 연락처(입력한 경우)로 결과를 안내한다.\n\n"
            "| 긴급도 | 처리 기한(가상 시제품 기준) |\n|---|---|\n"
            "| 긴급 | 접수 후 24시간 이내 |\n"
            "| 보통 | 3영업일 이내 |\n"
            "| 낮음 | 7영업일 이내 |\n\n"
            "처리 상태는 `접수 → 배정 → 처리 중 → 완료` 4단계로 표시한다."
        )

    if has("privacy_anonymous"):
        md_parts.append(
            "## 4. 익명 신고와 개인정보 보호\n"
            "- **익명 신고**: '익명으로 신고하기'를 선택하면 이름·연락처를 수집하지 않는다.\n"
            "- **최소 수집**: 연락처는 선택 항목이며 처리 결과 알림 목적으로만 사용한다.\n"
            "- **제3자 제공 없음**: 수집한 정보는 시설 처리 담당 부서 외에 제공하지 않는다.\n"
            "- **보관·파기**: 처리 완료 후 목적 달성 시까지 보관하고 지체 없이 파기한다(가상 시제품 기준).\n"
            "- **사진 주의**: 얼굴·학번 등 개인정보가 보이는 사진은 가려서 첨부하도록 안내한다."
        )

    if has("validation_feedback"):
        md_parts.append(
            "## 5. 입력 검증과 제출 안내\n"
            "- 필수 항목(건물·층·호실·시설 유형·긴급도·상세 설명)이 비어 있으면 첫 오류 항목으로 포커스를 이동하고 오류 메시지를 표시한다.\n"
            "- 제출 중에는 버튼을 비활성화해 **중복 제출 방지**를 보장한다.\n"
            "- 성공 시 가상 접수번호(HB-0000)와 다음 안내를 표시하고, 실패·검증 오류 시 `role=\"status\"` 영역에 오류를 알린다."
        )

    if has("accessibility_mobile"):
        md_parts.append(
            "## 6. 접근성과 모바일 사용성\n"
            "- 모든 입력에 `<label for>`를 연결하고, 힌트는 `aria-describedby`로 연결한다.\n"
            "- 건너뛰기 링크, `:focus-visible` 포커스 표시, 충분한 색 대비(4.5:1 이상)를 적용한다.\n"
            "- 640px 이하 화면에서 1열로 접히고 버튼·선택지는 최소 44px 높이를 유지한다.\n"
            "- 키보드만으로 모든 항목을 입력·제출할 수 있다."
        )

    if not any(k in features for k in ("scope_goal", "intake_fields", "process_sla", "privacy_anonymous", "validation_feedback", "accessibility_mobile")):
        md = "\n\n".join(md_parts)
    else:
        md = "\n\n".join(md_parts)

    body_parts: list[str] = []
    if "accessibility_mobile" in features:
        body_parts.append('<a class="skip" href="#report-form">본문 바로가기</a>')
    if "scope_goal" in features:
        body_parts.append(
            '<header class="hero" id="guide">\n'
            "  <h1>캠퍼스 시설 불편 신고</h1>\n"
            '  <p class="lead">한빛대학교(가상) 재학생·교직원이 교내 시설 불편을 접수하면 담당 부서가 처리 상태를 안내합니다.</p>\n'
            '  <p class="muted">신고 범위: 조명·냉난방·수도·무선 인터넷·출입문·엘리베이터·강의실 비품</p>\n'
            "</header>"
        )
    else:
        body_parts.append('<header><h1>캠퍼스 시설 불편 신고</h1></header>')

    body_parts.append('<main id="main">')
    body_parts.append(_p1_form_html(features))

    if "process_sla" in features:
        body_parts.append(
            '<section class="card" id="process">\n'
            "  <h2>접수·처리 절차와 처리 기한</h2>\n"
            '  <ol class="steps">\n'
            "    <li><strong>접수</strong>: 신고서 제출 시 접수번호 발급</li>\n"
            "    <li><strong>담당 부서 배정</strong>: 시설 유형에 따라 시설관리팀 또는 정보전산팀 배정</li>\n"
            "    <li><strong>처리</strong>: 현장 확인 후 조치 및 상태 갱신</li>\n"
            "    <li><strong>완료 알림</strong>: 완료 시 결과 안내</li>\n"
            "  </ol>\n"
            "  <table>\n"
            "    <caption>긴급도별 처리 기한(가상 시제품 기준)</caption>\n"
            "    <thead><tr><th scope=\"col\">긴급도</th><th scope=\"col\">처리 기한</th></tr></thead>\n"
            "    <tbody>\n"
            "      <tr><td>긴급</td><td>접수 후 24시간 이내</td></tr>\n"
            "      <tr><td>보통</td><td>3영업일 이내</td></tr>\n"
            "      <tr><td>낮음</td><td>7영업일 이내</td></tr>\n"
            "    </tbody>\n"
            "  </table>\n"
            "</section>"
        )

    if "privacy_anonymous" in features:
        body_parts.append(
            '<section class="card" id="privacy">\n'
            "  <h2>익명 신고와 개인정보 보호</h2>\n"
            "  <ul>\n"
            "    <li>익명 신고를 선택하면 이름·연락처를 수집하지 않습니다.</li>\n"
            "    <li>연락처는 선택 항목이며 처리 결과 알림 목적으로만 사용합니다.</li>\n"
            "    <li>수집한 개인정보는 처리 담당 부서 외 제3자에게 제공하지 않습니다.</li>\n"
            "    <li>처리 완료 후 목적 달성 시까지 보관하고 지체 없이 파기합니다(가상 시제품 기준).</li>\n"
            "    <li>사진에 얼굴·학번 등 개인정보가 보이면 가려서 올려 주세요.</li>\n"
            "  </ul>\n"
            "</section>"
        )

    body_parts.append("</main>")

    css = _P1_CSS
    if "accessibility_mobile" in features:
        css += _P1_A11Y_CSS
    if "validation_feedback" in features:
        css += _P1_VAL_CSS
    script = _P1_SCRIPT if "validation_feedback" in features else ""
    page = _page("캠퍼스 시설 불편 신고 (가상 시제품)", css, "\n".join(body_parts), script)
    return _artifact(P1_ID, features, md, page)


def p1_criteria() -> list[Criterion]:
    def scope_goal(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 1. 목적과 대상" in md
            and "재학생·교직원" in md
            and "신고 범위" in md
            and 'id="guide"' in page
            and "한빛대학교" in page
        )

    def intake_fields(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        names = ("building", "floor", "room", "category", "urgency", "detail", "photo", "contact", "anonymous")
        return (
            "## 2. 입력 항목" in md
            and "| 위치(건물) | 필수 |" in md
            and "| 긴급도 | 필수 |" in md
            and all(f'name="{n}"' in page for n in names)
        )

    def process_sla(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 3. 접수·처리 절차와 처리 기한" in md
            and "담당 부서 배정" in md
            and "24시간 이내" in md
            and "3영업일 이내" in md
            and 'id="process"' in page
            and "24시간 이내" in page
        )

    def privacy_anonymous(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 4. 익명 신고와 개인정보 보호" in md
            and "익명" in md
            and "제3자" in md
            and "파기" in md
            and 'id="privacy"' in page
            and "익명 신고" in page
            and "개인정보" in page
        )

    def validation_feedback(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 5. 입력 검증과 제출 안내" in md
            and "중복 제출 방지" in md
            and 'role="status"' in page
            and 'aria-live="polite"' in page
            and 'id="form-status"' in page
            and "btn.disabled = true" in page
            and "addEventListener('submit'" in page
            and " required" in page
        )

    def accessibility_mobile(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 6. 접근성과 모바일 사용성" in md
            and "키보드" in md
            and "@media" in page
            and ":focus-visible" in page
            and '<label for="' in page
            and "aria-describedby" in page
            and 'class="skip"' in page
            and 'name="viewport"' in page
        )

    return [
        Criterion("scope_goal", "목적·대상·범위", 1.0, "critical", scope_goal,
                  "목적·대상(재학생·교직원)·신고 범위가 명확하지 않습니다.", "안내 섹션 추가"),
        Criterion("intake_fields", "핵심 입력 필드", 1.0, "critical", intake_fields,
                  "위치·시설 유형·긴급도·설명·사진·연락처·익명 입력 필드가 부족합니다.", "입력 항목 표와 폼 추가"),
        Criterion("privacy_anonymous", "익명·개인정보 보호", 1.0, "critical", privacy_anonymous,
                  "익명 신고와 개인정보 최소 수집·파기 안내가 없습니다.", "개인정보 안내 추가"),
        Criterion("process_sla", "처리 절차·기한", 1.0, "major", process_sla,
                  "접수→배정→처리→완료 단계와 긴급도별 처리 기한이 없습니다.", "절차와 SLA 추가"),
        Criterion("validation_feedback", "검증·제출 피드백", 1.0, "major", validation_feedback,
                  "필수값 검증·성공/오류 안내·중복 제출 방지가 없습니다.", "검증 스크립트와 상태 영역 추가"),
        Criterion("accessibility_mobile", "접근성·모바일", 1.0, "major", accessibility_mobile,
                  "label 연결·포커스 표시·모바일 대응이 부족합니다.", "접근성/반응형 보강"),
    ]


P1_SPEC = Spec(
    spec_id="QUALITY-02-P1",
    title=P1_TITLE,
    statement=(
        "한빛대학교(가상) 학생·교직원이 캠퍼스 시설 불편을 신고할 수 있는 안내 문서와 "
        "오프라인 단일 HTML 폼 시제품을 만든다. 모바일 우선이며 개인정보를 최소 수집하고 "
        "익명 신고를 지원해야 한다. 실제 전화번호·통계·후기 등 확인되지 않은 정보를 만들지 않는다."
    ),
    requirements=[
        "목적·대상·신고 범위 명시",
        "위치(건물/층/호실)·시설 유형·긴급도·상세 설명·사진(선택)·연락처(선택)·익명 신고 입력",
        "접수→담당 부서 배정→처리→완료 알림 절차와 긴급도별 처리 기한",
        "익명 신고·개인정보 최소 수집·제3자 미제공·파기 안내",
        "필수값 검증·제출 성공/오류 안내·중복 제출 방지",
        "접근성(label, 키보드, 대비)과 모바일 반응형",
    ],
    metadata={"fictional": True, "institution": "한빛대학교(가상)"},
)


# ===========================================================================
# 문제 2: 학생 팀 일정 조율
# ===========================================================================
P2_ID = "problem-02-team-schedule"
P2_TITLE = "학생 팀 일정 조율 도우미 — 가능 시간 수집·공통 슬롯 계산 (가상 문제)"

P2_FEATURES = [
    "goal_users_scenario",
    "time_input_structure",
    "common_slot_ranking",
    "edge_cases",
    "share_privacy",
    "accessibility_mobile",
]

P2_CHANGE_NOTES = {
    "goal_users_scenario": "목표·사용자(4~6명 학생 팀)·사용 시나리오 섹션 추가",
    "time_input_structure": "요일×시간대 20개 슬롯 표와 팀원 이름 입력·다중 선택 UI 추가",
    "common_slot_ranking": "가능 인원 집계·동률 규칙·상위 3개 추천과 JS 계산 로직 추가",
    "edge_cases": "이름/슬롯 미입력·중복 이름·1명만 입력·전원 공통 없음 예외 안내 추가",
    "share_privacy": "결과 요약 복사 버튼과 로컬 전용·개인정보 비전송 안내 추가",
    "accessibility_mobile": "label·fieldset/legend·aria-live·포커스 표시·모바일 미디어쿼리 보강",
}

_P2_CSS = """
* { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, -apple-system, "Apple SD Gothic Neo", "Malgun Gothic", sans-serif; color: #16202a; background: #f4f7fb; line-height: 1.55; }
main { max-width: 900px; margin: 0 auto; padding: 20px 14px 48px; }
.card { background: #fff; border: 1px solid #d7e0ea; border-radius: 12px; padding: 20px; margin-bottom: 16px; }
h1 { font-size: 1.45rem; margin: 0 0 6px; }
h2 { font-size: 1.1rem; margin: 0 0 10px; }
.muted { color: #52606d; font-size: 0.92rem; }
.row { display: flex; flex-wrap: wrap; gap: 8px; align-items: end; }
input[type="text"] { padding: 10px 12px; border: 1px solid #9fb3c8; border-radius: 8px; font: inherit; min-width: 220px; }
button { background: #2457c5; color: #fff; border: 0; border-radius: 8px; padding: 10px 16px; font: inherit; font-weight: 600; cursor: pointer; }
button.secondary { background: #e8eef7; color: #16325c; border: 1px solid #b8c7dc; }
button:disabled { opacity: 0.6; cursor: not-allowed; }
.slot-grid { display: grid; gap: 6px; margin-top: 10px; }
.slot-row { display: grid; grid-template-columns: 54px repeat(4, 1fr); gap: 6px; align-items: center; }
.slot-check-label { display: flex; align-items: center; gap: 6px; padding: 8px; border: 1px solid #cbd5e1; border-radius: 8px; background: #fbfdff; }
.day { font-weight: 700; text-align: center; }
.member-list { list-style: none; padding: 0; margin: 10px 0 0; }
.member-list li { padding: 8px 10px; border: 1px solid #d7e0ea; border-radius: 8px; margin-bottom: 6px; }
.ranking { margin: 8px 0 0; padding-left: 20px; }
.empty-state { color: #52606d; font-style: italic; }
.status { margin-top: 8px; min-height: 1.4em; font-weight: 600; color: #164a2c; }
.status.error { color: #9b1c1c; }
"""

_P2_A11Y_CSS = """
.skip { position: absolute; left: -9999px; top: 0; background: #2457c5; color: #fff; padding: 8px 12px; }
.skip:focus { left: 8px; z-index: 10; }
:focus-visible { outline: 3px solid #0b3d91; outline-offset: 2px; }
input:focus-visible, button:focus-visible { outline: 3px solid #0b3d91; outline-offset: 2px; }
@media (max-width: 640px) {
  main { padding: 12px 8px 32px; }
  .card { padding: 14px; }
  .slot-row { grid-template-columns: 40px repeat(2, 1fr); }
  input[type="text"] { min-width: 0; width: 100%; }
  button, .slot-check-label { min-height: 44px; }
  .row { flex-direction: column; align-items: stretch; }
}
"""

_P2_SLOTS = [
    "월 09-12", "월 12-15", "월 15-18", "월 18-21",
    "화 09-12", "화 12-15", "화 15-18", "화 18-21",
    "수 09-12", "수 12-15", "수 15-18", "수 18-21",
    "목 09-12", "목 12-15", "목 15-18", "목 18-21",
    "금 09-12", "금 12-15", "금 15-18", "금 18-21",
]


def _p2_slots_grid(features: FeatureSet) -> str:
    a11y = "accessibility_mobile" in features
    days = [("월", _P2_SLOTS[0:4]), ("화", _P2_SLOTS[4:8]), ("수", _P2_SLOTS[8:12]),
            ("목", _P2_SLOTS[12:16]), ("금", _P2_SLOTS[16:20])]
    rows: list[str] = []
    idx = 0
    for day, slots in days:
        cells: list[str] = [f'<div class="day">{day}</div>']
        for slot in slots:
            cid = f"slot-{idx}"
            if a11y:
                cells.append(
                    f'<label class="slot-check-label" for="{cid}">'
                    f'<input class="slot-check" id="{cid}" type="checkbox" data-slot="{slot}" value="{slot}">'
                    f"<span>{slot.split(' ')[1]}</span></label>"
                )
            else:
                cells.append(
                    f'<span class="slot-check-label">'
                    f'<input class="slot-check" id="{cid}" type="checkbox" data-slot="{slot}" value="{slot}">'
                    f"<span>{slot.split(' ')[1]}</span></span>"
                )
            idx += 1
        rows.append('        <div class="slot-row">' + "".join(cells) + "</div>")
    return "\n".join(rows)


def _p2_script(features: FeatureSet) -> str:
    if "time_input_structure" not in features:
        return ""
    ranking = "common_slot_ranking" in features
    edge = "edge_cases" in features
    share = "share_privacy" in features
    parts: list[str] = []
    parts.append("""
(function () {
  var SLOTS = __SLOTS__;
  var members = [];
  var nameInput = document.getElementById('member-name');
  var addBtn = document.getElementById('add-member');
  var memberList = document.getElementById('member-list');
  var statusEl = document.getElementById('form-status');
  var emptyEl = document.getElementById('empty-state');

  function setStatus(message, isError) {
    if (!statusEl) { return; }
    statusEl.textContent = message;
    statusEl.classList.toggle('error', !!isError);
  }

  function selectedSlots() {
    return Array.prototype.slice.call(document.querySelectorAll('.slot-check:checked'))
      .map(function (el) { return el.getAttribute('data-slot'); });
  }

  function resetSlots() {
    Array.prototype.slice.call(document.querySelectorAll('.slot-check')).forEach(function (el) {
      el.checked = false;
    });
  }
""".replace("__SLOTS__", repr(_P2_SLOTS)))
    if ranking:
        parts.append("""
  function computeRanking() {
    var counts = {};
    SLOTS.forEach(function (slot) { counts[slot] = 0; });
    members.forEach(function (m) {
      m.slots.forEach(function (slot) { counts[slot] = (counts[slot] || 0) + 1; });
    });
    var ranked = SLOTS.map(function (slot, i) { return { slot: slot, count: counts[slot], order: i }; })
      .filter(function (x) { return x.count > 0; })
      .sort(function (a, b) { return (b.count - a.count) || (a.order - b.order); });
    return ranked;
  }

  function renderRanking() {
    var listEl = document.getElementById('ranking-list');
    if (!listEl) { return; }
    listEl.innerHTML = '';
    if (members.length === 0) {
      if (emptyEl) { emptyEl.textContent = '아직 등록된 팀원이 없습니다. 이름과 가능한 시간을 입력해 주세요.'; }
      return;
    }
    if (emptyEl) { emptyEl.textContent = ''; }
    var ranked = computeRanking();
    if (ranked.length === 0) {
      if (emptyEl) { emptyEl.textContent = '공통 가능한 시간이 없습니다.'; }
      return;
    }
    if (ranked[0].count < members.length && emptyEl) {
      emptyEl.textContent = '전원 공통 시간은 없습니다. 최다 가능 시간을 참고해 주세요.';
    }
    ranked.slice(0, 3).forEach(function (item) {
      var li = document.createElement('li');
      var all = item.count === members.length ? ' — 전원 가능' : '';
      li.textContent = item.slot + ' (' + item.count + '/' + members.length + '명)' + all;
      listEl.appendChild(li);
    });
  }
""")
    else:
        parts.append("""
  function renderRanking() {}
""")
    parts.append("""
  function renderMembers() {
    if (!memberList) { return; }
    memberList.innerHTML = '';
    members.forEach(function (m) {
      var li = document.createElement('li');
      li.textContent = m.name + ' — ' + (m.slots.length ? m.slots.join(', ') : '선택한 시간 없음');
      memberList.appendChild(li);
    });
  }

  if (addBtn && nameInput) {
    addBtn.addEventListener('click', function () {
      var name = (nameInput.value || '').trim();
      var slots = selectedSlots();
      if (!name) {
        setStatus('이름을 입력해 주세요.', true);
        nameInput.focus();
        return;
      }
      if (members.some(function (m) { return m.name === name; })) {
        setStatus('이미 등록된 이름입니다.', true);
        nameInput.focus();
        return;
      }
      if (slots.length === 0) {
        setStatus('가능한 시간을 하나 이상 선택해 주세요.', true);
        return;
      }
      members.push({ name: name, slots: slots });
      nameInput.value = '';
      resetSlots();
      setStatus(name + ' 님의 가능 시간을 추가했습니다.', false);
      renderMembers();
      renderRanking();
      if (members.length === 1 && emptyEl) {
        emptyEl.textContent = '현재 팀원 1명의 가능 시간만 입력되었습니다.';
      }
      nameInput.focus();
    });
  }
""")
    if share:
        parts.append("""
  function buildSummary() {
    var lines = ['[팀 일정 조율 결과 요약]'];
    members.forEach(function (m) { lines.push('- ' + m.name + ': ' + m.slots.join(', ')); });
    var ranked = computeRanking();
    if (ranked.length) {
      lines.push('추천 시간(가능 인원 순, 동률은 이른 시간 우선):');
      ranked.slice(0, 3).forEach(function (x) {
        lines.push('  ' + x.slot + ' (' + x.count + '/' + members.length + '명' + (x.count === members.length ? ', 전원 가능' : '') + ')');
      });
    } else {
      lines.push('아직 공통 가능한 시간이 없습니다.');
    }
    return lines.join('\\n');
  }

  var copyBtn = document.getElementById('copy-summary');
  if (copyBtn) {
    copyBtn.addEventListener('click', function () {
      var text = buildSummary();
      var out = document.getElementById('summary-output');
      if (out) { out.textContent = text; }
      function fallbackCopy() {
        var ta = document.createElement('textarea');
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        try { document.execCommand('copy'); } catch (e) {}
        document.body.removeChild(ta);
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(function () {
          setStatus('결과 요약을 클립보드에 복사했습니다.', false);
        }, function () {
          fallbackCopy();
          setStatus('결과 요약을 복사했습니다(대체 방식).', false);
        });
      } else {
        fallbackCopy();
        setStatus('결과 요약을 복사했습니다(대체 방식).', false);
      }
    });
  }
""")
    parts.append("\n})();\n")
    return "".join(parts)


def p2_compose(features: FeatureSet) -> Artifact:
    has = features.__contains__
    md_parts: list[str] = ["# 학생 팀 일정 조율 도우미 (가상 시제품)"]

    if has("goal_users_scenario"):
        md_parts.append(
            "## 1. 목표와 사용자\n"
            "- **목표**: 팀원이 메신저에서 가능한 시간을 주고받는 대신, 한 화면에서 가능 시간을 모아 공통 슬롯을 찾는다.\n"
            "- **사용자**: 4~6명으로 구성된 학생 팀 프로젝트 조원\n"
            "- **사용 시나리오**: 시험 기간·공강이 제각각인 팀원이 과제 마감 전 회의 시간을 정할 때 링크 하나를 열어 각자 가능한 시간을 체크하고, 추천 시간 상위 3개를 보고 정한다.\n"
            "- **범위**: 월~금 4개 시간대(20개 슬롯), 오프라인 단일 HTML 시제품."
        )
    else:
        md_parts.append("팀원들의 가능한 시간을 모아 주세요.\n\n- 이름:\n- 가능한 시간:")

    if has("time_input_structure"):
        md_parts.append(
            "## 2. 시간 슬롯과 입력 방식\n"
            "- 팀원 이름을 입력하고, 가능한 슬롯을 여러 개 선택해 추가한다.\n"
            "- 시간대: 09–12, 12–15, 15–18, 18–21 (요일: 월~금) → **20개 슬롯**\n\n"
            "| 요일 | 09–12 | 12–15 | 15–18 | 18–21 |\n|---|---|---|---|---|\n"
            "| 월 | ✓ | ✓ | ✓ | ✓ |\n| 화 | ✓ | ✓ | ✓ | ✓ |\n| 수 | ✓ | ✓ | ✓ | ✓ |\n"
            "| 목 | ✓ | ✓ | ✓ | ✓ |\n| 금 | ✓ | ✓ | ✓ | ✓ |"
        )

    if has("common_slot_ranking"):
        md_parts.append(
            "## 3. 공통 가능 시간 계산 규칙\n"
            "- 입력된 모든 팀원의 선택을 슬롯별로 합산한다.\n"
            "- **가능 인원이 많은 순**으로 정렬하고 **상위 3개**를 추천한다.\n"
            "- **동률**이면 슬롯 순서(월요일 이른 시간 우선)로 결정한다.\n"
            "- 가능 인원이 전체 팀원 수와 같으면 `전원 가능`으로 표시한다."
        )

    if has("edge_cases"):
        md_parts.append(
            "## 4. 예외 상황 처리\n"
            "- 이름이 비어 있으면 `이름을 입력해 주세요.` 오류를 표시하고 이름 칸으로 포커스를 옮긴다.\n"
            "- 가능한 슬롯을 하나 이상 선택하지 않으면 추가하지 않고 `가능한 시간을 하나 이상 선택해 주세요.`라고 안내한다.\n"
            "- 이미 등록된 이름은 중복 등록하지 않는다.\n"
            "- 아직 등록된 팀원이 없으면 `아직 등록된 팀원이 없습니다.` 빈 상태를 보여 준다.\n"
            "- 팀원이 1명뿐이면 1명 기준 추천임을 알린다.\n"
            "- 전원이 겹치는 시간이 없으면 `전원 공통 시간은 없습니다.`라고 안내하고 최다 가능 시간을 보여 준다."
        )

    if has("share_privacy"):
        md_parts.append(
            "## 5. 결과 공유와 개인정보\n"
            "- `결과 요약 복사` 버튼으로 추천 시간과 팀원별 가능 시간을 텍스트로 복사해 단체 채팅방에 붙여 넣는다.\n"
            "- 입력한 이름과 시간 정보는 현재 브라우저 메모리에서만 처리하며 서버로 전송되지 않습니다.\n"
            "- 이 시제품은 로컬 파일로 동작하며, 새로고침하면 입력 내용이 초기화됩니다."
        )

    if has("accessibility_mobile"):
        md_parts.append(
            "## 6. 접근성과 모바일 사용성\n"
            "- 모든 입력에 `<label for>`를 연결하고 슬롯 묶음은 `fieldset`/`legend`로 묶는다.\n"
            "- 상태 메시지는 `aria-live=\"polite\"`로 알리고 `:focus-visible` 포커스 표시를 적용한다.\n"
            "- 640px 이하에서 시간대 그리드를 2열로 접고 버튼·라벨은 최소 44px 높이를 유지한다.\n"
            "- 키보드만으로 이름 입력·슬롯 선택·추가·복사가 가능하다."
        )

    md = "\n\n".join(md_parts)

    a11y = has("accessibility_mobile")
    body_parts: list[str] = []
    if a11y:
        body_parts.append('<a class="skip" href="#main">본문 바로가기</a>')
    body_parts.append('<main id="main">')

    if has("goal_users_scenario"):
        body_parts.append(
            '<header class="card" id="goal">\n'
            "  <h1>학생 팀 일정 조율 도우미</h1>\n"
            '  <p class="muted">4~6명 학생 팀이 가능한 시간을 한 화면에서 모아 공통 슬롯을 찾는 오프라인 시제품입니다.</p>\n'
            "  <p>사용 시나리오: 시험 기간·공강이 달라도 각자 가능한 시간을 체크하고 추천 시간 상위 3개로 회의 시간을 정합니다.</p>\n"
            "</header>"
        )
    else:
        body_parts.append('<header class="card"><h1>학생 팀 일정 조율</h1><p>가능한 시간을 모아 주세요.</p></header>')

    if has("time_input_structure"):
        name_field = (
            '<div class="row">\n'
            '  <div>\n'
            '    <label for="member-name">팀원 이름</label><br>\n'
            '    <input id="member-name" type="text" placeholder="예: 김하늘" autocomplete="off" aria-describedby="name-hint">\n'
            '    <p class="muted" id="name-hint">같은 이름은 한 번만 등록됩니다.</p>\n'
            "  </div>\n"
            '  <button id="add-member" type="button">가능 시간 추가</button>\n'
            "</div>"
            if a11y
            else '<div class="row">\n'
            '  <p class="muted">팀원 이름</p>\n'
            '  <input id="member-name" type="text" placeholder="예: 김하늘" autocomplete="off">\n'
            '  <button id="add-member" type="button">가능 시간 추가</button>\n'
            "</div>"
        )
        legend = (
            '<fieldset class="card"><legend>가능한 시간대 선택 (20개 슬롯)</legend>'
            if a11y
            else '<div class="card"><h2>가능한 시간대 선택 (20개 슬롯)</h2>'
        )
        legend_close = "</fieldset>" if a11y else "</div>"
        input_section = (
            '<section class="card" id="input">\n'
            "  <h2>가능한 시간 입력</h2>\n"
            f"{name_field}\n"
            f"  {legend}\n"
            '    <div class="slot-grid">\n'
            f"{_p2_slots_grid(features)}\n"
            "    </div>\n"
            f"  {legend_close}\n"
            '  <h2>등록된 팀원</h2>\n'
            '  <ul class="member-list" id="member-list"></ul>\n'
            '  <p class="empty-state" id="empty-state">아직 등록된 팀원이 없습니다.</p>\n'
            '  <div class="status" id="form-status" role="status" aria-live="polite"></div>\n'
            "</section>"
        )
        body_parts.append(input_section)
    else:
        body_parts.append(
            '<section class="card" id="input">\n'
            "  <h2>가능한 시간 입력</h2>\n"
            '  <p class="muted">팀원 이름</p>\n'
            '  <input id="member-name" type="text">\n'
            '  <p class="muted">가능한 시간</p>\n'
            '  <textarea id="simple-times" rows="3"></textarea>\n'
            "</section>"
        )

    if has("common_slot_ranking"):
        body_parts.append(
            '<section class="card" id="ranking" aria-live="polite">\n'
            "  <h2>추천 시간 (가능 인원 많은 순, 동률은 이른 시간 우선)</h2>\n"
            '  <ol class="ranking" id="ranking-list"></ol>\n'
            '  <p class="muted" id="ranking-note">상위 3개를 추천합니다.</p>\n'
            "</section>"
        )

    if has("share_privacy"):
        body_parts.append(
            '<section class="card" id="share">\n'
            "  <h2>결과 공유</h2>\n"
            '  <button id="copy-summary" class="secondary" type="button">결과 요약 복사</button>\n'
            '  <pre id="summary-output" class="muted"></pre>\n'
            "  <h2>개인정보 안내</h2>\n"
            '  <p id="privacy" class="muted">입력한 이름과 시간 정보는 이 브라우저 메모리에서만 처리되며 서버로 전송되지 않습니다. 새로고침하면 초기화됩니다.</p>\n'
            "</section>"
        )

    body_parts.append("</main>")
    css = _P2_CSS + (_P2_A11Y_CSS if a11y else "")
    script = _p2_script(features)
    page = _page("학생 팀 일정 조율 도우미 (가상 시제품)", css, "\n".join(body_parts), script)
    return _artifact(P2_ID, features, md, page)


def p2_criteria() -> list[Criterion]:
    def goal_users_scenario(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 1. 목표와 사용자" in md
            and "시나리오" in md
            and "4~6명" in md
            and 'id="goal"' in page
            and "일정 조율" in page
        )

    def time_input_structure(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 2. 시간 슬롯과 입력 방식" in md
            and "09–12" in md
            and "18–21" in md
            and "20개 슬롯" in md
            and 'id="member-name"' in page
            and page.count('class="slot-check"') >= 20
            and 'data-slot="월 09-12"' in page
            and 'id="add-member"' in page
        )

    def common_slot_ranking(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 3. 공통 가능 시간 계산 규칙" in md
            and "동률" in md
            and "상위 3개" in md
            and 'id="ranking-list"' in page
            and "computeRanking" in page
            and "전원 가능" in page
            and "sort(" in page
        )

    def edge_cases(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 4. 예외 상황 처리" in md
            and "이름을 입력해 주세요" in md
            and "가능한 슬롯을 하나 이상" in md
            and "이미 등록된 이름" in md
            and "아직 등록된 팀원이 없습니다" in md
            and "전원 공통 시간은 없습니다" in md
            and "아직 등록된 팀원이 없습니다" in page
            and "전원 공통 시간은 없습니다" in page
            and "이미 등록된 이름입니다" in page
        )

    def share_privacy(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 5. 결과 공유와 개인정보" in md
            and "서버로 전송되지 않습니다" in md
            and "복사" in md
            and 'id="copy-summary"' in page
            and "navigator.clipboard" in page
            and "execCommand" in page
            and 'id="privacy"' in page
            and "서버로 전송되지 않습니다" in page
        )

    def accessibility_mobile(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 6. 접근성과 모바일 사용성" in md
            and "키보드" in md
            and "@media" in page
            and ":focus-visible" in page
            and "<legend" in page
            and 'aria-live="polite"' in page
            and '<label for="member-name"' in page
            and "aria-describedby" in page
            and 'class="skip"' in page
        )

    return [
        Criterion("goal_users_scenario", "목표·사용자·시나리오", 1.0, "critical", goal_users_scenario,
                  "목표·사용자·사용 시나리오가 명확하지 않습니다.", "목표와 시나리오 추가"),
        Criterion("time_input_structure", "시간 슬롯 입력 구조", 1.0, "critical", time_input_structure,
                  "요일×시간대 슬롯 구조와 팀원 이름·다중 선택 UI가 없습니다.", "슬롯 표와 입력 UI 추가"),
        Criterion("common_slot_ranking", "공통 슬롯 계산", 1.0, "critical", common_slot_ranking,
                  "공통 가능 시간 집계·정렬·동률 규칙과 구현이 없습니다.", "랭킹 계산 로직 추가"),
        Criterion("edge_cases", "예외 상황 처리", 1.0, "major", edge_cases,
                  "빈 입력·중복 이름·1명·전원 공통 없음 등 예외 안내가 부족합니다.", "예외 처리 추가"),
        Criterion("share_privacy", "공유·개인정보", 1.0, "major", share_privacy,
                  "결과 공유(복사) 기능과 로컬 전용·개인정보 안내가 없습니다.", "공유/개인정보 추가"),
        Criterion("accessibility_mobile", "접근성·모바일", 1.0, "major", accessibility_mobile,
                  "label·legend·aria-live·포커스 표시·모바일 대응이 부족합니다.", "접근성/반응형 보강"),
    ]


P2_SPEC = Spec(
    spec_id="QUALITY-02-P2",
    title=P2_TITLE,
    statement=(
        "4~6명 학생 팀이 회의 시간을 정할 때 가능한 시간을 한 화면에서 모아 공통 슬롯을 "
        "계산하는 오프라인 단일 HTML 시제품과 사용 안내 문서를 만든다. 외부 서버·로그인 없이 "
        "동작하고 개인정보를 저장하지 않는다."
    ),
    requirements=[
        "목표·사용자(4~6명 학생 팀)·사용 시나리오",
        "월~금 × 4개 시간대(20개 슬롯) 가능 시간 수집 UI",
        "가능 인원 많은 순·동률 시 이른 시간 우선·상위 3개 추천 계산",
        "빈 입력·중복 이름·1명만 입력·전원 공통 없음 예외 처리",
        "결과 요약 복사와 로컬 전용·개인정보 비전송 안내",
        "접근성(label, fieldset/legend, aria-live, 키보드)과 모바일 반응형",
    ],
    metadata={"fictional": True},
)


# ===========================================================================
# 문제 3: 소상공인 홍보 시제품
# ===========================================================================
P3_ID = "problem-03-small-business-promo"
P3_TITLE = "소상공인 홍보 시제품 — 해변 동네 빵집 '파도빵' 랜딩 페이지·홍보 문구 (가상 문제)"

P3_FEATURES = [
    "identity_target",
    "offer_story",
    "cta_contact",
    "channels_copy",
    "mobile_design_a11y",
    "seo_honesty",
]

P3_CHANGE_NOTES = {
    "identity_target": "상호·업종·위치(가상)·타깃 고객·핵심 메시지(히어로) 추가",
    "offer_story": "대표 메뉴 3종(가상 예시 가격)·차별점·이야기 섹션 추가",
    "cta_contact": "예약 알림·길찾기·문의 CTA와 실제 채널 연결 전 플레이스홀더 안내 추가",
    "channels_copy": "인스타그램·카카오톡 채널·문자/플레이스용 홍보 문구 3종 추가",
    "mobile_design_a11y": "모바일 우선 반응형 CSS·시맨틱 구조·aria/포커스·reduced-motion 보강",
    "seo_honesty": "title/description/OG 메타와 '가상 시제품' 고지·정직성 원칙 추가",
}

_P3_CSS = """
* { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, -apple-system, "Apple SD Gothic Neo", "Malgun Gothic", sans-serif; color: #1d2a33; background: #fffaf2; line-height: 1.6; }
main { max-width: 960px; margin: 0 auto; padding: 0 16px 40px; }
section { padding: 32px 0; }
h1 { font-size: 1.9rem; margin: 0 0 8px; }
h2 { font-size: 1.3rem; margin: 0 0 12px; }
.muted { color: #5b6770; }
.hero { background: linear-gradient(135deg, #fff3d6, #d9effc); padding: 40px 16px; border-radius: 0 0 20px 20px; }
.tagline { font-size: 1.1rem; font-weight: 700; color: #0b4f6c; }
.menu-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; }
.menu-card { background: #fff; border: 1px solid #eadfc8; border-radius: 14px; padding: 16px; }
.price { font-weight: 800; color: #8a4b08; }
.cta-row { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 16px; }
.cta { display: inline-block; text-decoration: none; background: #0b6e8f; color: #fff; padding: 12px 18px; border-radius: 10px; font-weight: 700; }
.cta.alt { background: #fff; color: #0b4f6c; border: 2px solid #0b6e8f; }
.button-reset { font: inherit; cursor: pointer; border-radius: 10px; }
footer { background: #103b4a; color: #e6f4f8; padding: 20px 16px; border-radius: 14px; margin-top: 20px; }
details { background: #fff; border: 1px solid #eadfc8; border-radius: 12px; padding: 12px 16px; }
table { border-collapse: collapse; width: 100%; }
th, td { border: 1px solid #e2d5bd; padding: 8px; text-align: left; }
"""

_P3_A11Y_CSS = """
.skip { position: absolute; left: -9999px; top: 0; background: #0b6e8f; color: #fff; padding: 8px 12px; }
.skip:focus { left: 8px; z-index: 10; }
:focus-visible { outline: 3px solid #0b3d91; outline-offset: 3px; }
a:focus-visible, button:focus-visible { outline: 3px solid #0b3d91; outline-offset: 3px; }
@media (prefers-reduced-motion: reduce) { * { scroll-behavior: auto !important; transition: none !important; } }
@media (max-width: 720px) {
  h1 { font-size: 1.6rem; }
  .menu-grid { grid-template-columns: 1fr; }
  .cta, .button-reset { min-height: 44px; display: inline-flex; align-items: center; justify-content: center; }
  .cta-row { flex-direction: column; }
  section { padding: 22px 0; }
}
"""

_P3_SCRIPT = """
(function () {
  var statusEl = document.getElementById('cta-status');
  function setStatus(msg) { if (statusEl) { statusEl.textContent = msg; } }
  var reserve = document.getElementById('cta-reserve');
  if (reserve) {
    reserve.addEventListener('click', function () {
      setStatus('가상 시제품입니다. 실제 운영 시 공식 예약 채널로 연결됩니다.');
    });
  }
})();
"""


def p3_compose(features: FeatureSet) -> Artifact:
    has = features.__contains__
    md_parts: list[str] = ["# 파도빵 홍보 시제품 (가상)"]

    if has("identity_target"):
        md_parts.append(
            "## 1. 브랜드 한 줄 소개와 타깃 고객\n"
            "- **상호**: 파도빵 (가상의 해변 동네 빵집)\n"
            "- **업종**: 수제 빵집\n"
            "- **위치**: 부산 기장 해변 산책길 인근 (가상)\n"
            "- **타깃 고객**: 해변 산책객, 주말 가족 방문객, 등하굣길 학생, 근처 직장인\n"
            "- **핵심 메시지**: \"바다 산책길에 만나는 갓 구운 빵\"\n"
            "- **소개**: 작은 매장에서 매일 소량씩 구워 당일 판매하는 동네 빵집을 가정한 홍보 시제품입니다."
        )
    else:
        md_parts.append("맛있는 빵을 팝니다. 많이 찾아 주세요.")

    if has("offer_story"):
        md_parts.append(
            "## 2. 대표 메뉴와 이야기(가상 예시)\n"
            "| 메뉴 | 가상 예시 가격 | 설명 |\n|---|---|---|\n"
            "| 소금빵 | 3,500원 | 겉은 바삭하고 속은 쫄깃한 기본 메뉴 |\n"
            "| 감귤 크림빵 | 4,200원 | 상큼한 감귤 크림을 넣은 계절 메뉴 |\n"
            "| 통밀 식빵 | 6,800원 | 매일 아침 반죽해 당일 구워 내는 식사용 빵 |\n\n"
            "- **차별점**: 매일 소량 굽기, 국내산 재료 사용, 당일 생산·당일 판매.\n"
            "- 위 메뉴와 가격은 **가상 시제품용 예시**이며 실제 판매 정보가 아닙니다."
        )

    if has("cta_contact"):
        md_parts.append(
            "## 3. 행동 유도(CTA)와 문의 안내\n"
            "- **1차 CTA**: \"오늘 굽는 시간 알림 받기\" — 실제 운영 시 공식 채널 구독으로 연결\n"
            "- **2차 CTA**: \"산책길에서 찾아오기\" — 지도 링크는 실제 운영 시 공식 지도로 연결\n"
            "- **3차 CTA**: \"단체 예약 문의\" — 실제 운영 시 공식 문의 채널로 연결\n"
            "- 실제 전화번호·계정은 가상이므로 임의로 만들지 않으며, 이 시제품에서는 버튼을 눌러도 외부로 연결되지 않습니다."
        )

    if has("channels_copy"):
        md_parts.append(
            "## 4. 채널별 홍보 문구\n"
            "**인스타그램 캡션**\n"
            "> 바다 산책하다 들르는 동네 빵집, 파도빵(가상). 오늘 갓 구운 소금빵과 감귤 크림빵을 소량 준비했어요. 해변 산책길에서 만나요!\n"
            "> #기장여행 #해변산책 #동네빵집 #수제빵 #소금빵 (가상 시제품 예시)\n\n"
            "**카카오톡 채널 공지**\n"
            "> [파도빵 가상 공지] 오늘의 빵 굽는 시간 안내입니다. 소금빵 10:30·15:00, 통밀 식빵 11:00에 나옵니다. (가상 예시)\n\n"
            "**문자·플레이스 소개(80자 내외)**\n"
            "> 기장 해변 산책길 동네 빵집 파도빵(가상). 매일 소량 굽는 소금빵·감귤 크림빵·통밀 식빵. 산책하다 들러 보세요."
        )

    if has("mobile_design_a11y"):
        md_parts.append(
            "## 5. 모바일 우선 디자인과 접근성\n"
            "- 360px 화면을 먼저 설계하고 720px 이하에서 메뉴 카드를 1열로 접는다.\n"
            "- 768px 이상에서는 메뉴 카드를 3열로 보여 준다.\n"
            "- 버튼·링크는 최소 44px 높이, 텍스트 대비 4.5:1 이상, `:focus-visible` 포커스 표시를 적용한다.\n"
            "- 장식 이미지는 외부 파일 없이 CSS 그라디언트와 `role=\"img\"` 인라인 SVG를 쓰고 `aria-label`을 제공한다.\n"
            "- 키보드만으로 모든 CTA를 사용할 수 있고 `prefers-reduced-motion`을 존중한다."
        )

    if has("seo_honesty"):
        md_parts.append(
            "## 6. 검색 노출(SEO)과 정직성 원칙\n"
            "- HTML에 `title`, `meta description`, `og:title`, `og:description`, `og:type`을 넣는다.\n"
            "- 문서와 페이지에 **가상 시제품**임을 명시한다.\n"
            "- 검증되지 않은 방문자 후기·통계·실적이나 최저가·순위 표현은 넣지 않는다.\n"
            "- 외부 이미지·CDN·추적 스크립트 없이 오프라인에서 단독으로 동작한다."
        )

    md = "\n\n".join(md_parts)

    body_parts: list[str] = []
    if "mobile_design_a11y" in features:
        body_parts.append('<a class="skip" href="#main">본문 바로가기</a>')

    if "identity_target" in features:
        body_parts.append(
            '<header class="hero" id="identity">\n'
            "  <h1>파도빵</h1>\n"
            '  <p class="tagline">바다 산책길에 만나는 갓 구운 빵</p>\n'
            "  <p>부산 기장 해변 산책길 인근의 작은 수제 빵집을 가정한 <strong>가상 시제품</strong>입니다. 해변 산책객·주말 가족·등하굣길 학생·근처 직장인을 위한 동네 빵집입니다.</p>\n"
            "</header>"
        )
    else:
        body_parts.append('<header class="hero"><h1>파도빵</h1><p>맛있는 빵을 팝니다.</p></header>')

    if "offer_story" in features:
        body_parts.append(
            '<main id="main">\n'
            '<section id="menu">\n'
            "  <h2>대표 메뉴</h2>\n"
            '  <div class="menu-grid">\n'
            '    <article class="menu-card"><h3>소금빵</h3><p class="price">3,500원</p><p>겉은 바삭하고 속은 쫄깃한 기본 메뉴</p></article>\n'
            '    <article class="menu-card"><h3>감귤 크림빵</h3><p class="price">4,200원</p><p>상큼한 감귤 크림을 넣은 계절 메뉴</p></article>\n'
            '    <article class="menu-card"><h3>통밀 식빵</h3><p class="price">6,800원</p><p>매일 아침 반죽해 당일 구워 내는 식사용 빵</p></article>\n'
            "  </div>\n"
            '  <p class="muted disclaimer">가상 시제품용 예시 메뉴·가격입니다. 실제 판매 정보가 아닙니다.</p>\n'
            "  <p>매일 소량 굽고, 국내산 재료로 당일 생산·당일 판매하는 것을 원칙으로 합니다.</p>\n"
            "</section>"
        )
    else:
        body_parts.append('<main id="main"><section><h2>파도빵</h2><p>매일 소량 굽는 동네 빵집입니다.</p></section>')

    if "cta_contact" in features:
        body_parts.append(
            '<section id="cta">\n'
            "  <h2>오늘의 빵 소식을 받아 보세요</h2>\n"
            "  <p>예약 알림·길찾기·단체 예약 문의를 한 곳에 모았습니다. 아래 버튼은 가상 시제품용이며 외부로 연결되지 않습니다.</p>\n"
            '  <div class="cta-row">\n'
            '    <a class="cta" id="cta-reserve" href="#cta">오늘 굽는 시간 알림 받기</a>\n'
            '    <a class="cta alt" id="cta-directions" href="#cta">산책길에서 찾아오기</a>\n'
            '    <a class="cta alt" id="cta-kakao" href="#cta">단체 예약 문의</a>\n'
            "  </div>\n"
            '  <p class="muted" id="cta-status" role="status" aria-live="polite"></p>\n'
            '  <p class="muted">실제 운영 시 공식 채널·지도 링크를 연결하며 전화번호를 임의로 만들지 않습니다.</p>\n'
            "</section>"
        )

    if "channels_copy" in features:
        body_parts.append(
            '<section id="channels">\n'
            "  <details>\n"
            "    <summary>운영자용 채널별 홍보 문구 보기</summary>\n"
            "    <h3>인스타그램 캡션</h3>\n"
            "    <p>바다 산책하다 들르는 동네 빵집, 파도빵(가상). 오늘 갓 구운 소금빵과 감귤 크림빵을 소량 준비했어요. 해변 산책길에서 만나요! #기장여행 #해변산책 #동네빵집</p>\n"
            "    <h3>카카오톡 채널 공지</h3>\n"
            "    <p>[파도빵 가상 공지] 오늘의 빵 굽는 시간 안내입니다. 소금빵 10:30·15:00, 통밀 식빵 11:00에 나옵니다.</p>\n"
            "    <h3>문자·플레이스 소개</h3>\n"
            "    <p>기장 해변 산책길 동네 빵집 파도빵(가상). 매일 소량 굽는 소금빵·감귤 크림빵·통밀 식빵. 산책하다 들러 보세요.</p>\n"
            "  </details>\n"
            "</section>"
        )

    if "mobile_design_a11y" in features:
        body_parts.append(
            '<section id="accessibility">\n'
            '  <svg role="img" aria-label="파도 모양 장식 아이콘" width="56" height="56" viewBox="0 0 56 56">'
            '<rect width="56" height="56" rx="12" fill="#0b6e8f"/><path d="M8 34 Q18 22 28 34 T48 34" stroke="#fff" stroke-width="4" fill="none" stroke-linecap="round"/></svg>\n'
            '  <p class="muted">모바일 우선(360px~) 반응형이며, 키보드 포커스 표시와 충분한 색 대비를 적용했습니다.</p>\n'
            "</section>"
        )

    if "seo_honesty" in features:
        body_parts.append(
            '<footer id="notice">\n'
            "  <p><strong>가상 시제품 안내</strong>: 이 페이지의 상호·메뉴·가격·위치·문구는 모두 가상 예시이며 실제 매장·판매 정보가 아닙니다.</p>\n"
            "  <p>검증되지 않은 방문자 후기·통계·순위 표현을 넣지 않았고, 외부 이미지나 추적 스크립트 없이 오프라인으로 동작합니다.</p>\n"
            "</footer>"
        )

    body_parts.append("</main>")

    css = _P3_CSS + (_P3_A11Y_CSS if "mobile_design_a11y" in features else "")
    script = _P3_SCRIPT if "cta_contact" in features else ""
    page = _page("파도빵 | 바다 산책길에 만나는 갓 구운 빵 (가상 시제품)", css, "\n".join(body_parts), script)

    if "seo_honesty" in features:
        # head 메타 태그를 title 앞에 삽입
        page = page.replace(
            "<title>",
            '<meta name="description" content="부산 기장 해변 산책길 인근의 동네 빵집 파도빵(가상 시제품) 소개와 대표 메뉴, 오늘의 빵 굽는 시간 안내.">\n'
            '<meta property="og:title" content="파도빵 | 바다 산책길에 만나는 갓 구운 빵">\n'
            '<meta property="og:description" content="매일 소량 굽는 소금빵·감귤 크림빵·통밀 식빵. (가상 시제품)">\n'
            '<meta property="og:type" content="website">\n'
            "<title>",
            1,
        )

    return _artifact(P3_ID, features, md, page)


def p3_criteria() -> list[Criterion]:
    def identity_target(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 1. 브랜드 한 줄 소개와 타깃 고객" in md
            and "파도빵" in md
            and "타깃 고객" in md
            and "바다 산책길에 만나는 갓 구운 빵" in md
            and 'id="identity"' in page
            and "바다 산책길에 만나는 갓 구운 빵" in page
        )

    def offer_story(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 2. 대표 메뉴와 이야기" in md
            and "소금빵" in md
            and "3,500원" in md
            and "통밀 식빵" in md
            and "가상 시제품용 예시" in md
            and 'id="menu"' in page
            and "소금빵" in page
            and "3,500원" in page
            and "통밀 식빵" in page
            and "가상 시제품용 예시 메뉴·가격" in page
        )

    def cta_contact(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 3. 행동 유도(CTA)와 문의 안내" in md
            and "오늘 굽는 시간 알림 받기" in md
            and "임의로 만들지 않" in md
            and 'id="cta"' in page
            and 'id="cta-reserve"' in page
            and 'id="cta-directions"' in page
            and 'id="cta-kakao"' in page
            and "외부로 연결되지 않습니다" in page
        )

    def channels_copy(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 4. 채널별 홍보 문구" in md
            and "인스타그램 캡션" in md
            and "카카오톡 채널 공지" in md
            and "문자·플레이스 소개" in md
            and 'id="channels"' in page
            and "인스타그램 캡션" in page
        )

    def mobile_design_a11y(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        return (
            "## 5. 모바일 우선 디자인과 접근성" in md
            and "360px" in md
            and "prefers-reduced-motion" in md
            and "@media" in page
            and ":focus-visible" in page
            and "prefers-reduced-motion" in page
            and 'role="img"' in page
            and "aria-label" in page
            and 'class="skip"' in page
            and 'name="viewport"' in page
        )

    def seo_honesty(spec: Spec, a: Artifact) -> bool:
        md = a.content
        page = a.html or ""
        banned = ("최저가", "1위", "베스트셀러")
        return (
            "## 6. 검색 노출(SEO)과 정직성 원칙" in md
            and "가상 시제품" in md
            and "검증되지 않은" in md
            and 'name="description"' in page
            and 'property="og:title"' in page
            and 'property="og:description"' in page
            and "가상 시제품" in page
            and "http://" not in page
            and "https://" not in page
            and all(word not in page for word in banned)
        )

    return [
        Criterion("identity_target", "브랜드·타깃", 1.0, "critical", identity_target,
                  "상호·업종·위치·타깃 고객·핵심 메시지가 명확하지 않습니다.", "히어로 브랜드 소개 추가"),
        Criterion("offer_story", "메뉴·차별점", 1.0, "major", offer_story,
                  "대표 메뉴·가상 가격·차별점 소개가 부족합니다.", "메뉴/이야기 섹션 추가"),
        Criterion("cta_contact", "CTA·문의", 1.0, "critical", cta_contact,
                  "행동 유도(CTA)와 실제 채널 연결 전 안내가 없습니다.", "CTA 섹션 추가"),
        Criterion("channels_copy", "채널별 홍보 문구", 1.0, "major", channels_copy,
                  "인스타그램·카카오톡·문자/플레이스용 홍보 문구가 없습니다.", "채널별 문구 추가"),
        Criterion("mobile_design_a11y", "모바일·접근성", 1.0, "major", mobile_design_a11y,
                  "모바일 우선 반응형·접근성(포커스/대체 텍스트/모션 최소화)이 부족합니다.", "반응형/접근성 보강"),
        Criterion("seo_honesty", "SEO·정직성", 1.0, "critical", seo_honesty,
                  "SEO 메타·가상 시제품 고지 또는 정직성(외부 리소스/과장 없음)이 부족합니다.", "메타/고지 추가"),
    ]


P3_SPEC = Spec(
    spec_id="QUALITY-02-P3",
    title=P3_TITLE,
    statement=(
        "부산 기장 해변 인근의 가상의 작은 빵집 '파도빵'을 홍보하는 오프라인 단일 HTML 랜딩 "
        "페이지(시제품)와 채널별 홍보 문구 문서를 만든다. 모든 상호·메뉴·가격·후기는 가상 "
        "예시임을 밝히고, 검증되지 않은 정보·실제 전화번호를 만들지 않는다."
    ),
    requirements=[
        "상호·업종·위치(가상)·타깃 고객·핵심 메시지",
        "대표 메뉴 3종(가상 예시 가격)·차별점",
        "행동 유도(CTA)와 실제 채널 연결 전 플레이스홀더 안내",
        "인스타그램·카카오톡·문자/플레이스용 홍보 문구",
        "모바일 우선 반응형·접근성(포커스, 대체 텍스트, 모션 최소화)",
        "title/description/OG 메타, 가상 시제품 고지, 검증되지 않은 정보·과장 없음",
    ],
    metadata={"fictional": True, "business": "파도빵(가상)"},
)


# ===========================================================================
# 번들/드래프터/수정자
# ===========================================================================
@dataclass
class ProblemBundle:
    id: str
    folder: str
    spec: Spec
    criteria: list[Criterion]
    composer: Composer
    oneshot_features: tuple[str, ...]
    change_notes: dict[str, str]
    base_features: tuple[str, ...] = ()

    def evaluator(self) -> RubricEvaluator:
        return RubricEvaluator(self.criteria)

    def drafter(self) -> "TemplateDrafter":
        return TemplateDrafter(self.composer, self.base_features)

    def fixer(self) -> "FeatureFixer":
        return FeatureFixer(self.composer, self.change_notes)

    def oneshot(self) -> Artifact:
        return self.composer(set(self.base_features) | set(self.oneshot_features))


class TemplateDrafter:
    """v1 초안 생성기: 기준선(base) 기능만 담은 최소 초안을 만든다."""

    def __init__(self, composer: Composer, base_features: Sequence[str] = ()) -> None:
        self.composer = composer
        self.base_features = tuple(base_features)

    def draft(self, spec: Spec) -> Artifact:
        return self.composer(set(self.base_features))


class FeatureFixer:
    """결함별 수정자: 전달된 결함 id마다 해당 기능을 추가하고 재조합한다."""

    def __init__(self, composer: Composer, change_notes: dict[str, str]) -> None:
        self.composer = composer
        self.change_notes = change_notes

    def fix(self, spec: Spec, artifact: Artifact, defects: Sequence[Defect]) -> FixOutcome:
        features = set(artifact.metadata.get("features", []))
        fixed: list[str] = []
        changes: list[str] = []
        for defect in defects:
            if defect.criterion_id in self.change_notes:
                features.add(defect.criterion_id)
                fixed.append(defect.criterion_id)
                changes.append(f"[{defect.criterion_id}] {self.change_notes[defect.criterion_id]}")
            else:
                changes.append(f"[{defect.criterion_id}] 수정 규칙 없음 — 변경하지 않음")
        new_artifact = self.composer(features)
        return FixOutcome(artifact=new_artifact, fixed_defect_ids=fixed, changes=changes)


def get_bundles() -> list[ProblemBundle]:
    """문제 3종 번들을 고정 순서로 반환한다."""

    return [
        ProblemBundle(
            id=P1_ID,
            folder="problem-01-campus-facility-report",
            spec=P1_SPEC,
            criteria=p1_criteria(),
            composer=p1_compose,
            oneshot_features=("scope_goal", "intake_fields"),
            change_notes=dict(P1_CHANGE_NOTES),
        ),
        ProblemBundle(
            id=P2_ID,
            folder="problem-02-team-schedule",
            spec=P2_SPEC,
            criteria=p2_criteria(),
            composer=p2_compose,
            oneshot_features=("goal_users_scenario", "time_input_structure"),
            change_notes=dict(P2_CHANGE_NOTES),
        ),
        ProblemBundle(
            id=P3_ID,
            folder="problem-03-small-business-promo",
            spec=P3_SPEC,
            criteria=p3_criteria(),
            composer=p3_compose,
            oneshot_features=("identity_target", "offer_story"),
            change_notes=dict(P3_CHANGE_NOTES),
        ),
    ]


def evaluate_all_features(bundle: ProblemBundle) -> Evaluation:
    """진단용: 번들의 모든 기능이 포함된 산출물을 평가한다."""

    all_features = set(bundle.change_notes.keys())
    return bundle.evaluator().evaluate(bundle.spec, bundle.composer(all_features))
