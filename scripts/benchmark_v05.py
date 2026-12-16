"""Run the v0.5 before/after optimization benchmark and print/write JSON.

Usage: python3 scripts/benchmark_v05.py [--out path.json]
No paid API is called; token numbers are estimates (characters // 4).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from lab.optimization import run_benchmark  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="v0.5 optimization before/after benchmark")
    parser.add_argument("--out", help="optional path to write the JSON report")
    args = parser.parse_args(argv)
    result = run_benchmark()
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {out_path}")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
