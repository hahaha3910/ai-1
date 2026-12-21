#!/usr/bin/env python3
"""STUDIO-MVP-01 오프라인 데이터 생성기 (표준 라이브러리만, 0원, 외부 요청 0).

QUALITY-02(`projects/ai-rd-lab/quality-loop-poc/sample_problems.py`)의 가상 문제 3종을
그대로 재사용해, 연수용 오프라인 앱(`index.html`)이 브라우저에서 바로 쓰는
`assets/studio_data.js`를 만든다.

- 문제 3종 × 기능 부분집합 64개(=2^6)의 시제품 산출물(md/html)과 독립 루브릭 평가 결과를
  미리 계산해 넣는다. 브라우저는 외부 요청 없이 이 표를 조회한다.
- 평가는 QUALITY-02의 실제 `RubricEvaluator`로 수행한다(자체 재채점 아님).
- 이 스크립트는 저장소 파일을 수정하지 않고 `assets/studio_data.js`만 새로 쓴다.

실행:
    python3 projects/ai-rd-lab/studio-mvp-01/tools/build_data.py
"""
from __future__ import annotations

import argparse
import importlib.util
import itertools
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
REPO_ROOT = PROJECT_ROOT.parents[2] if len(PROJECT_ROOT.parents) > 2 else PROJECT_ROOT
DEFAULT_OUT = PROJECT_ROOT / "assets" / "studio_data.js"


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


def _load_quality_modules():
    qdir = find_quality_dir()
    if qdir is None:
        raise SystemExit(
            "QUALITY-02 모듈을 찾을 수 없습니다. 저장소에서는 projects/ai-rd-lab/quality-loop-poc, "
            f"번들 단독 해제 환경에서는 project/와 같은 위치의 quality-loop-poc/ 가 필요합니다. 탐색 기준: {PROJECT_ROOT}"
        )
    if str(qdir) not in sys.path:
        sys.path.insert(0, str(qdir))
    import quality_loop  # type: ignore
    import sample_problems  # type: ignore
    return quality_loop, sample_problems


def subset_key(features: set[str], order: list[str]) -> str:
    """기능 부분집합 키 — 순서를 고정해 결정적으로 만든다."""
    return "|".join(f for f in order if f in features)


def build_payload() -> dict[str, Any]:
    ql, sp = _load_quality_modules()
    problems: list[dict[str, Any]] = []
    for bundle in sp.get_bundles():
        features_order = list(bundle.change_notes.keys())
        evaluator = bundle.evaluator()
        subsets: dict[str, Any] = {}
        for r in range(len(features_order) + 1):
            for comb in itertools.combinations(features_order, r):
                fset = set(comb)
                key = subset_key(fset, features_order)
                artifact = bundle.composer(fset)
                ev = evaluator.evaluate(bundle.spec, artifact)
                subsets[key] = {
                    "md": artifact.content,
                    "html": artifact.html or "",
                    "eval": {
                        "score": ev.score,
                        "passed": bool(ev.passed),
                        "defects": [
                            {
                                "criterionId": d.criterion_id,
                                "summary": d.summary,
                                "severity": d.severity,
                                "hint": d.hint,
                            }
                            for d in ev.defects
                        ],
                    },
                }
        problems.append(
            {
                "id": bundle.id,
                "folder": bundle.folder,
                "title": bundle.spec.title,
                "statement": bundle.spec.statement,
                "requirements": list(bundle.spec.requirements),
                "fictional": True,
                "features": features_order,
                "featureCount": len(features_order),
                "changeNotes": dict(bundle.change_notes),
                "criteria": [
                    {
                        "id": c.id,
                        "title": c.title,
                        "weight": c.weight,
                        "severity": c.severity,
                        "defectSummary": c.defect_summary,
                        "hint": c.fix_hint,
                    }
                    for c in bundle.criteria
                ],
                "subsetKeys": sorted(subsets.keys()),
                "subsets": subsets,
            }
        )
    return {
        "schema": "studio-mvp-01-data/1",
        "source": {
            "module": "projects/ai-rd-lab/quality-loop-poc/sample_problems.py",
            "rubric": "projects/ai-rd-lab/quality-loop-poc/quality_loop.py::RubricEvaluator",
            "note": "QUALITY-02 가상 문제 3종의 compose 결과와 RubricEvaluator 평가를 그대로 사용",
        },
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "syntheticOnly": True,
        "costKrw": 0,
        "problems": problems,
    }


def render_js(payload: dict[str, Any]) -> str:
    body = json.dumps(payload, ensure_ascii=False, indent=1)
    # 스크립트 안에서 </script> 가 나타나지 않도록 '<' 를 안전하게 이스케이프한다.
    body = body.replace("</", "<\\/")
    return (
        "/* AUTO-GENERATED by tools/build_data.py — 직접 수정하지 마세요.\n"
        " * 원천: QUALITY-02 sample_problems.py + quality_loop.RubricEvaluator (가상 문제 3종)\n"
        " * 합성 데이터 전용 · 비용 0원 · 외부 요청 0 */\n"
        "globalThis.STUDIO_DATA = " + body + ";\n"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    payload = build_payload()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_js(payload), encoding="utf-8")
    if not args.quiet:
        total_subsets = sum(len(p["subsets"]) for p in payload["problems"])
        print(f"wrote {out} ({out.stat().st_size} bytes, problems={len(payload['problems'])}, subsets={total_subsets})")
        for p in payload["problems"]:
            base = p["subsets"][""]["eval"]
            full = p["subsets"]["|".join(p["features"])]["eval"]
            print(f"- {p['id']}: features={p['featureCount']} base_score={base['score']} full_passed={full['passed']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
