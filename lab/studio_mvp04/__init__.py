"""STUDIO-MVP-04 MOCK adapter 패키지 — 오프라인·합성(가상) 계약 전용.

* ``contracts``: 4종 도구 메타·공식 지원표·5종 상태·전이 표·수동 인계 스키마·슬롯 계약 상수
* ``policy``: STOP=TRUE 잠금, 0원 차단, 명시 승인/철회, fail-closed 게이트
* ``mock_adapters``: ``ToolAdapter`` 프로토콜과 4종 MOCK 어댑터(외부 호출 0)
* ``slot_sync``: studio-mvp-01 슬롯 계약·어댑터 레지스트리 정합 대조(오프라인 스냅샷 + JS 정적 대조)
* ``cli``: 오프라인 진단·모의 실행 CLI(``python3 -m lab.studio_mvp04.cli``)
"""
from . import contracts, mock_adapters, policy, slot_sync

__all__ = ["contracts", "policy", "mock_adapters", "slot_sync", "cli"]


def __getattr__(name: str):
    """``cli`` 는 지연 import 한다 — ``python3 -m lab.studio_mvp04.cli`` 실행 시
    runpy 의 "found in sys.modules ... prior to execution" 경고를 피하기 위해서다."""
    if name == "cli":
        from .cli import main as _cli_main  # noqa: F401 - 서브모듈 로드로 패키지 속성이 채워진다

        return globals()["cli"]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
