#!/usr/bin/env python3
"""STUDIO-MVP-01 정적·동작 검증기 (표준 라이브러리만, 0원, 외부 요청 0).

검증 항목
1. 정적 오프라인 경계: 외부 URL/통신 API 0, CSP 메타, 로컬 자산만 참조
2. 합성 데이터 무결성: studio_data.js(3문제 × 64 부분집합)가 QUALITY-02
   composer + RubricEvaluator 결과와 바이트 단위로 같음
3. 루프 패리티: Python quality_loop.py ↔ JS StudioCore (8개 주입 시나리오)
4. 합성 문제 3종 JS 완주/회귀: Deno로 JS 엔진을 실제 실행, 산출물 검증,
   Python quality_loop 직접 실행 결과와 지표 일치
5. 산출물 정적 검사: 외부 URL 0, QUALITY-02 루브릭으로 v1/v2/v3 재평가(6→3→0 결함, 0→50→100점)

실행:
    python3 projects/ai-rd-lab/studio-mvp-01/tools/studio_check.py [--out <dir>]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
ASSETS = PROJECT_ROOT / "assets"
DEFAULT_OUT = PROJECT_ROOT / "outputs" / "verification"


def _quality_dir_candidates() -> list[Path]:
    """quality-loop-poc 위치 후보.

    저장소 레이아웃(projects/ai-rd-lab/quality-loop-poc)과 번들 단독 해제 레이아웃
    (project/와 같은 위치의 quality-loop-poc/)을 모두 찾고, 상위 디렉터리도 차례로 살핀다.
    """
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
    """QUALITY-02 모듈(quality_loop.py·sample_problems.py)이 있는 디렉터리를 찾는다."""
    for cand in _quality_dir_candidates():
        if (cand / "quality_loop.py").is_file() and (cand / "sample_problems.py").is_file():
            return cand
    return None


QUALITY_DIR = find_quality_dir() or (PROJECT_ROOT.parent / "quality-loop-poc")

FORBIDDEN_NETWORK = [
    ("http_url", re.compile(r"https?://", re.I)),
    ("fetch_call", re.compile(r"\bfetch\s*\(")),
    ("xhr", re.compile(r"\bXMLHttpRequest\b")),
    ("websocket", re.compile(r"\bWebSocket\b")),
    ("eventsource", re.compile(r"\bEventSource\b")),
    ("sendbeacon", re.compile(r"\bsendBeacon\b")),
    ("importscripts", re.compile(r"\bimportScripts\b")),
    ("import_css", re.compile(r"@import\b")),
    ("css_url_http", re.compile(r"url\(\s*['\"]?https?:", re.I)),
    ("script_src_remote", re.compile(r"<script[^>]+src\s*=\s*['\"](?:https?:)?//", re.I)),
    ("link_remote", re.compile(r"<link[^>]+href\s*=\s*['\"](?:https?:)?//", re.I)),
]

SENSITIVE_OUTPUT_PATTERNS = [
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("korean_phone", re.compile(r"\b01[016789][\-\s.]?\d{3,4}[\-\s.]?\d{4}\b")),
    ("rrn", re.compile(r"\b\d{6}-\d{7}\b")),
    ("github_token", re.compile(r"(?:ghp_|gho_|ghs_|github_pat_)[0-9A-Za-z_]{20,}")),
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z_\-]{20,}")),
]


def _load_quality():
    qdir = find_quality_dir()
    if qdir is None:
        raise SystemExit(
            "quality-loop-poc를 찾을 수 없습니다. 저장소에서는 projects/ai-rd-lab/quality-loop-poc, "
            "번들 단독 해제 환경에서는 project/와 같은 위치의 quality-loop-poc/ 가 필요합니다. "
            f"탐색 기준: {PROJECT_ROOT}"
        )
    if str(qdir) not in sys.path:
        sys.path.insert(0, str(qdir))
    import quality_loop  # type: ignore
    import sample_problems  # type: ignore
    return quality_loop, sample_problems


def find_deno() -> str | None:
    for cand in (str(Path.home() / ".local" / "bin" / "deno"), "/workspace/.local/bin/deno"):
        if Path(cand).exists():
            return cand
    return shutil.which("deno")


# ---------------------------------------------------------------------------
# 1. 정적 오프라인 경계
# ---------------------------------------------------------------------------
def static_checks() -> dict[str, Any]:
    files = [
        PROJECT_ROOT / "index.html",
        ASSETS / "styles.css",
        ASSETS / "studio_core.js",
        ASSETS / "studio_app.js",
        ASSETS / "studio_integrations.js",
        ASSETS / "synthetic_scenarios.js",
        ASSETS / "studio_data.js",
    ]
    findings: list[str] = []
    sizes: dict[str, int] = {}
    for f in files:
        if not f.exists():
            findings.append(f"missing: {f.relative_to(PROJECT_ROOT)}")
            continue
        text = f.read_text(encoding="utf-8")
        sizes[str(f.relative_to(PROJECT_ROOT))] = len(text.encode("utf-8"))
        for name, pat in FORBIDDEN_NETWORK:
            for m in pat.finditer(text):
                snippet = text[max(0, m.start() - 30): m.start() + 40].replace("\n", " ")
                findings.append(f"{f.name}: {name}: …{snippet}…")
    html = (PROJECT_ROOT / "index.html").read_text(encoding="utf-8")
    csp_required = ["default-src 'none'", "connect-src 'none'", "form-action 'none'", "base-uri 'none'"]
    csp_ok = all(x in html for x in csp_required) and 'http-equiv="Content-Security-Policy"' in html
    srcs = re.findall(r'<script[^>]+src="([^"]+)"', html)
    hrefs = re.findall(r'<link[^>]+href="([^"]+)"', html)
    local_refs_ok = all((PROJECT_ROOT / s).exists() for s in srcs) and all((PROJECT_ROOT / h).exists() for h in hrefs)
    if not local_refs_ok:
        findings.append("local script/link reference missing")
    sandbox_ok = 'sandbox="allow-scripts"' in html or 'sandbox="allow-scripts allow-forms"' in html
    inline_handler = re.findall(r"\son[a-z]+\s*=\s*['\"]", html)
    if inline_handler:
        findings.append(f"inline event handler attributes in index.html: {len(inline_handler)}")
    return {
        "schema": "studio-mvp-01-static-checks/1",
        "syntheticOnly": True,
        "ok": not findings and csp_ok and local_refs_ok and sandbox_ok,
        "findings": findings,
        "file_bytes": sizes,
        "csp_ok": csp_ok,
        "local_refs_ok": local_refs_ok,
        "script_refs": srcs,
        "style_refs": hrefs,
        "iframe_sandbox_ok": sandbox_ok,
    }


# ---------------------------------------------------------------------------
# 2. 합성 데이터 무결성
# ---------------------------------------------------------------------------
def load_studio_data_js() -> dict[str, Any]:
    text = (ASSETS / "studio_data.js").read_text(encoding="utf-8")
    start = text.index("globalThis.STUDIO_DATA = ") + len("globalThis.STUDIO_DATA = ")
    end = text.rindex(";")
    return json.loads(text[start:end])


def data_integrity_checks() -> dict[str, Any]:
    data = load_studio_data_js()
    ql, sp = _load_quality()
    errors: list[str] = []
    bundles = {b.id: b for b in sp.get_bundles()}
    if data.get("schema") != "studio-mvp-01-data/1":
        errors.append("data schema mismatch")
    if len(data.get("problems", [])) != 3:
        errors.append("problems != 3")
    checked = 0
    for p in data["problems"]:
        bundle = bundles.get(p["id"])
        if bundle is None:
            errors.append(f"unknown problem {p['id']}")
            continue
        evaluator = bundle.evaluator()
        feats = list(bundle.change_notes.keys())
        if p["features"] != feats:
            errors.append(f"{p['id']}: feature order mismatch")
        if len(p["subsets"]) != 64:
            errors.append(f"{p['id']}: subset count {len(p['subsets'])} != 64")
        for key, sub in p["subsets"].items():
            fset = set(key.split("|")) if key else set()
            if not fset <= set(feats):
                errors.append(f"{p['id']}: bad subset key {key!r}")
                continue
            artifact = bundle.composer(fset)
            ev = evaluator.evaluate(bundle.spec, artifact)
            if sub["md"] != artifact.content or sub["html"] != (artifact.html or ""):
                errors.append(f"{p['id']}[{key}]: artifact mismatch")
            want = {
                "score": ev.score, "passed": bool(ev.passed),
                "defects": [
                    {"criterionId": d.criterion_id, "summary": d.summary, "severity": d.severity, "hint": d.hint}
                    for d in ev.defects
                ],
            }
            if sub["eval"] != want:
                errors.append(f"{p['id']}[{key}]: eval mismatch")
            checked += 1
    return {"ok": not errors, "errors": errors[:30], "checked_subsets": checked, "problems": len(data["problems"])}


# ---------------------------------------------------------------------------
# 3. 루프 패리티
# ---------------------------------------------------------------------------
def parity_check() -> dict[str, Any]:
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import parity  # type: ignore
    fixture = parity.build_fixture()
    tmp = Path(tempfile.mkdtemp(prefix="studio-parity-"))
    try:
        fx_path = tmp / "fixtures.json"
        fx_path.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
        deno = find_deno()
        if not deno:
            return {"ok": False, "error": "deno not found", "scenarios": len(fixture["scenarios"])}
        script = PROJECT_ROOT / "js_tests" / "run_parity.js"
        proc = subprocess.run([deno, "run", "--no-remote", "--allow-read", str(script), str(fx_path)],
                              capture_output=True, text=True, timeout=120, env={**os.environ, "NO_COLOR": "1"})
        if proc.returncode != 0:
            return {"ok": False, "error": proc.stderr[:800], "scenarios": len(fixture["scenarios"])}
        actual = json.loads(proc.stdout)
        diffs = parity.compare(fixture["expected"], actual)
        return {"ok": not diffs, "diffs": diffs[:30], "scenarios": len(fixture["scenarios"]), "names": sorted(actual.keys())}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------------------
# 3-2. 연동 슬롯 계약 (스킬 카드 6종 수동 인계 · MOCK adapter 상태 계약)
# ---------------------------------------------------------------------------
def integration_static_checks() -> dict[str, Any]:
    findings: list[str] = []
    for name in ("studio_integrations.js", "studio_app.js"):
        p = ASSETS / name
        if not p.is_file():
            findings.append(f"missing: assets/{name}")
            continue
        text = p.read_text(encoding="utf-8")
        for label, pat in (
            ("innerHTML assignment", re.compile(r"\.innerHTML\s*=")),
            ("insertAdjacentHTML", re.compile(r"\.insertAdjacentHTML\s*\(")),
            ("document.write", re.compile(r"document\.write\s*\(")),
            ("eval", re.compile(r"(?<![A-Za-z0-9_])eval\s*\(")),
            ("new Function", re.compile(r"new\s+Function\s*\(")),
        ):
            if pat.search(text):
                findings.append(f"{name}: forbidden {label}")
    mod = ASSETS / "studio_integrations.js"
    mod_text = mod.read_text(encoding="utf-8") if mod.is_file() else ""
    required_tokens = [
        "DRAFT (SYNTHETIC)", "validateSkillCardBundle", "applySkillCardToStep",
        "MOCK_ADAPTER_STATES", "evaluateAdapterGate",
        "UNCONNECTED", "AUTH_REQUIRED", "ZERO_COST_BLOCKED", "SIMULATED", "APPROVAL_REQUIRED",
        "Higgsfield", "CapCut", "Skydive", "FFmpeg",
    ]
    for token in required_tokens:
        if token not in mod_text:
            findings.append(f"studio_integrations.js: missing token {token}")
    html = (PROJECT_ROOT / "index.html").read_text(encoding="utf-8")
    for token in ('id="integration-slot"', 'id="slot-skill-file"', 'src="assets/studio_integrations.js"'):
        if token not in html:
            findings.append(f"index.html: missing {token}")
    return {"ok": not findings, "findings": findings[:30]}


def integration_contract_check() -> dict[str, Any]:
    static = integration_static_checks()
    deno = find_deno()
    if not deno:
        return {"ok": False, "static": static, "blocked": "deno not found", "passed": 0, "failed": 0, "checks": []}
    script = PROJECT_ROOT / "js_tests" / "run_integrations.js"
    proc = subprocess.run([deno, "run", "--no-remote", "--allow-read", str(script)],
                          capture_output=True, text=True, timeout=120, env={**os.environ, "NO_COLOR": "1"})
    if not proc.stdout.strip():
        return {"ok": False, "static": static, "error": proc.stderr[-800:], "passed": 0, "failed": 0, "checks": []}
    try:
        summary = json.loads(proc.stdout)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "static": static, "error": f"JSON parse 실패: {exc}", "passed": 0, "failed": 0, "checks": []}
    failed_checks = [c for c in summary.get("checks", []) if not c.get("ok")]
    return {
        "ok": bool(summary.get("ok")) and static["ok"],
        "static": static,
        "schema": summary.get("schema"),
        "syntheticOnly": summary.get("syntheticOnly"),
        "passed": summary.get("passed", 0),
        "failed": summary.get("failed", 0),
        "groups": summary.get("groups", {}),
        "failed_checks": failed_checks[:10],
        "checks": summary.get("checks", []),
    }


# ---------------------------------------------------------------------------
# 3-3. P2 4건 회귀 (L-08 민감값 필터 · L-03/L-04 중첩 타입 · L-05 loop 재검증)
# ---------------------------------------------------------------------------
def p2_security_check() -> dict[str, Any]:
    deno = find_deno()
    if not deno:
        return {"ok": False, "blocked": "deno not found", "passed": 0, "failed": 0, "groups": {}, "checks": []}
    script = PROJECT_ROOT / "js_tests" / "run_p2_security.js"
    proc = subprocess.run([deno, "run", "--no-remote", "--allow-read", str(script)],
                          capture_output=True, text=True, timeout=120, env={**os.environ, "NO_COLOR": "1"})
    if not proc.stdout.strip():
        return {"ok": False, "error": proc.stderr[-800:], "passed": 0, "failed": 0, "groups": {}, "checks": []}
    try:
        summary = json.loads(proc.stdout)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"JSON parse 실패: {exc}", "passed": 0, "failed": 0, "groups": {}, "checks": []}
    failed_checks = [c for c in summary.get("checks", []) if not c.get("ok")]
    return {
        "ok": bool(summary.get("ok")),
        "schema": summary.get("schema"),
        "syntheticOnly": summary.get("syntheticOnly"),
        "passed": summary.get("passed", 0),
        "failed": summary.get("failed", 0),
        "groups": summary.get("groups", {}),
        "failed_checks": failed_checks[:10],
        "checks": summary.get("checks", []),
    }


# ---------------------------------------------------------------------------
# 4·5. 합성 문제 3종 JS 완주 + Python 기준 비교 + 산출물 검증
# ---------------------------------------------------------------------------
def python_three_problem_run() -> list[dict[str, Any]]:
    ql, sp = _load_quality()
    policy = ql.LoopPolicy(max_rounds=ql.MAX_ROUNDS, max_fixes_per_round=3, budget_limit=0.0, round_cost=0.0)
    out = []
    for bundle in sp.get_bundles():
        result = ql.run_quality_loop(
            bundle.spec, bundle.drafter(), bundle.evaluator(), bundle.fixer(),
            policy=policy, stop_check=lambda: False,
        )
        out.append({
            "id": bundle.id,
            "status": result.status,
            "outcome": result.outcome,
            "rounds_run": result.rounds_run,
            "revision_count": result.revision_count,
            "defects_fixed_total": result.defects_fixed_total,
            "rollback_count": result.rollback_count,
            "regression_count": result.regression_count,
            "best_version": result.best_version,
            "final_version": result.final_version,
            "total_cost_krw": round(result.total_cost, 6),
            "approved": result.approved,
            "scores": [rec.evaluation.score for rec in result.history],
            "defects_per_round": [sorted(d.criterion_id for d in rec.evaluation.defects) for rec in result.history],
        })
    return out


def synthetic_js_run(out_dir: Path) -> dict[str, Any]:
    deno = find_deno()
    if not deno:
        return {"ok": False, "blocked": "deno not found (BLOCKED)"}
    cmd = [deno, "run", "--no-remote", "--allow-read", "--allow-write",
           str(PROJECT_ROOT / "js_tests" / "run_synthetic.js"), str(out_dir)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        return {"ok": False, "error": proc.stderr[-1200:], "stdout": proc.stdout[-500:]}
    summary = json.loads(proc.stdout)
    return {"ok": bool(summary.get("ok")), "summary": summary}


def verify_outputs(out_dir: Path) -> dict[str, Any]:
    ql, sp = _load_quality()
    bundles = {b.id: b for b in sp.get_bundles()}
    errors: list[str] = []
    per_problem: list[dict[str, Any]] = []
    for problem in load_studio_data_js()["problems"]:
        pid = problem["id"]
        d = out_dir / problem["folder"]
        run = json.loads((d / "run.json").read_text(encoding="utf-8"))
        ok = True
        for name in ("prototype-v1.html", "prototype-v2.html", "prototype-v3.html", "summary.md", "summary.html",
                     "source.md", "record.json", "handoff.md"):
            if not (d / name).exists():
                errors.append(f"{pid}: missing {name}")
                ok = False
        # 외부 URL 0 검사 (모든 산출물)
        for f in d.iterdir():
            if f.is_file():
                txt = f.read_text(encoding="utf-8", errors="ignore")
                if re.search(r"https?://", txt, re.I):
                    errors.append(f"{pid}/{f.name}: external URL found")
                    ok = False
                for sname, spat in SENSITIVE_OUTPUT_PATTERNS:
                    if spat.search(txt):
                        errors.append(f"{pid}/{f.name}: sensitive pattern {sname}")
                        ok = False
        # QUALITY-02 루브릭으로 JS 산출물 재평가
        bundle = bundles[pid]
        rubric_scores = []
        rubric_defects = []
        for ver in (1, 2, 3):
            md = (d / f"prototype-v{ver}.md").read_text(encoding="utf-8")
            html = (d / f"prototype-v{ver}.html").read_text(encoding="utf-8")
            ev = bundle.evaluator().evaluate(bundle.spec, ql.Artifact(content=md, html=html))
            rubric_scores.append(ev.score)
            rubric_defects.append(sorted(x.criterion_id for x in ev.defects))
        if rubric_scores != [0.0, 50.0, 100.0]:
            errors.append(f"{pid}: rubric scores {rubric_scores} != [0, 50, 100]")
            ok = False
        record = json.loads((d / "record.json").read_text(encoding="utf-8"))
        if record.get("status") != "APPROVED" or record.get("approved") is not True or record.get("costKrw") != 0:
            errors.append(f"{pid}: record approval/cost mismatch")
            ok = False
        # P3-2: record JSON의 편집 원본 Markdown 참조 키(sourceMd)가 source.md와 일치하는지 확인
        source_md_text = (d / "source.md").read_text(encoding="utf-8")
        src_ref = record.get("sourceMdRef") or {}
        if record.get("sourceMd") != source_md_text:
            errors.append(f"{pid}: record.sourceMd != source.md")
            ok = False
        if src_ref.get("generator") != "buildSourceMd" or src_ref.get("format") != "text/markdown" or src_ref.get("chars") != len(source_md_text):
            errors.append(f"{pid}: record.sourceMdRef mismatch {src_ref!r}")
            ok = False
        # P3-3: 검증 로그 JSON은 schema와 syntheticOnly:true를 명시해야 한다
        for fname in ("record.json", "run.json", "stop_check.json"):
            doc = json.loads((d / fname).read_text(encoding="utf-8"))
            if not isinstance(doc.get("schema"), str) or not doc.get("schema") or doc.get("syntheticOnly") is not True:
                errors.append(f"{pid}/{fname}: missing schema/syntheticOnly")
                ok = False
        per_problem.append({
            "id": pid, "ok": ok and run.get("checks", {}).get("problem_ok") is True,
            "rubric_scores_v1_v2_v3": rubric_scores,
            "rubric_defect_counts": [len(x) for x in rubric_defects],
            "record_status": record.get("status"), "record_approved": record.get("approved"),
        })
    summary_doc = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    if not isinstance(summary_doc.get("schema"), str) or not summary_doc.get("schema") or summary_doc.get("syntheticOnly") is not True:
        errors.append("summary.json: missing schema/syntheticOnly")
    return {"ok": not errors and all(p["ok"] for p in per_problem), "errors": errors[:30], "problems": per_problem}


def compare_python_js(py_rows: list[dict[str, Any]], js_summary: dict[str, Any]) -> dict[str, Any]:
    js_by_id = {p["id"]: p for p in js_summary.get("problems", [])}
    diffs: list[str] = []
    for row in py_rows:
        pdir = None
        for p in (js_summary.get("problems") or []):
            if p["id"] == row["id"]:
                pdir = p["folder"]
        if pdir is None:
            diffs.append(f"{row['id']}: missing JS result")
            continue
        run_json = json.loads((Path(js_summary["_out_dir"]) / pdir / "run.json").read_text(encoding="utf-8"))
        c = run_json["checks"]
        pairs = [
            ("status", row["status"], c["loop_status"]),
            ("outcome", row["outcome"], c["loop_outcome"]),
            ("rounds_run", row["rounds_run"], c["rounds_run"]),
            ("revision_count", row["revision_count"], c["revision_count"]),
            ("defects_fixed_total", row["defects_fixed_total"], c["defects_fixed_total"]),
            ("rollback_count", row["rollback_count"], c["rollback_count"]),
            ("regression_count", row["regression_count"], c["regression_count"]),
            ("best_version", row["best_version"], c["best_version"]),
            ("final_version", row["final_version"], c["final_version"]),
            ("total_cost_krw", row["total_cost_krw"], c["total_cost_krw"]),
            ("scores", row["scores"], c["scores"]),
            ("defects_per_round", row["defects_per_round"], c["defect_sequence"]),
        ]
        for name, a, b in pairs:
            if a != b:
                diffs.append(f"{row['id']}.{name}: python={a!r} js={b!r}")
    return {"ok": not diffs, "diffs": diffs}


def run_all(out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, Any] = {
        "schema": "studio-mvp-01-verification/1",
        "syntheticOnly": True,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
    }

    static = static_checks()
    result["static_offline"] = static
    (out_dir / "static_checks.txt").write_text(
        json.dumps(static, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    integ = data_integrity_checks()
    result["data_integrity"] = integ

    parity = parity_check()
    result["loop_parity"] = parity

    integ = integration_contract_check()
    result["integration_contract"] = integ

    p2sec = p2_security_check()
    result["p2_security"] = p2sec

    three_dir = out_dir / "three_problems"
    if three_dir.exists():
        shutil.rmtree(three_dir)
    js_run = synthetic_js_run(three_dir)
    result["synthetic_js_run"] = {"ok": js_run.get("ok"), "blocked": js_run.get("blocked"), "error": js_run.get("error")}
    if js_run.get("ok"):
        summary = js_run["summary"]
        # P3-3: JS 요약 로그에도 schema와 syntheticOnly:true가 있는지 확인한다.
        summary_schema_ok = isinstance(summary.get("schema"), str) and bool(summary.get("schema")) and summary.get("syntheticOnly") is True
        result["synthetic_js_run"]["schema_ok"] = summary_schema_ok
        summary["_out_dir"] = str(three_dir)
        result["outputs_verification"] = verify_outputs(three_dir)
        py_rows = python_three_problem_run()
        result["python_quality_loop"] = py_rows
        result["python_vs_js"] = compare_python_js(py_rows, summary)
        # 요약에서 임시 키 제거
        summary.pop("_out_dir", None)
        (out_dir / "synthetic_js_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    checks = [result["static_offline"]["ok"], result["data_integrity"]["ok"], result["loop_parity"]["ok"],
              result["integration_contract"]["ok"], result["p2_security"]["ok"], bool(result["synthetic_js_run"]["ok"])]
    if "outputs_verification" in result:
        checks.append(result["outputs_verification"]["ok"])
        checks.append(result["python_vs_js"]["ok"])
    result["ok"] = all(checks)
    (out_dir / "verification_summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = [
        "STUDIO-MVP-01 검증 요약 (오프라인·0원)",
        f"- 정적 오프라인 경계: {'PASS' if result['static_offline']['ok'] else 'FAIL'} (외부 URL/통신 API 0, CSP {'OK' if result['static_offline']['csp_ok'] else 'NG'})",
        f"- 합성 데이터 무결성: {'PASS' if result['data_integrity']['ok'] else 'FAIL'} ({result['data_integrity']['checked_subsets']} subsets)",
        f"- 루프 패리티(Python quality_loop ↔ JS StudioCore): {'PASS' if result['loop_parity']['ok'] else 'FAIL'} ({result['loop_parity'].get('scenarios')} 시나리오)",
        f"- 연동 슬롯 계약(스킬 카드 6종·MOCK adapter): {'PASS' if result['integration_contract']['ok'] else 'FAIL'} "
        f"({result['integration_contract'].get('passed')}항목 통과·실패 {result['integration_contract'].get('failed')}, 외부 호출 0·STOP 차단)",
        f"- P2 4건 회귀(L-08 필터·L-03/L-04 타입·L-05 loop 승인/정책): {'PASS' if result['p2_security']['ok'] else 'FAIL'} "
        f"({result['p2_security'].get('passed')}항목 통과·실패 {result['p2_security'].get('failed')})" +
        (f" ({result['p2_security'].get('blocked')})" if result['p2_security'].get('blocked') else ''),
        f"- 합성 3종 JS 완주/회귀: {'PASS' if result['synthetic_js_run']['ok'] else 'FAIL'}" + (f" ({result['synthetic_js_run'].get('blocked')})" if result['synthetic_js_run'].get('blocked') else ''),
    ]
    if "outputs_verification" in result:
        ov = result["outputs_verification"]
        lines.append(f"- 산출물 검증(외부 URL 0·QUALITY-02 루브릭 재평가·record): {'PASS' if ov['ok'] else 'FAIL'} " +
                     ", ".join(f"{p['id'].split('-',1)[0]}:{p['rubric_scores_v1_v2_v3']}" for p in ov["problems"]))
        lines.append(f"- Python quality_loop ↔ JS 3문제 지표 일치: {'PASS' if result['python_vs_js']['ok'] else 'FAIL'}")
    lines.append(f"- 종합: {'PASS' if result['ok'] else 'FAIL'}")
    (out_dir / "verification_log.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args()
    res = run_all(Path(args.out))
    print((Path(args.out) / "verification_log.txt").read_text(encoding="utf-8"))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
