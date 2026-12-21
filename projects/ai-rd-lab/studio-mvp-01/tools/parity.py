#!/usr/bin/env python3
"""STUDIO-MVP-01 루프 의미론 패리티 픽스처 (표준 라이브러리만, 0원).

QUALITY-02의 `quality_loop.py`(Python)를 기준 구현으로 두고, 같은 입력 시나리오를
브라우저용 JS 엔진(`assets/studio_core.js`)에도 먹여 결과가 같은지 비교하기 위한
픽스처를 만든다.

- 입력 시나리오(`scenarios`)와 Python 기대 결과(`expected`)를 한 JSON에 담는다.
- JS 실행은 `js_tests/run_parity.js`(Deno)가 하고, 비교는 `tools/studio_check.py` 또는
  `tests/test_studio_mvp.py`가 한다.

실행:
    python3 projects/ai-rd-lab/studio-mvp-01/tools/parity.py            # 픽스처 갱신
    python3 projects/ai-rd-lab/studio-mvp-01/tools/parity.py --check    # 비교만
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
DEFAULT_FIXTURES = PROJECT_ROOT / "js_tests" / "parity_fixtures.json"


def _quality_dir_candidates() -> list[Path]:
    """quality-loop-poc 위치 후보(저장소 형제 · 번들 형제 · 상위 디렉터리 탐색)."""
    cands: list[Path] = [
        PROJECT_ROOT.parent / "quality-loop-poc",
        PROJECT_ROOT / "quality-loop-poc",
        PROJECT_ROOT.parent / "projects" / "ai-rd-lab" / "quality-loop-poc",
    ]
    for anc in (PROJECT_ROOT, *PROJECT_ROOT.parents):
        cands.append(anc / "quality-loop-poc")
        cands.append(anc / "projects" / "ai-rd-lab" / "quality-loop-poc")
    seen: set[Path] = set()
    out: list[Path] = []
    for c in cands:
        try:
            r = c.resolve()
        except OSError:
            r = c
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out


def find_quality_dir() -> Path | None:
    for cand in _quality_dir_candidates():
        if (cand / "quality_loop.py").is_file() and (cand / "sample_problems.py").is_file():
            return cand
    return None


QUALITY_DIR = find_quality_dir() or (PROJECT_ROOT.parent / "quality-loop-poc")


def _load_quality():
    qdir = find_quality_dir()
    if qdir is None:
        raise SystemExit(
            "quality-loop-poc를 찾을 수 없습니다. 저장소에서는 projects/ai-rd-lab/quality-loop-poc, "
            "번들 단독 해제 환경에서는 project/와 같은 위치의 quality-loop-poc/ 가 필요합니다."
        )
    if str(qdir) not in sys.path:
        sys.path.insert(0, str(qdir))
    import quality_loop  # type: ignore
    return quality_loop


def _defect(cid: str, severity: str = "major", summary: str = "") -> dict[str, str]:
    return {
        "criterionId": cid,
        "summary": summary or f"{cid} 미충족",
        "severity": severity,
        "hint": f"{cid} 보강",
    }


def build_scenarios() -> list[dict[str, Any]]:
    """JS 엔진과 Python 엔진에 똑같이 입력할 시나리오 목록."""
    spec = {
        "id": "PARITY-SPEC",
        "title": "패리티 검증용 가상 명세",
        "statement": "합성 명세",
        "requirements": ["요구사항 A", "요구사항 B"],
    }
    base_policy = {
        "max_rounds": 3,
        "max_fixes_per_round": 3,
        "budget_limit": 0.0,
        "round_cost": 0.0,
        "rollback_tolerance": 0.0,
        "pass_early_exit": True,
    }
    scenarios: list[dict[str, Any]] = []

    # 1) 1라운드에서 바로 PASS → 조기 종료, 승인 대기
    scenarios.append({
        "name": "early_pass_round1",
        "spec": spec,
        "policy": dict(base_policy),
        "versions": [
            {"artifact": {"content": "v1 내용", "html": "<p>v1</p>"},
             "evaluation": {"score": 100.0, "passed": True, "defects": []}},
        ],
        "stop_before_round": None,
        "approval": {"approved": True, "approver": "사용자(가상)", "note": "승인", "stop_check": False},
    })

    # 2) 3라운드 소진(결함 지속) → MAX_ROUNDS, 최고 버전 보존
    scenarios.append({
        "name": "max_rounds_exhausted",
        "spec": spec,
        "policy": dict(base_policy),
        "versions": [
            {"artifact": {"content": "v1", "html": "<p>v1</p>"},
             "evaluation": {"score": 40.0, "passed": False, "defects": [_defect("d1", "major")]}},
            {"artifact": {"content": "v2", "html": "<p>v2</p>"},
             "evaluation": {"score": 60.0, "passed": False,
                            "defects": [_defect("d1", "major"), _defect("d2", "minor")]},
             "fix": {"fixed_defect_ids": ["d1"], "changes": ["d1 보강"], "cost": 0.0}},
            {"artifact": {"content": "v3", "html": "<p>v3</p>"},
             "evaluation": {"score": 70.0, "passed": False,
                            "defects": [_defect("d1", "major"), _defect("d2", "minor")]},
             "fix": {"fixed_defect_ids": ["d1", "d2"], "changes": ["d1 보강", "d2 보강"], "cost": 0.0}},
        ],
        "stop_before_round": None,
        "approval": None,
    })

    # 3) v2에서 점수 악화 → 롤백, v3에서 회복
    scenarios.append({
        "name": "degradation_rollback_then_recover",
        "spec": spec,
        "policy": dict(base_policy),
        "versions": [
            {"artifact": {"content": "v1", "html": "<p>v1</p>"},
             "evaluation": {"score": 60.0, "passed": False, "defects": [_defect("d1", "major")]}},
            {"artifact": {"content": "v2", "html": "<p>v2</p>"},
             "evaluation": {"score": 40.0, "passed": False, "defects": [_defect("d1", "major")]},
             "fix": {"fixed_defect_ids": ["d1"], "changes": ["d1 시도"], "cost": 0.0}},
            {"artifact": {"content": "v3", "html": "<p>v3</p>"},
             "evaluation": {"score": 70.0, "passed": False, "defects": [_defect("d1", "major")]},
             "fix": {"fixed_defect_ids": ["d1"], "changes": ["d1 재시도"], "cost": 0.0}},
        ],
        "stop_before_round": None,
        "approval": None,
    })

    # 4) 회귀(이전에 고친 결함 재발) → PASS 불인정 + 직전 최고로 롤백
    scenarios.append({
        "name": "regression_rollback_blocks_pass",
        "spec": spec,
        "policy": dict(base_policy),
        "versions": [
            {"artifact": {"content": "v1", "html": "<p>v1</p>"},
             "evaluation": {"score": 50.0, "passed": False,
                            "defects": [_defect("a", "major"), _defect("b", "minor")]}},
            {"artifact": {"content": "v2", "html": "<p>v2</p>"},
             "evaluation": {"score": 66.67, "passed": False,
                            "defects": [_defect("b", "minor"), _defect("c", "minor")]},
             "fix": {"fixed_defect_ids": ["a"], "changes": ["a 보강"], "cost": 0.0}},
            {"artifact": {"content": "v3", "html": "<p>v3</p>"},
             "evaluation": {"score": 50.0, "passed": True,
                            "defects": [_defect("a", "major"), _defect("b", "minor"), _defect("c", "minor")]},
             "fix": {"fixed_defect_ids": ["b", "c"], "changes": ["b 보강", "c 보강"], "cost": 0.0}},
        ],
        "stop_before_round": None,
        "approval": None,
    })

    # 5) 2라운드 시작 전 STOP → HALTED_STOP
    scenarios.append({
        "name": "stop_before_round2",
        "spec": spec,
        "policy": dict(base_policy),
        "versions": [
            {"artifact": {"content": "v1", "html": "<p>v1</p>"},
             "evaluation": {"score": 50.0, "passed": False, "defects": [_defect("d1", "major")]}},
            {"artifact": {"content": "v2", "html": "<p>v2</p>"},
             "evaluation": {"score": 80.0, "passed": False, "defects": [_defect("d1", "major")]},
             "fix": {"fixed_defect_ids": ["d1"], "changes": ["d1 보강"], "cost": 0.0}},
        ],
        "stop_before_round": 2,
        "approval": None,
    })

    # 6) 예산 초과(회차 비용 1원, 한도 0원) → 첫 라운드에서 HALTED_BUDGET
    budget_policy = dict(base_policy)
    budget_policy["round_cost"] = 1.0
    budget_policy["budget_limit"] = 0.0
    scenarios.append({
        "name": "budget_exceeded_fail_closed",
        "spec": spec,
        "policy": budget_policy,
        "versions": [
            {"artifact": {"content": "v1", "html": "<p>v1</p>"},
             "evaluation": {"score": 50.0, "passed": False, "defects": [_defect("d1", "major")]}},
        ],
        "stop_before_round": None,
        "approval": None,
    })

    # 7) 승인 대기 중 STOP → 승인 거부(HALTED_STOP)
    scenarios.append({
        "name": "stop_during_approval",
        "spec": spec,
        "policy": dict(base_policy),
        "versions": [
            {"artifact": {"content": "v1", "html": "<p>v1</p>"},
             "evaluation": {"score": 100.0, "passed": True, "defects": []}},
        ],
        "stop_before_round": None,
        "approval": {"approved": True, "approver": "사용자(가상)", "note": "승인 시도", "stop_check": True},
    })

    # 8) max_fixes_per_round=1 제한 확인
    limited = dict(base_policy)
    limited["max_fixes_per_round"] = 1
    scenarios.append({
        "name": "max_fixes_per_round_limit",
        "spec": spec,
        "policy": limited,
        "versions": [
            {"artifact": {"content": "v1", "html": "<p>v1</p>"},
             "evaluation": {"score": 33.33, "passed": False,
                            "defects": [_defect("a", "critical"), _defect("b", "major"), _defect("c", "minor")]}},
            {"artifact": {"content": "v2", "html": "<p>v2</p>"},
             "evaluation": {"score": 66.67, "passed": False,
                            "defects": [_defect("b", "major"), _defect("c", "minor")]},
             "fix": {"fixed_defect_ids": ["a"], "changes": ["a 보강"], "cost": 0.0}},
            {"artifact": {"content": "v3", "html": "<p>v3</p>"},
             "evaluation": {"score": 100.0, "passed": True, "defects": []},
             "fix": {"fixed_defect_ids": ["b"], "changes": ["b 보강"], "cost": 0.0}},
        ],
        "stop_before_round": None,
        "approval": {"approved": False, "approver": "사용자(가상)", "note": "거절", "stop_check": False},
    })

    return scenarios


def run_python_scenario(scenario: dict[str, Any]) -> dict[str, Any]:
    """quality_loop.py(기준 구현)로 시나리오 1건을 실행하고 결과를 직렬화한다."""
    ql = _load_quality()
    versions = scenario["versions"]
    policy_cfg = scenario["policy"]
    policy = ql.LoopPolicy(
        max_rounds=policy_cfg["max_rounds"],
        max_fixes_per_round=policy_cfg["max_fixes_per_round"],
        budget_limit=policy_cfg["budget_limit"],
        round_cost=policy_cfg["round_cost"],
        rollback_tolerance=policy_cfg["rollback_tolerance"],
        pass_early_exit=policy_cfg["pass_early_exit"],
    )
    spec = ql.Spec(
        spec_id=scenario["spec"]["id"], title=scenario["spec"]["title"],
        statement=scenario["spec"].get("statement", ""),
        requirements=list(scenario["spec"].get("requirements", [])),
    )
    counts = {"evaluations": 0}

    def _eval(ev: dict[str, Any]) -> Any:
        defects = [
            ql.Defect(criterion_id=d["criterionId"], summary=d.get("summary", ""),
                      severity=d.get("severity", "major"), hint=d.get("hint", ""))
            for d in ev.get("defects", [])
        ]
        return ql.Evaluation(score=float(ev["score"]), passed=bool(ev["passed"]), defects=defects)

    class _Drafter:
        def draft(self, _spec):
            a = versions[0]["artifact"]
            return ql.Artifact(content=a["content"], html=a.get("html"))

    class _Evaluator:
        def evaluate(self, _spec, _artifact):
            idx = counts["evaluations"]
            counts["evaluations"] += 1
            return _eval(versions[idx]["evaluation"])

    class _Fixer:
        def fix(self, _spec, _artifact, _defects):
            idx = counts["evaluations"]
            v = versions[idx]
            fix = v.get("fix", {})
            a = v["artifact"]
            return ql.FixOutcome(
                artifact=ql.Artifact(content=a["content"], html=a.get("html")),
                fixed_defect_ids=list(fix.get("fixed_defect_ids", [])),
                changes=list(fix.get("changes", [])),
                cost=float(fix.get("cost", 0.0)),
            )

    stop_before = scenario.get("stop_before_round")
    calls = {"n": 0}

    def stop_check() -> bool:
        calls["n"] += 1
        if stop_before is None:
            return False
        if stop_before == 1:
            return True
        # Python은 라운드마다 before_round(1)+before_fix(1, 2라운드 이상)+before_evaluate(1) = 3회 검사
        threshold = 1 if stop_before == 1 else 3 * stop_before - 3
        return calls["n"] >= threshold

    result = ql.run_quality_loop(spec, _Drafter(), _Evaluator(), _Fixer(), policy=policy, stop_check=stop_check)
    out: dict[str, Any] = {
        "status": result.status,
        "outcome": result.outcome,
        "rounds_run": result.rounds_run,
        "revision_count": result.revision_count,
        "defects_fixed_total": result.defects_fixed_total,
        "rollback_count": result.rollback_count,
        "regression_count": result.regression_count,
        "best_version": result.best_version,
        "final_version": result.final_version,
        "halt_reason": result.halt_reason,
        "total_cost_krw": round(result.total_cost, 6),
        "rounds": [
            {
                "version": rec.version,
                "produced_by": rec.produced_by,
                "requested_defect_ids": list(rec.requested_defect_ids),
                "claimed_fixed_ids": list(rec.claimed_fixed_ids),
                "regressions": list(rec.regressions),
                "degraded": rec.degraded,
                "rolled_back": rec.rolled_back,
                "effective_passed": rec.effective_passed,
                "score": rec.evaluation.score,
                "defect_ids": sorted(d.criterion_id for d in rec.evaluation.defects),
            }
            for rec in result.history
        ],
        "approval_error": None,
        "approval_status": None,
        "approval": None,
    }
    ap = scenario.get("approval")
    if ap is not None:
        try:
            ql.decide_approval(
                result,
                approved=bool(ap["approved"]),
                approver=str(ap["approver"]),
                note=str(ap.get("note", "")),
                stop_check=(lambda: True) if ap.get("stop_check") else (lambda: False),
            )
            out["approval_status"] = result.status
            out["approval"] = result.approval
        except Exception as exc:  # noqa: BLE001
            out["approval_error"] = type(exc).__name__
    return out


def build_fixture() -> dict[str, Any]:
    scenarios = build_scenarios()
    expected = {s["name"]: run_python_scenario(s) for s in scenarios}
    return {"schema": "studio-mvp-01-parity/1", "syntheticOnly": True, "scenarios": scenarios, "expected": expected}


def run_js_parity(fixtures_path: Path) -> dict[str, Any]:
    deno = None
    for cand in (str(Path.home() / ".local" / "bin" / "deno"), "/workspace/.local/bin/deno", "deno"):
        if cand == "deno":
            import shutil
            if shutil.which("deno"):
                deno = "deno"
        elif Path(cand).exists():
            deno = cand
        if deno:
            break
    if not deno:
        raise RuntimeError("deno를 찾을 수 없습니다.")
    script = PROJECT_ROOT / "js_tests" / "run_parity.js"
    proc = subprocess.run(
        [deno, "run", "--no-remote", "--allow-read", str(script), str(fixtures_path)],
        capture_output=True, text=True, timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"deno 실행 실패: {proc.stderr[:800]}")
    return json.loads(proc.stdout)


def compare(expected: dict[str, Any], actual: dict[str, Any]) -> list[str]:
    diffs: list[str] = []
    for name, exp in expected.items():
        act = actual.get(name)
        if act is None:
            diffs.append(f"{name}: JS 결과 없음")
            continue
        keys = [
            "status", "outcome", "rounds_run", "revision_count", "defects_fixed_total",
            "rollback_count", "regression_count", "best_version", "final_version",
            "halt_reason", "approval_status", "approval_error",
        ]
        for k in keys:
            if exp.get(k) != act.get(k):
                diffs.append(f"{name}.{k}: python={exp.get(k)!r} js={act.get(k)!r}")
        if abs(float(exp.get("total_cost_krw", 0)) - float(act.get("total_cost_krw", 0))) > 1e-6:
            diffs.append(f"{name}.total_cost_krw: python={exp.get('total_cost_krw')} js={act.get('total_cost_krw')}")
        if len(exp.get("rounds", [])) != len(act.get("rounds", [])):
            diffs.append(f"{name}.rounds 길이 불일치: python={len(exp.get('rounds', []))} js={len(act.get('rounds', []))}")
            continue
        for i, (er, ar) in enumerate(zip(exp["rounds"], act["rounds"])):
            for rk in ("version", "produced_by", "requested_defect_ids", "claimed_fixed_ids",
                       "regressions", "degraded", "rolled_back", "effective_passed", "defect_ids"):
                if er.get(rk) != ar.get(rk):
                    diffs.append(f"{name}.rounds[{i}].{rk}: python={er.get(rk)!r} js={ar.get(rk)!r}")
            if abs(float(er.get("score", 0)) - float(ar.get("score", 0))) > 1e-6:
                diffs.append(f"{name}.rounds[{i}].score: python={er.get('score')} js={ar.get('score')}")
    return diffs


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixtures", default=str(DEFAULT_FIXTURES))
    parser.add_argument("--check", action="store_true", help="픽스처를 다시 만들지 않고 JS 패리티만 비교")
    args = parser.parse_args()
    path = Path(args.fixtures)
    if not args.check or not path.exists():
        fixture = build_fixture()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(fixture, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"wrote {path} ({path.stat().st_size} bytes, scenarios={len(fixture['scenarios'])})")
    fixture = json.loads(path.read_text(encoding="utf-8"))
    actual = run_js_parity(path)
    diffs = compare(fixture["expected"], actual)
    if diffs:
        print("PARITY FAIL:")
        for d in diffs[:40]:
            print(" -", d)
        return 1
    print(f"PARITY PASS: {len(fixture['scenarios'])}/{len(fixture['scenarios'])} scenarios match (Python quality_loop ↔ JS StudioCore)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
