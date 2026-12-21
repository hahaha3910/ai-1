"""Schemas and validators for the QUALITY-04 explicit preference profile.

Only explicit, choice-based user selections are accepted.  Free text is
optional, bounded (<=120 chars) and scanned for personal data before it is
stored.  Inference from conversations is never part of this schema.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping

from lab.errors import ValidationError

# v2 adds snapshot provenance meta keys + approval decision history (PKL3-RP-070
# O-04).  v1 payloads are migrated on from_json (see profile._migrate_legacy_payload).
LEGACY_RECORD_SCHEMAS = ("quality-04-preference-record/1",)
RECORD_SCHEMA = "quality-04-preference-record/2"
FORM_SCHEMA = "quality-04-input-form/1"
EXAMPLE_REQUEST_SCHEMA = "quality-04-example-request/1"

LEGACY_SCHEMA_VERSIONS = ("quality-04-preference-profile/1",)
SCHEMA_VERSION = "quality-04-preference-profile/2"

# --- preference domains (TASK 198: 디자인 스타일·가독성·기능 완성도·영상 연출/일관성) ---
DOMAINS = (
    "design_style",
    "readability",
    "feature_completeness",
    "video_direction",
    "video_consistency",
)

DOMAIN_LABELS = {
    "design_style": "디자인 스타일",
    "readability": "가독성",
    "feature_completeness": "기능 완성도",
    "video_direction": "영상 연출",
    "video_consistency": "영상 일관성",
}

OPTION_SETS: dict[str, tuple[tuple[str, str], ...]] = {
    "design_style": (
        ("clean_minimal", "여백 중심의 단순 구성"),
        ("structured_grid", "격자·카드형 정보 구조"),
        ("editorial_typographic", "타이포그래피 중심 편집 구성"),
        ("bold_high_contrast", "강한 대비의 굵은 강조"),
        ("soft_muted", "낮은 채도와 부드러운 색조"),
    ),
    "readability": (
        ("short_sentences", "짧은 문장으로 끊어 쓰기"),
        ("bullet_first", "핵심을 먼저 글머리로 정리"),
        ("large_type", "큰 글자와 넉넉한 줄 간격"),
        ("clear_heading_levels", "제목 단계를 분명히 구분"),
        ("plain_terms", "어려운 용어를 쉬운 말로 풀기"),
    ),
    "feature_completeness": (
        ("offline_first", "연결 없이도 핵심 기능 동작"),
        ("explicit_error_states", "오류 상태를 숨기지 않고 안내"),
        ("step_by_step_wizard", "단계별 진행 안내"),
        ("single_screen_summary", "한 화면에 요약 우선"),
        ("before_after_compare", "전후 비교 화면 제공"),
    ),
    "video_direction": (
        ("fast_cuts", "짧고 빠른 컷 전환"),
        ("measured_pacing", "여유 있는 호흡의 전개"),
        ("caption_emphasis", "자막으로 핵심 강조"),
        ("narration_led", "내레이션 중심 전개"),
        ("silent_readable", "소리 없이도 이해되는 구성"),
    ),
    "video_consistency": (
        ("fixed_character_anchor", "캐릭터 기준 시트 고정"),
        ("consistent_color_palette", "색 팔레트 일관 유지"),
        ("same_camera_grammar", "같은 카메라 문법 반복"),
        ("recurring_title_layout", "제목 배치 템플릿 반복"),
        ("strict_shot_duration", "컷 길이 규칙 유지"),
    ),
}

REASON_CODES = (
    ("clarity", "알아보기 쉬워서"),
    ("speed", "빨리 이해돼서"),
    ("trust", "믿음이 가서"),
    ("aesthetics", "보기 좋아서"),
    ("consistency", "매번 같아서"),
    ("accessibility", "접근성이 좋아서"),
    ("other_text", "직접 적은 이유(짧게)"),
)

POLARITIES = ("prefer", "avoid")
POLARITY_LABELS = {"prefer": "선호", "avoid": "비선호"}

CONFIRMED = "CONFIRMED"
HYPOTHESIS = "HYPOTHESIS"
CONFIRMATION_STATES = (CONFIRMED, HYPOTHESIS)

ORIGIN_USER = "user_explicit_selection"
ORIGIN_SYNTHETIC = "synthetic_fixture"
DATA_ORIGINS = (ORIGIN_USER, ORIGIN_SYNTHETIC)

# --- example request media types and required context fields ---
# TASK / GPT-MSG-1221-ALL-APPROVED: 영상·글·이미지·UI 예시 요청 시
# 상황/대상/사용처/목적/활용법 구체화 필드 포함.
MEDIA_TYPES = ("video", "text", "image", "ui")
MEDIA_TYPE_LABELS = {"video": "영상", "text": "글", "image": "이미지", "ui": "UI"}

EXAMPLE_CONTEXT_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("situation", "상황", "어떤 상황에서 쓰는 예시인지"),
    ("subject", "대상", "누구에게, 또는 무엇을 대상으로 하는지"),
    ("usage", "사용처", "어디에 붙이거나 어디서 쓰는지"),
    ("purpose", "목적", "이 예시로 무엇을 이루려는지"),
    ("application", "활용법", "예시를 받은 뒤 어떻게 쓸지"),
)
EXAMPLE_CONTEXT_FIELD_NAMES = tuple(item[0] for item in EXAMPLE_CONTEXT_FIELDS)
EXAMPLE_FIELD_MIN_CHARS = 2
EXAMPLE_FIELD_MAX_CHARS = 120
_PLACEHOLDER_VALUES = frozenset(
    {"", "-", "없음", "아무거나", "적당히", "기타", "n/a", "tbd", "미정", "추후", "상관없음"}
)
_PLACEHOLDER_EXTRA_BASES = frozenset({"na", "tba", "none", "null", "테스트", "test"})
_PLACEHOLDER_SUFFIXES = (
    "입니다", "이에요", "예요", "이야", "이다", "으로", "용", "임", "함", "요", "로",
    "어요", "아요", "습니다", "습니까", "네요", "군요", "지요", "다", "어", "아",
)
# Request-style fillers that follow a placeholder stem ("아무거나 해주세요" 등).
_PLACEHOLDER_REQUEST_WORDS = frozenset(
    {
        "해주세요", "해주세여", "해줘요", "해줘", "해달라고", "해달라", "주세요", "줘요", "줘",
        "입력해주세요", "입력해줘", "입력해요", "입력", "등등", "부탁해요", "부탁드려요", "부탁",
        "아무거나", "적당히", "알아서",
        # P3 F4-03: filler words that may stand alone after a placeholder stem.
        "맘대로", "마음대로", "대충", "대강", "좀", "아무렇게나", "빨리", "얼른", "그냥",
        "추천좀", "선택좀", "골라요", "골라", "골라줘", "골라줘요",
    }
)
# Request-style endings that may follow a placeholder stem (P3 D3-04):
# "아무거나 해"·"아무거나 좋아요"·"적당히 해주면 돼요"·"아무거나 선택해주세요" 등.
_PLACEHOLDER_REQUEST_ENDINGS = (
    "해주세요", "해주세여", "해줘요", "해줘", "해주면돼요", "해주면돼",
    "하면돼요", "하면돼", "해도돼요", "해도돼", "해도괜찮아요", "해도괜찮아",
    "해도됩니다", "해도된다", "하세요", "해요", "해", "해라",
    "주세요", "줘요", "줘", "주면돼요", "주면돼", "주라",
    "좋아요", "좋아", "좋습니다", "괜찮아요", "괜찮아", "괜찮습니다",
    "돼요", "돼", "되요", "됩니다", "된다", "선택해요", "추천해요", "선택", "추천",
    "알아서", "입력", "등등", "부탁해요", "부탁드려요", "부탁해", "부탁",
    "상관없어요", "상관없어",
    "골라요", "골라줘요", "골라줘", "골라", "해줄래요", "해줄래", "해봐", "해보세요", "해주라",
)
# Short verb/adverb stems that may precede a request ending in a placeholder
# tail (keeps concrete values like "아무거나 해도 되는 디자인" accepted).
_PLACEHOLDER_REQUEST_PREFIXES = frozenset(
    {
        "", "해", "하", "추천", "선택", "입력", "골라", "고르", "정", "결정",
        "알아서", "알아", "편하", "편한", "마음", "대로", "그냥", "보", "써", "주",
        "만들", "처리", "로",
        # P3 F4-03: request-style fillers before an ending.
        "맘대로", "마음대로", "대충", "대강", "적당히", "아무렇게나", "좀", "빨리", "얼른",
        "추천좀", "선택좀", "골라서", "임의로", "아무거나",
    }
)
# Filler/verb-stem words that may be combined in a request prefix (P3 E5-03):
# "아무거나 대충 추천해주세요" → 대충+추천, "아무거나 좀 정해줘" → 좀+정.
_REQUEST_FILLER_WORDS = frozenset(
    word for word in _PLACEHOLDER_REQUEST_PREFIXES if word
)
_PLACEHOLDER_NOMINAL_TAILS = (
    "입니다", "이에요", "예요", "이야", "이다", "습니다", "음", "함", "임", "다",
)

REASON_TEXT_MAX_CHARS = 120
PROJECT_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{1,31}\Z")
_TASK_ID_RE = PROJECT_ID_RE

MAX_RECORDS_PER_STORE = 5000

# --- personal data guard (explicit selections only; no personal info stored) ---
# Separator class for digit-group patterns; tilde and colon are common domestic
# phone separators as well (P3 C3-11).
_SEP = r"[ \t.\-):~]"
# Free-text patterns run on the NFKC/format-cleaned text as-is (URLs keep "/").
_TEXT_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("url", re.compile(r"(?:https?|hxxps?|fxp)://", re.IGNORECASE)),
    ("url", re.compile(r"\bwww\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", re.IGNORECASE)),
    ("long_token", re.compile(r"\b[A-Za-z0-9_-]{32,}\b")),
    ("mention", re.compile(r"(?<!\w)@(?!(?:staticmethod|classmethod|property)\b)[A-Za-z0-9_]{2,}")),
)
# Digit-separator patterns run on the separator-normalized view (dash-like chars
# unified to "-" and spaces/tabs around hyphens removed before scanning).
_SEP_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("phone", re.compile(r"(?<!\d)01[016789]" + _SEP + r"{0,2}\d{3,4}" + _SEP + r"{0,2}\d{4,5}(?!\d)")),
    ("phone", re.compile(r"(?<!\d)0(?:2|[3-6]\d|70)" + _SEP + r"{0,2}\d{3,4}" + _SEP + r"{0,2}\d{4}(?!\d)")),
    ("phone", re.compile(r"(?<![\d+])(?:\+|00)[ \t]?82" + _SEP + r"{0,2}0?\d{1,2}" + _SEP + r"{1,2}\d{3,4}" + _SEP + r"{1,2}\d{4}(?!\d)")),
    ("phone", re.compile(r"(?<![\d+])\+\d{1,3}[ \t.\-]?\(?\d{1,4}\)?(?:[ \t.\-]\d{2,4}){2,3}(?!\d)")),
    ("rrn", re.compile(r"(?<!\d)\d{6}[ \t.\-]?[1-8]\d{6}(?!\d)")),
)
_ACCOUNT_GROUP_RE = re.compile(r"(?<![\d.\-])\d{2,6}(?:[-.]\d{2,6}){1,4}(?![\d.\-])")
_ACCOUNT_DIGITS_RE = re.compile(r"(?<!\d)\d{10,16}(?!\d)")
_ACCOUNT_BANK_RE = re.compile(
    r"(?:은행|뱅크|계좌(?:번호)?|예금주|농협|신협|수협|축협|새마을금고|우체국|국민은행|신한은행|"
    r"우리은행|하나은행|기업은행|부산은행|대구은행|경남은행|광주은행|전북은행|제주은행|아이엠뱅크)"
    r"[ \t:]*\d(?:[ \t-]*\d){5,}"
)
_ADDRESS_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"[가-힣]{1,10}(?:특별시|광역시|도)[ \t]+[가-힣]{1,10}(?:시|군|구)"),
    re.compile(r"[가-힣]{2,10}시[ \t]+[가-힣]{1,10}(?:구|군)(?=$|[ \t,])"),
    re.compile(r"\d{1,4}[ \t]*동[ \t]*\d{1,4}[ \t]*호"),
    re.compile(r"[가-힣]{2,10}(?:로|길)[ \t]*\d{1,4}(?:-\d{1,4})?[ \t]*[,，(][ \t]*\d{1,4}[ \t]*동"),
    re.compile(r"[가-힣]{2,8}[ \t]+[가-힣]{1,8}(?:군|구)[ \t]+[가-힣]{1,8}(?:읍|면)"),
    re.compile(r"[가-힣]{2,10}(?:로|길)[ \t]*\d{1,4}(?:-\d{1,4})?[ \t]*번길[ \t]*\d{1,4}"),
)
# Bare road-name + number forms (P3 C3-09 · E4-03 · E4-04 · A5-05).  A number
# that is directly followed by a Hangul counter ("2개"·"3배"·"45도"·"5분") is
# prose, not a building number, so the trailing boundary rules out noun + 로
# particle sentences such as "차례로 2개 배치" or "결과로 3개의 시안 비교".
# Spaced counters ("무작위로 2 개"·"도구로 3 가지") and range hyphens
# ("무작위로 2-3개") are handled by the same trailing boundary: a counter word
# after optional spaces/tabs (optionally with a following particle) and a
# half-open range ("2-3"/"2 - 3"/"2~3") both reject a match, even after the
# optional "-\d{1,4}" group backtracks to the leading number.
_BARE_ROAD_COUNTER = (
    r"(?:개|가지|장|번|회|분|초|도|배|단계|등분|차선|시간|코스|명|곳|줄|건|층|쪽|권|"
    r"잔|병|마리|대|인분|퍼센트|프로|살|채|켤레)"
)
_BARE_ROAD_COUNTER_TAIL = (
    r"(?:을|를|이|가|은|는|의|에|로|으로|만|도|과|와|씩|째|쯤|가량|짜리)?"
)
_BARE_ROAD_RE = re.compile(
    r"(?<![가-힣])([가-힣]{1,10}(?:로|길))[ \t]*(\d{1,4}(?:-\d{1,4})?)"
    r"(?![0-9A-Za-z가-힣]|\.\d|[ \t]*[-~][ \t]*\d"
    r"|[ \t]+" + _BARE_ROAD_COUNTER + _BARE_ROAD_COUNTER_TAIL + r"(?![가-힣]))"
)
# Road-name block form: road name + ga-block number + building number (E4-03).
_ROAD_BLOCK_RE = re.compile(
    r"(?<![가-힣])[가-힣]{1,4}\d{1,2}가[ \t]*\d{1,4}(?:-\d{1,4})?(?![0-9A-Za-z가-힣]|\.\d)"
)
# Words ending in 로 that are particles/adverbs, not road names (E4-04).
_ROAD_NAME_STOPWORDS = frozenset(
    {
        "차례로", "결과로", "순서로", "정도로", "비율로", "규모로", "임의로", "별도로",
        "각도로", "크기로", "종류로", "경로로", "가로", "세로", "바로", "서로", "따로",
        "그대로", "이대로", "저대로", "대로", "으로", "이로", "그로", "저로", "요로",
        "주로", "방법으로", "이유로", "목적으로", "형태로", "느낌으로", "방향으로",
        "때문에", "대신에", "기준으로", "원칙으로", "중심으로", "토대로", "근거로",
        "예시로", "사례로", "문제로", "대안으로", "선택으로", "조건으로", "비교로",
        "정리로", "설명으로", "안내로", "요청으로", "확인으로", "검토로", "진행으로",
        "작업으로", "단계로", "부분으로", "전체로", "일부로", "나머지로", "보통으로",
        "기본으로", "일반으로", "최소로", "최대로", "평균으로", "합계로", "증가로",
        "감소로", "변경으로", "수정으로", "삭제로", "추가로", "교체로", "적용으로",
        "반영으로", "실행으로", "처리로", "저장으로", "출력으로", "입력으로",
        "말로", "글로", "한글로", "영어로", "국어로", "숫자로", "문자로", "코드로",
        "파일로", "이미지로", "텍스트로", "예를", "무엇으로", "어디로", "누구로",
        # P3 A5-05: common nouns/adverbs ending in 로/길 that are not road names.
        "무작위로", "도구로", "재료로", "회로", "도로", "먼길", "산길", "등굣길",
        "별개로", "단위로",
    }
)
# Separator unification for PII scanning: dash-like chars, middle dots and slashes
# collapse to "-", then spaces/tabs around hyphens are dropped.
_DASH_LIKE_CHARS = frozenset(
    "/\u2010\u2011\u2012\u2013\u2014\u2015\u2212\u00b7\u2022\u2027\u30fb\u119e"
)
_SPACED_HYPHEN_RE = re.compile(r"[ \t]*-[ \t]*")
# Spaced dot separators between digit groups (P3 C3-10).
_SPACED_DOT_RE = re.compile(r"[ \t]*\.[ \t]*")
# Spaced tilde/colon separators (P3 E4-07): drop spaces around ~ and : for scanning.
_SPACED_TILDE_COLON_RE = re.compile(r"[ \t]*([~:])[ \t]*")


def _is_bare_road_address(road: str) -> bool:
    """Return True when a bare Hangul+로/길 token looks like a road name."""
    if road in _ROAD_NAME_STOPWORDS:
        return False
    if road.endswith("대로"):
        return len(road) >= 3
    if road.endswith("으로"):
        return False
    return True


def _has_address_pattern(text: str) -> bool:
    if any(pattern.search(text) for pattern in _ADDRESS_PATTERNS):
        return True
    for match in _BARE_ROAD_RE.finditer(text):
        if _is_bare_road_address(match.group(1)):
            return True
    return bool(_ROAD_BLOCK_RE.search(text))


def _pii_scan_text(norm: str) -> str:
    """Normalize dash-like separators and squash spaces around -/./~/: for scanning."""
    chars = []
    for ch in norm:
        if ch in _DASH_LIKE_CHARS or unicodedata.category(ch) == "Pd":
            chars.append("-")
        else:
            chars.append(ch)
    text = _SPACED_HYPHEN_RE.sub("-", "".join(chars))
    text = _SPACED_DOT_RE.sub(".", text)
    return _SPACED_TILDE_COLON_RE.sub(r"\1", text)


def _normalize_text(value: Any) -> str:
    """NFKC-normalize, drop zero-width format chars, collapse whitespace/control chars."""
    text = unicodedata.normalize("NFKC", str(value))
    cleaned = []
    for ch in text:
        category = unicodedata.category(ch)
        if category == "Cf":
            # Zero-width / format characters would otherwise split digit groups.
            continue
        if category == "Cc" or ch in {"\u00a0", "\u3000"}:
            cleaned.append(" ")
        else:
            cleaned.append(ch)
    return " ".join("".join(cleaned).split())


def _strip_marks(text: str) -> str:
    """Drop punctuation, symbols, spaces and control marks for placeholder checks."""
    return "".join(
        ch for ch in text if unicodedata.category(ch)[0] not in {"P", "S", "Z", "C"}
    )


def _placeholder_bases() -> frozenset[str]:
    bases = set(_PLACEHOLDER_EXTRA_BASES)
    for value in _PLACEHOLDER_VALUES:
        core = _strip_marks(unicodedata.normalize("NFKC", value).casefold())
        if core:
            bases.add(core)
    return frozenset(bases)


def _placeholder_stems() -> frozenset[str]:
    stems = set(_PLACEHOLDER_BASES)
    for base in _PLACEHOLDER_BASES:
        for tail in _PLACEHOLDER_NOMINAL_TAILS:
            if base.endswith(tail) and len(base) - len(tail) >= 2:
                stems.add(base[: -len(tail)])
    return frozenset(stems)


_PLACEHOLDER_BASES = _placeholder_bases()
_PLACEHOLDER_STEMS = _placeholder_stems()


def _is_placeholder_core(core: str) -> bool:
    if not core:
        return True
    for stem in _PLACEHOLDER_STEMS:
        if core == stem:
            return True
        for suffix in _PLACEHOLDER_SUFFIXES:
            if core == stem + suffix:
                return True
        if len(stem) >= 2 and len(core) % len(stem) == 0 and core == stem * (len(core) // len(stem)):
            return True
    return False


def _is_placeholder_request_prefix(prefix: str) -> bool:
    """Return True when ``prefix`` is built only from filler/verb-stem words.

    P3 E5-03: combinations such as 대충+추천, 좀+정, 맘대로+정 or
    마음대로+추천 (e.g. "아무거나 대충 추천해주세요", "아무거나 좀 정해줘")
    must be recognised as request fillers, not content.
    """
    if prefix in _PLACEHOLDER_REQUEST_PREFIXES or _is_placeholder_core(prefix):
        return True
    if not prefix:
        return False
    size = len(prefix)
    reachable = [False] * (size + 1)
    reachable[0] = True
    for start in range(size):
        if not reachable[start]:
            continue
        for end in range(start + 1, size + 1):
            piece = prefix[start:end]
            if piece in _REQUEST_FILLER_WORDS or _is_placeholder_core(piece):
                reachable[end] = True
    return reachable[size]


def _is_placeholder_request_tail(rest: str) -> bool:
    """Return True when the text after a placeholder stem is a filler request.

    Accepts the enumerated request words, placeholder repeats, and request
    endings such as 해/좋아요/괜찮아요/선택해주세요/추천해주세요/해주면돼요.
    Contentful tails ("해도되는디자인", "큰글자", "연주하는사람") stay accepted.
    """
    if rest in _PLACEHOLDER_REQUEST_WORDS or _is_placeholder_core(rest):
        return True
    for ending in _PLACEHOLDER_REQUEST_ENDINGS:
        if rest == ending:
            return True
        if rest.endswith(ending):
            prefix = rest[: -len(ending)]
            if _is_placeholder_request_prefix(prefix):
                return True
    return False


def is_placeholder_value(value: Any) -> bool:
    """Return True for placeholders incl. punctuation, particle, request and repetition variants."""
    if not isinstance(value, str):
        return False
    folded = unicodedata.normalize("NFKC", value).casefold()
    if folded.strip() in _PLACEHOLDER_VALUES:
        return True
    core = _strip_marks(folded)
    if _is_placeholder_core(core):
        return True
    for stem in _PLACEHOLDER_STEMS:
        if len(stem) >= 2 and core.startswith(stem):
            rest = core[len(stem):]
            if rest and _is_placeholder_request_tail(rest):
                return True
            for suffix in _PLACEHOLDER_SUFFIXES:
                if rest.startswith(suffix) and len(rest) > len(suffix):
                    tail = rest[len(suffix):]
                    if tail in _PLACEHOLDER_REQUEST_WORDS or _is_placeholder_core(tail):
                        return True
    return False


def _looks_like_account(norm: str) -> bool:
    for match in _ACCOUNT_GROUP_RE.finditer(norm):
        groups = re.split(r"[-.]", match.group(0))
        total = sum(len(group) for group in groups)
        if len(groups) >= 2 and 10 <= total <= 16:
            return True
    if _ACCOUNT_DIGITS_RE.search(norm):
        return True
    return bool(_ACCOUNT_BANK_RE.search(norm))


def detect_personal_data(text: Any) -> list[str]:
    """Return the names of personal-data patterns found in ``text``."""
    if not isinstance(text, str) or not text:
        return []
    norm = _normalize_text(text)
    sep_norm = _pii_scan_text(norm)
    hits: list[str] = []
    for name, pattern in _TEXT_PII_PATTERNS:
        for match in pattern.finditer(norm):
            token = match.group(0)
            # Long lowercase snake_case identifiers without digits (report keys,
            # check names) are code names, not opaque secret tokens.
            if (
                name == "long_token"
                and "_" in token
                and token == token.lower()
                and not any(ch.isdigit() for ch in token)
            ):
                continue
            if name not in hits:
                hits.append(name)
            break
    for name, pattern in _SEP_PII_PATTERNS:
        if name in hits:
            continue
        for _match in pattern.finditer(sep_norm):
            hits.append(name)
            break
    if "account" not in hits and (
        _looks_like_account(norm) or _looks_like_account(sep_norm)
    ):
        hits.append("account")
    if "address" not in hits and (
        _has_address_pattern(norm) or _has_address_pattern(sep_norm)
    ):
        hits.append("address")
    return hits


def validate_project_id(project_id: Any) -> str:
    if not isinstance(project_id, str) or not PROJECT_ID_RE.fullmatch(project_id):
        raise ValidationError(
            "PROJECT_ID_INVALID: project_id must be a 2-32 char lowercase slug"
        )
    return project_id


def validate_task_id(task_id: Any) -> str:
    if task_id in (None, ""):
        return ""
    if not isinstance(task_id, str) or not _TASK_ID_RE.fullmatch(task_id):
        raise ValidationError(
            "TASK_ID_INVALID: task_id must be empty or a 2-32 char lowercase slug"
        )
    return task_id


def validate_domain(domain: Any) -> str:
    if domain not in DOMAINS:
        raise ValidationError(f"DOMAIN_INVALID: {domain!r} is not one of {DOMAINS}")
    return domain


def validate_option(domain: str, option_id: Any) -> str:
    validate_domain(domain)
    allowed = {key for key, _ in OPTION_SETS[domain]}
    if not isinstance(option_id, str) or option_id not in allowed:
        raise ValidationError(
            f"OPTION_INVALID: {option_id!r} is not an option of domain {domain}"
        )
    return option_id


def validate_polarity(polarity: Any) -> str:
    if not isinstance(polarity, str) or polarity not in POLARITIES:
        raise ValidationError(f"POLARITY_INVALID: {polarity!r} must be prefer or avoid")
    return polarity


def validate_reason_code(code: Any) -> str:
    allowed = {key for key, _ in REASON_CODES}
    if not isinstance(code, str) or code not in allowed:
        raise ValidationError(f"REASON_CODE_INVALID: {code!r}")
    return code


def validate_reason_text(text: Any) -> str:
    if text in (None, ""):
        return ""
    if not isinstance(text, str):
        raise ValidationError("REASON_TEXT_INVALID: must be a string")
    if len(text) > REASON_TEXT_MAX_CHARS:
        raise ValidationError(
            f"REASON_TEXT_TOO_LONG: max {REASON_TEXT_MAX_CHARS} chars"
        )
    if any(unicodedata.category(ch) in {"Cc", "Cf"} and ch not in {" "} for ch in text):
        raise ValidationError("REASON_TEXT_INVALID: control characters are not allowed")
    hits = detect_personal_data(text)
    if hits:
        raise ValidationError(
            "PERSONAL_DATA_BLOCKED: reason_text contains " + ",".join(sorted(hits))
        )
    return _normalize_text(text)


def option_label(domain: str, option_id: str) -> str:
    validate_option(domain, option_id)
    return dict(OPTION_SETS[domain])[option_id]


def validate_expires_at(expires_at: Any) -> str:
    if expires_at in (None, ""):
        return ""
    if not isinstance(expires_at, str):
        raise ValidationError("EXPIRES_AT_INVALID: must be an ISO-8601 string")
    from datetime import datetime

    try:
        parsed = datetime.fromisoformat(expires_at)
    except ValueError as exc:
        raise ValidationError("EXPIRES_AT_INVALID: not ISO-8601") from exc
    if parsed.tzinfo is None:
        raise ValidationError("EXPIRES_AT_INVALID: timezone offset is required")
    return expires_at


# --- input form (선택형 양식) ---
def build_input_form(
    project_id: str,
    *,
    task_id: str = "",
    include_example_request: bool = True,
) -> dict[str, Any]:
    """Build the choice-based preference input form for a project/task."""
    project = validate_project_id(project_id)
    task = validate_task_id(task_id)
    sections = []
    for domain in DOMAINS:
        sections.append(
            {
                "domain": domain,
                "label": DOMAIN_LABELS[domain],
                "multi_select": True,
                "options": [
                    {"option_id": key, "label": label} for key, label in OPTION_SETS[domain]
                ],
                "polarity_choices": [
                    {"polarity": "prefer", "label": "선호해요"},
                    {"polarity": "avoid", "label": "피하고 싶어요"},
                ],
                "reason_code_choices": [
                    {"reason_code": key, "label": label} for key, label in REASON_CODES
                ],
                "reason_text": {
                    "required": False,
                    "max_chars": REASON_TEXT_MAX_CHARS,
                    "personal_data_blocked": True,
                },
            }
        )
    form: dict[str, Any] = {
        "schema": FORM_SCHEMA,
        "project_id": project,
        "task_id": task,
        "explicit_only": True,
        "inference_allowed": False,
        "instructions": (
            "본인이 직접 고른 선택만 기록합니다. 대화 원문·추측·개인정보는 넣지 마세요. "
            "확인하지 않은 항목은 HYPOTHESIS로만 저장되고 추천·평가에는 반영되지 않습니다."
        ),
        "sections": sections,
        "confirmation_policy": {
            "user_confirmed_required": True,
            "unconfirmed_state": HYPOTHESIS,
            "confirmed_state": CONFIRMED,
            "apply_requires_project_approval": True,
        },
        "safety": {
            "stop_locked": True,
            "cost_krw": 0,
            "network_enabled": False,
            "personal_data_collection": False,
        },
    }
    if include_example_request:
        form["example_request"] = {
            "media_types": [
                {"media_type": key, "label": MEDIA_TYPE_LABELS[key]} for key in MEDIA_TYPES
            ],
            "required_context_fields": [
                {"field": name, "label": label, "hint": hint}
                for name, label, hint in EXAMPLE_CONTEXT_FIELDS
            ],
            "min_chars": EXAMPLE_FIELD_MIN_CHARS,
            "max_chars": EXAMPLE_FIELD_MAX_CHARS,
            "placeholder_values_rejected": sorted(_PLACEHOLDER_VALUES - {""}),
        }
    return form


# --- example request context (영상·글·이미지·UI 예시 요청 구체화) ---
def validate_example_field(name: str, label: str, value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationError(f"EXAMPLE_FIELD_MISSING: {name}({label}) is required")
    normalized = _normalize_text(value)
    if is_placeholder_value(normalized):
        raise ValidationError(
            f"EXAMPLE_FIELD_NOT_CONCRETE: {name}({label}) needs a concrete value"
        )
    if len(normalized) < EXAMPLE_FIELD_MIN_CHARS:
        raise ValidationError(
            f"EXAMPLE_FIELD_TOO_SHORT: {name}({label}) requires at least "
            f"{EXAMPLE_FIELD_MIN_CHARS} chars"
        )
    if len(normalized) > EXAMPLE_FIELD_MAX_CHARS:
        raise ValidationError(
            f"EXAMPLE_FIELD_TOO_LONG: {name}({label}) max {EXAMPLE_FIELD_MAX_CHARS} chars"
        )
    hits = detect_personal_data(normalized)
    if hits:
        raise ValidationError(
            f"PERSONAL_DATA_BLOCKED: {name}({label}) contains " + ",".join(sorted(hits))
        )
    return normalized


def build_example_request(
    media_type: str,
    context: Mapping[str, Any],
    *,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Validate the 5 concrete context fields for a video/text/image/ui example request."""
    if media_type not in MEDIA_TYPES:
        raise ValidationError(
            f"MEDIA_TYPE_INVALID: {media_type!r} must be one of {MEDIA_TYPES}"
        )
    if not isinstance(context, Mapping):
        raise ValidationError("EXAMPLE_CONTEXT_INVALID: mapping with 5 fields required")
    unknown = sorted(set(context) - set(EXAMPLE_CONTEXT_FIELD_NAMES))
    if unknown:
        raise ValidationError("EXAMPLE_CONTEXT_UNKNOWN_FIELD: " + ",".join(unknown))
    cleaned: dict[str, str] = {}
    labels: dict[str, str] = {}
    for name, label, _hint in EXAMPLE_CONTEXT_FIELDS:
        if name not in context:
            raise ValidationError(f"EXAMPLE_FIELD_MISSING: {name}({label}) is required")
        cleaned[name] = validate_example_field(name, label, context[name])
        labels[name] = label
    result: dict[str, Any] = {
        "schema": EXAMPLE_REQUEST_SCHEMA,
        "project_id": validate_project_id(project_id) if project_id else "",
        "media_type": media_type,
        "media_label": MEDIA_TYPE_LABELS[media_type],
        "context": cleaned,
        "context_labels": labels,
        "concrete": True,
        "missing_fields": [],
        "cost_krw": 0,
        "network_calls": 0,
        "stop_locked": True,
    }
    return result


def example_request_missing(media_type: str, context: Mapping[str, Any]) -> list[str]:
    """Return the context fields still missing or non-concrete (for form guidance)."""
    if media_type not in MEDIA_TYPES:
        raise ValidationError(f"MEDIA_TYPE_INVALID: {media_type!r}")
    missing = []
    for name, label, _hint in EXAMPLE_CONTEXT_FIELDS:
        value = context.get(name) if isinstance(context, Mapping) else None
        try:
            validate_example_field(name, label, value)
        except ValidationError:
            missing.append(name)
    return missing
