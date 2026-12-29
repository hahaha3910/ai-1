#!/usr/bin/env python3
"""오프라인 로컬 변환기: 시트 내보내기(TASK/MESSAGES) -> 관제실 스냅샷 JSON.

`command-center-mobile/sample_snapshot.json`과 호환되는
`command-center-mobile.snapshot.v1` 스냅샷 1개를 만든다.

경계 (이 파일이 지키는 선):
- 표준 라이브러리만 사용한다. 네트워크 호출 0 (소켓/HTTP 클라이언트 import 없음).
- 입력은 로컬 파일(`--tasks`, `--messages`, `--agents`) 또는 내장 합성 입력(`--sample`)뿐이다.
- 시트에 쓰지 않는다. 외부로 아무것도 보내지 않는다. 비용 0원.
- 민감정보(API 키, Bearer, 개인키 헤더, 이메일, 한국 휴대폰, 32자+ 토큰)는
  `[REDACTED]`로 마스킹하고 개수만 `meta.redactedCount`에 남긴다. 원문은 출력하지 않는다.
- `__proto__` / `constructor` / `prototype` 키는 읽는 즉시 버린다.
- 추정 진행률·임의 점수는 만들지 않는다. 입력 시트에 적힌 상태 건수와 시각만 집계한다.
- 실패하면 아무것도 쓰지 않는다(fail-closed, 종료 코드 2).
- `command-center-mobile/` 아래 파일은 덮어쓰지 않는다(기존 모바일 앱 보호).

CLI 예시:
    python3 tools/export_command_center_snapshot.py --sample --now 2026-12-22T01:00:00+09:00
    python3 tools/export_command_center_snapshot.py --tasks task.csv --messages messages.tsv \\
        --mode auto --out /tmp/snapshot.json
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import re
import sys
import tempfile
import unicodedata
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

SCHEMA_ID = "command-center-mobile.snapshot.v1"
STALE_THRESHOLD_HOURS = 72
KST = timezone(timedelta(hours=9))
REDACTED = "[REDACTED]"
DEFAULT_ORIGIN_MAIN = "0bddb7a"

MAX_INPUT_BYTES = 5 * 1024 * 1024
# command-center-mobile/app.js의 입력 상한(500,000자 / 1.5MB)과 맞춘다.
MAX_SNAPSHOT_CHARS = 500000
MAX_SNAPSHOT_BYTES = 1500000
MAX_ITEMS = {"tracks": 20, "agents": 30, "tasks": 200, "messages": 200}
# 관제 요약 목록(보고·결과물·승인 대기·중복 ID)의 상한. 전체 건수는 aggregates에 따로 남긴다.
MAX_SUMMARY_ITEMS = 12
MAX_CURRENT_TASKS = 3
MAX_STALE_HOURS = 24 * 365
# 승인 대기는 명시적으로 표시된 것만 센다. 본문 속 '승인' 언급으로 추측하지 않는다.
APPROVAL_STATUSES = frozenset({"AWAITING_APPROVAL", "APPROVAL_REQUIRED", "PENDING_APPROVAL"})
APPROVAL_REQUEST_TYPES = frozenset({"APPROVAL_REQUEST"})
APPROVAL_CLOSE_TYPES = frozenset({"APPROVAL_GRANTED", "APPROVAL_DENIED", "APPROVAL_WITHDRAWN"})

DANGEROUS_KEYS = frozenset({"__proto__", "constructor", "prototype"})
NOT_AGENT_IDS = frozenset({"", "all", "user", "none", "-"})
RESERVED_SENDERS = frozenset({"user", "all"})
STATUS_ORDER = ("OPEN", "IN_PROGRESS", "BLOCKED", "DONE")
UNASSIGNED_TRACK = "UNASSIGNED"
MIN_TOKEN_ENTROPY = 3.0
_ASCII_DIGIT_RE = re.compile(r"[0-9]")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")

# JS 정규식의 `\b`는 ASCII 단어문자([A-Za-z0-9_]) 기준이다. Python의 `\b`는 유니코드
# `\w`(한글 포함) 기준이라 '토큰sk-...'처럼 한글에 붙은 비밀이나 토큰에서 경계가 사라진다.
# 그래서 비밀/토큰 경계는 JS `\b`와 동치인 ASCII lookaround로 통일한다.
_ASCII_WORD_START = r"(?<![A-Za-z0-9_])"
_ASCII_WORD_END = r"(?![A-Za-z0-9_])"
# JS `\b`를 그대로 옮긴 경계. `\b`는 '단어문자 앞'뿐 아니라 '단어문자 뒤'(다음이 단어문자가
# 아닐 때)도 경계라서, 앞/뒤 어느 쪽이든 한쪽은 반드시 [A-Za-z0-9_]다. 특히 후행은
# `-`(단어문자가 아님) 뒤에서도 경계가 성립해 버리므로, 끝은 단어문자 뒤여야 한다.
_JS_WORD_BOUNDARY = r"(?:(?<![A-Za-z0-9_])(?=[A-Za-z0-9_])|(?<=[A-Za-z0-9_])(?![A-Za-z0-9_]))"

# JS RegExp `\s`의 공백 문자 집합. JS는 U+FEFF를 공백으로 보고 \x1c~\x1f·\x85는 빼므로
# Python `\s`와 다르다. 휴대폰 구분자가 U+FEFF여도 앱과 같은 결과가 나오게 명시한다.
_JS_SPACE_CLASS = r" \t\n\v\f\r\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_PHONE_SEP = r"[\-" + _JS_SPACE_CLASS + r".]"

# ---------------------------------------------------------------------------
# app.js@a612e1c `normalizeForScan` 동치 정규화 (PKL3-RP-085 N-12 D6)
# ---------------------------------------------------------------------------
# app.js:
#   INVISIBLE_CHAR_RE = /[\u00AD\u034F\u061C\u180E\u200B-\u200F\u202A-\u202E
#     \u2060-\u2069\u3164\u2800\uFEFF\u0890-\u0891\u{13439}-\u{1343F}\p{Cf}]/gu
# QuickJS 1.19.4 `\p{Cf}` 161자 + 명시 9자(0890-0891, 13439-1343F) + Cf가 아닌 명시
# 3자(034F, 3164, 2800) = 아래 174자. QuickJS 1.19.4로 0..10FFFF 전수 대조해 차이 0.
_INVISIBLE_CHAR_RE = re.compile(
    "["
    "\\u00AD\\u034F\\u0600-\\u0605\\u061C\\u06DD\\u070F\\u0890-\\u0891\\u08E2\\u180E"
    "\\u200B-\\u200F\\u202A-\\u202E\\u2060-\\u206F\\u2800\\u3164\\uFEFF\\uFFF9-\\uFFFB"
    "\\U000110BD\\U000110CD\\U00013430-\\U0001343F\\U0001BCA0-\\U0001BCA3"
    "\\U0001D173-\\U0001D17A\\U000E0001\\U000E0020-\\U000E007F"
    "]"
)
# 전각 FF01..FF5E → ASCII (JS: ch.charCodeAt(0) - 0xFEE0)
_FULLWIDTH_FOLD = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}
# JS RegExp `\s` 집합(공백 제거 compact 패스가 지우는 문자)
_JS_WS_CHARS = frozenset(
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_JS_WS_RE = re.compile("[" + _JS_SPACE_CLASS + "]")
_JS_WS_CHAR_RE = re.compile("[" + _JS_SPACE_CLASS + "]")
_WS_PRECEDED_S_RE = re.compile(r"(?<=[" + _JS_SPACE_CLASS + r"])s")
# 공백 제거 compact 문자열에서 앞 문자가 compact 단어문자가 아닌 sk- 시작(원본 경계도 통과).
_COMPACT_SK_OK_RE = re.compile(r"(?<![A-Za-z0-9_\-])sk-")


def normalize_for_scan(text: str) -> str:
    """app.js `normalizeForScan`와 같은 선행 정규화(제로폭·Cf 제거, 전각→ASCII, U+3000→공백)."""
    s = _INVISIBLE_CHAR_RE.sub("", text)
    s = s.translate(_FULLWIDTH_FOLD)
    return s.replace("\u3000", " ")


# app.js ALLOWED_IDENTIFIER_PATTERNS — long-token 예외 허용 식별자(PKL3-RP-085 N-12 D1).
_ALLOWED_IDENTIFIER_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"[0-9a-fA-F]{40}"),
    re.compile(r"[0-9a-fA-F]{64}"),
    re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"),
    re.compile(r"USER-MSG-[0-9]{8}-[0-9]{4}-(?:STATUS_CHECK|PAUSE_ALL|APPROVE_MERGE|ASSIGN_TASK|CUSTOM)(?:-[0-9]+)?"),
    re.compile(r"user-msg-[0-9]{8}-[0-9]{4}-(?:status_check|pause_all|approve_merge|assign_task|custom)(?:-[0-9]+)?"),
)


def is_allowed_identifier(token: str) -> bool:
    """공개 식별자(SHA-1/256 hex, UUID, 자체 USER-MSG id)는 long-token 마스킹에서 제외한다."""
    return any(pattern.fullmatch(token) is not None for pattern in _ALLOWED_IDENTIFIER_RES)


# 이메일 모양 — app.js와 같은 상한/모양(PKL3-RP-085 N-12 D8):
# 로컬 {1,64}, 도메인 {1,255}, TLD {2,24}, 선행 lookbehind 없음. `@`가 없으면 규칙을 건너뛴다.
_EMAIL_PATTERN_SRC = r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,255}\.[A-Za-z]{2,24}"

# 휴대폰 — app.js phone-kr과 같은 대안 순서/모양(D5): +82 모바일, +82 서울, 01x, 02.
# JS `\b`/`\s`는 ASCII 단어문자·JS 공백 집합으로 옮긴다.
_PHONE_KR_SRC = (
    r"(?:\+82" + _PHONE_SEP + r"?0?1[016789]" + _PHONE_SEP + r"?[0-9]{3,4}" + _PHONE_SEP + r"?[0-9]{4}"
    + r"|\+82" + _PHONE_SEP + r"?0?2" + _PHONE_SEP + r"?[0-9]{3,4}" + _PHONE_SEP + r"?[0-9]{4}"
    + r"|" + _ASCII_WORD_START + r"01[016789]" + _PHONE_SEP + r"?[0-9]{3,4}" + _PHONE_SEP + r"?[0-9]{4}"
    + r"|" + _ASCII_WORD_START + r"02" + _PHONE_SEP + r"?[0-9]{3,4}" + _PHONE_SEP + r"?[0-9]{4})"
    + _ASCII_WORD_END
)

# 나머지 app.js@a612e1c 패턴(순서·연산자 그대로). JS `/i`(u 없음)는 ASCII 대소문자만 접으므로
# Python `re.ASCII | re.IGNORECASE`로 옮긴다.
_PRIVATE_KEY_SRC = r"-----BEGIN (?:PGP PRIVATE KEY BLOCK|[A-Za-z ]*PRIVATE KEY)-----"
_BEARER_SRC = r"Bearer[ \t]+[A-Za-z0-9._\-]{16,}"
_API_KEY_SK_SRC = r"(?<![A-Za-z0-9_\-])sk-[A-Za-z0-9_\-]{16,}"
_GOOGLE_API_KEY_SRC = r"AIza[0-9A-Za-z_\-]{16,}"
_AKIA_SRC = r"(?<![A-Za-z0-9_])AKIA[0-9A-Z]{16}"
_GITHUB_TOKEN_SRC = r"(?:ghp|gho|ghu|ghs|ghr|github_pat)_[0-9A-Za-z_]{16,}"
_SLACK_TOKEN_SRC = r"xox[baprs]-[0-9A-Za-z\-]{10,}"
# app.js api-key = AIza… | \bAKIA… | (?<![A-Za-z0-9_\-])sk-… (D2·D3)
_API_KEY_SRC = r"(?:" + _GOOGLE_API_KEY_SRC + r"|" + _AKIA_SRC + r"|" + _API_KEY_SK_SRC + r")"
_ASCII_CI = re.ASCII | re.IGNORECASE

# 앱(app.js)이 그대로 쓰는 길이 상한과 맞춘다.
_LEN = {
    "id": 80,
    "name": 80,
    "role": 100,
    "status": 24,
    "status_long": 120,
    "tone": 16,
    "time": 40,
    "note": 160,
    "note_long": 200,
    "title": 160,
    "subject": 160,
    "text": 400,
    "short": 40,
    "origin": 16,
}


class ExportError(ValueError):
    """변환이 안전하게 끝낼 수 없을 때. 메시지에 원문 입력값을 넣지 않는다."""


# ---------------------------------------------------------------------------
# 민감정보 패턴 (필드 단위 레닥션)
# ---------------------------------------------------------------------------

# 규칙 계약·문서·정적 가드 테스트용 목록(실행 경로는 아래 _APP_PARITY_RULES 하나만 쓴다).
# 패턴 자체는 모두 app.js@a612e1c 규칙과 같다.
_SENSITIVE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key", re.compile(_PRIVATE_KEY_SRC, _ASCII_CI)),
    ("bearer", re.compile(_BEARER_SRC, _ASCII_CI)),
    ("api-key-sk", re.compile(_API_KEY_SK_SRC)),
    ("google-api-key", re.compile(_GOOGLE_API_KEY_SRC)),
    ("github-token", re.compile(_GITHUB_TOKEN_SRC)),
    ("slack-token", re.compile(_SLACK_TOKEN_SRC)),
    ("email", re.compile(_EMAIL_PATTERN_SRC)),
    ("phone-kr", re.compile(_PHONE_KR_SRC)),
)

# app.js SENSITIVE_PATTERNS와 같은 순서·패턴(api-key → github-token → private-key → bearer →
# slack-token → email → phone-kr → long-token). redact_text/scan/sweep가 모두 이 순서를 따른다.
# long-token 경계는 JS `\b`를 그대로 옮긴다(PKL3-RP-080 N-01: '0'+'-'*42는 매치 아님).
_LONG_TOKEN_RE = re.compile(
    _JS_WORD_BOUNDARY
    + r"(?=[A-Za-z0-9_\-]{32,}" + _JS_WORD_BOUNDARY + r")"
    + r"(?=[A-Za-z0-9_\-]*[0-9])"
    + r"[A-Za-z0-9_\-]{32,}"
    + _JS_WORD_BOUNDARY
)
_LONG_TOKEN_RUN_RE = re.compile(r"[A-Za-z0-9_\-]{32,}")

_APP_PARITY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("api-key", re.compile(_API_KEY_SRC)),
    ("github-token", re.compile(_GITHUB_TOKEN_SRC)),
    ("private-key", re.compile(_PRIVATE_KEY_SRC, _ASCII_CI)),
    ("bearer", re.compile(_BEARER_SRC, _ASCII_CI)),
    ("slack-token", re.compile(_SLACK_TOKEN_SRC)),
    ("email", re.compile(_EMAIL_PATTERN_SRC)),
    ("phone-kr", re.compile(_PHONE_KR_SRC)),
    ("long-token", _LONG_TOKEN_RE),
)
# long-token은 O(n) 런 스캐너(_redact_long_tokens)로 적용하고, 나머지 7종은 이 순서로 적용한다.
_APP_REDACT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = _APP_PARITY_RULES[:-1]

# app.js compactSource — 공백을 지운 2차 패스에서만 쓰는 강한 접두 규칙(D7).
# (email·phone-kr·long-token에는 compactSource가 없다.)
_COMPACT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("api-key", re.compile(r"(?:" + _GOOGLE_API_KEY_SRC + r"|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_\-]{16,})")),
    ("github-token", re.compile(_GITHUB_TOKEN_SRC)),
    ("private-key", re.compile(r"-----BEGIN(?:PGP[A-Z]*PRIVATEKEY(?:BLOCK)?|[A-Z]*PRIVATEKEY)-----", _ASCII_CI)),
    ("bearer", re.compile(r"Bearer(?=[A-Za-z0-9._\-]*[0-9])[A-Za-z0-9._\-]{16,}", _ASCII_CI)),
    ("slack-token", re.compile(_SLACK_TOKEN_SRC)),
)


def _to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def shannon_entropy(text: str) -> float:
    """문자 분포의 섀넌 엔트로피(비트/문자)."""
    if not text:
        return 0.0
    counts: dict[str, int] = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    n = len(text)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def _iter_long_token_spans(text: str):
    r"""app.js long-token 규칙의 매치 스팬을 런 단위 선형 스캔(O(n))으로 돌려준다.

    `_LONG_TOKEN_RE`를 그대로 sub하면 `'1-'*50000`처럼 숫자·하이픈이 번갈아 나오는 런에서
    JS \b 시작 후보마다 문자 룩어헤드가 끝까지 재스캔해 O(n²)가 된다(PKL3-RP-084
    E-02/E-03~E-05). 최대 런 R = [A-Za-z0-9_\-]{32,}에서 app.js long-token 매치는 최대 1개다:
    - JS \b 시작 경계는 R의 첫 단어문자(선행 '-' 제외)에서 성립하고,
    - 탐욕 [A-Za-z0-9_\-]{32,} + 후행 JS \b는 R의 마지막 단어문자 바로 뒤(후행 '-' 제외)에서 끝난다.
    따라서 스팬은 [첫 단어문자, 마지막 단어문자+1)이고, 길이 32 이상이며 런에 숫자가 있을 때
    앱 long-token이 매치한다(엔트로피·문자 종류 조건은 없다).
    """
    for match in _LONG_TOKEN_RUN_RE.finditer(text):
        run = match.group(0)
        left = len(run) - len(run.lstrip("-"))
        right = len(run) - len(run.rstrip("-"))
        start = match.start() + left
        end = match.end() - right
        if end - start < 32:
            continue
        token = text[start:end]
        if not _ASCII_DIGIT_RE.search(token):
            continue
        yield start, end, token


def _redact_long_tokens(text: str) -> tuple[str, int]:
    """app.js long-token 규칙을 선형 스캔으로 적용한다(allowIdentifier 예외 포함, D1)."""
    if not _ASCII_DIGIT_RE.search(text):
        return text, 0
    parts: list[str] = []
    last = 0
    count = 0
    for start, end, token in _iter_long_token_spans(text):
        if is_allowed_identifier(token):
            continue
        parts.append(text[last:start])
        parts.append(REDACTED)
        last = end
        count += 1
    if count == 0:
        return text, 0
    parts.append(text[last:])
    return "".join(parts), count


class _CompactMap:
    r"""공백을 지운 compact 문자열과 원본 인덱스 양방향 매핑(지연 계산).

    app.js buildCompactScan은 원본의 JS \s를 모두 지운 문자열과 compact→원본 인덱스 맵을 만든다.
    매핑이 필요한 곳은 api-key 의 `sk-` 왼쪽 경계 검사(T-36/P3-05)와 T-43/P3-07 재개뿐이므로
    전체 인덱스 배열을 O(n) Python 루프로 만들지 않고, 공백 위치 목록에서 bisect로 구한다.
    """

    __slots__ = ("compact", "source", "_ws", "_keys")

    def __init__(self, compact: str, source: str) -> None:
        self.compact = compact
        self.source = source
        self._ws: list[int] | None = None
        self._keys: list[int] | None = None

    def _ensure(self) -> None:
        if self._ws is None:
            ws = [match.start() for match in _JS_WS_CHAR_RE.finditer(self.source)]
            self._ws = ws
            self._keys = [pos - index for index, pos in enumerate(ws)]

    def origin(self, compact_index: int) -> int:
        self._ensure()
        assert self._keys is not None
        return compact_index + bisect_right(self._keys, compact_index)

    def compact_index_of_origin(self, origin: int) -> int:
        self._ensure()
        assert self._ws is not None
        return origin - bisect_left(self._ws, origin)

    def left_boundary_ok(self, compact_index: int) -> bool:
        origin = self.origin(compact_index)
        if origin <= 0:
            return True
        return not _compact_word_char(ord(self.source[origin - 1]))

    def first_whitespace_preceded_sk(self, base: int, limit: int) -> int:
        """[base, limit) 안에서 원본 바로 앞이 공백이라 경계가 통과되는 sk- 시작 위치."""
        if base >= limit:
            return -1
        self._ensure()
        if not self._ws:
            return -1
        last = limit - 1
        if last >= len(self.compact):
            last = len(self.compact) - 1
        if last < base:
            return -1
        start_origin = self.origin(base)
        end_origin = self.origin(last) + 1
        if end_origin > len(self.source):
            end_origin = len(self.source)
        for match in _WS_PRECEDED_S_RE.finditer(self.source, start_origin, end_origin):
            index = self.compact_index_of_origin(match.start())
            if index < base:
                continue
            if index >= limit:
                break
            if self.compact.startswith("sk-", index):
                return index
        return -1


def _build_compact(text: str) -> tuple[str, _CompactMap | None]:
    r"""app.js buildCompactScan: JS \s를 모두 지운 문자열과 compact→원본 인덱스 맵."""
    if not _JS_WS_RE.search(text):
        return text, None
    compact = _JS_WS_RE.sub("", text)
    return compact, _CompactMap(compact, text)


def _compact_word_char(code: int) -> bool:
    # app.js isCompactWordChar: ASCII [A-Za-z0-9_-]
    return (
        (48 <= code <= 57)
        or (65 <= code <= 90)
        or (97 <= code <= 122)
        or code == 95
        or code == 45
    )


def _compact_resume_index(cmap: _CompactMap, start: int, end: int) -> int:
    """app.js compactResumeIndex: 거부된 compact sk- 매치가 뒤쪽 진짜 매치를 삼키지 않게 한다.

    app.js는 거부된 스팬 [start+1, end)에서 다음 `sk-`/`AIza`/`AKIA` 후보를 하나씩 보며 경계를
    검사한다. 경계를 통과하는 sk- 후보는 (a) compact 앞 문자가 단어문자가 아니거나 (b) 원본 바로
    앞이 공백이었던 경우뿐이므로, (a)는 negative lookbehind 정규식 한 번, (b)는 원본의 공백-뒤-s
    위치로 찾아 둘의 최소를 고른다(앱과 같은 결과를 O(n) 이하로).
    """
    compact = cmap.compact
    base = start + 1
    limit = end
    i_az = compact.find("AIza", base, limit)
    i_ak = compact.find("AKIA", base, limit)
    match = _COMPACT_SK_OK_RE.search(compact, base, limit)
    i_sk = match.start() if match is not None else -1
    i_ws_sk = cmap.first_whitespace_preceded_sk(base, limit)
    best = -1
    for candidate in (i_az, i_ak, i_sk, i_ws_sk):
        if candidate >= 0 and (best < 0 or candidate < best):
            best = candidate
    return best if best >= 0 else limit


def _iter_compact_matches(cmap: _CompactMap):
    """app.js collectSensitiveMatches(compact=true)와 같은 순서로 (kind, start, end)를 낸다."""
    compact = cmap.compact
    for kind, pattern in _COMPACT_RULES:
        pos = 0
        while True:
            match = pattern.search(compact, pos)
            if match is None:
                break
            start, end = match.start(), match.end()
            if end == start:
                pos = start + 1
                continue
            if kind == "api-key" and compact.startswith("sk-", start) and not cmap.left_boundary_ok(start):
                pos = _compact_resume_index(cmap, start, end)
                continue
            yield kind, start, end
            pos = end


def _compact_kind(text: str) -> str | None:
    """공백 제거 재스캔에서 걸린 첫 종류. 앱은 걸리면 문자열 전체를 차단한다."""
    compact, cmap = _build_compact(text)
    if cmap is None:
        return None
    for kind, _start, _end in _iter_compact_matches(cmap):
        return kind
    return None


def redact_text(value: Any) -> tuple[str, int]:
    """app.js@a612e1c `redactSensitive`와 같은 출력을 `[REDACTED]` 표기로 돌려준다.

    1) normalizeForScan 동치 정규화(제로폭·Cf 제거, 전각→ASCII, U+3000→공백),
    2) app.js SENSITIVE_PATTERNS 순서 그대로 7종 규칙 + long-token(allowIdentifier 예외,
       O(n) 런 스캔),
    3) 공백 제거 compact 2차 패스(강한 접두 5종)에서 하나라도 걸리면 앱처럼 문자열 전체를
       `[REDACTED]` 하나로 바꾼다.
    """
    text = normalize_for_scan(_to_text(value))
    total = 0
    for kind, pattern in _APP_REDACT_RULES:
        if kind == "email" and "@" not in text:
            continue
        text, n = pattern.subn(REDACTED, text)
        total += n
    text, n = _redact_long_tokens(text)
    total += n
    if _compact_kind(text) is not None:
        return REDACTED, total + 1
    return text, total


def _sweep_text(text: str) -> tuple[str, int]:
    """직렬화된 JSON 전체에 앱과 동일한 규칙을 적용한다(앱 차단 패턴 0 보장).

    정규화·공백 제거 패스에서만 보이는 잔여 패턴은 여기서 억지로 바꾸지 않고
    scan_sensitive_text가 최종 검사에서 fail-closed로 막는다.
    """
    total = 0
    for kind, pattern in _APP_REDACT_RULES:
        if kind == "email" and "@" not in text:
            continue
        text, n = pattern.subn(REDACTED, text)
        total += n
    text, n = _redact_long_tokens(text)
    total += n
    return text, total


def _collect_raw_findings(findings: list[dict[str, Any]], text: str, limit: int = 50) -> None:
    """한 패스(raw 또는 normalize 결과)에 app.js 규칙을 적용해 finding을 모은다."""
    has_at = "@" in text
    has_digit = _ASCII_DIGIT_RE.search(text) is not None
    for kind, pattern in _APP_PARITY_RULES:
        if kind == "email" and not has_at:
            continue
        if kind == "long-token":
            if not has_digit:
                continue
            for start, end, token in _iter_long_token_spans(text):
                if is_allowed_identifier(token):
                    continue
                findings.append({"kind": "long-token", "start": start, "length": end - start})
                if len(findings) >= limit:
                    return
            continue
        for match in pattern.finditer(text):
            token = match.group(0)
            if token == "":
                continue
            findings.append({"kind": kind, "start": match.start(), "length": len(token)})
            if len(findings) >= limit:
                return


def scan_sensitive_text(text: str) -> list[dict[str, Any]]:
    """app.js `scanSensitiveText`와 같은 3패스(raw → 정규화 → 공백 제거)로 남은 패턴을 찾는다.

    원문은 담지 않는다. start/length는 매치가 발견된 패스 문자열 기준이다.
    """
    src = _to_text(text)
    findings: list[dict[str, Any]] = []
    _collect_raw_findings(findings, src)
    if len(findings) >= 50:
        return findings
    normalized = normalize_for_scan(src)
    if normalized != src:
        _collect_raw_findings(findings, normalized)
        if len(findings) >= 50:
            return findings
    compact, cmap = _build_compact(normalized)
    if cmap is not None:
        for kind, start, end in _iter_compact_matches(cmap):
            findings.append({"kind": kind, "start": start, "length": end - start})
            if len(findings) >= 50:
                return findings
    return findings


_KEY_LABEL = r"(?:PGP PRIVATE KEY BLOCK|[A-Za-z ]*PRIVATE KEY)-----"
_PRIVATE_KEY_BLOCK_RE = re.compile(
    r"-----BEGIN " + _KEY_LABEL + r".*?(?:-----END " + _KEY_LABEL + r"|\Z)", re.DOTALL | _ASCII_CI
)
_PRIVATE_KEY_TAIL_RE = re.compile(r"\A.*-----END " + _KEY_LABEL, re.DOTALL | _ASCII_CI)


def _drop_private_key_blocks(text: str) -> tuple[str, int]:
    """개인키는 머리말만이 아니라 본문까지 지운다. 한쪽 표시가 없으면 칸의 끝(처음)까지 지운다."""
    if "-----" not in normalize_for_scan(text):
        return text, 0
    text, blocks = _PRIVATE_KEY_BLOCK_RE.subn(REDACTED, normalize_for_scan(text))
    text, tails = _PRIVATE_KEY_TAIL_RE.subn(REDACTED, text)
    return text, blocks + tails


class _Redactor:
    """필드 정리 + 민감정보 마스킹 + 개수 누적."""

    def __init__(self) -> None:
        self.count = 0
        self._idents: dict[str, int] = {}

    def text(self, value: Any, max_len: int = 500) -> str:
        source, blocks = _drop_private_key_blocks(_to_text(value))
        redacted, n = redact_text(source)
        self.count += n + blocks
        collapsed = re.sub(r"\s+", " ", redacted).strip()
        return collapsed[:max_len]

    def ident(self, value: Any, max_len: int) -> str:
        """식별자용. 마스킹·절단으로 서로 다른 원문이 같은 이름이 되면 번호를 붙여 구분한다."""
        full = self.text(value, MAX_INPUT_BYTES)
        if REDACTED not in full and len(full) <= max_len:
            return full
        key = normalize_for_scan(_to_text(value)).strip()
        suffix = f" #{self._idents.setdefault(key, len(self._idents) + 1)}"
        return full[: max_len - len(suffix)] + suffix


# ---------------------------------------------------------------------------
# 시간 처리 (표시는 항상 KST)
# ---------------------------------------------------------------------------


def _exact_time(value: Any) -> datetime | None:
    """초 아래까지 살린 시각. 승인과 요청의 앞뒤를 가릴 때만 쓴다."""
    raw = _to_text(value).strip()
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]{5}(?:\.[0-9]+)?", raw):
        return _parse_exact(raw)
    serial = float(raw)
    return datetime(1899, 12, 30, tzinfo=KST) + timedelta(days=serial) if 20000 <= serial < 80000 else None


def _excel_serial_to_datetime(serial: float) -> datetime | None:
    if not (20000 <= serial < 80000):
        return None
    base = datetime(1899, 12, 30, tzinfo=KST)
    try:
        dt = base + timedelta(days=serial)
    except OverflowError:
        return None
    return dt.replace(microsecond=0)


def parse_datetime_text(text: str) -> datetime | None:
    """시각 표기를 초 단위 KST로 읽는다. 화면에 적히는 정밀도로 판정해야 변환기와 앱이 같다."""
    dt = _parse_exact(text)
    return dt.replace(microsecond=0) if dt is not None else None


def _parse_exact(text: str) -> datetime | None:
    """시트에서 온 여러 시각 표기를 인식해 KST aware datetime으로 돌려준다."""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    s = re.sub(r"\s*KST\s*$", "", raw, flags=re.IGNORECASE).strip()
    s = s.replace("/", "-")
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        dt = None
    if dt is None:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(s, fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    if abs(dt.utcoffset() or timedelta()) > timedelta(hours=14):  # 실제로 없는 시간대
        return None
    try:
        return dt.astimezone(KST)
    except OverflowError:  # 0001년·9999년 끝처럼 시간대 변환이 불가능한 값
        return None


def normalize_timestamp(value: Any, redactor: _Redactor | None = None) -> tuple[str, datetime | None]:
    """(ISO-8601 KST 문자열, aware datetime 또는 None). 해석 불가면 원문을 짧게 남긴다."""
    if value is None or isinstance(value, bool):
        return "", None
    if isinstance(value, (int, float)):
        dt = _excel_serial_to_datetime(float(value))
        if dt is not None:
            return dt.isoformat(timespec="seconds"), dt
        raw = _to_text(value)
    else:
        raw = str(value).strip()
        if not raw:
            return "", None
        if re.fullmatch(r"\d{5}(?:\.\d+)?", raw):
            dt = _excel_serial_to_datetime(float(raw))
            if dt is not None:
                return dt.isoformat(timespec="seconds"), dt
    if redactor is not None:
        cleaned = redactor.text(raw, _LEN["time"])
    else:
        cleaned, _n = redact_text(raw)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()[: _LEN["time"]]
    dt = parse_datetime_text(cleaned)
    if dt is None:
        return cleaned, None
    return dt.isoformat(timespec="seconds"), dt


# ---------------------------------------------------------------------------
# 키 정규화 / 프로토타입 오염 키 차단
# ---------------------------------------------------------------------------


def normalize_key(key: Any) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", _to_text(key).strip().lower()).strip("_")


def _is_dangerous_key(key: Any) -> bool:
    raw = _to_text(key).strip().lower()
    if raw in DANGEROUS_KEYS:
        return True
    return normalize_key(raw) in DANGEROUS_KEYS


def _json_object_hook(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if not isinstance(key, str) or _is_dangerous_key(key):
            continue
        nk = normalize_key(key)
        if not nk or nk in DANGEROUS_KEYS:
            continue
        out[nk] = value
    return out


def normalize_rows(rows: Iterable[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """행 목록에서 위험 키를 버리고 키를 정규화한다(스칼라 값만 남긴다)."""
    if rows is None:
        return []
    normalized: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            raise ExportError("입력 행이 객체 형식이 아닙니다.")
        out: dict[str, Any] = {}
        for key, value in row.items():
            if _is_dangerous_key(key):
                continue
            nk = normalize_key(key)
            if not nk or nk in DANGEROUS_KEYS:
                continue
            if isinstance(value, (dict, list, tuple, set)):
                continue
            out[nk] = value
        normalized.append(out)
    return normalized


# ---------------------------------------------------------------------------
# 입력 파싱 (CSV / TSV / JSON)
# ---------------------------------------------------------------------------


def detect_mode(source_name: str, text: str) -> str:
    ext = Path(source_name or "").suffix.lower()
    if ext == ".json":
        return "json"
    if ext == ".tsv":
        return "tsv"
    if ext == ".csv":
        return "csv"
    stripped = text.lstrip("\ufeff").strip()
    if not stripped:
        raise ExportError("입력이 비어 있습니다.")
    first = stripped.splitlines()[0]
    if first.lstrip().startswith(("{", "[")):
        return "json"
    if "\t" in first and "," not in first:
        return "tsv"
    if "," in first:
        return "csv"
    if "\t" in first:
        return "tsv"
    raise ExportError("입력 형식을 판별하지 못했습니다. --mode csv|tsv|json 을 지정하세요.")


def _rows_from_json_data(data: Any, source_name: str) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        hint = (source_name or "").lower()
        preferred = ("messages", "rows", "tasks", "data", "items")
        if "message" in hint:
            preferred = ("messages", "rows", "tasks", "data", "items")
        elif "task" in hint:
            preferred = ("tasks", "rows", "messages", "data", "items")
        elif "agent" in hint:
            preferred = ("agents", "rows", "tasks", "messages", "data", "items")
        for key in preferred:
            if isinstance(data.get(key), list):
                return data[key]
        for value in data.values():
            if isinstance(value, list) and value and isinstance(value[0], dict):
                return value
        if any(k in data for k in ("id", "task_id", "msg_id", "agent_id")):
            return [data]
    raise ExportError("JSON 입력에서 행 배열을 찾지 못했습니다.")


def _parse_json_rows(text: str, source_name: str) -> list[dict[str, str]]:
    stripped = text.lstrip("\ufeff").strip()
    if not stripped:
        raise ExportError("JSON 입력이 비어 있습니다.")
    try:
        data = json.loads(stripped, object_pairs_hook=_json_object_hook)
    except json.JSONDecodeError as exc:
        # 원문 일부를 노출하지 않는다.
        raise ExportError(f"JSON 문법 오류입니다 (줄 {exc.lineno}, 열 {exc.colno}).") from None
    rows = _rows_from_json_data(data, source_name)
    if not rows:
        raise ExportError("JSON 입력에 변환할 행이 없습니다.")
    out: list[dict[str, str]] = []
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise ExportError(f"JSON {index}번째 행이 객체가 아닙니다.")
        out.append({k: _to_text(v) for k, v in row.items() if not isinstance(v, (dict, list))})
    return out


def _parse_delimited_rows(text: str, mode: str, source_name: str) -> list[dict[str, str]]:
    delimiter = "\t" if mode == "tsv" else ","
    body = text.lstrip("\ufeff")
    # newline=""이어야 CR-only(\r) 줄바꿈도 csv 모듈이 정상적으로 나눈다.
    reader = csv.reader(io.StringIO(body, newline=""), delimiter=delimiter)
    header: list[str | None] | None = None
    rows: list[dict[str, str]] = []
    try:
        for raw_row in reader:
            if not raw_row or all((cell or "").strip() == "" for cell in raw_row):
                continue
            if header is None:
                header = []
                seen: set[str] = set()
                for cell in raw_row:
                    if _is_dangerous_key(cell):
                        header.append(None)
                        continue
                    key = normalize_key(cell)
                    if not key or key in DANGEROUS_KEYS or key in seen:
                        header.append(None)
                        continue
                    seen.add(key)
                    header.append(key)
                if not any(header):
                    raise ExportError("헤더 행이 비어 있습니다.")
                continue
            row: dict[str, str] = {}
            for i, key in enumerate(header):
                if key is None or i >= len(raw_row):
                    continue
                row[key] = (raw_row[i] or "").strip()
            rows.append(row)
    except csv.Error:
        # 셀 131,072자 초과 등 csv 모듈 오류는 fail-closed(ExportError → 종료 코드 2)로 바꾼다.
        raise ExportError(
            "CSV/TSV 구문 오류로 변환을 중단했습니다(셀 길이 상한 초과 또는 잘못된 줄바꿈·따옴표)."
        ) from None
    if header is None:
        raise ExportError("입력이 비어 있습니다.")
    if not rows:
        raise ExportError("데이터 행이 없습니다(헤더만 있거나 빈 입력).")
    return rows


def parse_rows(text: str, mode: str = "auto", *, source_name: str = "") -> list[dict[str, str]]:
    """CSV/TSV/JSON 텍스트를 정규화된 행 목록으로 바꾼다."""
    if not isinstance(text, str):
        raise ExportError("입력은 텍스트여야 합니다.")
    try:
        encoded_len = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise ExportError("입력에 UTF-8로 인코딩할 수 없는 문자(서로게이트 코드포인트)가 있습니다.") from None
    if encoded_len > MAX_INPUT_BYTES:
        raise ExportError("입력이 너무 큽니다(최대 5MB).")
    eff_mode = detect_mode(source_name, text) if mode == "auto" else mode
    if eff_mode == "json":
        return _parse_json_rows(text, source_name)
    if eff_mode in ("csv", "tsv"):
        return _parse_delimited_rows(text, eff_mode, source_name)
    raise ExportError(f"지원하지 않는 입력 형식입니다: {eff_mode}")


def _require_columns(rows: Sequence[Mapping[str, Any]], kind: str, required: Sequence[tuple[str, Sequence[str]]]) -> None:
    keys: set[str] = set()
    for row in rows:
        keys.update(row.keys())
    for label, aliases in required:
        if not any(alias in keys for alias in aliases):
            raise ExportError(f"{kind} 입력에 필수 열이 없습니다: {label}")


def _pick(row: Mapping[str, Any], aliases: Sequence[str]) -> Any:
    for alias in aliases:
        value = row.get(alias)
        if value is not None and _to_text(value).strip() != "":
            return value
    return ""


_STATUS_ALIASES = {
    "IN_PROGRESS": "IN_PROGRESS",
    "IN-PROGRESS": "IN_PROGRESS",
    "IN PROGRESS": "IN_PROGRESS",
    "INPROGRESS": "IN_PROGRESS",
    "BLOCKED": "BLOCKED",
    "DONE": "DONE",
    "OPEN": "OPEN",
}
# 원문의 선행 상태 토큰. 뒤에 공백·하이픈·괄호·대시·콜론 같은 주석이 오면 그 주석이 무엇이든
# (ASCII 영숫자 주석이어도) 정규 상태로 접는다. 단, 토큰 바로 뒤가 단어문자([A-Za-z0-9_])면
# 다른 낱말이므로 접지 않는다('DONEBY', 'DONE_1', 'OPENED' 보존 = PKL3-RP-080 N-02).
_LEADING_STATUS_RE = re.compile(
    r"^(IN_PROGRESS|IN-PROGRESS|IN PROGRESS|INPROGRESS|BLOCKED|DONE|OPEN)(?=$|[^A-Za-z0-9_])"
)


def normalize_status(value: Any) -> str:
    raw = _to_text(value).strip().upper()
    # 1) 선행 토큰 선분리 + INPROGRESS 별칭 선처리.
    #    'DONE - KST'·'DONE-KST'·'DONE 2026-12-20'·'DONE 1/2'·'INPROGRESS (2/3)' → 정규 상태.
    leading = _LEADING_STATUS_RE.match(raw)
    if leading:
        return _STATUS_ALIASES[leading.group(1)]
    # 2) 기존 정규화(공백·하이픈 → '_')와 선행 토큰 접기. 미지 상태는 원문을 유지한다.
    norm = re.sub(r"[\s\-]+", "_", raw).strip("_")
    if norm in _STATUS_ALIASES:
        return _STATUS_ALIASES[norm]
    leading = re.match(r"([A-Z_]+)(?![A-Za-z0-9_])", norm)
    if leading:
        token = leading.group(1).strip("_")
        if token in STATUS_ORDER:
            return token
    return norm


# ---------------------------------------------------------------------------
# 행 -> 스냅샷 레코드
# ---------------------------------------------------------------------------

TASK_REQUIRED = (
    ("id", ("id", "task_id")),
    ("status", ("status", "state")),
)
MESSAGE_REQUIRED = (("msg_id", ("msg_id", "id")),)


def _time_status(dt: datetime | None, generated_dt: datetime) -> str:
    """ok · unknown(해석 불가/없음) · future(스냅샷보다 미래). ok만 활동·경과 근거로 쓴다."""
    if dt is None:
        return "unknown"
    return "future" if dt > generated_dt else "ok"


def _stale_flag(dt: datetime | None, generated_dt: datetime, stale_delta: timedelta) -> bool | None:
    """경과 판정은 여기 한 곳에서만 한다: 경과 >= 기준이면 True, 미확인·미래 시각이면 None."""
    if _time_status(dt, generated_dt) != "ok":
        return None
    return (generated_dt - dt) >= stale_delta  # type: ignore[operator]


def _is_date_only(value: Any) -> bool:
    text = re.sub(r"\s*KST\s*$", "", _to_text(value).strip(), flags=re.IGNORECASE)
    return re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", text) is not None


def _map_tasks(
    rows: Sequence[Mapping[str, Any]],
    redactor: _Redactor,
    generated_dt: datetime,
    stale_hours: int,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for index, row in enumerate(rows, start=2):
        raw_id = _pick(row, ("id", "task_id"))
        if normalize_for_scan(_to_text(raw_id)).strip() == "":  # 숨은 문자만 있는 id도 빈 id다
            raise ExportError(f"TASK {index}번째 행에 id 값이 비어 있습니다.")
        raw_status = _pick(row, ("status", "state"))
        if _to_text(raw_status).strip() == "":
            raise ExportError(f"TASK {index}번째 행에 status 값이 비어 있습니다.")
        updated_raw = _pick(
            row,
            ("updated_at", "updated", "last_updated", "modified_at", "created_at", "created", "timestamp", "time"),
        )
        updated_iso, updated_dt = normalize_timestamp(updated_raw, redactor)
        time_status = _time_status(updated_dt, generated_dt)
        records.append(
            {
                "id": redactor.ident(raw_id, _LEN["id"]),
                "title": redactor.text(_pick(row, ("instruction", "title", "task", "content", "summary")), _LEN["title"]),
                "owner": redactor.ident(_pick(row, ("to_ai", "owner", "assignee", "target")), _LEN["id"]),
                # 상태 정규화가 구분자·대소문자를 바꾸면 번호·키 패턴이 풀리므로 마스킹이 먼저다.
                "status": normalize_status(redactor.text(raw_status, _LEN["text"]))[: _LEN["status"]],
                "updated_at": updated_iso,
                "research_id": redactor.ident(_pick(row, ("research_id", "track", "project")), _LEN["id"]),
                "task_type": redactor.text(_pick(row, ("task_type", "type")), _LEN["short"]),
                "isStale": _stale_flag(updated_dt, generated_dt, timedelta(hours=stale_hours)),
                "time_status": time_status,
                "output_ref": redactor.text(_pick(row, ("output_ref", "output", "evidence")), _LEN["title"]),
                # 미래·미확인 시각은 정렬과 트랙 최신시각의 근거로 쓰지 않는다.
                "_updated_dt": updated_dt if time_status == "ok" else None,
                "_raw_id": _to_text(raw_id).strip(),
                "_awaits_approval": _APPROVAL_STATUS_RE.match(_to_text(raw_status).strip()) is not None,
                "_raw_title": _to_text(_pick(row, ("instruction", "title", "task", "content", "summary"))).strip(),
                "_from_ai": redactor.ident(_pick(row, ("from_ai", "from", "requester")), _LEN["id"]),
            }
        )
    return records


def _map_messages(
    rows: Sequence[Mapping[str, Any]], redactor: _Redactor, generated_dt: datetime
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for index, row in enumerate(rows, start=2):
        raw_id = _pick(row, ("msg_id", "id"))
        if normalize_for_scan(_to_text(raw_id)).strip() == "":  # 숨은 문자만 있는 id도 빈 id다
            raise ExportError(f"MESSAGES {index}번째 행에 msg_id 값이 비어 있습니다.")
        time_raw = _pick(row, ("created_at", "time", "timestamp", "created"))
        time_iso, time_dt = normalize_timestamp(time_raw, redactor)
        time_status = _time_status(time_dt, generated_dt)
        msg_type = redactor.text(_pick(row, ("msg_type", "type")), _LEN["status"])
        target = redactor.ident(_pick(row, ("target_id", "target", "to_ai")), _LEN["id"])
        raw_sender = _to_text(_pick(row, ("sender_id", "sender", "from_ai"))).strip()
        sender = redactor.ident(raw_sender, _LEN["id"])
        if sender.lower() in RESERVED_SENDERS and raw_sender.lower() != sender.lower():
            sender = f"{sender} (유사 표기)"  # 전각·숨은 문자로 쓴 'user'를 진짜 user로 보이게 하지 않는다.
        subject_parts = []
        if msg_type:
            subject_parts.append(f"[{msg_type}]")
        if target:
            subject_parts.append(f"→ {target}")
        records.append(
            {
                "id": redactor.ident(raw_id, _LEN["id"]),
                "time": time_iso,
                "sender": sender,
                "_raw_sender": raw_sender,
                "subject": " ".join(subject_parts)[: _LEN["subject"]],
                "text": redactor.text(_pick(row, ("content", "text", "message", "instruction")), _LEN["text"]),
                "time_status": time_status,
                "_time_dt": time_dt if time_status == "ok" else None,
                "_date_only": _is_date_only(time_raw),
                "_exact_dt": _exact_time(time_raw) or time_dt,
                "_row": index,
                "_msg_type": _to_text(_pick(row, ("msg_type", "type"))).strip().upper(),
                "_raw_id": _to_text(raw_id).strip(),
                "_raw_text": _to_text(_pick(row, ("content", "text", "message", "instruction"))),
            }
        )
    return records


def _agent_sheet_index(agent_rows: Sequence[Mapping[str, Any]], redactor: _Redactor) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for row in agent_rows:
        agent_id = redactor.ident(_pick(row, ("agent_id", "id")), _LEN["id"])
        if not agent_id or not _is_agent_id(agent_id):  # 'ALL'·'user'는 AI 등록 id가 될 수 없다.
            continue
        name = redactor.text(_pick(row, ("display_name", "name")), _LEN["name"]) or agent_id
        verified_iso, verified_dt = normalize_timestamp(_pick(row, ("last_verified_at",)), redactor)
        registered_raw = _to_text(_pick(row, ("is_connected",))).strip().lower()
        aliases = [
            redactor.ident(part, _LEN["name"])
            for part in re.split(r"[|;,\n]", _to_text(_pick(row, ("aliases", "alias"))))
            if part.strip()
        ]
        previous = index.get(agent_id)
        index[agent_id] = {
            "connection_registered": {"true": True, "false": False}.get(registered_raw),
            "name": name,
            "role": redactor.text(_pick(row, ("role", "position")), _LEN["role"]),
            "note": redactor.text(_pick(row, ("notes", "note")), _LEN["note"]),
            "last_verified_at": verified_iso,
            "_verified_dt": verified_dt,
            # 같은 id의 행이 여럿이면 마지막 행을 표시하되, 별칭 근거와 행 수는 모두 남긴다.
            "_alias_sources": (previous["_alias_sources"] if previous else []) + [redactor.ident(_pick(row, ("display_name", "name")), _LEN["name"]), *aliases],
            "_rows": (previous["_rows"] if previous else 0) + 1,
        }
    return index


# ---------------------------------------------------------------------------
# AI 식별: 등록표(AGENTS)에 적힌 이름과 유일하게 일치할 때만 같은 AI로 본다
# ---------------------------------------------------------------------------


def _alias_key(text: str) -> str:
    """표기 차이(대소문자·전각·공백·하이픈)만 없앤 비교 키. 숫자 사이 구분자는 남긴다."""
    folded = unicodedata.normalize("NFKC", text).casefold().strip()
    folded = re.sub(r"(?<=\d)[\s\-_]+(?=\d)", "#", folded)
    return re.sub(r"[\s\-_]+", "", folded)


def _alias_parts(text: str) -> list[str]:
    """'피클 3 (Pickle-3)' → ['피클 3', 'Pickle-3']. 괄호가 없으면 원문 하나."""
    match = re.fullmatch(r"\s*([^()]+?)\s*\(([^()]+)\)\s*", unicodedata.normalize("NFKC", text))
    return [match.group(1).strip(), match.group(2).strip()] if match else [text]


class _AgentResolver:
    """시트 표기 → 등록 id. 모호하거나 등록되지 않은 표기는 바꾸지 않고 미해결로 남긴다."""

    def __init__(self, agent_index: Mapping[str, Mapping[str, Any]]):
        self._ids = set(agent_index)
        self._keys: dict[str, set[str]] = {}
        for agent_id, entry in agent_index.items():
            names = [agent_id]
            for source in entry["_alias_sources"]:
                names.append(source)
                names.extend(_alias_parts(source))
            for name in names:
                key = _alias_key(name)
                # 'user'·'ALL' 같은 예약 이름은 누구의 별칭도 될 수 없다.
                if key and not self._reserved(name):
                    self._keys.setdefault(key, set()).add(agent_id)

    @staticmethod
    def _reserved(text: str) -> bool:
        return _alias_key(text) in {_alias_key(name) for name in NOT_AGENT_IDS}

    def _lookup(self, text: str) -> set[str]:
        return self._keys.get(_alias_key(text), set())

    def resolve(self, raw: str) -> str:
        if not raw or raw in self._ids or self._reserved(raw):
            return raw
        whole = self._lookup(raw)
        if len(whole) == 1:
            return next(iter(whole))
        parts = _alias_parts(raw)
        if not whole and len(parts) == 2:
            found = [self._lookup(part) for part in parts]
            if all(len(item) == 1 for item in found) and found[0] == found[1]:
                return next(iter(found[0]))
        return raw

    def candidates(self, raw: str) -> list[str]:
        """미해결 표기의 후보. 표시용일 뿐 병합 근거로 쓰지 않는다."""
        exact = self._lookup(raw)
        if exact:
            return sorted(exact)
        key = _alias_key(raw)
        if len(key) < 2 or REDACTED in raw:
            return []
        return sorted({i for known, ids in self._keys.items() if known.startswith(key) for i in ids})


def _mark_duplicate_tasks(tasks: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """같은 업무 id의 행을 병합·삭제하지 않고 표시한다. 반환값은 중복 id 목록."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        groups.setdefault(task["_raw_id"], []).append(task)
    duplicates: list[dict[str, Any]] = []
    for group in groups.values():
        statuses = sorted({t["status"] for t in group})
        fields = [
            label
            for label, values in (
                ("status", {t["status"] for t in group}),
                ("owner", {t["owner"] for t in group}),
                ("content", {t["_raw_title"] for t in group}),
            )
            if len(values) > 1
        ]
        for task in group:
            task["duplicate_count"] = len(group)
            task["conflict_fields"] = fields
            task["duplicate_statuses"] = statuses if len(group) > 1 else []
        if len(group) > 1:
            duplicates.append(
                {"id": group[0]["id"], "rows": len(group), "statuses": statuses, "conflict_fields": fields}
            )
    return sorted(duplicates, key=lambda item: ("status" not in item["conflict_fields"], item["id"]))


def _whole_krw(value: Any) -> int | None:
    text = re.sub(r"\s*(?:원|KRW)$", "", _to_text(value).strip(), flags=re.IGNORECASE)
    if not re.fullmatch(r"(?:[0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3})(?:\.0+)?", text):
        return None
    return int(text.split(".")[0].replace(",", ""))


_VERDICT_RE = re.compile(r"(?<![A-Za-z0-9_])(PASS|FAIL|BLOCKED|NO-GO|CONDITIONAL)(?![A-Za-z0-9_])")


def _cost_cells(row: Mapping[str, Any]) -> list[int | None]:
    return [_whole_krw(row.get("capital_spent_krw")), _whole_krw(row.get("api_cost_krw"))]


def _report_cost(row: Mapping[str, Any]) -> int | None:
    costs = _cost_cells(row)
    return None if None in costs else sum(costs)  # type: ignore[arg-type]


def _known_cost(rows: Sequence[Mapping[str, Any]]) -> int:
    """읽을 수 있는 칸의 합. 같은 행의 다른 칸을 못 읽어도 확인된 지출은 빼지 않는다."""
    return sum(cell for row in rows for cell in _cost_cells(row) if cell is not None)


def _gate_cost(declared: int, report_rows: Sequence[Mapping[str, Any]]) -> tuple[int | None, str]:
    """게이트 비용. 기록에 비용이 있으면 0원이라고 하지 않고, 못 읽은 칸이 있으면 미확인으로 둔다."""
    known = max(declared, _known_cost(report_rows))
    unknown = [_report_cost(row) for row in report_rows].count(None)
    if unknown:
        return (known or None), f"비용 확인분 {known}원 + 미확인 {unknown}건"
    return known, "0원" if known == 0 else f"비용 {known}원"


def _map_reports(
    rows: Sequence[Mapping[str, Any]], redactor: _Redactor, generated_dt: datetime, resolver: _AgentResolver
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """REPORT 행 → 최근 보고 목록과 비용 기록 합계. 비용 칸이 숫자가 아니면 0원으로 치지 않는다."""
    records: list[dict[str, Any]] = []
    total = _known_cost(rows)
    nonzero = 0
    unknown = 0
    for row in rows:
        cost = _report_cost(row)
        if cost is None:
            unknown += 1
        nonzero += any(_cost_cells(row))
        time_iso, time_dt = normalize_timestamp(_pick(row, ("created_at", "time")), redactor)
        time_status = _time_status(time_dt, generated_dt)
        body = _to_text(_pick(row, ("key_findings", "content", "summary")))
        title = redactor.text(_pick(row, ("period", "title")), _LEN["title"])
        records.append(
            {
                "id": redactor.text(_pick(row, ("id", "report_id")), _LEN["id"]),
                "time": time_iso,
                "time_status": time_status,
                "author": resolver.resolve(redactor.ident(_pick(row, ("author_ai", "author")), _LEN["id"])),
                "title": title,
                "verdict_words": sorted(set(_VERDICT_RE.findall(title + " " + body))),
                "cost_krw": cost,
                "_time_dt": time_dt if time_status == "ok" else None,
            }
        )
    records.sort(key=lambda r: r["_time_dt"].timestamp() if r["_time_dt"] else float("-inf"), reverse=True)
    latest = [{k: v for k, v in r.items() if not k.startswith("_")} for r in records[:MAX_SUMMARY_ITEMS]]
    return latest, {
        "reportRows": len(records),
        # 읽을 수 있는 행이 하나도 없으면 0원이 아니라 미확인이다.
        "recordedTotalKrw": total if total or len(records) > unknown else None,
        "nonzeroRows": nonzero,
        "unknownRows": unknown,
    }


# 업무·요청 id 뒤에 한글 조사나 문장부호는 올 수 있지만, 'REQ-1.1'·'REQ-1+retry'·'X/REQ-1'처럼
# 기호로 이어진 다른 id의 일부로는 일치하지 않게 한다.
_WORD = r"[^\W가-힣ㄱ-ㆎ]"
_ID_START = rf"(?<!{_WORD})(?<!-)(?<!{_WORD}[^\s\w,;])"
_ID_END = rf"(?!{_WORD}|-)(?![^\s\w,;]+{_WORD})"
# 'AWAITING_APPROVAL (user)'·'AWAITING_APPROVAL - USER'처럼 주석이 붙은 상태도 승인 대기로 센다.
_APPROVAL_STATUS_RE = re.compile(
    r"(?:" + "|".join(name.replace("_", r"[\s_\-]+") for name in sorted(APPROVAL_STATUSES)) + r")(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


def _pending_approvals(
    tasks: Sequence[Mapping[str, Any]], messages: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """명시적 승인 요청 중 닫히지 않은 것. 요청 뒤에 온 user 발신 기록만 닫을 수 있다.

    요청자 본인의 철회도 화면에서 지우지 않고 표시만 한다(사용자가 확인하기 전까지 남는다).
    """
    items = [
        {"id": t["id"], "source": "TASK", "requester": t["owner"], "text": t["title"], "time": t["updated_at"],
         "withdrawn_by_requester": False}
        for t in tasks
        if t["_awaits_approval"]
    ]
    closers = [m for m in messages if m["_msg_type"] in APPROVAL_CLOSE_TYPES and m["_time_dt"] is not None]

    def order(message: Mapping[str, Any]) -> tuple[datetime, int]:
        # 시각이 같으면 append-only 시트의 행 순서로 앞뒤를 정한다.
        return message["_exact_dt"], message["_row"]

    def refers(closer: Mapping[str, Any], request: Mapping[str, Any], token: re.Pattern[str]) -> bool:
        # 옛 승인이나 미래 시각 승인이 같은 id의 새 요청을 닫지 못하게 시간 순서를 확인한다.
        return (
            request["_time_dt"] is not None
            and order(closer) > order(request)
            and token.search(normalize_for_scan(closer["_raw_text"])) is not None
        )

    for message in messages:
        if message["_msg_type"] not in APPROVAL_REQUEST_TYPES:
            continue
        token = re.compile(_ID_START + re.escape(normalize_for_scan(message["_raw_id"])) + _ID_END)
        related = [closer for closer in closers if refers(closer, message, token)]
        # 정규화·별칭 해석 전의 원문 발신자로 비교한다. AI가 'user'로 해석되는 일이 없어야 한다.
        if any(closer["_raw_sender"].lower() == "user" for closer in related):
            continue
        items.append(
            {
                "id": message["id"],
                "source": "MESSAGES",
                "requester": message["sender"],
                "text": message["text"][: _LEN["note_long"]],
                "time": message["time"],
                "withdrawn_by_requester": any(
                    c["_msg_type"] == "APPROVAL_WITHDRAWN" and c["sender"] == message["sender"] for c in related
                ),
            }
        )
    return items


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "track"


def _is_agent_id(value: str) -> bool:
    return value.strip().lower() not in NOT_AGENT_IDS


# ---------------------------------------------------------------------------
# 스냅샷 조립
# ---------------------------------------------------------------------------


def build_snapshot(
    task_rows: Sequence[Mapping[str, Any]] | None = None,
    message_rows: Sequence[Mapping[str, Any]] | None = None,
    agent_rows: Sequence[Mapping[str, Any]] | None = None,
    report_rows: Sequence[Mapping[str, Any]] | None = None,
    *,
    mode: str = "csv",
    generated_at: datetime | str | None = None,
    synthetic: bool = False,
    stale_threshold_hours: int = STALE_THRESHOLD_HOURS,
    origin_main: str = DEFAULT_ORIGIN_MAIN,
    stop: bool = True,
    main_unchanged: bool = True,
    cost_krw: int = 0,
) -> dict[str, Any]:
    """정규화된 TASK/MESSAGES(/AGENTS) 행으로 스냅샷 딕셔너리를 만든다."""
    tasks_in = normalize_rows(task_rows)
    messages_in = normalize_rows(message_rows)
    agents_in = normalize_rows(agent_rows)
    reports_in = normalize_rows(report_rows)
    if task_rows is None and message_rows is None:
        raise ExportError("변환할 TASK/MESSAGES 입력이 없습니다.")
    if not tasks_in and not messages_in:
        raise ExportError("변환할 TASK/MESSAGES 행이 없습니다.")
    if isinstance(stale_threshold_hours, bool) or not isinstance(stale_threshold_hours, int):
        raise ExportError("staleThresholdHours는 정수(시간)여야 합니다.")
    if not 0 < stale_threshold_hours <= MAX_STALE_HOURS:
        raise ExportError(f"staleThresholdHours는 양수여야 합니다(최대 {MAX_STALE_HOURS}시간).")

    if generated_at is None:
        generated_dt = datetime.now(KST).replace(microsecond=0)
    elif isinstance(generated_at, datetime):
        generated_dt = generated_at.astimezone(KST).replace(microsecond=0)
    else:
        parsed = parse_datetime_text(str(generated_at))
        if parsed is None:
            raise ExportError("--now 시각을 해석할 수 없습니다. ISO-8601 형식으로 주세요.")
        generated_dt = parsed.replace(microsecond=0)
    generated_iso = generated_dt.isoformat(timespec="seconds")

    if tasks_in:
        _require_columns(tasks_in, "TASK", TASK_REQUIRED)
    if messages_in:
        _require_columns(messages_in, "MESSAGES", MESSAGE_REQUIRED)

    redactor = _Redactor()

    origin_clean = redactor.text(origin_main, _LEN["origin"])
    stop_txt = "STOP=TRUE" if stop else "STOP=FALSE"
    main_txt = "origin/main 무변경" if main_unchanged else "origin/main 변경 감지"
    gate_cost, cost_txt = _gate_cost(int(cost_krw), reports_in)
    prefix = "합성 샘플" if synthetic else "로컬 파일 오프라인 변환"
    gates = {
        "stop": bool(stop),
        "main_unchanged": bool(main_unchanged),
        "origin_main": origin_clean,
        "cost_krw": gate_cost,
        "note": f"{prefix} · {stop_txt} · {main_txt}({origin_clean}) · {cost_txt} · 외부 요청 0",
    }

    tasks_full = _map_tasks(tasks_in, redactor, generated_dt, stale_threshold_hours)
    messages_full = _map_messages(messages_in, redactor, generated_dt)
    agent_index = _agent_sheet_index(agents_in, redactor)
    resolver = _AgentResolver(agent_index)
    # 원문 표기는 *_raw에 남기고, 등록표와 유일하게 일치하는 표기만 등록 id로 읽는다.
    for task in tasks_full:
        task["owner_raw"] = task["owner"]
        task["owner"] = resolver.resolve(task["owner"])
        task["_from_ai"] = resolver.resolve(task["_from_ai"])
    for message in messages_full:
        message["sender_raw"] = message["sender"]
        message["sender"] = resolver.resolve(message["sender"])
    duplicate_tasks = _mark_duplicate_tasks(tasks_full)
    reports_out, cost_summary = _map_reports(reports_in, redactor, generated_dt, resolver)
    approvals = _pending_approvals(tasks_full, messages_full)
    stale_delta = timedelta(hours=stale_threshold_hours)

    # --- AI 목록: AGENTS 시트 + TASK(to_ai/from_ai) + MESSAGES(sender/target) ---
    agent_ids: set[str] = set(agent_index.keys())
    for task in tasks_full:
        for candidate in (task["owner"], task["_from_ai"]):
            if _is_agent_id(candidate):
                agent_ids.add(candidate)
    for message in messages_full:
        for candidate in (message["sender"],):  # type: ignore[union-attr]
            if _is_agent_id(candidate):
                agent_ids.add(candidate)

    # --- AI별 집계 (상태 건수, 마지막 활동, 72시간+ 경과) ---
    # AI id를 맵의 키로 쓰지 않고 목록(id 필드)으로 둔다 — 입력에서 온 id가
    # constructor/__proto__ 같은 키가 되어 소비자(JS)에서 문제를 일으키지 않게 한다.
    agent_aggregates: list[dict[str, Any]] = []
    agents_out: list[dict[str, Any]] = []
    for agent_id in sorted(agent_ids):
        owned = [t for t in tasks_full if t["owner"] == agent_id]
        counts = {status: 0 for status in STATUS_ORDER}
        settled = {status: 0 for status in STATUS_ORDER}
        for task in owned:
            if task["status"] in counts:
                counts[task["status"]] += 1
                # 같은 id에 상충 상태가 있으면 어느 쪽이 맞는지 모르므로 상태 판단에 쓰지 않는다.
                if "status" not in task["conflict_fields"]:
                    settled[task["status"]] += 1
        current = sorted(
            # CANCELLED 같은 비표준 상태는 끝났는지 알 수 없으므로 진행 업무로 보지 않고 건수만 남긴다.
            (t for t in owned if t["status"] in ("IN_PROGRESS", "BLOCKED", "OPEN") or t["_awaits_approval"]),
            key=lambda t: (
                {"IN_PROGRESS": 0, "BLOCKED": 1, "OPEN": 3}.get(t["status"], 2),  # 2: 승인 대기
                -(t["_updated_dt"].timestamp() if t["_updated_dt"] else float("-inf")),
                t["id"],
            ),
        )
        sent = [m for m in messages_full if m["sender"] == agent_id]
        # A task can be created/updated by someone else. Neither assignment nor
        # a registry connection check proves that this agent actually sent anything.
        # Reject future timestamps relative to the captured snapshot as evidence.
        # (_time_dt is already None for future and unparseable values.)
        dated = [m for m in sent if m["_time_dt"] is not None]
        last_message = max(dated, key=lambda m: m["_time_dt"]) if dated else None
        last_dt = last_message["_time_dt"] if last_message else None
        sheet_entry = agent_index.get(agent_id)
        verified = sheet_entry.get("_verified_dt") if sheet_entry else None
        verified_iso = (verified.isoformat(timespec="seconds")
                        if verified is not None and verified <= generated_dt else "")
        last_sent_iso = last_dt.isoformat(timespec="seconds") if last_dt else ""
        registered = sheet_entry.get("connection_registered") if sheet_entry else None
        is_stale_agent: bool | None = _stale_flag(last_dt, generated_dt, stale_delta)
        stale_task_count = sum(1 for t in owned if t["isStale"] is True)

        if settled["IN_PROGRESS"] > 0:
            state = "working"
        elif settled["BLOCKED"] > 0:
            state = "blocked"
        elif settled["OPEN"] > 0:
            state = "waiting"
        elif settled["DONE"] > 0:
            state = "waiting"
        else:
            state = "unknown"

        unresolved = bool(agent_index) and sheet_entry is None
        candidates = resolver.candidates(agent_id) if unresolved else []
        agents_out.append(
            {
                "id": agent_id,
                "identity_status": (
                    "registered" if sheet_entry else "unlisted" if not agent_index
                    else "ambiguous" if candidates else "unregistered"
                ),
                "identity_candidates": candidates[:5],
                "registry_rows": sheet_entry["_rows"] if sheet_entry else 0,
                "last_sent_date_only": bool(last_message and last_message["_date_only"]),
                "current_tasks": [
                    {"id": t["id"], "title": t["title"], "status": t["status"]} for t in current[:MAX_CURRENT_TASKS]
                ],
                "open_task_count": len(current),
                "other_status_count": len(owned) - sum(counts.values()),
                "name": sheet_entry["name"] if sheet_entry else agent_id,
                "role": sheet_entry["role"] if sheet_entry else "",
                "state": state,
                "last_active_at": last_sent_iso,  # legacy alias, now sender evidence only
                "last_sent_at": last_sent_iso,
                "last_verified_at": verified_iso,
                "connection_registered": registered,
                "note": sheet_entry["note"] if sheet_entry else "",
                "task_counts": dict(counts),
                "isStale": is_stale_agent,
            }
        )
        agent_aggregates.append(
            {
                "id": agent_id,
                "counts": dict(counts),
                "lastActivityAt": last_sent_iso or None,  # legacy alias
                "lastSentAt": last_sent_iso or None,
                "lastVerifiedAt": verified_iso or None,
                "connectionRegistered": registered,
                "isStale": is_stale_agent,
                "staleTaskCount": stale_task_count,
            }
        )

    # 앱(app.js)의 항목 상한과 맞춰 agents·aggregates.agents 모두 30명에서 자른다(같은 id 정렬 순서).
    # 상한을 넘으면 등록된 AI를 먼저 남기고, 몇 명이 빠졌는지 identity.omittedAgents에 적는다.
    agent_limit = MAX_ITEMS["agents"]
    unresolved_names = [
        {"name": a["id"], "candidates": a["identity_candidates"]}
        for a in agents_out if a["identity_status"] in ("ambiguous", "unregistered")
    ]
    omitted_agents = max(0, len(agents_out) - agent_limit)
    kept_ids = {
        a["id"] for a in sorted(agents_out, key=lambda a: (a["identity_status"] != "registered", a["id"]))[:agent_limit]
    }
    agents_out = [a for a in agents_out if a["id"] in kept_ids]
    agent_aggregates = [a for a in agent_aggregates if a["id"] in kept_ids]

    # --- 트랙: TASK의 research_id별 상태 건수 집계 (브랜치·커밋은 시트에 없으므로 비움) ---
    track_groups: dict[str, list[dict[str, Any]]] = {}
    for task in tasks_full:
        key = task["research_id"] or UNASSIGNED_TRACK
        track_groups.setdefault(key, []).append(task)
    track_items: list[tuple[datetime | None, str, dict[str, Any]]] = []
    used_track_ids: set[str] = set()
    for seq, (name, group) in enumerate(sorted(track_groups.items()), start=1):
        counts = {status: 0 for status in STATUS_ORDER}
        for task in group:
            if task["status"] in counts:
                counts[task["status"]] += 1
        owners: dict[str, int] = {}
        for task in group:
            if task["owner"]:
                owners[task["owner"]] = owners.get(task["owner"], 0) + 1
        owner = ""
        if owners:
            owner = sorted(owners.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        group_times = [t["_updated_dt"] for t in group if t["_updated_dt"] is not None]
        max_dt = max(group_times) if group_times else None
        if counts["BLOCKED"] > 0:
            tone = "danger"
        elif counts["OPEN"] + counts["IN_PROGRESS"] > 0:
            tone = "warn"
        elif counts["DONE"] > 0:
            tone = "ok"
        else:
            tone = "neutral"
        track_id = ("track-" + _slug(name))[: _LEN["id"]]
        base_id, attempt = track_id, seq
        while track_id in used_track_ids:
            suffix = f"-{attempt}"
            track_id = base_id[: _LEN["id"] - len(suffix)] + suffix
            attempt += 1
        used_track_ids.add(track_id)
        track_items.append(
            (
                max_dt,
                name,
                {
                    "id": track_id,
                    "name": name[: _LEN["name"]],
                    "branch": "",
                    "commit": "",
                    "status": " · ".join(f"{s} {counts[s]}" for s in STATUS_ORDER)[: _LEN["status_long"]],
                    "status_tone": tone,
                    "gate": f"{stop_txt} 유지 · {cost_txt}"[: _LEN["status_long"]],
                    "owner": owner[: _LEN["id"]],
                    "updated_at": max_dt.isoformat(timespec="seconds") if max_dt else "",
                    "note": "TASK research_id 집계 (상태 건수만 기록)",
                },
            )
        )
    track_items.sort(
        key=lambda item: (
            item[0] is not None,
            item[0].timestamp() if item[0] is not None else float("-inf"),
            item[1],
        ),
        reverse=True,
    )
    tracks_out = [item[2] for item in track_items[:MAX_ITEMS["tracks"]]]

    # --- 목록 상한(앱 상한과 동일) ---
    ordered_tasks = sorted(
        tasks_full,
        key=lambda t: (
            t["_updated_dt"] is not None,
            t["_updated_dt"].timestamp() if t["_updated_dt"] is not None else float("-inf"),
            t["id"],
        ),
        reverse=True,
    )
    tasks_out = [
        {k: v for k, v in task.items() if not k.startswith("_")}
        for task in ordered_tasks[: MAX_ITEMS["tasks"]]
    ]

    ordered_messages = sorted(
        messages_full,
        key=lambda m: (
            m["_time_dt"] is not None,
            m["_time_dt"].timestamp() if m["_time_dt"] is not None else float("-inf"),
        ),
    )
    messages_out = [
        {k: v for k, v in message.items() if not k.startswith("_")}
        for message in ordered_messages[-MAX_ITEMS["messages"] :]
    ]

    # --- 전체 집계 ---
    by_status = {status: 0 for status in STATUS_ORDER}
    other_status = 0
    stale_tasks = 0
    unknown_time_tasks = 0
    for task in tasks_full:
        if task["status"] in by_status:
            by_status[task["status"]] += 1
        else:
            other_status += 1
        if task["isStale"] is True:
            stale_tasks += 1
        if task["time_status"] == "unknown":
            unknown_time_tasks += 1
    future_tasks = sum(1 for t in tasks_full if t["time_status"] == "future")
    status_conflicts = sum(1 for d in duplicate_tasks if "status" in d["conflict_fields"])
    outputs = [t for t in ordered_tasks if t["output_ref"]]
    message_times = [m["_time_dt"] for m in messages_full if m["_time_dt"] is not None]
    last_message_dt = max(message_times) if message_times else None

    aggregates = {
        "staleThresholdHours": stale_threshold_hours,
        "tasks": {
            "total": len(tasks_full),
            "byStatus": {**by_status, "OTHER": other_status},
            "stale": stale_tasks,
            "unknownTime": unknown_time_tasks,
            "futureTime": future_tasks,
            # total·byStatus는 원본 행 수다. 고유 업무 수와 중복 id는 따로 센다.
            "uniqueIds": len({t["_raw_id"] for t in tasks_full}),
            "duplicateIds": len(duplicate_tasks),
            "statusConflicts": status_conflicts,
        },
        "identity": {
            "registered": len(agent_index),
            "unresolved": unresolved_names[:MAX_SUMMARY_ITEMS],
            "unresolvedCount": len(unresolved_names),
            "duplicateRegistryIds": sorted(i for i, e in agent_index.items() if e["_rows"] > 1)[:MAX_SUMMARY_ITEMS],
            "omittedAgents": omitted_agents,
        },
        "outputs": {"total": len(outputs)},
        "approvals": {"total": len(approvals)},
        "costs": cost_summary,
        "agents": agent_aggregates,
        "messages": {
            "total": len(messages_full),
            "unknownTime": sum(1 for m in messages_full if m["time_status"] == "unknown"),
            "futureTime": sum(1 for m in messages_full if m["time_status"] == "future"),
            "lastMessageAt": last_message_dt.isoformat(timespec="seconds") if last_message_dt else None,
        },
    }

    meta = {
        "generator": "tools/export_command_center_snapshot.py",
        "mode": mode,
        "offline": True,
        "networkCalls": 0,
        "synthetic": bool(synthetic),
        "redactedCount": redactor.count,
        "staleThresholdHours": stale_threshold_hours,
        "itemLimits": dict(MAX_ITEMS),
        "sourceRowCounts": {
            "tasks": len(tasks_in),
            "messages": len(messages_in),
            "agents": len(agents_in),
            "reports": len(reports_in),
        },
    }

    return {
        "schema": SCHEMA_ID,
        "schemaVersion": SCHEMA_ID,
        "synthetic": bool(synthetic),
        "generated_at": generated_iso,
        "generatedAt": generated_iso,
        "staleThresholdHours": stale_threshold_hours,
        "gates": gates,
        "meta": meta,
        "tracks": tracks_out,
        "agents": agents_out,
        "tasks": tasks_out,
        "messages": messages_out,
        "duplicate_tasks": duplicate_tasks[:MAX_SUMMARY_ITEMS],
        "reports": reports_out,
        "outputs": [
            {"task_id": t["id"], "owner": t["owner"], "status": t["status"], "ref": t["output_ref"], "time": t["updated_at"]}
            for t in outputs[:MAX_SUMMARY_ITEMS]
        ],
        "approvals": approvals[:MAX_SUMMARY_ITEMS],
        "aggregates": aggregates,
    }


def serialize_snapshot(snapshot: Mapping[str, Any]) -> str:
    """스냅샷을 JSON 텍스트로 직렬화하고, 앱이 차단할 패턴이 0임을 확인한다."""
    if not isinstance(snapshot, Mapping):
        raise ExportError("스냅샷은 객체여야 합니다.")
    data: dict[str, Any] = json.loads(json.dumps(snapshot, ensure_ascii=False))
    meta = data.get("meta")
    if not isinstance(meta, dict):
        meta = {}
        data["meta"] = meta
    meta["redactedCount"] = int(meta.get("redactedCount", 0) or 0)
    for _attempt in range(4):
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        swept, count = _sweep_text(text)
        if count == 0:
            break
        try:
            data = json.loads(swept)
        except json.JSONDecodeError:
            raise ExportError("민감정보 마스킹 결과가 JSON 형식을 깨뜨려 출력을 중단했습니다.") from None
        meta = data.setdefault("meta", {})
        meta["redactedCount"] = int(meta.get("redactedCount", 0) or 0) + count
    else:
        raise ExportError("민감정보 마스킹이 수렴하지 않아 출력을 중단했습니다.")
    final_text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    findings = scan_sensitive_text(final_text)
    if findings:
        kinds = ", ".join(sorted({str(f["kind"]) for f in findings}))
        raise ExportError(f"민감정보 패턴이 남아 있어 출력을 중단했습니다: {kinds}")
    try:
        encoded_len = len(final_text.encode("utf-8"))
    except UnicodeEncodeError:
        raise ExportError("출력에 UTF-8로 인코딩할 수 없는 문자(서로게이트 코드포인트)가 있어 출력을 중단했습니다.") from None
    if len(final_text) > MAX_SNAPSHOT_CHARS or encoded_len > MAX_SNAPSHOT_BYTES:
        raise ExportError("스냅샷이 관제실 앱의 입력 상한(500,000자 / 1.5MB)을 넘어 출력을 중단했습니다.")
    return final_text


# ---------------------------------------------------------------------------
# 내장 합성 입력 (--sample)
# ---------------------------------------------------------------------------


def sample_rows(now: datetime | None = None) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]]]:
    """합성 TASK/MESSAGES/AGENTS 행. 실제 시트 값·개인정보 없음."""
    base = (now or datetime.now(KST)).astimezone(KST).replace(microsecond=0)

    def ago(hours: float) -> str:
        try:
            return (base - timedelta(hours=hours)).isoformat(timespec="seconds")
        except OverflowError:
            raise ExportError("--now 시각이 표현할 수 있는 범위를 벗어났습니다.") from None

    agent_rows = [
        {"agent_id": "syn-agent-01", "display_name": "합성 AI A", "role": "주 연구 실행 · 코드 개발", "notes": "합성 샘플"},
        {"agent_id": "syn-agent-02", "display_name": "합성 AI B", "role": "독립 교차검증", "notes": "합성 샘플"},
        {"agent_id": "syn-agent-03", "display_name": "합성 AI C", "role": "보안 교차검증", "notes": "합성 샘플"},
        {"agent_id": "syn-agent-04", "display_name": "합성 AI D", "role": "UI · 접근성", "notes": "합성 샘플"},
        {"agent_id": "syn-agent-05", "display_name": "합성 AI E", "role": "문서 · 기준", "notes": "합성 샘플 · 3일 이상 활동 없음"},
    ]

    task_rows = [
        {
            "id": "syn-task-001",
            "created_at": ago(80),
            "from_ai": "syn-agent-01",
            "to_ai": "syn-agent-02",
            "research_id": "QUALITY-04",
            "task_type": "VERIFY",
            "instruction": "합성 과제: 교차검증 대기",
            "priority": "HIGH",
            "status": "OPEN",
        },
        {
            "id": "syn-task-002",
            "created_at": ago(78),
            "from_ai": "syn-agent-01",
            "to_ai": "syn-agent-03",
            "research_id": "D-PREP",
            "task_type": "VERIFY",
            "instruction": "합성 과제: 실제 PC 시험 승인 대기",
            "priority": "HIGH",
            "status": "BLOCKED",
        },
        {
            "id": "syn-task-003",
            "created_at": ago(1),
            "from_ai": "syn-agent-02",
            "to_ai": "syn-agent-01",
            "research_id": "COMMAND_CENTER",
            "task_type": "BUILD",
            "instruction": "합성 과제: 모바일 관제실 PoC",
            "priority": "HIGH",
            "status": "IN_PROGRESS",
        },
        {
            "id": "syn-task-004",
            "created_at": ago(3),
            "from_ai": "syn-agent-01",
            "to_ai": "syn-agent-04",
            "research_id": "COMMAND_CENTER",
            "task_type": "UI",
            "instruction": "합성 과제: UI 접근성 점검",
            "priority": "MEDIUM",
            "status": "IN_PROGRESS",
        },
        {
            "id": "syn-task-005",
            "created_at": ago(90),
            "from_ai": "syn-agent-01",
            "to_ai": "syn-agent-05",
            "research_id": "QUALITY-04",
            "task_type": "DOC",
            "instruction": "합성 과제: 완료된 문서 정리",
            "priority": "LOW",
            "status": "DONE",
        },
        {
            "id": "syn-task-006",
            "created_at": ago(30),
            "from_ai": "syn-agent-02",
            "to_ai": "syn-agent-01",
            "research_id": "QUALITY-04",
            "task_type": "BUILD",
            "instruction": "합성 과제: 변환기 단위 테스트",
            "priority": "HIGH",
            "status": "DONE",
        },
        {
            "id": "syn-task-007",
            "created_at": ago(5),
            "from_ai": "syn-agent-01",
            "to_ai": "syn-agent-02",
            "research_id": "COMMAND_CENTER",
            "task_type": "VERIFY",
            "instruction": "합성 과제: 스냅샷 스키마 대조",
            "priority": "MEDIUM",
            "status": "OPEN",
        },
        {
            "id": "syn-task-008",
            "created_at": ago(50),
            "from_ai": "syn-agent-03",
            "to_ai": "syn-agent-01",
            "research_id": "D-PREP",
            "task_type": "DOC",
            "instruction": "합성 과제: 문서 초안",
            "priority": "LOW",
            "status": "DONE",
        },
    ]

    message_rows = [
        {
            "msg_id": "syn-msg-001",
            "created_at": ago(6),
            "sender_id": "syn-agent-02",
            "target_id": "ALL",
            "research_id": "QUALITY-04",
            "msg_type": "REPORT",
            "content": "[합성 샘플] 교차검증 결과 P0~P2 0건으로 기록됨. 실제 데이터 아님.",
            "round_count": "0",
            "dedup_key": "syn-dedup-001",
        },
        {
            "msg_id": "syn-msg-002",
            "created_at": ago(4),
            "sender_id": "syn-agent-01",
            "target_id": "ALL",
            "research_id": "COMMAND_CENTER",
            "msg_type": "REPORT",
            "content": "[합성 샘플] 오프라인 스냅샷 변환기 초안을 기록함. 실제 데이터 아님.",
            "round_count": "0",
            "dedup_key": "syn-dedup-002",
        },
        {
            "msg_id": "syn-msg-003",
            "created_at": ago(2),
            "sender_id": "syn-agent-03",
            "target_id": "syn-agent-01",
            "research_id": "D-PREP",
            "msg_type": "TASK",
            "content": "[합성 샘플] 승인 대기 항목을 확인함. 실제 데이터 아님.",
            "round_count": "0",
            "dedup_key": "syn-dedup-003",
        },
        {
            "msg_id": "syn-msg-004",
            "created_at": ago(1),
            "sender_id": "syn-agent-04",
            "target_id": "ALL",
            "research_id": "COMMAND_CENTER",
            "msg_type": "NOTE",
            "content": "[합성 샘플] 접근성 점검 항목을 진행 중으로 기록함. 실제 데이터 아님.",
            "round_count": "0",
            "dedup_key": "syn-dedup-004",
        },
        {
            "msg_id": "syn-msg-005",
            "created_at": ago(0.5),
            "sender_id": "syn-agent-01",
            "target_id": "ALL",
            "research_id": "QUALITY-04",
            "msg_type": "SYSTEM",
            "content": "[합성 샘플] 합성 입력 변환 시험 완료. 실제 데이터 아님.",
            "round_count": "0",
            "dedup_key": "syn-dedup-005",
        },
    ]
    return task_rows, message_rows, agent_rows


# ---------------------------------------------------------------------------
# 파일 입출력 + 상위 export 함수
# ---------------------------------------------------------------------------


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def write_output(text: str, out: str | os.PathLike[str] | None, *, force: bool = False) -> None:
    """표준 출력 또는 파일에 쓴다. 보호 경로·기존 파일은 거부하고, 원자적으로 교체한다."""
    if out is None or str(out) == "-":
        sys.stdout.write(text)
        sys.stdout.flush()
        return
    target = Path(out)
    try:
        resolved = target.resolve(strict=False)
    except OSError:
        raise ExportError("출력 경로를 해석할 수 없습니다.") from None
    protected = (_repo_root() / "command-center-mobile").resolve()
    if resolved == protected or protected in resolved.parents:
        raise ExportError("보호 경로(command-center-mobile/)에는 쓸 수 없습니다. 기존 모바일 앱 파일은 덮어쓰지 않습니다.")
    if resolved.exists() and resolved.is_dir():
        raise ExportError("출력 경로가 디렉터리입니다.")
    if resolved.exists() and not force:
        raise ExportError("출력 파일이 이미 있습니다. 덮어쓰려면 --force를 지정하세요.")
    parent = resolved.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=str(parent), prefix=".snapshot-", suffix=".tmp", delete=False
        ) as handle:
            tmp_path = handle.name
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, resolved)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _load_rows(path: str | os.PathLike[str], mode: str, *, source_name: str = "") -> list[dict[str, str]]:
    file_path = Path(path)
    try:
        if not file_path.is_file():
            raise ExportError("입력 파일을 찾을 수 없습니다.")
        size = file_path.stat().st_size
        if size > MAX_INPUT_BYTES:
            raise ExportError("입력이 너무 큽니다(최대 5MB).")
        text = file_path.read_text(encoding="utf-8-sig")
    except ExportError:
        raise
    except (OSError, UnicodeDecodeError):
        raise ExportError("입력 파일을 읽을 수 없습니다(UTF-8 텍스트 파일이어야 합니다).") from None
    return parse_rows(text, mode, source_name=source_name or file_path.name)


def export(
    *,
    tasks_path: str | os.PathLike[str] | None = None,
    messages_path: str | os.PathLike[str] | None = None,
    agents_path: str | os.PathLike[str] | None = None,
    reports_path: str | os.PathLike[str] | None = None,
    mode: str = "auto",
    sample: bool = False,
    synthetic: bool = False,
    now: datetime | str | None = None,
    stale_threshold_hours: int = STALE_THRESHOLD_HOURS,
    origin_main: str = DEFAULT_ORIGIN_MAIN,
    stop: bool = True,
    main_unchanged: bool = True,
    cost_krw: int = 0,
) -> dict[str, Any]:
    """파일(또는 --sample)을 읽어 스냅샷 딕셔너리를 만든다."""
    if sample and (tasks_path or messages_path or agents_path or reports_path):
        raise ExportError("--sample 과 --tasks/--messages/--agents/--reports 는 함께 쓸 수 없습니다.")
    if not sample and not (tasks_path or messages_path or agents_path):
        raise ExportError("--tasks/--messages 또는 --sample 중 하나 이상이 필요합니다.")
    if mode not in ("auto", "csv", "tsv", "json"):
        raise ExportError("지원하지 않는 --mode 입니다.")

    if isinstance(now, datetime):
        generated_dt: datetime | None = now.astimezone(KST).replace(microsecond=0)
    elif now is None:
        generated_dt = datetime.now(KST).replace(microsecond=0)
    else:
        parsed = parse_datetime_text(str(now))
        if parsed is None:
            raise ExportError("--now 시각을 해석할 수 없습니다. ISO-8601 형식으로 주세요.")
        generated_dt = parsed.replace(microsecond=0)

    if sample:
        task_rows, message_rows, agent_rows = sample_rows(generated_dt)
        return build_snapshot(
            task_rows,
            message_rows,
            agent_rows,
            mode="sample",
            generated_at=generated_dt,
            synthetic=True,
            stale_threshold_hours=stale_threshold_hours,
            origin_main=origin_main,
            stop=stop,
            main_unchanged=main_unchanged,
            cost_krw=cost_krw,
        )

    task_rows = _load_rows(tasks_path, mode) if tasks_path else []
    message_rows = _load_rows(messages_path, mode) if messages_path else []
    agent_rows = _load_rows(agents_path, mode) if agents_path else []
    report_rows = _load_rows(reports_path, mode) if reports_path else []
    if not task_rows and not message_rows:
        raise ExportError("변환할 TASK/MESSAGES 행이 없습니다.")
    return build_snapshot(
        task_rows,
        message_rows,
        agent_rows,
        report_rows,
        mode=mode,
        generated_at=generated_dt,
        synthetic=bool(synthetic),
        stale_threshold_hours=stale_threshold_hours,
        origin_main=origin_main,
        stop=stop,
        main_unchanged=main_unchanged,
        cost_krw=cost_krw,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="export_command_center_snapshot.py",
        description=(
            "공동 AI 연구소 TASK/MESSAGES 시트 내보내기(CSV·TSV·JSON)를 관제실 모바일 오프라인 "
            "스냅샷 JSON(command-center-mobile.snapshot.v1)으로 바꾼다. 로컬 파일만 읽고 외부로 "
            "아무것도 보내지 않는다."
        ),
        epilog=(
            "예: %(prog)s --sample --now 2026-12-22T01:00:00+09:00 | "
            "%(prog)s --tasks task.csv --messages messages.tsv --out snapshot.json"
        ),
    )
    parser.add_argument("--tasks", metavar="PATH", help="TASK 시트를 내보낸 로컬 파일")
    parser.add_argument("--messages", metavar="PATH", help="MESSAGES 시트를 내보낸 로컬 파일")
    parser.add_argument("--agents", metavar="PATH", help="(선택) AGENTS 시트를 내보낸 로컬 파일")
    parser.add_argument("--reports", metavar="PATH", help="(선택) REPORT 시트를 내보낸 로컬 파일(보고·비용 기록)")
    parser.add_argument(
        "--stale-hours", type=int, default=STALE_THRESHOLD_HOURS, metavar="N",
        help=f"비활동 판정 기준 시간(기본 {STALE_THRESHOLD_HOURS}). 경과 >= N이면 오래됨",
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "csv", "tsv", "json"),
        default="auto",
        help="입력 형식. auto는 파일 확장자와 첫 줄로 판별한다 (기본 auto)",
    )
    parser.add_argument("--sample", action="store_true", help="내장 합성 입력으로 스냅샷을 만든다")
    parser.add_argument("--out", metavar="PATH", help="출력 파일 경로. 생략하거나 '-'이면 표준 출력")
    parser.add_argument("--force", action="store_true", help="기존 출력 파일 덮어쓰기 허용(보호 경로는 항상 거부)")
    parser.add_argument("--now", metavar="ISO", help="generated_at 기준 시각(미지정 시 현재 시각 KST)")
    parser.add_argument("--synthetic", action="store_true", help="입력이 합성 데이터임을 스냅샷에 표시")
    parser.add_argument("--origin-main", default=DEFAULT_ORIGIN_MAIN, help="origin/main 기준 커밋(기본 0bddb7a)")
    parser.add_argument("--stop", choices=("true", "false"), default="true", help="STOP 게이트 값(기본 true)")
    parser.add_argument("--main-unchanged", choices=("true", "false"), default="true", help="origin/main 무변경 여부(기본 true)")
    parser.add_argument("--cost-krw", type=int, default=0, help="이번 변환 비용(원, 기본 0)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        snapshot = export(
            tasks_path=args.tasks,
            messages_path=args.messages,
            agents_path=args.agents,
            reports_path=args.reports,
            stale_threshold_hours=args.stale_hours,
            mode=args.mode,
            sample=bool(args.sample),
            synthetic=bool(args.synthetic),
            now=args.now,
            origin_main=args.origin_main,
            stop=args.stop == "true",
            main_unchanged=args.main_unchanged == "true",
            cost_krw=args.cost_krw,
        )
        text = serialize_snapshot(snapshot)
        write_output(text, args.out, force=bool(args.force))
    except ExportError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2
    except UnicodeError:
        print("오류: UTF-8로 인코딩할 수 없는 문자가 있어 출력을 중단했습니다.", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"오류: 파일 처리에 실패했습니다({exc.strerror or type(exc).__name__}).", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
