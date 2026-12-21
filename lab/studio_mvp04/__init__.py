"""STUDIO-MVP-04 MOCK adapter 패키지 — 오프라인·합성(가상) 계약 전용.

* ``contracts``: 4종 도구 메타·공식 지원표·5종 상태·전이 표·수동 인계 스키마
* ``policy``: STOP=TRUE 잠금, 0원 차단, 명시 승인/철회, fail-closed 게이트
* ``mock_adapters``: ``ToolAdapter`` 프로토콜과 4종 MOCK 어댑터(외부 호출 0)
"""
from . import contracts, mock_adapters, policy

__all__ = ["contracts", "policy", "mock_adapters"]
