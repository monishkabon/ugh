import re
from typing import Optional

from config.settings import STRICT_ROLE_MATCH
from config.keywords import (
    DETAIL_ROLE_STOPWORDS,
    EARLY_CAREER_KEYWORDS,
    INTERN_KEYWORDS,
    ROLE_KEYWORDS,
    SENIOR_MANAGERIAL_KEYWORDS,
)
from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP

# Precompile internship keywords with word boundaries
_INTERN_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(k) for k in INTERN_KEYWORDS) + r")\b",
    re.IGNORECASE,
)

# Separate single-word and multi-word role keywords
_SINGLE_WORD_ROLES = [k for k in ROLE_KEYWORDS if len(k.split()) == 1]
_MULTI_WORD_ROLES = [k.lower() for k in ROLE_KEYWORDS if len(k.split()) > 1]

# Precompile single-word role pattern with word boundaries to avoid false positives (e.g., 'it', 'qa')
_SINGLE_WORD_ROLE_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(k) for k in _SINGLE_WORD_ROLES) + r")\b",
    re.IGNORECASE,
)

# Prose-safe role patterns excluding ambiguous short terms when inspecting free-form descriptions
_DETAIL_SINGLE_WORD_ROLES = [
    k for k in _SINGLE_WORD_ROLES if k.lower() not in DETAIL_ROLE_STOPWORDS
]
_DETAIL_MULTI_WORD_ROLES = [
    k for k in _MULTI_WORD_ROLES if k.lower() not in DETAIL_ROLE_STOPWORDS
]
_DETAIL_SINGLE_WORD_ROLE_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(k) for k in _DETAIL_SINGLE_WORD_ROLES) + r")\b",
    re.IGNORECASE,
)

_EARLY_CAREER_TITLE_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(k) for k in EARLY_CAREER_KEYWORDS) + r")\b",
    re.IGNORECASE,
)

_EARLY_CAREER_DETAIL_PATTERN = re.compile(
    r"\b(?:"
    r"entry[\s\-]+level|"
    r"early[\s\-]+career|"
    r"freshers?|"
    r"(?:fresh|recent|new)\s+grad(?:uate)?s?|"
    r"graduate\s+(?:role|position|program(?:me)?|scheme|opportunit(?:y|ies)|trainee|developer|engineer|analyst|intake|hire)s?|"
    r"(?:for|ideal\s+for|suitable\s+for|open\s+to|aimed\s+at|welcom(?:e|es|ing))\s+(?:(?:recent|fresh|new)\s+)?graduates?|"
    r"(?<!supervise\s)(?<!manage\s)(?<!mentor\s)trainee|"
    r"(?:seniority|experience|job)\s*level\s*[:\-]\s*(?:entry[\s\-]*level|junior|associate|graduate|trainee)|"
    r"(?:junior|associate)\s+(?:role|position|level|engineer|developer|analyst|consultant|qa|tester)"
    r")\b",
    re.IGNORECASE,
)

_SENIOR_MANAGERIAL_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(k) for k in SENIOR_MANAGERIAL_KEYWORDS) + r")\b",
    re.IGNORECASE,
)

_STRUCTURED_INTERNSHIP_PATTERN = re.compile(
    r"\b(?:employment|job)\s*type\s*[:\-]\s*(?:internship|intern)\b",
    re.IGNORECASE,
)

_STRUCTURED_SENIOR_PATTERN = re.compile(
    r"\b(?:seniority|experience)\s*level\s*[:\-]\s*(?:mid[\s\-]*senior|senior|director|executive|associate\s+director)\b",
    re.IGNORECASE,
)

_WORD_NUMBERS = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
    "twelve": "12",
    "eighteen": "18",
    "twenty-four": "24",
    "twenty four": "24",
    "thirty-six": "36",
    "thirty six": "36",
}

_WORD_NUM_PATTERN = re.compile(
    r"\b("
    + "|".join(re.escape(w) for w in sorted(_WORD_NUMBERS, key=len, reverse=True))
    + r")(?=\s*(?:-|to\s+\w+|\+?\s*(?:years?|yrs?|months?|mos?)\b))",
    re.IGNORECASE,
)

_NO_EXPERIENCE_PATTERN = re.compile(
    r"\b(?:no|zero|0)\s+(?:prior\s+|relevant\s+|work\s+|industry\s+)?experience(?:\s+required|\s+needed)?\b",
    re.IGNORECASE,
)

_PREFIX_EXPR = (
    r"(?:no\s+more\s+than|not\s+more\s+than|more\s+than|greater\s+than|"
    r"over|above|under|less\s+than|up\s+to|at\s+least|"
    r"minimum(?:\s+of)?|min\.?|maximum(?:\s+of)?|max\.?|[<>]=?)"
)

_EXPERIENCE_TAIL_CONTEXT_RE = re.compile(
    rf"(?P<prefix>{_PREFIX_EXPR}\s*)?"
    r"(?P<low>\d+(?:\.\d+)?)\s*(?:(?:-|to)\s*(?P<high>\d+(?:\.\d+)?))?\s*"
    r"(?P<plus>\+)?\s*(?P<unit>years?|yrs?|months?|mos?)"
    r"(?:\s*'|\s+of)?(?:\s+[a-z0-9/+.-]+){0,4}\s+(?:experience|exp)\b",
    re.IGNORECASE,
)

_EXPERIENCE_LEAD_CONTEXT_RE = re.compile(
    r"(?:\b(?:experience(?:\s+required|\s+needed|\s+level)?|requires?|requiring)\s*(?:[:\-]|of|is)?\s*)"
    rf"(?P<prefix>{_PREFIX_EXPR}\s*)?"
    r"(?P<low>\d+(?:\.\d+)?)\s*(?:(?:-|to)\s*(?P<high>\d+(?:\.\d+)?))?\s*"
    r"(?P<plus>\+)?\s*(?P<unit>years?|yrs?|months?|mos?)\b",
    re.IGNORECASE,
)

_NON_EXPERIENCE_FOLLOW_RE = re.compile(
    r"^\s*(?:ago|old|in\s+business|of\s+(?:age|business|history|heritage|excellence|innovation|"
    r"industry|company|leadership|delivering|service|combined)|"
    r"contract|warranty|term|lease|guarantee|bachelor'?s?|master'?s?|degree|diploma|academic|university)\b",
    re.IGNORECASE,
)

_NON_EXPERIENCE_PRECEDE_RE = re.compile(
    r"\b(?:bachelor'?s?|master'?s?|undergraduate|honou?rs?|degree|diploma)\s*(?:\(|of|:|\-)?\s*$",
    re.IGNORECASE,
)

_STANDALONE_EXPERIENCE_RE = re.compile(
    rf"(?:(?P<prefix>{_PREFIX_EXPR})\s*)?"
    r"(?P<low>\d+(?:\.\d+)?)\s*(?:(?:-|to)\s*(?P<high>\d+(?:\.\d+)?))?\s*"
    r"(?P<plus>\+)?\s*(?P<unit>years?|yrs?|months?|mos?)\b",
    re.IGNORECASE,
)


def _normalize_experience_text(text: str) -> str:
    normalized = re.sub(r"[\u2012\u2013\u2014\u2015\u2212]", "-", text)
    # Two passes handle ranges like "zero to two years" -> "0 to 2 years"
    for _ in range(2):
        normalized = _WORD_NUM_PATTERN.sub(
            lambda m: _WORD_NUMBERS[m.group(1).lower()],
            normalized,
        )
    return normalized


def _classify_experience_span(
    prefix: Optional[str],
    low_str: str,
    high_str: Optional[str],
    plus: Optional[str],
    unit: str,
) -> Optional[bool]:
    scale = 12.0 if unit.lower().startswith("mo") else 1.0
    low = float(low_str) / scale
    high = float(high_str) / scale if high_str is not None else None
    norm_prefix = re.sub(r"\s+", " ", (prefix or "").strip().lower())

    if norm_prefix in {"no more than", "not more than", "up to", "maximum", "maximum of", "max", "max.", "<="}:
        upper = high if high is not None else low
        return upper <= 2.0

    if norm_prefix in {"under", "less than", "<"}:
        upper = high if high is not None else low
        if upper <= 2.0:
            return True
        if upper > 3.0:
            return False
        return None

    if norm_prefix in {"more than", "greater than", "over", "above", ">"}:
        target = high if high is not None else low
        return False if target >= 2.0 else True

    if high is not None:
        return high <= 2.0

    if plus == "+":
        return False if low >= 2.0 else True

    return low <= 2.0


def assess_experience_eligibility(text: str) -> Optional[bool]:
    """
    Evaluate stated experience requirements in text against the 2-year maximum threshold.

    Returns:
        False: a requirement above two years is stated (takes precedence over any other signal).
        True: at least one requirement of at most two years is stated and none exceeds two years.
        None: no experience requirement could be identified.
    """
    if not text or not isinstance(text, str):
        return None

    normalized = _normalize_experience_text(text)
    has_within_two = bool(_NO_EXPERIENCE_PATTERN.search(normalized))
    has_over_two = False

    def _consume_match(match: re.Match) -> None:
        nonlocal has_within_two, has_over_two
        verdict = _classify_experience_span(
            match.group("prefix"),
            match.group("low"),
            match.group("high"),
            match.group("plus"),
            match.group("unit"),
        )
        if verdict is False:
            has_over_two = True
        elif verdict is True:
            has_within_two = True

    matched_spans = []
    for pattern in (_EXPERIENCE_TAIL_CONTEXT_RE, _EXPERIENCE_LEAD_CONTEXT_RE):
        for m in pattern.finditer(normalized):
            matched_spans.append((m.start(), m.end()))
            _consume_match(m)

    # Check standalone range/qualified year expressions (e.g., "0-2 years", "3+ years", "more than 2 years")
    # unless followed by non-experience nouns such as "ago" or "in business".
    for m in _STANDALONE_EXPERIENCE_RE.finditer(normalized):
        if any(start <= m.start() and m.end() <= end for start, end in matched_spans):
            continue
        has_qualifier = bool(m.group("prefix") or m.group("high") or m.group("plus"))
        is_short_standalone = len(normalized.strip()) <= 30
        if not has_qualifier and not is_short_standalone:
            continue
        trailing = normalized[m.end():m.end() + 40]
        preceding = normalized[max(0, m.start() - 35):m.start()]
        if _NON_EXPERIENCE_FOLLOW_RE.search(trailing) or _NON_EXPERIENCE_PRECEDE_RE.search(preceding):
            continue
        _consume_match(m)

    if has_over_two:
        return False
    if has_within_two:
        return True
    return None


def matches_internship(job_title: str) -> bool:
    """
    Check if a job title contains internship-related keywords.
    Uses word-boundary matching to avoid false positives like 'internal', 'international'.
    """
    if not job_title:
        return False
    return bool(_INTERN_PATTERN.search(job_title))


def matches_role(job_title: str) -> bool:
    """
    Check if a job title matches any of the target tech/DS roles.
    Uses word-boundary matching for single-word keywords, substring for phrases.
    """
    if not job_title:
        return False

    # 1. Fast check single-word roles via precompiled regex
    if _SINGLE_WORD_ROLE_PATTERN.search(job_title):
        return True

    # 2. Check multi-word phrases via substring search
    title_lower = job_title.lower()
    return any(phrase in title_lower for phrase in _MULTI_WORD_ROLES)


def matches_role_in_details(details: str) -> bool:
    """
    Check if free-form posting details match a target tech/DS role while excluding
    ambiguous English stop-words such as 'it'.
    """
    if not details or not isinstance(details, str):
        return False
    if _DETAIL_SINGLE_WORD_ROLE_PATTERN.search(details):
        return True
    details_lower = details.lower()
    return any(phrase in details_lower for phrase in _DETAIL_MULTI_WORD_ROLES)


def matches_senior_or_managerial(job_title: str) -> bool:
    """Check if a job title explicitly indicates a senior or managerial role."""
    if not job_title:
        return False
    return bool(_SENIOR_MANAGERIAL_PATTERN.search(job_title))


def is_dual_level_title(job_title: str) -> bool:
    """Return True when a title mixes a senior/managerial label with a non-senior target role segment."""
    if not job_title or not matches_senior_or_managerial(job_title):
        return False
    if "/" not in job_title and "|" not in job_title:
        return False
    segments = [seg.strip() for seg in re.split(r"[/|]", job_title) if seg.strip()]
    if len(segments) < 2:
        return False
    return any(
        not matches_senior_or_managerial(seg) and matches_role(seg)
        for seg in segments
    )


def matches_early_career(job_title: str, details: str = "") -> bool:
    """Check if title or listing details explicitly indicate an early-career role."""
    if job_title and _EARLY_CAREER_TITLE_PATTERN.search(job_title):
        return True
    if details and _EARLY_CAREER_DETAIL_PATTERN.search(details):
        return True
    return False


def is_early_career_candidate(job_title: str, strict: bool = STRICT_ROLE_MATCH) -> bool:
    """Check whether a non-internship title is role-eligible for entry-level evaluation."""
    if not job_title or not isinstance(job_title, str) or not job_title.strip():
        return False
    if matches_internship(job_title):
        return False
    if matches_senior_or_managerial(job_title) and not is_dual_level_title(job_title):
        return False
    if strict and not matches_role(job_title):
        return False
    return True


def is_entry_level_job(
    job_title: str,
    details: str = "",
    strict: bool = STRICT_ROLE_MATCH,
) -> bool:
    """Determine if a non-internship job qualifies as an early-career / entry-level role."""
    if not is_early_career_candidate(job_title, strict=strict):
        return False
    if details and (
        _STRUCTURED_INTERNSHIP_PATTERN.search(details)
        or _STRUCTURED_SENIOR_PATTERN.search(details)
    ):
        return False

    combined_text = f"{job_title}\n{details}" if details else job_title
    experience_verdict = assess_experience_eligibility(combined_text)
    if experience_verdict is False:
        return False
    if experience_verdict is True:
        return True
    return matches_early_career(job_title, details)


def is_relevant_job(
    job_title: str,
    strict: bool = STRICT_ROLE_MATCH,
    mode: str = "internship",
    details: str = "",
) -> bool:
    """
    Determine if a job posting is relevant.

    Default mode ('internship') preserves existing internship matching:
    if strict is True, must match BOTH intern keyword AND role keyword.
    Explicit mode ('entry_level') qualifies non-internship early-career roles.
    """
    if mode == "entry_level":
        return is_entry_level_job(job_title, details=details, strict=strict)
    if mode != "internship":
        raise ValueError(f"Unsupported matcher mode: {mode!r}")

    if not matches_internship(job_title):
        return False
    if strict:
        return matches_role(job_title) or (bool(details) and matches_role_in_details(details))
    return True


def classify_job_alert_type(
    job_title: str,
    details: str = "",
    strict: bool = STRICT_ROLE_MATCH,
) -> Optional[str]:
    """
    Classify a listing as 'internship', 'entry_level', or None.
    Existing internship matches always take precedence over entry-level classification.
    """
    if is_relevant_job(job_title, strict=strict, mode="internship", details=details):
        return ALERT_TYPE_INTERNSHIP
    if details and _STRUCTURED_INTERNSHIP_PATTERN.search(details):
        if not strict or matches_role(job_title) or matches_role_in_details(details):
            return ALERT_TYPE_INTERNSHIP
        return None
    if is_entry_level_job(job_title, details=details, strict=strict):
        return ALERT_TYPE_ENTRY_LEVEL
    return None
