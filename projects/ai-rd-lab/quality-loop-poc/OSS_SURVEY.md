# OSS 설계 참고 조사 — 반복 개선 시스템 PoC (QUALITY-02)

- 조사일: 2026-12-20 (KST)
- 방법: 패키지 설치(`pip install` 등) 없이, 실제 GitHub 저장소의 README와 LICENSE(및 `LICENSE-CODE`)만 `web_fetch`로 확인한 좁은 범위 조사.
- 원칙: 코드 복사·벤더링·의존성 추가 없음. 개념/패턴만 참고했으며, 이 PoC는 표준 라이브러리만 사용한다.
- 비용: 0원 (유료 API·클라우드·추적/텔레메트리 없음).

## 결론 요약

| 프로젝트 | 저장소 / 출처 URL | 확인한 라이선스 | 판정 | 이 PoC에서 참고한 패턴 | 반영 위치 |
|---|---|---|---|---|---|
| **MetaGPT** | https://github.com/FoundationAgents/MetaGPT | **MIT** (`LICENSE`: Copyright (c) 2024 Chenglin Wu) | **참고** | 역할별 SOP와 인계 계약 (`Code = SOP(Team)`, 제품/설계/엔지니어 역할 분담) | `Drafter`·`Evaluator`·`Fixer` 역할 프로토콜(최소 계약)과 `명세→초안→독립 평가→결함별 수정→회귀 확인→승인 대기` 단계 SOP |
| **langgraph** | https://github.com/langchain-ai/langgraph | **MIT** (`LICENSE`: Copyright (c) 2024 LangChain, Inc.) | **참고** | durable execution(상태 체크포인트·재개), human-in-the-loop(사람이 상태를 검사·수정) | 회차별 버전 스냅샷 보존, `best_version` 롤백, `AWAITING_APPROVAL` 승인 게이트 강제 |
| **crewAI** | https://github.com/crewAIInc/crewAI | **MIT** (`LICENSE`: Copyright (c) 2025 crewAI, Inc.) | **참고** | Crews(역할 기반 협업)·Flows(이벤트 기반 제어·상태) | 역할 분리(Drafter/Evaluator/Fixer)와 순차 흐름(평가→수정→재평가) 설계 |
| **OpenHands** | https://github.com/All-Hands-AI/OpenHands | **MIT** (`LICENSE`: Copyright © 2025 OpenHands contributors) | **참고(제한)** | 개발 루프와 격리 실행(로컬/Docker 샌드박스, 에이전트 서버 분리) | 작업 폴더 완전 격리(`projects/ai-rd-lab/quality-loop-poc/`), 외부 효과 0·비배포·실제 PC 조작 금지 원칙. 프레임워크는 설치·실행하지 않음 |
| **AutoGen** | https://github.com/microsoft/autogen | 저장소 상태 **ARCHIVED**; GitHub 표기 **CC-BY-4.0** (`LICENSE` = Creative Commons Attribution 4.0 International), 코드 라이선스 `LICENSE-CODE` = **MIT** | **보류** | 없음 | 채택하지 않음 |

## 프로젝트별 확인 내용

### 1. MetaGPT — 참고 (MIT)
- 출처: https://github.com/FoundationAgents/MetaGPT (default branch `main`), https://raw.githubusercontent.com/FoundationAgents/MetaGPT/main/LICENSE
- README 핵심 문장: "MetaGPT includes **product managers / architects / project managers / engineers**. It provides the entire process of a **software company along with carefully orchestrated SOPs.**" / "`Code = SOP(Team)` is the core philosophy."
- 라이선스 근거: GitHub 저장소 표기 `License: MIT License`; `LICENSE` 원문이 MIT 허가문(Copyright (c) 2024 Chenglin Wu)임을 확인.
- 차용한 패턴: 역할별로 입력·출력 계약을 분리하고(드래프터/평가자/수정자), 단계별 SOP를 고정.
- 차용하지 않은 것: MetaGPT 패키지·LLM 호출·역할 에이전트 구현·설치 안내(Python/Node/pnpm 요구) 등 일체. 코드 복사 없음.

### 2. langgraph — 참고 (MIT)
- 출처: https://github.com/langchain-ai/langgraph, https://raw.githubusercontent.com/langchain-ai/langgraph/main/LICENSE
- README 핵심 문장: "**Durable execution** — Build agents that persist through failures and can run for extended periods, automatically resuming from exactly where they left off." / "**Human-in-the-loop** — Seamlessly incorporate human oversight by inspecting and modifying agent state at any point during execution."
- 라이선스 근거: GitHub 저장소 표기 `License: MIT License`; `LICENSE` 원문 MIT(Copyright (c) 2024 LangChain, Inc.) 확인.
- 차용한 패턴: 상태 스냅샷 보존, 품질 악화 시 직전 최고 버전 롤백, 사람 승인 전 상태(`AWAITING_APPROVAL`)에서 정지.
- 구현 범위의 한계(정직 표기): 프로세스가 종료된 뒤 파일에서 자동으로 이어서 재개하는 `resume`은 이번 PoC 범위에 넣지 않았다. 회차별 스냅샷(`history`, `best_artifact`) 보존과 승인 대기까지만 구현했다. LangGraph 패키지는 설치·사용하지 않았다.

### 3. crewAI — 참고 (MIT)
- 출처: https://github.com/crewAIInc/crewAI, https://raw.githubusercontent.com/crewAIInc/crewAI/main/LICENSE
- README 핵심 문장: "**CrewAI Crews**: Optimize for autonomy and collaborative intelligence with role-based AI agents." / "**CrewAI Flows**: Build event-driven automations ... with native support for Crews." / "Secure, consistent state management between tasks"
- 라이선스 근거: GitHub 저장소 표기 `License: MIT License`; `LICENSE` 원문에 MIT 허가문(Copyright (c) 2025 crewAI, Inc.) 확인.
- 차용한 패턴: 역할 분리와 순차 흐름(초안→평가→수정→재평가), 단계 간 상태 전달.
- 차용하지 않은 것: CrewAI 패키지·Crew/Flow 구현·클라우드(AMP/Crew Control Plane)·텔레메트리 등 일체. 설치·실행 없음.

### 4. OpenHands — 참고(제한) (MIT)
- 출처: https://github.com/All-Hands-AI/OpenHands, https://raw.githubusercontent.com/OpenHands/OpenHands/main/LICENSE
- README 핵심 문장: "OpenHands Agent Canvas turns your coding agents into a self-hosted, always-on engineering team." / "It runs locally on your machine by default, but can connect to multiple “agent backends”, e.g. running agents in Docker containers, on VMs..." / "**Option 2: With a Docker Sandbox**"
- 라이선스 근거: GitHub 저장소 표기 `License: MIT License`; `LICENSE` 원문 MIT(Copyright © 2025 OpenHands contributors) 확인.
- 차용한 패턴: 격리 실행 경계(작업 폴더 밖 변경 금지, 외부 효과·배포·실제 PC 조작 금지)와 개발 루프(수정→테스트→재검증).
- 차용하지 않은 것: OpenHands 설치·Docker 실행·에이전트 서버·모델 호출. 이 PoC는 격리된 정적 폴더에서 표준 라이브러리 프로세스로만 실행된다.

### 5. AutoGen — 보류 (아카이브, 라이선스 혼재)
- 출처: https://github.com/microsoft/autogen, https://raw.githubusercontent.com/microsoft/autogen/main/LICENSE, https://raw.githubusercontent.com/microsoft/autogen/main/LICENSE-CODE
- 확인된 상태: GitHub 저장소 `Status: ARCHIVED`. README 경고문: "**⚠️ Project archived and no longer maintained** ... Microsoft is not providing bug fixes, security fixes, new features, or support for this project." / "Use archived repositories with caution." / "New users should start with Microsoft Agent Framework."
- 라이선스 근거: GitHub 표기 `License: Creative Commons Attribution 4.0 International`; `LICENSE` 원문이 CC-BY 4.0, `LICENSE-CODE` 원문이 MIT(Copyright (c) Microsoft Corporation).
- 판정 사유: 유지보수·보안 수정이 중단된 아카이브 저장소이며, 공식 문서도 새 프로젝트에는 후속 프레임워크(Microsoft Agent Framework)를 권고한다. 라이선스도 문서(CC-BY 4.0)와 코드(MIT)로 나뉘어 있어 검토 부담이 있다. 따라서 **채택 보류**, 코드·패턴 모두 사용하지 않았다.

## 라이선스·재사용 정리
- 참고한 4개 프로젝트(MetaGPT, langgraph, crewAI, OpenHands)는 모두 MIT로 확인됐다. 다만 이 PoC는 **어떤 코드·문서 문장도 복사하거나 의존성으로 추가하지 않았고**, 공개된 설계 개념(역할 분리, SOP, 체크포인트/롤백, 승인 게이트, 격리 실행)만 참고했다.
- AutoGen은 아카이브(유지보수 중단) 및 라이선스 이중 구조(문서 CC-BY 4.0 / 코드 MIT)로 **보류**했다. CC-BY 4.0은 출처 표시 의무가 있으므로 만약 향후 문서를 재사용한다면 별도 출처 표기가 필요하다(현재 미사용).
- 외부 패키지 설치·벤더링·네트워크 호출은 0건이며, 비용은 0원이다.
