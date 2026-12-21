"""QUALITY-02 공통 비교 산출물 3종 생성 스크립트 (오프라인·0원).

실행:
    python3 projects/ai-rd-lab/quality-loop-poc/run_samples.py

각 가상 문제에 대해
  * 조건 A: 일반 단일 AI 1회 초안(평가/수정 없음)
  * 조건 B: 반복 개선 워크플로(v1 -> v2 -> v3, 독립 평가 -> 결함별 수정 -> 회귀 확인 -> 승인 대기)
를 실제로 실행해 `samples/` 아래에 텍스트(.md)·HTML(.html)·실행 로그·지표를 저장한다.

중요:
  * 자체 채점(A/B 점수 확정)을 하지 않는다. 워크플로 내부 게이트 결과만 실행 로그에 남긴다.
  * 모든 비용은 0원(유료 API·네트워크 호출 없음).
  * B는 승인 대기(AWAITING_APPROVAL)에서 멈춘다. decide_approval()을 호출하지 않는다.
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from quality_loop import (  # noqa: E402
    COST_CURRENCY,
    MAX_ROUNDS,
    STATUS_AWAITING_APPROVAL,
    LoopPolicy,
    dumps_result,
    run_quality_loop,
    stop_requested,
)
from sample_problems import ProblemBundle, get_bundles  # noqa: E402

SAMPLES_DIR = ROOT / "samples"
STOP_FILE = ROOT / "STOP"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _ms(seconds: float) -> float:
    return round(seconds * 1000.0, 3)


def _spec_markdown(bundle: ProblemBundle) -> str:
    spec = bundle.spec
    reqs = "\n".join(f"- {r}" for r in spec.requirements)
    return (
        f"# {spec.title}\n\n"
        "> 가상 문제입니다. 등장하는 기관·상호·메뉴·가격·위치는 모두 가상 예시이며 실제 정보가 아닙니다.\n\n"
        f"## 문제 설명\n{spec.statement}\n\n"
        f"## 요구사항\n{reqs}\n\n"
        f"- 문제 ID: `{spec.spec_id}`\n"
        f"- 비교 조건: 조건 A(일반 단일 AI 1회 초안) vs 조건 B(반복 개선 워크플로 v1→v2→v3)\n"
        "- 비용: 0원 (오프라인·유료 API 없음)\n"
    )


def _execution_log_markdown(bundle: ProblemBundle, result: Any, elapsed_ms: float) -> str:
    lines: list[str] = []
    lines.append(f"# 실행 로그 — {bundle.spec.title}")
    lines.append("")
    lines.append("> 워크플로 내부 게이트 기록입니다. A/B 우열에 대한 최종 점수가 아니며, 블라인드 채점은 피클 3이 수행합니다.")
    lines.append("")
    lines.append("## 요약")
    lines.append(f"- 상태: `{result.status}` (사용자 승인 대기, 자동 승인 없음)")
    lines.append(f"- 종료 사유(outcome): `{result.outcome}`")
    lines.append(f"- 실행 회차(버전 수): {result.rounds_run} / 최대 {result.policy.max_rounds} (MAX_ROUNDS={MAX_ROUNDS})")
    lines.append(f"- 수정 횟수(새 버전을 만든 fix 호출 수): {result.revision_count}")
    lines.append(f"- 확인된 결함 수정 누계: {result.defects_fixed_total}")
    lines.append(f"- 품질 악화 롤백: {result.rollback_count}회 / 회귀 감지: {result.regression_count}건")
    lines.append(f"- 비용: {result.total_cost:.1f} {COST_CURRENCY}")
    lines.append(f"- 소요 시간(로컬 결정적 실행, LLM 대기 아님): {_ms(result.total_duration_sec):.3f} ms")
    lines.append(f"- 생성 시각(UTC): {datetime.now(timezone.utc).isoformat()}")
    lines.append("")
    lines.append("## 버전별 기록")
    lines.append("")
    lines.append("| 버전 | 생성 | 요청된 결함(수) | 내부 게이트 | 남은 결함 | 회귀 | 롤백 |")
    lines.append("|---|---|---|---|---|---|---|")
    for rec in result.history:
        remaining = ", ".join(d.criterion_id for d in rec.evaluation.defects) or "없음"
        requested = ", ".join(rec.requested_defect_ids) or "—"
        lines.append(
            f"| v{rec.version} | {rec.produced_by} | {requested} "
            f"| {'PASS' if rec.effective_passed else 'FAIL'} | {remaining} "
            f"| {', '.join(rec.regressions) or '없음'} | {'예' if rec.rolled_back else '아니오'} |"
        )
    lines.append("")
    lines.append("## 결함별 수정 내역")
    for rec in result.history:
        if rec.produced_by != "fix":
            continue
        lines.append(f"### v{rec.version} (요청 결함: {', '.join(rec.requested_defect_ids)})")
        for change in rec.fix_changes:
            lines.append(f"- {change}")
        lines.append(f"- 수정자 보고 id: {', '.join(rec.claimed_fixed_ids) or '없음'}")
        lines.append("")
    lines.append("## 이벤트 로그(요약)")
    for evt in result.log:
        if evt["stage"] in {"stop_check"}:
            continue
        stage = evt["stage"]
        extra = {k: v for k, v in evt.items() if k not in {"seq", "ts", "stage"}}
        lines.append(f"- `{evt['ts']}` [{stage}] {json.dumps(extra, ensure_ascii=False)}")
    lines.append("")
    lines.append(f"- 스크립트 전체 경과: {elapsed_ms:.3f} ms")
    lines.append(f"- STOP 파일 존재: {stop_requested(stop_file=STOP_FILE)} (STOP=TRUE 유지)")
    return "\n".join(lines) + "\n"


def _samples_readme() -> str:
    return """# QUALITY-02 공통 비교 산출물 (익명 A/B 블라인드 채점용)

가상 문제 3종에 대해 두 조건의 산출물을 정리했습니다. 모든 내용은 가상 예시이며 실제 기관·상호·가격·연락처가 아닙니다.

## 문제 폴더
- `problem-01-campus-facility-report/` — ① 캠퍼스 시설 불편 신고
- `problem-02-team-schedule/` — ② 학생 팀 일정 조율
- `problem-03-small-business-promo/` — ③ 소상공인 홍보 시제품

## 블라인드 채점에 쓸 파일
각 문제 폴더에서 **아래 4개 파일만** 채점 대상으로 넘깁니다.
- `A/final.md`, `A/final.html` — 조건 A(일반 단일 AI 1회 초안)
- `B/final.md`, `B/final.html` — 조건 B(반복 개선 워크플로 최종본 v3)

A/B 라벨 외에 어느 AI·어느 조건인지 드러내는 이름은 넣지 않았습니다. (조건 설명은 이 README와 `index.json`에만 있습니다.)

## 과정 증거(채점 자료와 분리)
- `B/v1.*`, `B/v2.*`, `B/v3.*` — 조건 B의 회차별 산출물(v3 = final)
- `logs/execution_log.json`, `logs/execution_log.md`, `logs/metrics.json` — 실제 실행 로그, 회차·수정 횟수·시간·비용(0원)
- `logs/condition_a.json` — 조건 A 생성 시간·비용(0원) 기록
- `spec.md` — 두 조건에 공통으로 주어진 문제 명세

> `logs/`의 내부 게이트 결과는 워크플로 자체 평가 기록이며 **A/B 비교 점수가 아닙니다**. 자체 점수는 확정하지 않았고, 블라인드 채점은 피클 3(`QUALITY-01`)이 수행합니다.

## 공통 사실
- 비용: 0원 (유료 API·외부 패키지·네트워크 호출 없음, 표준 라이브러리만 사용)
- 실행 환경: 오프라인 로컬 결정적 실행. 기록된 소요 시간은 로컬 계산 시간이며 실제 LLM API 지연 시간이 아닙니다.
- 조건 B는 `AWAITING_APPROVAL`(사용자 승인 대기) 상태에서 멈춰 있으며 자동 승인·배포되지 않았습니다.
- 모든 HTML은 외부 리소스 없이 오프라인으로 열립니다.
"""


def generate_samples() -> dict[str, Any]:
    if SAMPLES_DIR.exists():
        shutil.rmtree(SAMPLES_DIR)
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)

    policy = LoopPolicy(max_rounds=MAX_ROUNDS, max_fixes_per_round=3, budget_limit=0.0, round_cost=0.0)
    index: dict[str, Any] = {
        "task": "GPT-LAB-1220-QUALITY-02",
        "title": "반복 개선 시스템 PoC 공통 비교 산출물",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "currency": COST_CURRENCY,
        "total_cost_krw": 0.0,
        "policy": policy.to_dict(),
        "blind_grading_files": "각 문제 폴더의 A/final.md, A/final.html, B/final.md, B/final.html",
        "self_grading": "not performed (블라인드 채점: QUALITY-01 / 피클 3)",
        "problems": [],
    }

    _write(SAMPLES_DIR / "README.md", _samples_readme())

    for bundle in get_bundles():
        problem_dir = SAMPLES_DIR / bundle.folder
        _write(problem_dir / "spec.md", _spec_markdown(bundle))

        # ---- 조건 A: 일반 단일 AI 1회 초안 (평가/수정 호출 없음) ----
        t_a = time.perf_counter()
        a_artifact = bundle.oneshot()
        a_elapsed = time.perf_counter() - t_a
        _write(problem_dir / "A" / "final.md", a_artifact.content)
        _write(problem_dir / "A" / "final.html", a_artifact.html or "")
        a_meta = {
            "condition": "A_oneshot",
            "description": "평가·수정 루프 없이 한 번에 만든 초안",
            "versions": 1,
            "revisions": 0,
            "cost_krw": 0.0,
            "duration_ms": _ms(a_elapsed),
            "evaluated": False,
            "files": ["A/final.md", "A/final.html"],
        }
        _write(problem_dir / "logs" / "condition_a.json", json.dumps(a_meta, ensure_ascii=False, indent=2) + "\n")

        # ---- 조건 B: 반복 개선 워크플로 (v1 -> v2 -> v3, 승인 대기에서 정지) ----
        t_b = time.perf_counter()
        result = run_quality_loop(
            bundle.spec,
            bundle.drafter(),
            bundle.evaluator(),
            bundle.fixer(),
            policy=policy,
            stop_check=lambda: stop_requested(stop_file=STOP_FILE),
        )
        b_elapsed = time.perf_counter() - t_b

        if result.status != STATUS_AWAITING_APPROVAL:
            raise AssertionError(f"{bundle.id}: unexpected status {result.status} ({result.halt_reason})")
        if result.outcome != "PASS":
            raise AssertionError(f"{bundle.id}: expected PASS outcome, got {result.outcome}")
        if result.rounds_run != 3 or result.revision_count != 2:
            raise AssertionError(
                f"{bundle.id}: expected 3 versions / 2 revisions, got {result.rounds_run}/{result.revision_count}"
            )
        if result.total_cost != 0.0:
            raise AssertionError(f"{bundle.id}: cost must be 0, got {result.total_cost}")
        if result.approved or result.approval is not None:
            raise AssertionError(f"{bundle.id}: approval gate was bypassed")
        if result.final_artifact is None or result.final_version != 3:
            raise AssertionError(f"{bundle.id}: final artifact must be v3")
        if result.final_artifact.content == a_artifact.content:
            raise AssertionError(f"{bundle.id}: condition A equals condition B final")

        for rec in result.history:
            _write(problem_dir / "B" / f"v{rec.version}.md", rec.artifact.content)
            _write(problem_dir / "B" / f"v{rec.version}.html", rec.artifact.html or "")
        _write(problem_dir / "B" / "final.md", result.final_artifact.content)
        _write(problem_dir / "B" / "final.html", result.final_artifact.html or "")

        logs_dir = problem_dir / "logs"
        _write(logs_dir / "execution_log.json", dumps_result(result, include_artifacts=False) + "\n")
        _write(logs_dir / "execution_log.md", _execution_log_markdown(bundle, result, _ms(b_elapsed)))

        b_metrics = result.metrics()
        b_metrics.update(
            {
                "condition": "B_iterative",
                "description": "반복 개선 워크플로(v1→v2→v3): 명세→초안→독립 평가→결함별 수정→회귀 확인→승인 대기",
                "script_elapsed_ms": _ms(b_elapsed),
                "versions_files": [f"B/v{i}.md" for i in (1, 2, 3)] + [f"B/v{i}.html" for i in (1, 2, 3)],
                "final_files": ["B/final.md", "B/final.html"],
                "per_version": [r.summary_dict() for r in result.history],
                "note": "gate_score_internal은 워크플로 자체 게이트용이며 A/B 비교 점수가 아닙니다.",
            }
        )
        _write(logs_dir / "metrics.json", json.dumps(b_metrics, ensure_ascii=False, indent=2) + "\n")

        index["problems"].append(
            {
                "id": bundle.id,
                "folder": bundle.folder,
                "spec": f"{bundle.folder}/spec.md",
                "blind_grading_files": {
                    "A": [f"{bundle.folder}/A/final.md", f"{bundle.folder}/A/final.html"],
                    "B": [f"{bundle.folder}/B/final.md", f"{bundle.folder}/B/final.html"],
                },
                "condition_a": a_meta,
                "condition_b": {
                    "status": result.status,
                    "outcome": result.outcome,
                    "rounds_run": result.rounds_run,
                    "revision_count": result.revision_count,
                    "defects_fixed_total": result.defects_fixed_total,
                    "rollback_count": result.rollback_count,
                    "regression_count": result.regression_count,
                    "approved": result.approved,
                    "total_cost_krw": result.total_cost,
                    "duration_ms": _ms(result.total_duration_sec),
                    "final_version": result.final_version,
                },
                "logs": [f"{bundle.folder}/logs/execution_log.json", f"{bundle.folder}/logs/execution_log.md",
                         f"{bundle.folder}/logs/metrics.json", f"{bundle.folder}/logs/condition_a.json"],
            }
        )

    _write(SAMPLES_DIR / "index.json", json.dumps(index, ensure_ascii=False, indent=2) + "\n")
    return index


if __name__ == "__main__":
    summary = generate_samples()
    print(f"generated {len(summary['problems'])} problems under {SAMPLES_DIR}")
    for p in summary["problems"]:
        b = p["condition_b"]
        print(
            f"- {p['folder']}: B status={b['status']} outcome={b['outcome']} "
            f"versions={b['rounds_run']} revisions={b['revision_count']} "
            f"defects_fixed={b['defects_fixed_total']} cost={b['total_cost_krw']}"
        )
    print(f"total cost: {summary['total_cost_krw']} {summary['currency']}")
