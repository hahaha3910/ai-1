#!/usr/bin/env python3
"""관제실 화면(command-center-mobile)과 스냅샷을 HTML 파일 하나로 묶는다.

휴대폰에서 파일 하나만 열면 되도록 만든다. 로컬 파일만 읽고 쓰며 네트워크를 쓰지 않는다.
인라인 스크립트·스타일은 CSP 해시로 그 내용만 허용하고 connect-src 'none'을 유지한다.
스냅샷은 민감정보 검사를 다시 통과해야 하며, 결과 파일에는 연구소 기록이 들어가므로
저장소(공개)에 커밋하지 않도록 저장소 안쪽 경로에는 쓰지 않는다.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import export_command_center_snapshot as exporter  # noqa: E402

APP_DIR = Path(__file__).resolve().parents[1] / "command-center-mobile"
CSS_TAG = '<link rel="stylesheet" href="styles.css">'
JS_TAG = '<script src="app.js" defer></script>'


def _csp_hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii") + "'"


def _replace_once(html: str, old: str, new: str) -> str:
    if html.count(old) != 1:
        raise exporter.ExportError(f"화면 원본에서 예상한 위치를 찾지 못했습니다: {old[:40]}")
    return html.replace(old, new)


def build_page(snapshot_text: str) -> str:
    try:
        snapshot = json.loads(snapshot_text)
    except json.JSONDecodeError:
        raise exporter.ExportError("스냅샷이 올바른 JSON이 아닙니다.") from None
    if not isinstance(snapshot, dict) or snapshot.get("schema") != exporter.SCHEMA_ID:
        raise exporter.ExportError(f"schema 값이 {exporter.SCHEMA_ID} 이어야 합니다.")
    # \u0040 같은 이스케이프를 푼 값이 페이지에 들어가므로 원문과 푼 값을 모두 검사한다.
    decoded = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    if exporter.scan_sensitive_text(snapshot_text) or exporter.scan_sensitive_text(decoded):
        raise exporter.ExportError("스냅샷에 민감정보 의심 패턴이 있어 중단했습니다.")

    html = (APP_DIR / "index.html").read_text(encoding="utf-8")
    css = (APP_DIR / "styles.css").read_text(encoding="utf-8")
    js = (APP_DIR / "app.js").read_text(encoding="utf-8")
    if "</script" in js.lower() or "</style" in css.lower():
        raise exporter.ExportError("화면 원본에 인라인으로 넣을 수 없는 문자열이 있습니다.")
    html = _replace_once(html, "script-src 'self'", "script-src " + _csp_hash(js))
    html = _replace_once(html, "style-src 'self'", "style-src " + _csp_hash(css))
    html = _replace_once(html, CSS_TAG, f"<style>{css}</style>")
    html = _replace_once(html, JS_TAG, "")
    # '<'를 \u003c로 바꾸면 데이터 안의 </script>나 <!-- 가 태그로 해석되지 않는다.
    data = decoded.replace("<", "\\u003c")
    tail = f'<script type="application/json" id="embeddedSnapshot">{data}</script>\n<script>{js}</script>\n</body>'
    return _replace_once(html, "</body>", tail)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="build_command_center_page.py", description=__doc__.splitlines()[0])
    parser.add_argument("--snapshot", required=True, metavar="PATH", help="export_command_center_snapshot.py 출력")
    parser.add_argument("--out", required=True, metavar="PATH", help="만들 HTML 파일(저장소 바깥)")
    parser.add_argument("--force", action="store_true", help="기존 파일 덮어쓰기 허용")
    args = parser.parse_args(argv)
    try:
        target = Path(args.out).resolve()
        if APP_DIR.parent in target.parents:
            raise exporter.ExportError("저장소 안에는 쓸 수 없습니다. 연구소 기록이 공개될 수 있습니다.")
        source = Path(args.snapshot)
        if source.stat().st_size > exporter.MAX_SNAPSHOT_BYTES:
            raise exporter.ExportError("스냅샷이 너무 큽니다(최대 1.5MB).")
        exporter.write_output(build_page(source.read_text(encoding="utf-8")), target, force=args.force)
    except exporter.ExportError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2
    except (OSError, UnicodeError) as exc:
        print(f"오류: 파일을 처리하지 못했습니다({type(exc).__name__}).", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
