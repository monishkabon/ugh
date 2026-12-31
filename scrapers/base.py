from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import ipaddress
import json
import logging
import os
import random
import re
import time
import urllib.parse
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from bs4 import BeautifulSoup
from curl_cffi.const import CurlIpResolve, CurlOpt

from config.settings import DEFAULT_HEADERS, DEFAULT_MAX_DETAIL_FETCHES as SETTINGS_MAX_DETAIL_FETCHES
from models.job import ALERT_TYPE_ENTRY_LEVEL, Job
from scrapers import http_client
from utils.logging_config import redact_text
from utils.matcher import (
    classify_job_alert_type,
    classify_job_with_basis,
    is_early_career_candidate,
    is_relevant_job,
    matches_early_career,
    matches_internship,
    matches_non_target_domain,
    matches_role,
    matches_senior_or_managerial,
)
from utils.text import clean_text

logger = logging.getLogger(__name__)

STATUS_OK = "ok"
STATUS_EMPTY_CONFIRMED = "empty_confirmed"
STATUS_SKIPPED = "skipped"
STATUS_RATE_LIMITED = "rate_limited"
STATUS_BLOCKED = "blocked"
STATUS_LAYOUT_MISMATCH = "layout_mismatch"
STATUS_API_ERROR = "api_error"
STATUS_NETWORK_ERROR = "network_error"
STATUS_PARSE_ERROR = "parse_error"

DEGRADED_STATUSES = frozenset({
    STATUS_RATE_LIMITED,
    STATUS_BLOCKED,
    STATUS_LAYOUT_MISMATCH,
    STATUS_API_ERROR,
    STATUS_NETWORK_ERROR,
    STATUS_PARSE_ERROR,
})

IPV4_CURL_OPTIONS: Dict[Any, int] = {CurlOpt.IPRESOLVE: int(CurlIpResolve.V4)}

HTTP_403_BODY_PREVIEW_LIMIT = 300
ERROR_BODY_PREVIEW_FULL_LIMIT = 300
ERROR_BODY_PREVIEW_COMPACT_LIMIT = 200

KEY_DIAGNOSTIC_HEADERS: Tuple[str, ...] = (
    "server",
    "cf-mitigated",
    "cf-ray",
    "retry-after",
    "content-type",
    "x-amzn-errortype",
    "x-cache",
    "via",
    "location",
    "x-relay-mode",
    "x-relay-upstream-status",
    "x-relay-error",
    "x-relay-elapsed-ms",
)

BLOCKER_CLOUDFLARE_CHALLENGE = "cloudflare_challenge"
BLOCKER_CLOUDFLARE_WAF = "cloudflare_waf"
BLOCKER_AWS_ELB_WAF = "aws_elb_waf"
BLOCKER_ORIGIN_NGINX = "origin_nginx"
BLOCKER_RATE_LIMIT = "rate_limit"
BLOCKER_HTTP_4XX = "http_4xx"
BLOCKER_HTTP_5XX = "http_5xx"
BLOCKER_CONNECT_TIMEOUT = "connect_timeout"
BLOCKER_READ_TIMEOUT = "read_timeout"
BLOCKER_DNS_ERROR = "dns_error"
BLOCKER_TLS_ERROR = "tls_error"
BLOCKER_CONNECTION_ERROR = "connection_error"
BLOCKER_OTHER = "other"
BLOCKER_RELAY_AUTH_ERROR = http_client.BLOCKER_RELAY_AUTH_ERROR
BLOCKER_RELAY_TARGET_REJECTED = http_client.BLOCKER_RELAY_TARGET_REJECTED
BLOCKER_RELAY_UPSTREAM_TIMEOUT = http_client.BLOCKER_RELAY_UPSTREAM_TIMEOUT
BLOCKER_RELAY_UNREACHABLE = http_client.BLOCKER_RELAY_UNREACHABLE
BLOCKER_PROXY_AUTH_ERROR = http_client.BLOCKER_PROXY_AUTH_ERROR
BLOCKER_PROXY_CONNECT_ERROR = http_client.BLOCKER_PROXY_CONNECT_ERROR
BLOCKER_PROXY_TIMEOUT = http_client.BLOCKER_PROXY_TIMEOUT

EGRESS_BLOCKER_CLASSES = frozenset({
    BLOCKER_RELAY_AUTH_ERROR,
    BLOCKER_RELAY_TARGET_REJECTED,
    BLOCKER_RELAY_UPSTREAM_TIMEOUT,
    BLOCKER_RELAY_UNREACHABLE,
    BLOCKER_PROXY_AUTH_ERROR,
    BLOCKER_PROXY_CONNECT_ERROR,
    BLOCKER_PROXY_TIMEOUT,
})

ALL_BLOCKER_CLASSES = frozenset({
    BLOCKER_CLOUDFLARE_CHALLENGE,
    BLOCKER_CLOUDFLARE_WAF,
    BLOCKER_AWS_ELB_WAF,
    BLOCKER_ORIGIN_NGINX,
    BLOCKER_RATE_LIMIT,
    BLOCKER_HTTP_4XX,
    BLOCKER_HTTP_5XX,
    BLOCKER_CONNECT_TIMEOUT,
    BLOCKER_READ_TIMEOUT,
    BLOCKER_DNS_ERROR,
    BLOCKER_TLS_ERROR,
    BLOCKER_CONNECTION_ERROR,
    BLOCKER_OTHER,
}) | EGRESS_BLOCKER_CLASSES

_CLOUDFLARE_CHALLENGE_MARKERS: Tuple[str, ...] = (
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "challenge-platform",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "verify you are human",
    "managed challenge",
)

_LIBCURL_HELP_URL_RE = re.compile(
    r"\s*\(?\s*See\s+https?://curl\.se/libcurl/c/libcurl-errors\.html[^\r\n)]*\)?",
    re.IGNORECASE,
)
_MINIMAL_HTTP_ERROR_RE = re.compile(
    r"^(?:HTTP\s+Error\s+\d{3}|HTTP\s+\d{3}|\d{3}\s+(?:Client|Server)\s+Error|\d{3})\s*:?\s*$",
    re.IGNORECASE,
)
_HTML_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style|noscript)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")

RUNNER_EGRESS_ENV_VARS: Tuple[Tuple[str, str], ...] = (
    ("ip", "RUNNER_EGRESS_IP"),
    ("country", "RUNNER_EGRESS_COUNTRY"),
    ("region", "RUNNER_EGRESS_REGION"),
    ("city", "RUNNER_EGRESS_CITY"),
    ("org", "RUNNER_EGRESS_ORG"),
)

SENSITIVE_HEADER_NAMES = frozenset({
    "authorization",
    "proxy-authorization",
    "proxy-authenticate",
    "cookie",
    "set-cookie",
    "x-api-key",
    "api-key",
    "x-relay-key",
    "x-auth-token",
    "x-access-token",
    "x-csrf-token",
    "x-xsrf-token",
})

SENSITIVE_HEADER_SUBSTRINGS: Tuple[str, ...] = (
    "authorization",
    "cookie",
    "token",
    "secret",
    "password",
    "apikey",
    "api-key",
    "credential",
)

SENSITIVE_QUERY_KEYS = frozenset({
    "key",
    "pass",
    "pwd",
    "sig",
    "auth",
    "token",
    "secret",
    "password",
    "cookie",
    "session",
    "email",
    "signature",
    "apikey",
    "api_key",
    "api-key",
    "access_token",
    "refresh_token",
    "client_secret",
    "credential",
    "credentials",
})

SENSITIVE_QUERY_SUBSTRINGS: Tuple[str, ...] = (
    "token",
    "secret",
    "password",
    "passwd",
    "apikey",
    "api_key",
    "api-key",
    "auth",
    "cookie",
    "session",
    "signature",
    "credential",
    "email",
)

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def _sanitize_inline_text(value: Any) -> str:
    """Convert value to single-line text with non-printable control chars escaped."""
    text = str(value)
    escaped = _CONTROL_CHAR_RE.sub(lambda m: f"\\x{ord(m.group(0)):02x}", text)
    return " ".join(escaped.split())


def _is_sensitive_header(name: str) -> bool:
    lower = name.strip().lower()
    return lower in SENSITIVE_HEADER_NAMES or any(
        part in lower for part in SENSITIVE_HEADER_SUBSTRINGS
    )


def _is_sensitive_query_key(name: str) -> bool:
    lower = name.strip().lower()
    return (
        lower in SENSITIVE_QUERY_KEYS
        or lower.endswith("_key")
        or lower.endswith("-key")
        or any(part in lower for part in SENSITIVE_QUERY_SUBSTRINGS)
    )


def _sanitize_url_for_log(url: Any) -> str:
    """Strip userinfo and redact sensitive query parameter values and secrets in a URL."""
    if not isinstance(url, str) or not url.strip():
        return "unknown"
    raw = _sanitize_inline_text(url)
    try:
        parsed = urllib.parse.urlsplit(raw)
        netloc = parsed.netloc
        if "@" in netloc:
            _, host_part = netloc.rsplit("@", 1)
            netloc = f"[REDACTED]@{host_part}"
        query = parsed.query
        if query:
            pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
            rebuilt_parts: List[str] = []
            for k, v in pairs:
                enc_k = urllib.parse.quote_plus(k)
                if _is_sensitive_query_key(k):
                    rebuilt_parts.append(f"{enc_k}=[REDACTED]")
                else:
                    rebuilt_parts.append(f"{enc_k}={urllib.parse.quote_plus(v)}")
            query = "&".join(rebuilt_parts)
        rebuilt = urllib.parse.urlunsplit(
            (parsed.scheme, netloc, parsed.path, query, parsed.fragment)
        )
        return redact_text(rebuilt)
    except Exception:
        return redact_text(raw)


def _iter_header_pairs(headers: Any) -> Optional[List[Tuple[Any, Any]]]:
    """Safely extract (key, value) pairs from a response headers object."""
    if headers is None:
        return []
    try:
        if isinstance(headers, dict):
            return list(headers.items())
        if isinstance(headers, (list, tuple)):
            pairs: List[Tuple[Any, Any]] = []
            for entry in headers:
                if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                    return None
                pairs.append((entry[0], entry[1]))
            return pairs
        items_fn = getattr(headers, "items", None)
        if callable(items_fn):
            raw_items = list(items_fn())
            pairs = []
            for entry in raw_items:
                if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                    return None
                pairs.append((entry[0], entry[1]))
            return pairs
    except Exception:
        return None
    return None


def _extract_server_header(headers: Any) -> str:
    """Extract normalized Server header value case-insensitively, defaulting to 'missing'."""
    pairs = _iter_header_pairs(headers)
    if not pairs:
        return "missing"
    for key, val in pairs:
        try:
            if str(key).strip().lower() == "server":
                if val is None:
                    return "missing"
                cleaned = redact_text(_sanitize_inline_text(val))
                return cleaned if cleaned else "missing"
        except Exception:
            continue
    return "missing"


def classify_403_server(server_header: Any) -> str:
    """Classify an HTTP 403 Server header into aws_elb_waf, origin_nginx, or other."""
    if not isinstance(server_header, str):
        return "other"
    lower = server_header.strip().lower()
    if not lower or lower == "missing":
        return "other"
    if "awselb" in lower:
        return "aws_elb_waf"
    if "nginx" in lower:
        return "origin_nginx"
    return "other"


def _serialize_headers_for_log(headers: Any) -> str:
    """Serialize response headers as JSON with sensitive values and secrets redacted."""
    pairs = _iter_header_pairs(headers)
    if pairs is None:
        return "<unreadable>"
    sanitized: Dict[str, Any] = {}
    for key, val in pairs:
        try:
            key_str = _sanitize_inline_text(key) or "<empty>"
            if _is_sensitive_header(key_str):
                val_str = "[REDACTED]"
            else:
                val_str = redact_text(_sanitize_inline_text("" if val is None else val))
            if key_str in sanitized:
                existing = sanitized[key_str]
                if isinstance(existing, list):
                    existing.append(val_str)
                else:
                    sanitized[key_str] = [existing, val_str]
            else:
                sanitized[key_str] = val_str
        except Exception:
            continue
    return json.dumps(sanitized, ensure_ascii=True)


def _decode_response_body(response: Any) -> str:
    """Safely decode response body text or bytes without leaking mocks or raising."""
    if response is None:
        return ""
    decoded: Optional[str] = None
    try:
        raw_text = getattr(response, "text", None)
        if isinstance(raw_text, str):
            decoded = raw_text
    except Exception:
        decoded = None

    if decoded is None:
        try:
            raw_content = getattr(response, "content", None)
            if isinstance(raw_content, (bytes, bytearray)):
                decoded = bytes(raw_content).decode("utf-8", errors="replace")
            elif isinstance(raw_content, str):
                decoded = raw_content
            else:
                decoded = ""
        except Exception:
            decoded = ""
    return decoded or ""


def _extract_body_preview(
    response: Any,
    max_chars: int = HTTP_403_BODY_PREVIEW_LIMIT,
) -> Tuple[str, int, bool]:
    """Safely extract, normalize, redact, and bound a response body preview."""
    decoded = _decode_response_body(response)
    normalized = redact_text(_sanitize_inline_text(decoded))
    body_len = len(normalized)
    if body_len == 0:
        return "<empty>", 0, False

    limit = max(0, int(max_chars))
    truncated = body_len > limit
    return normalized[:limit], body_len, truncated


def _strip_html_to_text(raw: str) -> str:
    """Strip scripts, styles, and HTML markup to plain single-line text safely."""
    if not raw:
        return ""
    if "<" not in raw or ">" not in raw:
        return raw
    try:
        soup = BeautifulSoup(raw, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        return soup.get_text(" ", strip=True)
    except Exception:
        no_scripts = _HTML_SCRIPT_STYLE_RE.sub(" ", raw)
        return _HTML_TAG_RE.sub(" ", no_scripts)


def _extract_clean_body_preview(
    response: Any,
    max_chars: int = ERROR_BODY_PREVIEW_FULL_LIMIT,
) -> Tuple[str, int, bool]:
    """Decode, strip HTML/scripts, collapse whitespace, redact secrets, and bound preview."""
    decoded = _decode_response_body(response)
    if not decoded:
        return "", 0, False
    stripped = _strip_html_to_text(decoded)
    normalized = redact_text(_sanitize_inline_text(stripped))
    body_len = len(normalized)
    if body_len == 0:
        return "", 0, False
    limit = max(0, int(max_chars))
    return normalized[:limit], body_len, body_len > limit


def mask_ip_address(ip: Any) -> str:
    """Mask host portion of IPv4 (last octet -> x) or IPv6 (trailing groups -> ::xxxx)."""
    if not isinstance(ip, str):
        return "unknown"
    cleaned = ip.strip()
    if not cleaned or cleaned.lower() == "unknown":
        return "unknown"
    if "%" in cleaned:
        cleaned = cleaned.split("%", 1)[0].strip()
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return "unknown"
    if isinstance(addr, ipaddress.IPv4Address):
        octets = str(addr).split(".")
        return f"{octets[0]}.{octets[1]}.{octets[2]}.x"
    groups = [f"{int(g, 16):x}" for g in addr.exploded.split(":")[:3]]
    return f"{':'.join(groups)}::xxxx"


def strip_libcurl_boilerplate(text: Any) -> str:
    """Strip verbose libcurl help URLs, normalize whitespace, and redact secrets."""
    if text is None:
        return ""
    raw = str(text)
    if not raw.strip():
        return ""
    cleaned = _LIBCURL_HELP_URL_RE.sub("", raw)
    cleaned = _sanitize_inline_text(cleaned).strip()
    return redact_text(cleaned)


def _is_minimal_http_error(message: str, status: Optional[int]) -> bool:
    """Return True when an HTTP error string carries no diagnostic value beyond the status code."""
    cleaned = (message or "").strip()
    if not cleaned:
        return True
    if _MINIMAL_HTTP_ERROR_RE.match(cleaned):
        return True
    if status is not None and cleaned.lower() in (
        f"http {status}",
        f"http error {status}",
        f"http error {status}:",
        f"{status}",
    ):
        return True
    return False


def _short_endpoint(sanitized_url: str) -> str:
    """Format a sanitized URL concisely as host/path for compact reporting."""
    if not sanitized_url or sanitized_url == "unknown":
        return "unknown"
    try:
        parsed = urllib.parse.urlsplit(sanitized_url)
        host = parsed.netloc
        path = parsed.path or "/"
        if host:
            return f"{host}{path}"
    except Exception:
        pass
    return sanitized_url


def _extract_key_and_redacted_headers(
    headers: Any,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """Extract diagnostic key headers and a full redacted header map safely."""
    pairs = _iter_header_pairs(headers)
    if not pairs:
        return {}, {}

    key_headers: Dict[str, str] = {}
    redacted_headers: Dict[str, Any] = {}
    key_set = set(KEY_DIAGNOSTIC_HEADERS)

    for key, val in pairs:
        try:
            key_str = _sanitize_inline_text(key) or "<empty>"
            lower = key_str.lower()
            if _is_sensitive_header(key_str):
                val_str = "[REDACTED]"
            elif lower == "location" and isinstance(val, str) and val.strip():
                val_str = _sanitize_url_for_log(val)
            else:
                val_str = redact_text(_sanitize_inline_text("" if val is None else val))

            if key_str in redacted_headers:
                existing = redacted_headers[key_str]
                if isinstance(existing, list):
                    existing.append(val_str)
                else:
                    redacted_headers[key_str] = [existing, val_str]
            else:
                redacted_headers[key_str] = val_str

            if lower in key_set and val_str:
                if lower in key_headers:
                    key_headers[lower] = f"{key_headers[lower]}, {val_str}"
                else:
                    key_headers[lower] = val_str
        except Exception:
            continue

    return key_headers, redacted_headers


def _has_cloudflare_challenge_marker(headers: Any, body_text: str = "") -> bool:
    """Return True when response headers or body match Cloudflare managed challenge signatures."""
    pairs = _iter_header_pairs(headers)
    if pairs:
        for key, val in pairs:
            try:
                if str(key).strip().lower() == "cf-mitigated":
                    if isinstance(val, str) and "challenge" in val.strip().lower():
                        return True
            except Exception:
                continue
    if body_text:
        lower_body = body_text.lower()
        if any(marker in lower_body for marker in _CLOUDFLARE_CHALLENGE_MARKERS):
            return True
    return False


def classify_blocker(
    http_status: Optional[int] = None,
    headers: Any = None,
    body_text: str = "",
    exc: Optional[BaseException] = None,
    raw_error: str = "",
    egress_backend: str = http_client.EGRESS_DIRECT,
) -> str:
    """Deterministically classify a failure into one of the blocker_class tags."""
    status = (
        http_status
        if isinstance(http_status, int) and not isinstance(http_status, bool)
        else None
    )
    egress_cls, _ = http_client.classify_egress_error(
        http_status=status,
        headers=headers,
        body_text=body_text,
        exc=exc,
        raw_error=raw_error,
        egress_backend=egress_backend,
    )
    if egress_cls is not None:
        return egress_cls

    key_headers, _ = _extract_key_and_redacted_headers(headers)
    server_lower = (key_headers.get("server") or "").strip().lower()

    if status is not None:
        if status in (403, 429):
            if _has_cloudflare_challenge_marker(headers, body_text):
                return BLOCKER_CLOUDFLARE_CHALLENGE
            if "cloudflare" in server_lower:
                return BLOCKER_CLOUDFLARE_WAF
        if status == 403:
            if "awselb" in server_lower or "x-amzn-errortype" in key_headers:
                return BLOCKER_AWS_ELB_WAF
            if "nginx" in server_lower:
                return BLOCKER_ORIGIN_NGINX
        if status == 429:
            return BLOCKER_RATE_LIMIT
        if 400 <= status <= 499:
            return BLOCKER_HTTP_4XX
        if 500 <= status <= 599:
            return BLOCKER_HTTP_5XX

    exc_type_names = (
        " ".join(cls.__name__.lower() for cls in type(exc).__mro__)
        if exc is not None
        else ""
    )
    msg_parts = [raw_error or ""]
    if exc is not None:
        try:
            msg_parts.append(str(exc))
        except Exception:
            pass
    msg_lower = " ".join(msg_parts).lower()

    has_timeout_signal = (
        "curl: (28)" in msg_lower
        or "timed out" in msg_lower
        or "timeout" in msg_lower
    )
    connect_timeout_markers = (
        "connection timed out",
        "connect timeout",
        "connect() timed out",
        "ssl connection timeout",
        "connecting to",
        "failed to connect",
    )
    if "connecttimeout" in exc_type_names or (
        has_timeout_signal and any(m in msg_lower for m in connect_timeout_markers)
    ):
        return BLOCKER_CONNECT_TIMEOUT

    if (
        "readtimeout" in exc_type_names
        or "timeout" in exc_type_names
        or has_timeout_signal
        or "operation timed out" in msg_lower
    ):
        return BLOCKER_READ_TIMEOUT

    dns_markers = (
        "curl: (6)",
        "could not resolve host",
        "couldn't resolve host",
        "name or service not known",
        "nodename nor servname",
        "temporary failure in name resolution",
        "getaddrinfo failed",
        "dns error",
        "dns lookup",
    )
    if (
        "gaierror" in exc_type_names
        or "dns" in exc_type_names
        or any(m in msg_lower for m in dns_markers)
    ):
        return BLOCKER_DNS_ERROR

    tls_markers = (
        "curl: (35)",
        "curl: (51)",
        "curl: (58)",
        "curl: (59)",
        "curl: (60)",
        "ssl connect error",
        "ssl certificate",
        "certificate verify failed",
        "tls handshake",
        "ssl handshake",
        "tlsv1",
        "sslv3",
        "ssl error",
        "tls error",
    )
    if (
        "ssl" in exc_type_names
        or "tls" in exc_type_names
        or any(m in msg_lower for m in tls_markers)
    ):
        return BLOCKER_TLS_ERROR

    conn_markers = (
        "curl: (7)",
        "curl: (52)",
        "curl: (55)",
        "curl: (56)",
        "failed to connect",
        "couldn't connect",
        "connection refused",
        "connection reset",
        "empty reply from server",
        "remote end closed",
        "host unreachable",
        "network is unreachable",
        "connection aborted",
        "connectionerror",
    )
    if (
        any(
            t in exc_type_names
            for t in (
                "connectionerror",
                "connectionreseterror",
                "connectionrefusederror",
                "brokenpipeerror",
            )
        )
        or any(m in msg_lower for m in conn_markers)
    ):
        return BLOCKER_CONNECTION_ERROR

    return BLOCKER_OTHER


def _get_runner_egress_context() -> str:
    """Build formatted CI runner egress metadata string from RUNNER_EGRESS_* env vars."""
    parts: List[Tuple[str, str]] = []
    has_known = False
    for label, env_key in RUNNER_EGRESS_ENV_VARS:
        raw = os.getenv(env_key, "")
        cleaned = redact_text(_sanitize_inline_text(raw)) if isinstance(raw, str) else ""
        if not cleaned or cleaned.lower() == "unknown":
            parts.append((label, "unknown"))
        else:
            has_known = True
            parts.append((label, cleaned))
    if not has_known:
        return "unknown"
    return " ".join(f"{label}={val}" for label, val in parts)


def log_http_403_diagnostic(
    source: str,
    response: Any,
    url: Optional[str] = None,
    target_logger: Optional[logging.Logger] = None,
) -> Optional[str]:
    """Emit a warning-level diagnostic record for HTTP 403 responses without raising."""
    try:
        status = getattr(response, "status_code", None)
        if not isinstance(status, int) or isinstance(status, bool) or status != 403:
            return None

        source_label = redact_text(_sanitize_inline_text(source)) if source else "unknown"
        if not source_label:
            source_label = "unknown"

        target_url = url
        if not isinstance(target_url, str) or not target_url.strip():
            resp_url = getattr(response, "url", None)
            target_url = resp_url if isinstance(resp_url, str) and resp_url.strip() else "unknown"
        sanitized_url = _sanitize_url_for_log(target_url)

        headers = getattr(response, "headers", None)
        server_header = _extract_server_header(headers)
        classification = classify_403_server(server_header)
        serialized_headers = _serialize_headers_for_log(headers)
        body_preview, body_len, body_truncated = _extract_body_preview(
            response, max_chars=HTTP_403_BODY_PREVIEW_LIMIT
        )
        egress_context = _get_runner_egress_context()

        message = (
            f"HTTP 403 diagnostic | source={source_label} | class={classification} | "
            f"server={server_header} | url={sanitized_url} | egress={egress_context} | "
            f"headers={serialized_headers} | body_len={body_len} | "
            f"body_truncated={'true' if body_truncated else 'false'} | "
            f"body_preview={body_preview}"
        )
        message = redact_text(message)
        (target_logger or logger).warning(message)
        return message
    except Exception:
        return None


@dataclass
class ErrorDiagnostic:
    """Unified, redacted structured diagnostic payload for a degraded or failed portal."""

    portal_name: str
    error_category: str
    blocker_class: str = BLOCKER_OTHER
    http_status: Optional[int] = None
    transport: str = "curl_cffi"
    ip_family: str = "unknown"
    endpoint: str = "unknown"
    server_header: str = "unknown"
    key_headers: Dict[str, str] = field(default_factory=dict)
    redacted_headers: Dict[str, Any] = field(default_factory=dict)
    body_preview: str = ""
    body_len: int = 0
    body_truncated: bool = False
    exception_type: str = ""
    raw_error: str = ""
    summary: str = ""
    elapsed_ms: Optional[int] = None
    partial_context: str = ""
    tenant: str = ""
    phase: str = ""
    egress_mode: str = http_client.EGRESS_DIRECT
    egress_trail: str = ""

    @property
    def short_endpoint(self) -> str:
        return _short_endpoint(self.endpoint)

    def compact_preview(self, max_chars: int = ERROR_BODY_PREVIEW_COMPACT_LIMIT) -> str:
        text = self.body_preview or ""
        if not text or max_chars <= 0:
            return ""
        if len(text) <= max_chars:
            return text
        if max_chars <= 1:
            return text[:max_chars]
        return text[: max_chars - 1].rstrip() + "…"

    def format_log_suffix(self) -> str:
        parts = [f"blocker={self.blocker_class}"]
        if self.server_header and self.server_header != "unknown":
            parts.append(f"server={self.server_header}")
        if self.ip_family and self.ip_family != "unknown":
            parts.append(f"ip_family={self.ip_family}")
        if self.elapsed_ms is not None:
            parts.append(f"elapsed_ms={self.elapsed_ms}")
        if self.partial_context:
            parts.append(f"partial={self.partial_context}")
        return " ".join(parts)


def build_error_diagnostic(
    portal_name: str,
    error_category: str,
    response: Any = None,
    exc: Optional[BaseException] = None,
    url: Optional[str] = None,
    http_status: Optional[int] = None,
    transport: str = "curl_cffi",
    ip_family: str = "unknown",
    elapsed_ms: Optional[int] = None,
    partial_context: str = "",
    tenant: str = "",
    phase: str = "",
    note: str = "",
    egress_mode: str = http_client.EGRESS_DIRECT,
    egress_trail: str = "",
) -> ErrorDiagnostic:
    """Build a fail-safe, redacted ErrorDiagnostic from HTTP responses and/or exceptions."""
    try:
        source_label = redact_text(_sanitize_inline_text(portal_name)) if portal_name else "unknown"
        category = redact_text(_sanitize_inline_text(error_category)) if error_category else STATUS_NETWORK_ERROR
        resp = response if response is not None else getattr(exc, "response", None)

        resolved_status: Optional[int] = None
        if isinstance(http_status, int) and not isinstance(http_status, bool):
            resolved_status = http_status
        else:
            raw_status = getattr(resp, "status_code", None)
            if isinstance(raw_status, int) and not isinstance(raw_status, bool):
                resolved_status = raw_status

        target_url = url
        if not isinstance(target_url, str) or not target_url.strip():
            resp_url = getattr(resp, "url", None)
            target_url = resp_url if isinstance(resp_url, str) and resp_url.strip() else "unknown"
        sanitized_endpoint = _sanitize_url_for_log(target_url)

        headers = getattr(resp, "headers", None) if resp is not None else None
        key_headers, redacted_headers = _extract_key_and_redacted_headers(headers)
        raw_server = _extract_server_header(headers) if resp is not None else "missing"
        server_header = "unknown" if not raw_server or raw_server == "missing" else raw_server

        raw_body = _decode_response_body(resp)[:8192] if resp is not None else ""
        body_preview, body_len, body_truncated = _extract_clean_body_preview(
            resp, max_chars=ERROR_BODY_PREVIEW_FULL_LIMIT
        )

        exc_type = type(exc).__name__ if exc is not None else ""
        raw_error = (
            strip_libcurl_boilerplate(str(exc))
            if exc is not None
            else strip_libcurl_boilerplate(note)
        )

        clean_egress_mode = (
            redact_text(_sanitize_inline_text(egress_mode))
            if egress_mode
            else http_client.EGRESS_DIRECT
        )
        clean_egress_trail = (
            redact_text(_sanitize_inline_text(egress_trail))
            if egress_trail
            else ""
        )

        blocker_class = classify_blocker(
            http_status=resolved_status,
            headers=headers,
            body_text=f"{raw_body} {body_preview}",
            exc=exc,
            raw_error=raw_error,
            egress_backend=clean_egress_mode,
        )

        clean_note = strip_libcurl_boilerplate(note) if note else ""
        clean_partial = redact_text(_sanitize_inline_text(partial_context)) if partial_context else ""
        clean_tenant = redact_text(_sanitize_inline_text(tenant)) if tenant else ""
        clean_phase = redact_text(_sanitize_inline_text(phase)) if phase else ""
        clean_transport = redact_text(_sanitize_inline_text(transport)) if transport else "curl_cffi"
        clean_ip_family = (
            ip_family if ip_family in ("ipv4", "default", "unknown") else "unknown"
        )
        clean_elapsed = (
            max(0, int(round(elapsed_ms)))
            if isinstance(elapsed_ms, (int, float)) and not isinstance(elapsed_ms, bool)
            else None
        )

        short_ep = _short_endpoint(sanitized_endpoint)
        summary_parts: List[str] = []
        if clean_note and not _is_minimal_http_error(clean_note, resolved_status):
            summary_parts.append(clean_note)
            if blocker_class != BLOCKER_OTHER and blocker_class not in clean_note.lower():
                summary_parts.append(f"[{blocker_class}]")
            if key_headers.get("retry-after") and "retry-after" not in clean_note.lower():
                summary_parts.append(f"retry-after={key_headers['retry-after']}")
        elif resolved_status is not None and _is_minimal_http_error(raw_error, resolved_status):
            head = f"HTTP {resolved_status} {blocker_class}"
            if server_header != "unknown":
                head += f" via {server_header}"
            if short_ep != "unknown":
                head += f" at {short_ep}"
            summary_parts.append(head)
            if key_headers.get("cf-mitigated"):
                summary_parts.append(f"cf-mitigated={key_headers['cf-mitigated']}")
            if key_headers.get("retry-after"):
                summary_parts.append(f"retry-after={key_headers['retry-after']}")
            if body_preview:
                snippet = (
                    body_preview[:140].rstrip() + "…"
                    if len(body_preview) > 140
                    else body_preview
                )
                summary_parts.append(f"— {snippet}")
        elif raw_error:
            if blocker_class in (BLOCKER_CONNECT_TIMEOUT, BLOCKER_READ_TIMEOUT):
                meta = [blocker_class]
                if clean_ip_family != "unknown":
                    meta.append(clean_ip_family)
                if clean_elapsed is not None:
                    meta.append(f"{clean_elapsed}ms")
                head = f"{' / '.join(meta)}"
                if short_ep != "unknown":
                    head += f" at {short_ep}"
                summary_parts.append(f"{head}: {raw_error}")
            else:
                summary_parts.append(raw_error)
                if key_headers.get("retry-after") and "retry-after" not in raw_error.lower():
                    summary_parts.append(f"(retry-after={key_headers['retry-after']})")
        else:
            head = blocker_class
            if resolved_status is not None:
                head = f"HTTP {resolved_status} {blocker_class}"
            if short_ep != "unknown":
                head += f" at {short_ep}"
            summary_parts.append(head)

        summary = redact_text(" ".join(p for p in summary_parts if p).strip())

        return ErrorDiagnostic(
            portal_name=source_label or "unknown",
            error_category=category,
            blocker_class=blocker_class,
            http_status=resolved_status,
            transport=clean_transport,
            ip_family=clean_ip_family,
            endpoint=sanitized_endpoint,
            server_header=server_header,
            key_headers=key_headers,
            redacted_headers=redacted_headers,
            body_preview=body_preview,
            body_len=body_len,
            body_truncated=body_truncated,
            exception_type=exc_type,
            raw_error=raw_error,
            summary=summary,
            elapsed_ms=clean_elapsed,
            partial_context=clean_partial,
            tenant=clean_tenant,
            phase=clean_phase,
            egress_mode=clean_egress_mode,
            egress_trail=clean_egress_trail,
        )
    except Exception:
        return ErrorDiagnostic(
            portal_name=str(portal_name or "unknown"),
            error_category=str(error_category or STATUS_NETWORK_ERROR),
            blocker_class=BLOCKER_OTHER,
            summary=redact_text(strip_libcurl_boilerplate(note or (str(exc) if exc else ""))),
            egress_mode=str(egress_mode or http_client.EGRESS_DIRECT),
            egress_trail=redact_text(str(egress_trail or "")),
        )


@dataclass
class PortalDiagnostic:
    """Structured per-portal execution diagnostic recorded during a scrape run."""

    portal_name: str
    status: str = STATUS_OK
    http_status: Optional[int] = None
    raw_count: int = 0
    detail_fetches_used: int = 0
    detail_fetches_skipped_cap: int = 0
    detail_429_count: int = 0
    matched_internships: int = 0
    matched_entry_level: int = 0
    skip_reasons: Dict[str, int] = field(default_factory=dict)
    message: str = ""
    error_diagnostic: Optional[ErrorDiagnostic] = None
    egress_mode: str = http_client.EGRESS_DIRECT
    egress_trail: str = ""

    @property
    def egress_failover_occurred(self) -> bool:
        return " -> " in (self.egress_trail or "")

    def record_skip(self, reason: str, count: int = 1) -> None:
        if not reason or count <= 0:
            return
        self.skip_reasons[reason] = self.skip_reasons.get(reason, 0) + count

    def record_detail_429(self, count: int = 1) -> None:
        if count <= 0:
            return
        self.detail_429_count += count
        if self.http_status is None:
            self.http_status = 429

    def record_match(self, alert_type: str) -> None:
        if alert_type == ALERT_TYPE_ENTRY_LEVEL:
            self.matched_entry_level += 1
        else:
            self.matched_internships += 1

    @property
    def total_matched(self) -> int:
        return self.matched_internships + self.matched_entry_level

    @property
    def is_degraded(self) -> bool:
        return self.status in DEGRADED_STATUSES

    def format_line(self) -> str:
        http_part = f"http={self.http_status}" if self.http_status is not None else "http=n/a"
        skips = ", ".join(
            f"{k}={v}" for k, v in sorted(self.skip_reasons.items()) if v > 0
        ) or "none"
        detail_429_part = f" detail_429={self.detail_429_count}" if self.detail_429_count > 0 else ""
        err_part = (
            f" | {self.error_diagnostic.format_log_suffix()}"
            if self.error_diagnostic is not None
            else ""
        )
        trail_part = (
            f" trail={redact_text(self.egress_trail)}"
            if self.egress_failover_occurred
            else ""
        )
        msg_part = f" | note={self.message}" if self.message else ""
        return (
            f"[{self.status}] {self.portal_name}: {http_part} raw={self.raw_count} "
            f"matched={self.total_matched} (intern={self.matched_internships}, entry={self.matched_entry_level}) "
            f"details={self.detail_fetches_used} capped={self.detail_fetches_skipped_cap}"
            f"{detail_429_part} skipped=[{skips}] egress={self.egress_mode}{trail_part}{err_part}{msg_part}"
        )


def extract_html_detail_text(raw_html: Any) -> str:
    """Extract readable main-content text from an HTML detail page."""
    if not isinstance(raw_html, str) or not raw_html.strip():
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "nav", "header", "footer"]):
        tag.decompose()
    container = soup.find("main") or soup.find("article") or soup.body or soup
    return clean_text(container.get_text(" ", strip=True))


def extract_dict_details(item: dict, text_fields: Sequence[str]) -> str:
    """Extract normalized qualification/description details from an API item dict."""
    if not isinstance(item, dict):
        return ""

    parts: List[str] = []
    for key in text_fields:
        val = item.get(key)
        if isinstance(val, dict):
            val = (
                val.get("rendered")
                or val.get("label")
                or val.get("text")
                or val.get("name")
                or ""
            )
        if isinstance(val, str) and val.strip():
            cleaned = (
                extract_html_detail_text(val) if "<" in val and ">" in val else clean_text(val)
            )
            if cleaned:
                parts.append(cleaned)

    for level_key in ("experienceLevel", "experience_level", "seniority", "jobLevel"):
        level_val = item.get(level_key)
        if isinstance(level_val, dict):
            level_val = level_val.get("label") or level_val.get("name") or ""
        if isinstance(level_val, str) and level_val.strip():
            parts.append(f"Experience level: {clean_text(level_val)}")

    for type_key in ("typeOfEmployment", "job_type", "employment_type", "workerType"):
        type_val = item.get(type_key)
        if isinstance(type_val, dict):
            type_val = type_val.get("label") or type_val.get("name") or ""
        if isinstance(type_val, str) and type_val.strip():
            parts.append(f"Employment type: {clean_text(type_val)}")

    min_exp = item.get("min_experience", item.get("minimumExperience"))
    max_exp = item.get("max_experience", item.get("maximumExperience"))
    if min_exp is not None and max_exp is not None:
        parts.append(f"Experience: {min_exp}-{max_exp} years")
    elif max_exp is not None:
        parts.append(f"Experience: up to {max_exp} years")
    elif min_exp is not None:
        parts.append(f"Experience: {min_exp} years")

    return " ".join(parts)


class BaseScraper(ABC):
    """Abstract base class for all site scrapers."""

    DEFAULT_MAX_DETAIL_FETCHES = SETTINGS_MAX_DETAIL_FETCHES

    def __init__(self, name: str, max_detail_fetches: Optional[int] = None):
        self.name = name
        self.max_detail_fetches = (
            self.DEFAULT_MAX_DETAIL_FETCHES
            if max_detail_fetches is None
            else max_detail_fetches
        )
        self.logger = logging.getLogger(f"scraper.{self.name}")
        self.last_diagnostic = PortalDiagnostic(portal_name=self.name)
        self._last_detail_http_status: Optional[int] = None
        self._last_detail_diagnostic: Optional[ErrorDiagnostic] = None

    def reset_diagnostic(self) -> PortalDiagnostic:
        self.last_diagnostic = PortalDiagnostic(portal_name=self.name)
        self._last_detail_http_status = None
        self._last_detail_diagnostic = None
        return self.last_diagnostic

    def set_diagnostic_status(
        self,
        status: str,
        message: str = "",
        http_status: Optional[int] = None,
        error_diagnostic: Optional[ErrorDiagnostic] = None,
    ) -> None:
        self.last_diagnostic.status = status
        if message:
            self.last_diagnostic.message = message
        if http_status is not None:
            self.last_diagnostic.http_status = http_status
        if error_diagnostic is not None:
            self.last_diagnostic.error_diagnostic = error_diagnostic
            if not self.last_diagnostic.message and error_diagnostic.summary:
                self.last_diagnostic.message = error_diagnostic.summary
            if self.last_diagnostic.http_status is None and error_diagnostic.http_status is not None:
                self.last_diagnostic.http_status = error_diagnostic.http_status

    def _record_egress_outcome(self, result: http_client.EgressExecutionResult) -> None:
        """Record active egress mode and preserve failover trails on self.last_diagnostic."""
        self.last_diagnostic.egress_mode = result.egress_mode or http_client.EGRESS_DIRECT
        if result.egress_trail:
            if " -> " in result.egress_trail or not self.last_diagnostic.egress_failover_occurred:
                self.last_diagnostic.egress_trail = redact_text(result.egress_trail)

    def egress_get(
        self,
        url: str,
        headers: Optional[dict] = None,
        timeout: Any = None,
        curl_options: Optional[Dict[Any, Any]] = None,
        **kwargs: Any,
    ) -> http_client.EgressExecutionResult:
        """Issue a GET request via the Selective Egress Router scoped to self.name."""
        result = http_client.execute_routed_get(
            url,
            portal_name=self.name,
            headers=headers,
            timeout=timeout,
            curl_options=curl_options,
            **kwargs,
        )
        self._record_egress_outcome(result)
        return result

    def record_error_diagnostic(
        self,
        status: str,
        response: Any = None,
        exc: Optional[BaseException] = None,
        url: Optional[str] = None,
        http_status: Optional[int] = None,
        transport: str = "curl_cffi",
        ip_family: str = "default",
        elapsed_ms: Optional[int] = None,
        partial_context: str = "",
        tenant: str = "",
        phase: str = "",
        note: str = "",
        egress_mode: Optional[str] = None,
        egress_trail: Optional[str] = None,
    ) -> ErrorDiagnostic:
        """Build and attach a structured ErrorDiagnostic to self.last_diagnostic."""
        resolved_egress_mode = (
            egress_mode
            if egress_mode is not None
            else (self.last_diagnostic.egress_mode or http_client.EGRESS_DIRECT)
        )
        resolved_egress_trail = (
            egress_trail
            if egress_trail is not None
            else (self.last_diagnostic.egress_trail or "")
        )
        err_diag = build_error_diagnostic(
            portal_name=self.name,
            error_category=status,
            response=response,
            exc=exc,
            url=url,
            http_status=http_status,
            transport=transport,
            ip_family=ip_family,
            elapsed_ms=elapsed_ms,
            partial_context=partial_context,
            tenant=tenant,
            phase=phase,
            note=note,
            egress_mode=resolved_egress_mode,
            egress_trail=resolved_egress_trail,
        )
        self.set_diagnostic_status(
            status,
            message=note or err_diag.summary,
            http_status=err_diag.http_status if http_status is None else http_status,
            error_diagnostic=err_diag,
        )
        return err_diag

    def finalize_diagnostic(self, empty_confirmed: bool = False, note: str = "") -> PortalDiagnostic:
        diag = self.last_diagnostic
        if diag.status == STATUS_OK and diag.raw_count == 0:
            if empty_confirmed:
                diag.status = STATUS_EMPTY_CONFIRMED
                if note and not diag.message:
                    diag.message = note
            else:
                diag.status = STATUS_LAYOUT_MISMATCH
                if not diag.message:
                    diag.message = note or "No listings parsed and no empty-state marker found."
        elif note and not diag.message:
            diag.message = note
        return diag

    @staticmethod
    def needs_detail_evaluation(title: str) -> bool:
        """True when a posting requires detail text to decide vague-internship domain or entry-level eligibility."""
        if not title or is_relevant_job(title) or matches_non_target_domain(title):
            return False
        return matches_internship(title) or is_early_career_candidate(title)

    @staticmethod
    def candidate_priority(title: str) -> int:
        """Lower number = higher priority for bounded detail-page fetches."""
        if matches_internship(title):
            return 0
        if matches_early_career(title):
            return 1
        return 2

    def classify_skip_reason(self, title: str, details: str = "") -> str:
        """Infer a human-readable exclusion reason when a candidate does not match."""
        if not title or not title.strip():
            return "incomplete"
        if matches_senior_or_managerial(title) and not is_early_career_candidate(title):
            return "senior"
        if not matches_role(title) and not matches_internship(title):
            return "non_role"
        if matches_internship(title) and not matches_role(title):
            return "non_role"
        if details:
            return "over_2yr_exp"
        return "no_early_career_signal"

    @abstractmethod
    def scrape(self) -> List[Job]:
        """Execute scraping logic and return a list of matched Job objects."""
        pass

    def build_classified_job(
        self,
        title: str,
        company: str,
        url: str,
        source: str,
        details: str = "",
        match_title: Optional[str] = None,
    ) -> Optional[Job]:
        """Classify a posting and return a Job when internship or entry-level rules match."""
        eval_title = match_title if match_title is not None else title
        alert_type, match_basis = classify_job_with_basis(eval_title, details=details)
        if not alert_type:
            return None
        return Job(
            title=title,
            company=company,
            url=url,
            source=source,
            alert_type=alert_type,
            match_basis=match_basis,
        )

    @staticmethod
    def parse_retry_after(header_value: Any, max_wait: float = 120.0) -> Optional[float]:
        """Parse a Retry-After header (seconds or HTTP-date) into bounded wait seconds."""
        if not isinstance(header_value, str):
            return None
        raw = header_value.strip()
        if not raw:
            return None
        try:
            return max(0.0, min(max_wait, float(raw)))
        except ValueError:
            pass
        try:
            dt = parsedate_to_datetime(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            delta = (dt - datetime.now(timezone.utc)).total_seconds()
            return max(0.0, min(max_wait, delta))
        except Exception:
            return None

    @staticmethod
    def compute_backoff_delay(
        attempt: int,
        base_delays: Sequence[float] = (5.0, 15.0, 30.0),
        jitter_range: Tuple[float, float] = (0.2, 1.2),
        retry_after: Any = None,
        max_wait: float = 120.0,
    ) -> float:
        """Compute retry wait seconds honoring Retry-After when present or escalating base delays with jitter."""
        jitter = (
            random.uniform(jitter_range[0], jitter_range[1])
            if jitter_range and jitter_range[1] > 0
            else 0.0
        )
        retry_sec = BaseScraper.parse_retry_after(retry_after, max_wait=max_wait)
        if retry_sec is not None:
            return min(max_wait, max(0.0, retry_sec) + jitter)
        idx = max(0, min(attempt - 1, len(base_delays) - 1)) if base_delays else 0
        base = float(base_delays[idx]) if base_delays else 0.0
        return min(max_wait, max(0.0, base) + jitter)

    @staticmethod
    def is_cloudflare_challenge(response: Any) -> bool:
        """Return True when response headers or 403/429 body indicate a Cloudflare challenge."""
        if response is None:
            return False
        headers = getattr(response, "headers", None)
        if _has_cloudflare_challenge_marker(headers, ""):
            return True
        raw_status = getattr(response, "status_code", None)
        if isinstance(raw_status, int) and not isinstance(raw_status, bool) and raw_status in (403, 429):
            body_text = _decode_response_body(response)[:8192]
            if body_text and _has_cloudflare_challenge_marker(None, body_text):
                return True
        return False

    def raise_for_status(self, response: Any, url: Optional[str] = None) -> None:
        """Log HTTP 403 diagnostic context before delegating to response.raise_for_status()."""
        log_http_403_diagnostic(
            source=self.name,
            response=response,
            url=url,
            target_logger=self.logger,
        )
        response.raise_for_status()

    def fetch_detail_text(
        self,
        url: str,
        headers: Optional[dict] = None,
        listing_html: str = "",
        timeout: int = 15,
        session: Optional[http_client.Session] = None,
        json_extractor: Optional[Callable[[Any], str]] = None,
        max_429_retries: int = 2,
        backoff_delays: Sequence[float] = (5.0, 15.0),
        on_429: Optional[Callable[[], None]] = None,
    ) -> str:
        """Fetch and extract detail text for a candidate posting with bounded 429 backoff."""
        self._last_detail_http_status = None
        self._last_detail_diagnostic = None
        self.last_diagnostic.detail_fetches_used += 1
        req_headers = http_client.sanitize_headers(
            headers if headers is not None else DEFAULT_HEADERS
        )

        use_routed_egress = session is None and http_client.is_portal_egress_routed(self.name)

        for attempt in range(max_429_retries + 1):
            logged_403 = False
            attempt_start = time.monotonic()
            attempt_egress_mode = self.last_diagnostic.egress_mode or http_client.EGRESS_DIRECT
            attempt_egress_trail = self.last_diagnostic.egress_trail or ""
            try:
                if session is not None:
                    response = session.get(url, headers=req_headers, timeout=timeout)
                elif use_routed_egress:
                    egress_res = self.egress_get(url, headers=req_headers, timeout=timeout)
                    attempt_egress_mode = egress_res.egress_mode
                    attempt_egress_trail = egress_res.egress_trail
                    if egress_res.exc is not None:
                        raise egress_res.exc
                    response = egress_res.response
                else:
                    response = http_client.get(url, headers=req_headers, timeout=timeout)
                elapsed_ms = int((time.monotonic() - attempt_start) * 1000)
                raw_status = getattr(response, "status_code", 200)
                status_code = raw_status if isinstance(raw_status, int) else 200
                self._last_detail_http_status = status_code

                if status_code == 429:
                    self.last_diagnostic.record_detail_429()
                    self._last_detail_diagnostic = build_error_diagnostic(
                        portal_name=self.name,
                        error_category=STATUS_RATE_LIMITED,
                        response=response,
                        url=url,
                        http_status=429,
                        ip_family="default",
                        elapsed_ms=elapsed_ms,
                        phase="detail",
                        egress_mode=attempt_egress_mode,
                        egress_trail=attempt_egress_trail,
                    )
                    if on_429 is not None:
                        on_429()
                    if self.is_cloudflare_challenge(response) or attempt >= max_429_retries:
                        self.logger.warning(
                            f"{self.name} detail request returned HTTP 429 for {url}"
                        )
                        return ""
                    resp_headers = getattr(response, "headers", None)
                    retry_after = (
                        resp_headers.get("Retry-After")
                        if resp_headers is not None and hasattr(resp_headers, "get")
                        else None
                    )
                    wait_s = self.compute_backoff_delay(
                        attempt + 1,
                        base_delays=backoff_delays,
                        retry_after=retry_after,
                    )
                    self.logger.warning(
                        f"{self.name} detail request returned HTTP 429 for {url} "
                        f"(attempt {attempt + 1}/{max_429_retries + 1}), backing off {wait_s:.1f}s."
                    )
                    time.sleep(wait_s)
                    continue

                if status_code >= 400:
                    if status_code == 403:
                        log_http_403_diagnostic(
                            source=self.name,
                            response=response,
                            url=url,
                            target_logger=self.logger,
                        )
                        logged_403 = True
                    self._last_detail_diagnostic = build_error_diagnostic(
                        portal_name=self.name,
                        error_category=STATUS_BLOCKED if status_code == 403 else STATUS_NETWORK_ERROR,
                        response=response,
                        url=url,
                        http_status=status_code,
                        ip_family="default",
                        elapsed_ms=elapsed_ms,
                        phase="detail",
                        egress_mode=attempt_egress_mode,
                        egress_trail=attempt_egress_trail,
                    )
                    self.logger.warning(
                        f"{self.name} detail request returned HTTP {status_code} for {url}"
                    )
                    return ""

                if json_extractor is not None:
                    data = response.json()
                    return clean_text(json_extractor(data) or "")
                raw_text = getattr(response, "text", "")
                if not isinstance(raw_text, str) or not raw_text.strip():
                    return ""
                if listing_html and raw_text == listing_html:
                    return ""
                return extract_html_detail_text(raw_text)
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - attempt_start) * 1000)
                resp = getattr(exc, "response", None)
                exc_status = getattr(resp, "status_code", None)
                if exc_status == 403 and not logged_403:
                    log_http_403_diagnostic(
                        source=self.name,
                        response=resp,
                        url=url,
                        target_logger=self.logger,
                    )
                self._last_detail_diagnostic = build_error_diagnostic(
                    portal_name=self.name,
                    error_category=STATUS_RATE_LIMITED if exc_status == 429 else STATUS_NETWORK_ERROR,
                    response=resp,
                    exc=exc,
                    url=url,
                    http_status=exc_status if isinstance(exc_status, int) else None,
                    ip_family="default",
                    elapsed_ms=elapsed_ms,
                    phase="detail",
                    egress_mode=attempt_egress_mode,
                    egress_trail=attempt_egress_trail,
                )
                if exc_status == 429:
                    self._last_detail_http_status = 429
                    self.last_diagnostic.record_detail_429()
                    if on_429 is not None:
                        on_429()
                    if attempt < max_429_retries:
                        resp_headers = getattr(resp, "headers", None)
                        retry_after = (
                            resp_headers.get("Retry-After")
                            if resp_headers is not None and hasattr(resp_headers, "get")
                            else None
                        )
                        wait_s = self.compute_backoff_delay(
                            attempt + 1,
                            base_delays=backoff_delays,
                            retry_after=retry_after,
                        )
                        time.sleep(wait_s)
                        continue
                self.logger.warning(f"{self.name} detail fetch failed for {url}: {exc}")
                return ""
        return ""
