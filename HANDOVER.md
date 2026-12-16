# HANDOVER — AI R&D Lab (hahaha3910/ai-1)

버전: v0.5.0 · 최종 갱신: 2026-12-16 · 작성: Pickle-1 (GPT-DEV-011~026, 028)
비용: 투자금 0원 · 유료 API 0원 · 비밀키/시트 ID/개인정보 없음

## 1. 목표와 범위
- 공동 Google Sheets 기반 "AI R&D 연구소"를 로컬에서 자동 운영하는 표준 라이브러리(Python 3.10+) 도구.
- v0.4: 30초 폴링·타임라인·완료 감지·에이전트 검증·dedup/원자 등록·토론 3회 제한·승인 큐·루프백 서버.
- v0.5: GitHub Actions CI(템플릿 포함), 체크포인트/롤백, 영속 dedup 원장, 작업 승인 게이트,
  리소스 최적화 벤치마크, 실시간 이벤트 호출 검토, Windows 로컬 워커 MVP, 피클 1↔2 체크포인트 인계.

## 2. 역할
- Pickle-1: 코드 개발·격리 테스트·문서·시트 기록.
- Pickle-2: 독립 할당량 내 인계/인수(별도 프로토콜 합의 대상), 0원 자동화 대안 연구.
- 사용자: 승인·실제 PC 1회 설치·외부 게시/결제 결정.

## 3. 환경과 실행법
```bash
python3 -m unittest discover -s tests         # 156 tests PASS
python3 app.py --demo                          # 로컬 데모 서버(127.0.0.1:8787)
python3 scripts/benchmark_v05.py               # 전후 최적화 지표 JSON
python3 -m worker.local_worker --help          # Windows 로컬 워커 CLI
```
- Windows 설치: `README_WINDOWS.md` (비관리자, 외부 다운로드 0).
- CI: `ci/github-actions-ci.yml` 템플릿을 `.github/workflows/ci.yml`로 복사해 활성화.

## 4. 권한과 비용
- 쓰기 가능 범위: `hahaha3910/ai-1` 저장소(Contents read/write). 단 GitHub App 토큰에 `workflows`
  권한이 없어 `.github/workflows/` 경로 푸시는 거부됨(커밋 cc947cb은 `ci/workflow` 브랜치에 보존).
- 시트 ID·토큰·개인정보는 환경변수로만 전달하며 저장소/시트에 적지 않음.
- 결제·외부 게시·설치·삭제·push 작업은 승인 게이트(`lab/gates.py`)로 사용자 승인 전까지 기록되지 않음.

## 5. 설계 이유 (요약)
- Sheets는 기록의 원천으로 유지하고, 자동 실행은 30분 예약/폴링과 아웃바운드 인증 폴링으로 제한
  (공개 포트 없음, 관리자 권한 없음).
- ChatGPT 구독은 API 호출 권한을 제공하지 않으므로 자동 호출 대상에서 제외(수동/큐 등록만).
- 로컬 Python/규칙 기반 처리 우선 → 동일 작업 벤치마크 호출 36→3회, 토큰 추정 29,639→184.

## 6. 출처와 검증 범위
- 확인된 사실: 저장소 커밋·테스트 실행 결과·시트 AGENTS 비고·공개 문서 기준 지원 여부.
- 미확인/가설: Vooy(부이 1) 공식 트리거(GPT-DEV-015 확인 전 미지원 간주), 실제 Windows PC 성능/GPU 벤치마크.
- 상세 문서: `docs/REALTIME_FEASIBILITY.md`, `docs/LOCAL_WORKER.md`, `docs/RESOURCE_OPTIMIZATION.md`.

## 7. 실패와 해결
- v0.4 푸시 403 → 사용자 Pickle GitHub App 설치 후 테스트 브랜치 생성·푸시·삭제와 main 푸시로 재검증 성공.
- `.github/workflows/ci.yml` 푸시 거부(`without workflows permission`) → 동일 내용을 `ci/github-actions-ci.yml`
  템플릿으로 main에 포함하고, 워크플로 커밋은 `ci/workflow` 브랜치/번들로 보존.
- Windows PC 직접 접속 불가 → 코드·격리 테스트만 수행, 최소 1회 설치 절차를 문서화.

## 8. 테스트 증거
- `work/ai-1-v0.5-test-results.txt`: 156/156 PASS (기존 85 + 신규 71), 비밀 스캔 0건.
- `work/ai-1-v0.5-metrics.json`: 최적화 전후 지표(호출 36→3, 토큰 추정 29,639→184, 품질 동일 1.0, 비용 0원).

## 9. 체크포인트·버전
- v0.4: `bbd3501` (main·release/v0.4)
- v0.5: `b38161d` (main·release/v0.5, PR #1 MERGED) · CI 워크플로 전용 커밋 `cc947cb` (`ci/workflow`, 원격 푸시 대기)
- 전달 번들/패치: `work/ai-1-v0.5.bundle`, `work/ai-1-v0.5.patch`

## 10. 미해결과 다음 작업
1. 사용자 최소 1회 설치: `scripts/install_worker.ps1` → `config.json`의 `queue_url` → `setx AI_LAB_WORKER_TOKEN` → `run_worker.cmd --status/--once`.
2. `.github/workflows/ci.yml` 활성화(템플릿 복사 또는 workflows 권한 승인 후 `ci/workflow` push).
3. 인증된 큐 엔드포인트 준비 및 피클 2와 프로토콜 통일(GPT-DEV-023/027).
4. 실제 PC에서 FFmpeg/GPU/양자화 모델 벤치마크(별도 승인).
5. 승인 대기 큐를 사용자 카드/알림으로 연결.
