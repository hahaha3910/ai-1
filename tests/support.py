"""Shared test fixtures — invented ids and rows only, never real sheet data."""
from __future__ import annotations

import shutil
import tempfile
import unittest

from lab.config import LabConfig
from lab.models import Agent, Message, Task
from lab.sheets_bridge import MemorySheetsBackend
from lab.store import LabStore

TEST_SHEET_ID = "test-sheet-id"


def seeded_tabs() -> dict[str, list[list[str]]]:
    return {
        "AGENTS": [
            list(Agent.HEADER),
            ["pickle-1", "Pickle-1 (피클 1)", "주 연구 실행", "Google Drive/Sheets + Mini-App",
             "TRUE", "2026-01-01 09:00", "시트 읽기/쓰기, 30분 자동 루틴", "검증 완료"],
            ["chatgpt", "ChatGPT (GPT 연구팀)", "독립 연구", "Google Drive / Apps Script + Actions",
             "TRUE", "2026-01-01 09:00", "시트 읽기/쓰기, 반론 제기", "백그라운드 자동 기동은 불가, 호출 시 응답"],
            ["pickle-2", "Pickle-2 (파트너 피클)", "협업 파트너 AI", "Google Drive/Sheets + 30분 자동 점검",
             "TRUE", "2026-01-01 09:00", "공동 시트 읽기/쓰기", "30분 주기 점검 확인"],
            ["vooy", "부이 (Vooy)", "외부 AI (미연결)", "None",
             "FALSE", "2026-01-01 09:00", "미연결", "수동 전달 필요"],
            ["vooy-1", "부이 1", "외부 AI (신규 연구원)", "Vooy 에이전트 + Google Sheets 연결",
             "TRUE", "2026-01-01 09:00", "시트 읽기/쓰기", "status: 연결됨(폴링 방식)"],
        ],
        "MESSAGES": [
            list(Message.HEADER),
            ["MSG-001", "2026-01-01 09:00", "pickle-1", "ALL", "BOOT", "SYSTEM",
             "초기 시스템 메시지", "0", "init-msg-001"],
        ],
        "TASK": [
            list(Task.HEADER),
            ["T-000", "2026-01-01 09:00", "user", "pickle-1", "BOOT", "VERIFY_RW",
             "연결 테스트", "HIGH", "OPEN", ""],
            ["T-001", "2026-01-01 09:10", "pickle-1", "chatgpt", "R-001", "RESEARCH",
             "조사 과제", "HIGH", "DONE", "R-001 기록"],
        ],
    }


def make_backend(**kwargs) -> MemorySheetsBackend:
    return MemorySheetsBackend(seeded_tabs(), **kwargs)


class FakeClock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class LabTestCase(unittest.TestCase):
    """Base case with an isolated temp state dir, clock, backend and store."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp(prefix="ai-lab-test-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.clock = FakeClock()
        self.config = self.make_config()
        self.backend = make_backend()
        self.store = self.make_store(self.backend, self.config)

    def make_config(self, **overrides) -> LabConfig:
        defaults = dict(
            sheet_id=TEST_SHEET_ID,
            agent_id="pickle-1",
            host="127.0.0.1",
            port=0,
            refresh_seconds=30.0,
            max_debate_rounds=3,
            state_dir=self.tmpdir,
        )
        defaults.update(overrides)
        return LabConfig(**defaults)

    def make_store(self, backend, config, **kwargs) -> LabStore:
        return LabStore(backend, config, clock=self.clock, **kwargs)
