import html
import re
from typing import Iterable, List, Optional, Tuple

from config.settings import STRICT_ROLE_MATCH
from config.keywords import (
    DETAIL_ROLE_KEYWORDS,
    DETAIL_ROLE_STOPWORDS,
    EARLY_CAREER_KEYWORDS,
    GENERIC_TITLE_ROLE_TOKENS,
    HARD_NON_TARGET_DOMAIN_KEYWORDS,
    INTERN_KEYWORDS,
    NON_TARGET_DOMAIN_KEYWORDS,
    ROLE_KEYWORDS,
    SENIOR_MANAGERIAL_KEYWORDS,
)
from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP

# Longest-first placeholder protection for technical tokens containing punctuation
_TECH_TOKEN_PROTECTIONS = (
    (re.compile(r"(?<![a-z0-9])asp\.net(?![a-z0-9])"), "xtechxaspnetx", "asp.net"),
    (re.compile(r"(?<![a-z0-9])\.net(?![a-z0-9])"), "xtechxdotnetx", ".net"),
    (re.compile(r"(?<![a-z0-9])node\.js(?![a-z0-9])"), "xtechxnodejsx", "node.js"),
    (re.compile(r"(?<![a-z0-9])next\.js(?![a-z0-9])"), "xtechxnextjsx", "next.js"),
    (re.compile(r"(?<![a-z0-9])c\+\+(?![a-z0-9+])"), "xtechxcppx", "c++"),
    (re.compile(r"(?<![a-z0-9])c#(?![a-z0-9])"), "xtechxcsharpx", "c#"),
    (re.compile(r"(?<![a-z0-9])ci\s*/\s*cd(?![a-z0-9])"), "xtechxcicdx", "ci/cd"),
)
_DELIMITER_ARTIFACT_RE = re.compile(r"[|/\\\-–—_&+\[\]()?]+")
_MULTI_WHITESPACE_RE = re.compile(r"\s+")


def normalize_match_text(text: str) -> str:
    """
    Deterministically normalize title/detail text before keyword matching:
    1. Decode HTML entities and case-fold to lowercase.
    2. Preserve technical tokens with punctuation (c++, c#, .net, node.js, next.js, asp.net, ci/cd).
    3. Replace delimiter and encoding artifacts (|, /, \\, -, –, —, _, &, +, [], (), ?) with spaces.
    4. Restore preserved technical tokens and collapse consecutive whitespace.
    """
    if not text or not isinstance(text, str):
        return ""
    normalized = html.unescape(text).lower()
    for pattern, placeholder, _ in _TECH_TOKEN_PROTECTIONS:
        normalized = pattern.sub(placeholder, normalized)
    normalized = _DELIMITER_ARTIFACT_RE.sub(" ", normalized)
    for _, placeholder, canonical in _TECH_TOKEN_PROTECTIONS:
        normalized = normalized.replace(placeholder, canonical)
    return _MULTI_WHITESPACE_RE.sub(" ", normalized).strip()


def _dedupe_normalized(terms: Iterable[str]) -> List[str]:
    seen = set()
    ordered: List[str] = []
    for raw in terms:
        norm = normalize_match_text(raw)
        if norm and norm not in seen:
            seen.add(norm)
            ordered.append(norm)
    return ordered


def _phrase_to_bounded_regex(phrase: str) -> str:
    escaped = re.escape(phrase)
    lead = (
        r"(?<!non )(?<![a-z0-9])"
        if (phrase == "it" or phrase.startswith("it "))
        else r"(?<![a-z0-9])"
    )
    trail = r"(?![a-z0-9+])" if phrase.endswith("+") else r"(?![a-z0-9])"
    if phrase.endswith(" develop"):
        return rf"{lead}{escaped}(?:er|ers|ment|ing)?{trail}"
    if phrase.endswith(" admin"):
        return rf"{lead}{escaped}(?:istrator|istrators|istration|s)?{trail}"
    return rf"{lead}{escaped}{trail}"


# Precompile internship keywords with strict token boundaries on normalized text
_NORMALIZED_INTERN_KEYWORDS = _dedupe_normalized(INTERN_KEYWORDS)
_INTERN_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:" + "|".join(re.escape(k) for k in _NORMALIZED_INTERN_KEYWORDS) + r")(?![a-z0-9])",
    re.IGNORECASE,
)

# Separate normalized single-word and multi-word role keywords
_NORMALIZED_ROLE_KEYWORDS = _dedupe_normalized(ROLE_KEYWORDS)
_SINGLE_WORD_ROLES = [k for k in _NORMALIZED_ROLE_KEYWORDS if len(k.split()) == 1]
_MULTI_WORD_ROLES = [k for k in _NORMALIZED_ROLE_KEYWORDS if len(k.split()) > 1]

# Precompile single-word role pattern with strict non-alphanumeric boundaries; guard 'it' against 'non it'
_SINGLE_WORD_ROLE_PARTS = [_phrase_to_bounded_regex(k) for k in _SINGLE_WORD_ROLES]
_SINGLE_WORD_ROLE_PATTERN = re.compile(
    "|".join(_SINGLE_WORD_ROLE_PARTS),
    re.IGNORECASE,
)

_MULTI_WORD_ROLE_PATTERNS = [
    (phrase, re.compile(_phrase_to_bounded_regex(phrase), re.IGNORECASE))
    for phrase in _MULTI_WORD_ROLES
]

# Core specific role terms capable of overriding soft business department words
_NORMALIZED_GENERIC_ROLE_TOKENS = frozenset(_dedupe_normalized(GENERIC_TITLE_ROLE_TOKENS))
_CORE_SINGLE_WORD_ROLES = [
    k for k in _SINGLE_WORD_ROLES if k not in _NORMALIZED_GENERIC_ROLE_TOKENS
]
_CORE_MULTI_WORD_PATTERNS = [
    (phrase, re.compile(_phrase_to_bounded_regex(phrase), re.IGNORECASE))
    for phrase in _MULTI_WORD_ROLES
    if phrase not in _NORMALIZED_GENERIC_ROLE_TOKENS
]
_CORE_SINGLE_WORD_PATTERN = re.compile(
    "|".join(_phrase_to_bounded_regex(k) for k in _CORE_SINGLE_WORD_ROLES),
    re.IGNORECASE,
)

# High-precision detail role patterns for vague-title internship descriptions
_NORMALIZED_DETAIL_STOPWORDS = frozenset(_dedupe_normalized(DETAIL_ROLE_STOPWORDS))
_NORMALIZED_DETAIL_ROLES = [
    k for k in _dedupe_normalized(DETAIL_ROLE_KEYWORDS) if k not in _NORMALIZED_DETAIL_STOPWORDS
]
_DETAIL_SINGLE_WORD_ROLES = [k for k in _NORMALIZED_DETAIL_ROLES if len(k.split()) == 1]
_DETAIL_MULTI_WORD_ROLES = [k for k in _NORMALIZED_DETAIL_ROLES if len(k.split()) > 1]
_DETAIL_SINGLE_WORD_ROLE_PATTERN = (
    re.compile(
        "|".join(_phrase_to_bounded_regex(k) for k in _DETAIL_SINGLE_WORD_ROLES),
        re.IGNORECASE,
    )
    if _DETAIL_SINGLE_WORD_ROLES
    else None
)
_DETAIL_MULTI_WORD_PATTERNS = [
    (phrase, re.compile(_phrase_to_bounded_regex(phrase), re.IGNORECASE))
    for phrase in _DETAIL_MULTI_WORD_ROLES
]

# Non-target domain patterns (compiled on normalized forms)
_NORMALIZED_HARD_NON_TARGET = _dedupe_normalized(HARD_NON_TARGET_DOMAIN_KEYWORDS)
_HARD_NON_TARGET_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:"
    + "|".join(re.escape(k) for k in sorted(_NORMALIZED_HARD_NON_TARGET, key=len, reverse=True))
    + r")(?![a-z0-9])",
    re.IGNORECASE,
)
_HARD_NON_TARGET_SET = frozenset(_NORMALIZED_HARD_NON_TARGET)
_SOFT_NON_TARGET_KEYWORDS = [
    k for k in _dedupe_normalized(NON_TARGET_DOMAIN_KEYWORDS) if k not in _HARD_NON_TARGET_SET
]
_SOFT_NON_TARGET_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:"
    + "|".join(re.escape(k) for k in sorted(_SOFT_NON_TARGET_KEYWORDS, key=len, reverse=True))
    + r")(?![a-z0-9])",
    re.IGNORECASE,
)
# Standalone non-technical 'operations' in normalized title (excludes IT/Security/Cloud/Dev/etc. Operations)
_NON_TECH_OPERATIONS_RE = re.compile(
    r"(?<!\bit\s)(?<!\bsecurity\s)(?<!\bcloud\s)(?<!\bdev\s)(?<!\bml\s)(?<!\bai\s)"
    r"(?<!\bdata\s)(?<!\bnetwork\s)(?<!\bsystem\s)(?<!\bsystems\s)(?<!\bplatform\s)"
    r"(?<!\binfrastructure\s)(?<!\btech\s)(?<!\btechnical\s)(?<!\bcyber\s)(?<!\bsoc\s)(?<!\bnoc\s)"
    r"\boperations\b(?!\s+(?:and\s+)?it\b)",
    re.IGNORECASE,
)

_STRUCTURED_NON_TARGET_DEPT_RE = re.compile(
    r"\bdepartment\s*[:\-]\s*(?:sales|marketing|hr|human\s+resources|finance|accounting|legal|logistics|procurement|sourcing|apparel|retail)\b",
    re.IGNORECASE,
)

_NORMALIZED_EARLY_CAREER_KEYWORDS = _dedupe_normalized(EARLY_CAREER_KEYWORDS)
_EARLY_CAREER_TITLE_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:"
    + "|".join(re.escape(k) for k in sorted(_NORMALIZED_EARLY_CAREER_KEYWORDS, key=len, reverse=True))
    + r")(?![a-z0-9])",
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

_NORMALIZED_SENIOR_KEYWORDS = _dedupe_normalized(SENIOR_MANAGERIAL_KEYWORDS)
_SENIOR_MANAGERIAL_PATTERN = re.compile(
    r"(?<![a-z0-9])(?:"
    + "|".join(re.escape(k) for k in sorted(_NORMALIZED_SENIOR_KEYWORDS, key=len, reverse=True))
    + r")(?![a-z0-9])",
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
    Uses normalized text and word-boundary matching to avoid false positives like 'internal', 'international'.
    """
    normalized = normalize_match_text(job_title)
    if not normalized:
        return False
    return bool(_INTERN_PATTERN.search(normalized))


def _has_core_title_role(job_title: str) -> bool:
    """True when a title explicitly names a specific target technical role (beyond bare 'IT' or 'Software')."""
    normalized = normalize_match_text(job_title)
    if not normalized:
        return False
    if _CORE_SINGLE_WORD_PATTERN.search(normalized):
        return True
    return any(pattern.search(normalized) for _, pattern in _CORE_MULTI_WORD_PATTERNS)


def matches_non_target_domain(job_title: str) -> bool:
    """
    Return True when a job title explicitly belongs to an out-of-scope department/profession
    (e.g., HR, Finance, Accounting, Marketing, Sales, Business Development, Graphic Design,
    Sourcing, Health & Safety, Apparel/Manufacturing, Clinical Coding, Non-IT, Hospitality,
    Branding, Interior Drafting) without a core target technical role overriding a soft department label.
    """
    normalized = normalize_match_text(job_title)
    if not normalized:
        return False
    if _HARD_NON_TARGET_PATTERN.search(normalized):
        return True
    has_soft_non_target = bool(
        _SOFT_NON_TARGET_PATTERN.search(normalized)
        or _NON_TECH_OPERATIONS_RE.search(normalized)
    )
    if not has_soft_non_target:
        return False
    return not _has_core_title_role(normalized)


def find_matching_role(job_title: str) -> Optional[str]:
    """Return the matched target role keyword/phrase in a job title, or None."""
    normalized = normalize_match_text(job_title)
    if not normalized:
        return None
    if matches_non_target_domain(normalized):
        return None

    for phrase, pattern in _MULTI_WORD_ROLE_PATTERNS:
        if pattern.search(normalized):
            return phrase

    m = _SINGLE_WORD_ROLE_PATTERN.search(normalized)
    if m:
        return m.group(0).lower()
    return None


def matches_role(job_title: str) -> bool:
    """
    Check if a job title matches any of the target tech/DS roles and does not belong
    to an explicitly excluded non-target domain.
    """
    return find_matching_role(job_title) is not None


def find_matching_role_in_details(details: str) -> Optional[str]:
    """
    Return the matched high-precision target role term from free-form posting details,
    excluding boilerplate/generic words (e.g., 'it', 'software', 'analytics', 'digital transformation').
    """
    normalized = normalize_match_text(details)
    if not normalized:
        return None
    for phrase, pattern in _DETAIL_MULTI_WORD_PATTERNS:
        if pattern.search(normalized):
            return phrase
    if _DETAIL_SINGLE_WORD_ROLE_PATTERN is not None:
        m = _DETAIL_SINGLE_WORD_ROLE_PATTERN.search(normalized)
        if m:
            return m.group(0).lower()
    return None


def matches_role_in_details(details: str) -> bool:
    """
    Check if free-form posting details match an unambiguous target technical/data role
    from DETAIL_ROLE_KEYWORDS.
    """
    return find_matching_role_in_details(details) is not None


def matches_senior_or_managerial(job_title: str) -> bool:
    """Check if a job title explicitly indicates a senior or managerial role."""
    normalized = normalize_match_text(job_title)
    if not normalized:
        return False
    return bool(_SENIOR_MANAGERIAL_PATTERN.search(normalized))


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
    normalized_title = normalize_match_text(job_title)
    if normalized_title and _EARLY_CAREER_TITLE_PATTERN.search(normalized_title):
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
    if matches_non_target_domain(job_title):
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
        or _STRUCTURED_NON_TARGET_DEPT_RE.search(details)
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

    Default mode ('internship'): must match internship keyword, must not belong to an
    excluded non-target domain, and if strict is True must match a target role in title
    or (for vague/generic internship titles) an unambiguous role term in details.
    Explicit mode ('entry_level') qualifies non-internship early-career roles.
    """
    if mode == "entry_level":
        return is_entry_level_job(job_title, details=details, strict=strict)
    if mode != "internship":
        raise ValueError(f"Unsupported matcher mode: {mode!r}")

    if not matches_internship(job_title):
        return False
    if matches_non_target_domain(job_title):
        return False
    if details and _STRUCTURED_NON_TARGET_DEPT_RE.search(details) and not matches_role(job_title):
        return False
    if strict:
        return matches_role(job_title) or (bool(details) and matches_role_in_details(details))
    return True


def classify_job_with_basis(
    job_title: str,
    details: str = "",
    strict: bool = STRICT_ROLE_MATCH,
) -> Tuple[Optional[str], str]:
    """
    Classify a listing into (alert_type, match_basis), or (None, '') when excluded.
    Internship matches always take precedence over entry-level classification.
    """
    if not job_title or not isinstance(job_title, str) or not job_title.strip():
        return None, ""
    if matches_non_target_domain(job_title):
        return None, ""

    if matches_internship(job_title):
        if details and _STRUCTURED_NON_TARGET_DEPT_RE.search(details) and not matches_role(job_title):
            return None, ""
        if not strict:
            return ALERT_TYPE_INTERNSHIP, "internship:unrestricted"
        title_kw = find_matching_role(job_title)
        if title_kw:
            return ALERT_TYPE_INTERNSHIP, f"title_role:{title_kw}"
        if details:
            detail_kw = find_matching_role_in_details(details)
            if detail_kw:
                return ALERT_TYPE_INTERNSHIP, f"detail_role:{detail_kw}"
        return None, ""

    if details and _STRUCTURED_INTERNSHIP_PATTERN.search(details):
        if _STRUCTURED_NON_TARGET_DEPT_RE.search(details) and not matches_role(job_title):
            return None, ""
        if not strict:
            return ALERT_TYPE_INTERNSHIP, "structured_internship:unrestricted"
        title_kw = find_matching_role(job_title)
        if title_kw:
            return ALERT_TYPE_INTERNSHIP, f"title_role:{title_kw}"
        detail_kw = find_matching_role_in_details(details)
        if detail_kw:
            return ALERT_TYPE_INTERNSHIP, f"detail_role:{detail_kw}"
        return None, ""

    if is_entry_level_job(job_title, details=details, strict=strict):
        title_kw = find_matching_role(job_title) or "role"
        combined_text = f"{job_title}\n{details}" if details else job_title
        signal = (
            "<=2yr_exp"
            if assess_experience_eligibility(combined_text) is True
            else "early_career_signal"
        )
        return ALERT_TYPE_ENTRY_LEVEL, f"entry_level:{title_kw}:{signal}"

    return None, ""


def classify_job_alert_type(
    job_title: str,
    details: str = "",
    strict: bool = STRICT_ROLE_MATCH,
) -> Optional[str]:
    """
    Classify a listing as 'internship', 'entry_level', or None.
    Existing internship matches always take precedence over entry-level classification.
    """
    alert_type, _ = classify_job_with_basis(job_title, details=details, strict=strict)
    return alert_type
