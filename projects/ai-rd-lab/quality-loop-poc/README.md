# QUALITY-02 반복 개선 시스템 격리 PoC

공동 AI 연구소 과제 `GPT-LAB-1220-QUALITY-02`의 격리 PoC입니다.  
**0원 · 비배포 · 외부 패키지 없음(표준 라이브러리만) · 시트/클론 직접 쓰기 없음 · `STOP=TRUE` 유지**

## 폴더 구성

```
projects/ai-rd-lab/quality-loop-poc/
├── README.md                 # 이 문서
├── OSS_SURVEY.md             # OSS 설계 참고 조사(MetaGPT/langgraph/crewAI/OpenHands/AutoGen)
├── quality_loop.py           # 반복 개선 워크플로 엔진(격리 PoC)
├── sample_problems.py        # 가상 문제 3종 명세·루브릭·오프라인 composer(0원)
├── run_samples.py            # 조건 A/B 산출물 생성 스크립트
├── tests/
│   └── test_quality_loop.py  # unittest + pytest 호환 단위 테스트 35건
└── samples/                  # 공통 비교 산출물 3종(익명 A/B 블라인드 채점용)
    ├── README.md
    ├── index.json
    └── problem-01-campus-facility-report/
        problem-02-team-schedule/
        problem-03-small-business-promo/
            ├── spec.md
            ├── A/   (final.md, final.html)          # 조건 A: 일반 단일 AI 1회 초안
            ├── B/   (v1~v3, final.md/html)          # 조건 B: 반복 개선 워크플로
            └── logs/ (execution_log.*, metrics.json, condition_a.json)
```

## 워크플로 (`quality_loop.py`)

`명세(Spec) → 초안(Drafter) → 독립 평가(Evaluator) → 결함별 수정(Fixer) → 회귀 테스트 → 승인 대기`

### 핵심 정책
| 정책 | 구현 |
|---|---|
| 최대 3회 반복 | `MAX_ROUNDS = 3` 하드 상한. `LoopPolicy(max_rounds>3)`는 `ValueError`로 거부. 최대 후보 v1~v3 |
| 조기 종료(PASS 시) | 남은 결함 0·회귀 0이고 평가자 `passed=True`면 `early_exit_pass` 후 반복 종료 |
| 품질 악화 시 롤백/보존 | 직전 최고 점수보다 하락하면 해당 후보를 폐기(`rolled_back`)하고 직전 최고 버전을 작업 기준으로 되돌림. 다음 수정은 최고 버전의 결함 목록으로 수행 |
| 회귀 테스트 | 이전에 해소된 기준이 다시 결함으로 나타나면(reregression) `passed=True`여도 PASS 불인정·직전 최고 버전으로 롤백 |
| 예산/STOP 즉시 중단 | `stop_check`, 환경변수 `STOP=TRUE`/`QUALITY_LOOP_STOP=TRUE`, STOP 파일, `budget_limit`/`round_cost` 초과 시 각 단계 진입 전 즉시 `HALTED_STOP`/`HALTED_BUDGET` |
| 사용자 승인 게이트 강제 | 정상 종료는 항상 `AWAITING_APPROVAL`. PASS여도 자동 승인·발행 없음. `decide_approval(..., approved=True, approver=...)`로만 `APPROVED`, 승인 전 `require_approved()`는 예외 |
| 비용 | 기본 `budget_limit=0.0`, `round_cost=0.0` KRW. 유료 API·네트워크 호출 없음 |

### 역할 계약 (OSS 참고 패턴)
- `Drafter.draft(spec) -> Artifact`
- `Evaluator.evaluate(spec, artifact) -> Evaluation` (독립 평가: `RubricEvaluator`는 공개 `content`/`html`만 검사)
- `Fixer.fix(spec, artifact, defects) -> FixOutcome` (결함 id별 수정 내역 보고)

### 주요 상태
- `AWAITING_APPROVAL` — 정상 종료(PASS 또는 MAX_ROUNDS). 승인 대기.
- `APPROVED` / `REJECTED` — 명시적 승인/거절 후.
- `HALTED_STOP` — STOP 요청.
- `HALTED_BUDGET` — 예산 초과.

### 실행 중단(STOP)
- 기본: 환경변수 `STOP=TRUE` 또는 `QUALITY_LOOP_STOP=TRUE`이면 중단.
- 샘플 생성 스크립트: `projects/ai-rd-lab/quality-loop-poc/STOP` 파일이 존재하면 중단(현재 파일 없음).
- 존재 확인 중 오류가 나면 fail-closed로 중단한다.

## 실행 방법

```bash
# 1) 공통 비교 산출물 3종 재생성 (0원·오프라인)
python3 projects/ai-rd-lab/quality-loop-poc/run_samples.py

# 2) 단위 테스트 — stdlib unittest
python3 -m unittest discover -s projects/ai-rd-lab/quality-loop-poc/tests -p "test_*.py" -v

# 3) 단위 테스트 — pytest
python3 -m pytest projects/ai-rd-lab/quality-loop-poc/tests -v
```

테스트 로그는 `work/quality-02-test.txt`에 저장되어 있습니다(실측 명령·통과 건수 포함).

## 공통 비교 산출물 (`samples/`)

가상 문제 3종:
1. `problem-01-campus-facility-report` — 캠퍼스 시설 불편 신고 (가상 한빛대학교)
2. `problem-02-team-schedule` — 학생 팀 일정 조율 (가상 4~6인 팀)
3. `problem-03-small-business-promo` — 소상공인 홍보 시제품 (가상 해변 빵집 '파도빵')

각 문제마다:
- **조건 A** `A/final.md`, `A/final.html` — 일반 단일 AI 1회 초안(평가/수정 없음)
- **조건 B** `B/v1.* → B/v2.* → B/v3.*`, `B/final.*` — 반복 개선 워크플로(v3 = final)
- **로그** `logs/execution_log.json|md`, `logs/metrics.json`, `logs/condition_a.json` — 회차·결함별 수정·시간·수정 횟수·비용(0원)

### 블라인드 채점 안내
- 피클 3(`QUALITY-01`)에게는 각 문제 폴더의 `A/final.md|html`와 `B/final.md|html`만 넘기면 됩니다.
- A/B 외에 어느 AI·어느 조건인지 드러내는 이름은 본문에 넣지 않았습니다.
- **자체 점수는 확정하지 않았습니다.** `logs/`의 `gate_score_internal`은 워크플로 자체 게이트 기록이며 A/B 비교 점수가 아닙니다.
- 샘플 B는 모두 `AWAITING_APPROVAL`(자동 승인 없음)에서 멈췄고 비용은 0원입니다.
- 실행 시간은 오프라인 로컬 결정적 계산 시간(수 ms)이며 실제 LLM API 지연 시간이 아닙니다.

## 산출물의 한계와 정직성 표기
- 샘플 생성은 외부 LLM/API 호출 없이 `sample_problems.py`의 결정적 템플릿 composer로 수행했습니다. 즉 이 PoC는 "반복 개선 워크플로 메커니즘"의 격리 검증이며, 실제 LLM 호출 비용/지연/품질 향상 폭을 측정한 실험이 아닙니다.
- 등장하는 기관·상호·메뉴·가격·위치는 전부 가상 예시이며, 실제 전화번호·계정·통계·후기·수상 실적을 만들지 않았습니다.
- 조건 B는 사용자 승인 전이므로 발행·배포·시트 기록을 하지 않았습니다. 시트 기록과 피클 3 전달은 메인이 수행합니다.
- 이 폴더 밖의 운영·보안 코드(`lab/alert_events.py`, `lab/pc_assist/observer_poc.py`, `tests/test_pc_assist_poc.py`, `tests/test_harden_1220.py` 등)는 수정하지 않았습니다.
