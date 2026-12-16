"""Environment-variable configuration.

No credentials, spreadsheet ids, emails or personal identifiers are stored in
this module. Everything private comes from the process environment (or a local
``.env`` file that is excluded from version control).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError

VERSION = "0.4.0"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
DEFAULT_REFRESH_SECONDS = 30.0
DEFAULT_MAX_DEBATE_ROUNDS = 3
DEFAULT_WATCH_TABS = ("AGENTS", "MESSAGES", "TASK")
DEFAULT_STATE_DIR = "state"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def read_env_file(path: str | os.PathLike) -> dict[str, str]:
    """Parse a simple KEY=VALUE ``.env`` file without touching the environment."""
    result: dict[str, str] = {}
    file_path = Path(path)
    if not file_path.exists():
        return result
    for raw in file_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            result[key] = value
    return result


def load_env_file(path: str | os.PathLike, environ: dict | None = None) -> dict[str, str]:
    """Fill environment variables from a ``.env`` file without overriding existing ones."""
    target = os.environ if environ is None else environ
    loaded = read_env_file(path)
    for key, value in loaded.items():
        if key not in target or target[key] == "":
            target[key] = value
    return loaded


def _split_list(value: str | None) -> tuple[str, ...] | None:
    if value is None:
        return None
    items = tuple(part.strip() for part in value.split(",") if part.strip())
    return items or None


@dataclass(frozen=True)
class LabConfig:
    """Runtime settings for the v0.4 command center."""

    sheet_id: str | None = None
    agent_id: str = "pickle-1"
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    refresh_seconds: float = DEFAULT_REFRESH_SECONDS
    max_debate_rounds: int = DEFAULT_MAX_DEBATE_ROUNDS
    state_dir: str = DEFAULT_STATE_DIR
    api_token: str | None = None
    auto_agent_ids: tuple[str, ...] | None = None
    watch_tabs: tuple[str, ...] = DEFAULT_WATCH_TABS
    gog_binary: str = "gog"

    @classmethod
    def from_env(cls, environ: dict | None = None) -> "LabConfig":
        env = os.environ if environ is None else environ

        def get(name: str, default: str = "") -> str:
            value = env.get(name)
            if value is None or str(value).strip() == "":
                return default
            return str(value).strip()

        sheet_id = get("AI_LAB_SHEET_ID") or None

        try:
            port = int(get("AI_LAB_PORT", str(DEFAULT_PORT)))
        except ValueError as exc:
            raise ConfigError("AI_LAB_PORT must be an integer") from exc
        if not (1 <= port <= 65535):
            raise ConfigError("AI_LAB_PORT out of range (1-65535)")

        try:
            refresh_seconds = float(get("AI_LAB_REFRESH_SECONDS", str(DEFAULT_REFRESH_SECONDS)))
        except ValueError as exc:
            raise ConfigError("AI_LAB_REFRESH_SECONDS must be a number") from exc
        if refresh_seconds < 1:
            raise ConfigError("AI_LAB_REFRESH_SECONDS must be >= 1 (Google Sheets quota safety)")

        try:
            max_rounds = int(get("AI_LAB_MAX_DEBATE_ROUNDS", str(DEFAULT_MAX_DEBATE_ROUNDS)))
        except ValueError as exc:
            raise ConfigError("AI_LAB_MAX_DEBATE_ROUNDS must be an integer") from exc
        if max_rounds < 1:
            raise ConfigError("AI_LAB_MAX_DEBATE_ROUNDS must be >= 1")

        host = get("AI_LAB_HOST", DEFAULT_HOST) or DEFAULT_HOST
        api_token = get("AI_LAB_API_TOKEN") or None
        auto_ids = _split_list(get("AI_LAB_AUTO_AGENT_IDS") or None)
        tabs = _split_list(get("AI_LAB_WATCH_TABS") or None) or DEFAULT_WATCH_TABS

        return cls(
            sheet_id=sheet_id,
            agent_id=get("AI_LAB_AGENT_ID", "pickle-1") or "pickle-1",
            host=host,
            port=port,
            refresh_seconds=refresh_seconds,
            max_debate_rounds=max_rounds,
            state_dir=get("AI_LAB_STATE_DIR", DEFAULT_STATE_DIR) or DEFAULT_STATE_DIR,
            api_token=api_token,
            auto_agent_ids=auto_ids,
            watch_tabs=tuple(tab.upper() for tab in tabs),
            gog_binary=get("AI_LAB_GOG_BINARY", "gog") or "gog",
        )

    def is_loopback(self) -> bool:
        host = self.host.strip().lower()
        return host in LOOPBACK_HOSTS or host.startswith("127.")

    def validate_binding(self) -> "LabConfig":
        """Refuse to expose the API on a non-loopback address without a token."""
        if not self.is_loopback() and not self.api_token:
            raise ConfigError(
                "AI_LAB_HOST is not a loopback address; set AI_LAB_API_TOKEN before binding it"
            )
        return self
