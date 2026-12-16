#!/usr/bin/env python3
"""AI R&D Lab v0.5 local command center.

Usage:
    python app.py            # loads .env, binds 127.0.0.1:8787 by default
    python app.py --demo     # in-memory sample data, no Google connection
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from lab.config import LabConfig, load_env_file
from lab.errors import ConfigError
from lab.server import build_store, create_server, shutdown_server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI R&D Lab v0.5 local command center")
    parser.add_argument("--host", help="bind address (default: AI_LAB_HOST or 127.0.0.1)")
    parser.add_argument("--port", type=int, help="bind port (default: AI_LAB_PORT or 8787)")
    parser.add_argument("--refresh-seconds", type=float, help="refresh interval (default: 30)")
    parser.add_argument("--demo", action="store_true", help="run with in-memory demo data")
    parser.add_argument("--no-poller", action="store_true", help="disable the background refresh thread")
    args = parser.parse_args(argv)

    env_file = Path(".env")
    if env_file.exists():
        load_env_file(env_file)

    overrides = {}
    if args.host:
        overrides["host"] = args.host
    if args.port:
        overrides["port"] = args.port
    if args.refresh_seconds:
        overrides["refresh_seconds"] = args.refresh_seconds

    try:
        config = LabConfig.from_env()
        if overrides:
            from dataclasses import replace
            config = replace(config, **overrides)
        config.validate_binding()
        store = build_store(config, demo=args.demo)
        server = create_server(config, store, start_poller=not args.no_poller)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    host, port = server.server_address[:2]
    print(f"AI R&D Lab v0.5 listening on http://{host}:{port} (agent={config.agent_id})")
    if args.demo:
        print("demo mode: in-memory sample data, nothing is written to Google Sheets")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down")
    finally:
        shutdown_server(server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
