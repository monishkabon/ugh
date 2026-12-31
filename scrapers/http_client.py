"""Centralized curl_cffi HTTP client with browser TLS/HTTP2 impersonation and Selective Egress Router."""
from dataclasses import dataclass
import logging
import os
import threading
import time
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Set, Tuple
import urllib.parse

from curl_cffi import requests as cffi_requests

from config.settings import DEFAULT_HEADERS, SCRAPER_IMPERSONATE
from utils.logging_config import redact_text

logger = logging.getLogger(__name__)

RequestException = cffi_requests.exceptions.RequestException
HTTPError = cffi_requests.exceptions.HTTPError
ConnectTimeout = cffi_requests.exceptions.ConnectTimeout
ConnectionError = getattr(cffi_requests.exceptions, "ConnectionError", RequestException)
ReadTimeout = getattr(cffi_requests.exceptions, "ReadTimeout", RequestException)
Timeout = getattr(cffi_requests.exceptions, "Timeout", RequestException)
ProxyError = getattr(cffi_requests.exceptions, "ProxyError", RequestException)
InvalidProxyURL = getattr(cffi_requests.exceptions, "InvalidProxyURL", RequestException)
DNSError = getattr(cffi_requests.exceptions, "DNSError", RequestException)
SSLError = getattr(cffi_requests.exceptions, "SSLError", RequestException)
Session = cffi_requests.Session
Response = cffi_requests.Response

EGRESS_DIRECT = "direct"
EGRESS_CF_WORKER = "cf_worker_relay"
EGRESS_VPS_PROXY = "vps_proxy"
EGRESS_SELF_HOSTED = "self_hosted_vps"

DEFAULT_EGRESS_ROUTED_PORTALS: Tuple[str, ...] = ("TopJobs", "XpressJobs", "HNB")
VALID_EGRESS_STRATEGIES: Tuple[str, ...] = (
    "auto",
    "worker_then_vps",
    "vps_then_worker",
    "worker_only",
    "vps_only",
    "direct",
)
ALLOWED_PROXY_SCHEMES: FrozenSet[str] = frozenset({"http", "https", "socks5h"})

BLOCKER_RELAY_AUTH_ERROR = "relay_auth_error"
BLOCKER_RELAY_TARGET_REJECTED = "relay_target_rejected"
BLOCKER_RELAY_UPSTREAM_TIMEOUT = "relay_upstream_timeout"
BLOCKER_RELAY_UNREACHABLE = "relay_unreachable"
BLOCKER_PROXY_AUTH_ERROR = "proxy_auth_error"
BLOCKER_PROXY_CONNECT_ERROR = "proxy_connect_error"
BLOCKER_PROXY_TIMEOUT = "proxy_timeout"

FAILOVER_BLOCKER_CLASSES: FrozenSet[str] = frozenset({
    BLOCKER_RELAY_UNREACHABLE,
    BLOCKER_RELAY_UPSTREAM_TIMEOUT,
    BLOCKER_RELAY_AUTH_ERROR,
    BLOCKER_RELAY_TARGET_REJECTED,
    BLOCKER_PROXY_CONNECT_ERROR,
    BLOCKER_PROXY_TIMEOUT,
    BLOCKER_PROXY_AUTH_ERROR,
    "aws_elb_waf",
    "cloudflare_waf",
    "connect_timeout",
    "read_timeout",
})

_egress_lock = threading.Lock()
_sticky_host_backends: Dict[str, str] = {}
_logged_egress_keys: Set[str] = set()

__all__ = [
    "ALLOWED_PROXY_SCHEMES",
    "BLOCKER_PROXY_AUTH_ERROR",
    "BLOCKER_PROXY_CONNECT_ERROR",
    "BLOCKER_PROXY_TIMEOUT",
    "BLOCKER_RELAY_AUTH_ERROR",
    "BLOCKER_RELAY_TARGET_REJECTED",
    "BLOCKER_RELAY_UNREACHABLE",
    "BLOCKER_RELAY_UPSTREAM_TIMEOUT",
    "ConnectTimeout",
    "ConnectionError",
    "DEFAULT_EGRESS_ROUTED_PORTALS",
    "DNSError",
    "EGRESS_CF_WORKER",
    "EGRESS_DIRECT",
    "EGRESS_SELF_HOSTED",
    "EGRESS_VPS_PROXY",
    "EgressAttempt",
    "EgressConfig",
    "EgressExecutionResult",
    "FAILOVER_BLOCKER_CLASSES",
    "HTTPError",
    "InvalidProxyURL",
    "ProxyError",
    "ReadTimeout",
    "RequestException",
    "Response",
    "SSLError",
    "Session",
    "Timeout",
    "VALID_EGRESS_STRATEGIES",
    "VpsProxyConfig",
    "WorkerRelayConfig",
    "classify_egress_error",
    "create_session",
    "execute_routed_get",
    "get",
    "get_sticky_backend_for_host",
    "is_portal_egress_routed",
    "post",
    "reset_egress_state",
    "resolve_egress_config",
    "resolve_impersonate",
    "sanitize_headers",
]


@dataclass(frozen=True)
class WorkerRelayConfig:
    """Validated Cloudflare Worker relay configuration with redacted repr."""

    url: str
    secret: str

    def __repr__(self) -> str:
        return "WorkerRelayConfig(url='[REDACTED]', secret='[REDACTED]')"


@dataclass(frozen=True)
class VpsProxyConfig:
    """Validated regional VPS proxy configuration with redacted repr."""

    url: str
    scheme: str

    def __repr__(self) -> str:
        return f"VpsProxyConfig(scheme={self.scheme!r}, url='[REDACTED_PROXY]')"


@dataclass(frozen=True)
class EgressConfig:
    """Resolved runtime configuration for the Selective Egress Router."""

    runner_mode: str
    is_self_hosted: bool
    strategy: str
    routed_portals: FrozenSet[str]
    worker: Optional[WorkerRelayConfig] = None
    proxy: Optional[VpsProxyConfig] = None
    warnings: Tuple[str, ...] = ()
    info_note: str = ""

    @property
    def active_backend_labels(self) -> Tuple[str, ...]:
        if self.is_self_hosted:
            return (EGRESS_SELF_HOSTED,)
        ordered = self.ordered_backends()
        return tuple(ordered)

    def ordered_backends(self) -> List[str]:
        if self.is_self_hosted:
            return [EGRESS_SELF_HOSTED]
        if self.strategy == "direct":
            return [EGRESS_DIRECT]
        if self.strategy == "worker_only":
            return [EGRESS_CF_WORKER] if self.worker is not None else [EGRESS_DIRECT]
        if self.strategy == "vps_only":
            return [EGRESS_VPS_PROXY] if self.proxy is not None else [EGRESS_DIRECT]
        if self.strategy == "vps_then_worker":
            candidates: List[str] = []
            if self.proxy is not None:
                candidates.append(EGRESS_VPS_PROXY)
            if self.worker is not None:
                candidates.append(EGRESS_CF_WORKER)
            return candidates or [EGRESS_DIRECT]
        # Default: auto / worker_then_vps
        candidates = []
        if self.worker is not None:
            candidates.append(EGRESS_CF_WORKER)
        if self.proxy is not None:
            candidates.append(EGRESS_VPS_PROXY)
        return candidates or [EGRESS_DIRECT]


@dataclass(frozen=True)
class EgressAttempt:
    """Single backend request attempt recorded by the Selective Egress Router."""

    backend: str
    http_status: Optional[int]
    blocker_class: str
    elapsed_ms: Optional[int]
    is_worker_error: bool = False
    failover_triggered: bool = False

    def format_step(self) -> str:
        if self.http_status is not None:
            if self.blocker_class:
                return f"{self.backend}({self.http_status} {self.blocker_class})"
            return f"{self.backend}({self.http_status})"
        if self.blocker_class:
            return f"{self.backend}({self.blocker_class})"
        return f"{self.backend}(error)"


@dataclass
class EgressExecutionResult:
    """Outcome of executing a routed GET request across one or more egress backends."""

    response: Any
    exc: Optional[BaseException]
    egress_mode: str
    egress_trail: str
    attempts: Tuple[EgressAttempt, ...]
    blocker_class: str = ""

    @property
    def elapsed_ms(self) -> Optional[int]:
        if not self.attempts:
            return None
        return self.attempts[-1].elapsed_ms


def _is_impersonate_managed_header(name: str) -> bool:
    lower = name.strip().lower()
    return lower == "user-agent" or lower.startswith("sec-ch-ua")


def resolve_impersonate(impersonate: Optional[str] = None) -> str:
    """Resolve the active browser impersonation profile (explicit arg > env > settings > 'chrome')."""
    if impersonate is not None and impersonate.strip():
        return impersonate.strip()
    env_val = (os.getenv("SCRAPER_IMPERSONATE", "") or "").strip()
    if env_val:
        return env_val
    return (SCRAPER_IMPERSONATE or "").strip() or "chrome"


def sanitize_headers(headers: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """Return request headers stripped of User-Agent and sec-ch-ua* so they stay aligned with impersonation."""
    source = DEFAULT_HEADERS if headers is None else headers
    return {
        k: v
        for k, v in source.items()
        if isinstance(k, str) and not _is_impersonate_managed_header(k)
    }


def create_session(
    impersonate: Optional[str] = None,
    headers: Optional[Mapping[str, str]] = None,
) -> Session:
    """Create a browser-impersonated curl_cffi Session initialized with sanitized headers."""
    session = cffi_requests.Session(impersonate=resolve_impersonate(impersonate))
    session.headers.update(sanitize_headers(headers))
    return session


def get(
    url: str,
    headers: Optional[Mapping[str, str]] = None,
    impersonate: Optional[str] = None,
    curl_options: Optional[Dict[Any, Any]] = None,
    **kwargs: Any,
) -> Response:
    """Send a browser-impersonated HTTP GET request."""
    if curl_options is not None:
        kwargs["curl_options"] = curl_options
    return cffi_requests.get(
        url,
        headers=sanitize_headers(headers),
        impersonate=resolve_impersonate(impersonate),
        **kwargs,
    )


def post(
    url: str,
    headers: Optional[Mapping[str, str]] = None,
    impersonate: Optional[str] = None,
    **kwargs: Any,
) -> Response:
    """Send a browser-impersonated HTTP POST request."""
    return cffi_requests.post(
        url,
        headers=sanitize_headers(headers),
        impersonate=resolve_impersonate(impersonate),
        **kwargs,
    )


def reset_egress_state() -> None:
    """Clear run-scoped per-host sticky failover bindings and deduplicated config log keys."""
    with _egress_lock:
        _sticky_host_backends.clear()
        _logged_egress_keys.clear()


def get_sticky_backend_for_host(hostname: str) -> Optional[str]:
    """Return the currently pinned secondary backend for a hostname, if any."""
    key = (hostname or "").strip().lower()
    if not key:
        return None
    with _egress_lock:
        return _sticky_host_backends.get(key)


def _log_once(key: str, level: int, message: str) -> None:
    with _egress_lock:
        if key in _logged_egress_keys:
            return
        _logged_egress_keys.add(key)
    logger.log(level, redact_text(message))


def _validate_worker_url(raw_url: str) -> Optional[str]:
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return None
    try:
        parsed = urllib.parse.urlsplit(cleaned)
    except Exception:
        return None
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return None
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None
    return cleaned.rstrip("/")


def _validate_proxy_url(raw_url: str) -> Optional[VpsProxyConfig]:
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return None
    try:
        parsed = urllib.parse.urlsplit(cleaned)
        port = parsed.port
    except Exception:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_PROXY_SCHEMES:
        return None
    if not parsed.hostname:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    return VpsProxyConfig(url=cleaned, scheme=scheme)


def _parse_routed_portals(raw: str) -> FrozenSet[str]:
    if raw is None or not str(raw).strip():
        return frozenset(p.lower() for p in DEFAULT_EGRESS_ROUTED_PORTALS)
    tokens = {part.strip().lower() for part in str(raw).split(",") if part.strip()}
    return frozenset(tokens) if tokens else frozenset(p.lower() for p in DEFAULT_EGRESS_ROUTED_PORTALS)


def resolve_egress_config(env: Optional[Mapping[str, str]] = None) -> EgressConfig:
    """Resolve multi-tier egress config with deterministic precedence and secret-safe validation."""
    source = os.environ if env is None else env
    raw_runner = (source.get("SCRAPER_RUNNER_MODE", "") or "").strip().lower().replace("-", "_")
    is_self_hosted = raw_runner == "self_hosted"
    runner_mode = "self_hosted" if is_self_hosted else "github_hosted"

    routed_portals = _parse_routed_portals(source.get("EGRESS_ROUTED_PORTALS", ""))

    raw_worker_url = (source.get("EGRESS_RELAY_URL", "") or "").strip()
    raw_worker_secret = (source.get("EGRESS_RELAY_SECRET", "") or "").strip()
    raw_proxy_url = (source.get("PORTAL_EGRESS_PROXY_URL", "") or "").strip()
    raw_strategy = (source.get("EGRESS_STRATEGY", "") or "").strip().lower()

    warnings: List[str] = []
    info_note = ""

    if is_self_hosted:
        if raw_worker_url or raw_worker_secret or raw_proxy_url:
            info_note = (
                "SCRAPER_RUNNER_MODE=self_hosted active: bypassing configured "
                "EGRESS_RELAY_URL/PORTAL_EGRESS_PROXY_URL to avoid double-proxying."
            )
        return EgressConfig(
            runner_mode=runner_mode,
            is_self_hosted=True,
            strategy="self_hosted",
            routed_portals=routed_portals,
            worker=None,
            proxy=None,
            warnings=(),
            info_note=info_note,
        )

    if not raw_strategy:
        strategy = "worker_then_vps"
    elif raw_strategy in VALID_EGRESS_STRATEGIES:
        strategy = "worker_then_vps" if raw_strategy == "auto" else raw_strategy
    else:
        warnings.append(
            f"Invalid EGRESS_STRATEGY='{redact_text(raw_strategy)}'; falling back to 'auto' (worker_then_vps)."
        )
        strategy = "worker_then_vps"

    worker_cfg: Optional[WorkerRelayConfig] = None
    if raw_worker_url and not raw_worker_secret:
        warnings.append(
            "EGRESS_RELAY_URL is set without EGRESS_RELAY_SECRET; disabling cf_worker_relay backend."
        )
    elif raw_worker_secret and not raw_worker_url:
        warnings.append(
            "EGRESS_RELAY_SECRET is set without EGRESS_RELAY_URL; disabling cf_worker_relay backend."
        )
    elif raw_worker_url and raw_worker_secret:
        validated_url = _validate_worker_url(raw_worker_url)
        if validated_url is None:
            warnings.append(
                "EGRESS_RELAY_URL is malformed or non-HTTPS; disabling cf_worker_relay backend."
            )
        else:
            worker_cfg = WorkerRelayConfig(url=validated_url, secret=raw_worker_secret)

    proxy_cfg: Optional[VpsProxyConfig] = None
    if raw_proxy_url:
        proxy_cfg = _validate_proxy_url(raw_proxy_url)
        if proxy_cfg is None:
            warnings.append(
                "PORTAL_EGRESS_PROXY_URL has an invalid scheme or malformed syntax "
                "(expected http://, https://, or socks5h://); disabling vps_proxy backend."
            )

    return EgressConfig(
        runner_mode=runner_mode,
        is_self_hosted=False,
        strategy=strategy,
        routed_portals=routed_portals,
        worker=worker_cfg,
        proxy=proxy_cfg,
        warnings=tuple(warnings),
        info_note="",
    )


def is_portal_egress_routed(
    portal_name: str,
    config: Optional[EgressConfig] = None,
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    """Return True iff portal_name is opted in via EGRESS_ROUTED_PORTALS."""
    cleaned = (portal_name or "").strip().lower()
    if not cleaned:
        return False
    cfg = config if config is not None else resolve_egress_config(env=env)
    return cleaned in cfg.routed_portals


def _extract_headers_lower(headers: Any) -> Dict[str, str]:
    if headers is None:
        return {}
    pairs: List[Tuple[Any, Any]] = []
    try:
        if isinstance(headers, dict):
            pairs = list(headers.items())
        elif isinstance(headers, (list, tuple)):
            for entry in headers:
                if isinstance(entry, (list, tuple)) and len(entry) == 2:
                    pairs.append((entry[0], entry[1]))
        else:
            items_fn = getattr(headers, "items", None)
            if callable(items_fn):
                for entry in list(items_fn()):
                    if isinstance(entry, (list, tuple)) and len(entry) == 2:
                        pairs.append((entry[0], entry[1]))
    except Exception:
        return {}

    result: Dict[str, str] = {}
    for k, v in pairs:
        try:
            key = str(k).strip().lower()
            val = "" if v is None else str(v).strip()
            if key:
                result[key] = val
        except Exception:
            continue
    return result


def classify_egress_error(
    http_status: Optional[int] = None,
    headers: Any = None,
    body_text: str = "",
    exc: Optional[BaseException] = None,
    raw_error: str = "",
    egress_backend: str = EGRESS_DIRECT,
) -> Tuple[Optional[str], bool]:
    """Classify relay/proxy-layer failures distinctly from upstream origin/WAF errors.

    Returns ``(blocker_class_or_None, is_worker_error)``. When ``blocker_class`` is ``None``,
    the caller should classify using standard upstream/transport blocker rules.
    """
    status = (
        http_status
        if isinstance(http_status, int) and not isinstance(http_status, bool)
        else None
    )
    h = _extract_headers_lower(headers)

    if egress_backend == EGRESS_CF_WORKER:
        upstream_status = h.get("x-relay-upstream-status", "").strip()
        relay_error = h.get("x-relay-error", "").strip().lower()
        server_lower = h.get("server", "").strip().lower()

        if status is None:
            return BLOCKER_RELAY_UNREACHABLE, True

        if relay_error == "auth_error":
            return BLOCKER_RELAY_AUTH_ERROR, True
        if relay_error == "target_rejected":
            return BLOCKER_RELAY_TARGET_REJECTED, True
        if relay_error == "upstream_timeout":
            return BLOCKER_RELAY_UPSTREAM_TIMEOUT, True

        if not upstream_status:
            if status == 401:
                return BLOCKER_RELAY_AUTH_ERROR, True
            if status == 403:
                # Preserve upstream classification if origin markers are present even in simplified mocks.
                if (
                    "awselb" in server_lower
                    or "nginx" in server_lower
                    or "x-amzn-errortype" in h
                ):
                    return None, False
                return BLOCKER_RELAY_TARGET_REJECTED, True
            if status in (522, 524):
                return BLOCKER_RELAY_UPSTREAM_TIMEOUT, True
            if 500 <= status <= 599:
                return None, True

        return None, False

    if egress_backend == EGRESS_VPS_PROXY:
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

        if status == 407 or (
            "proxy authentication" in msg_lower
            or ("407" in msg_lower and "proxy" in msg_lower)
            or "received http code 407" in msg_lower
        ):
            return BLOCKER_PROXY_AUTH_ERROR, False

        if status is None:
            has_timeout = (
                "timed out" in msg_lower
                or "timeout" in msg_lower
                or "curl: (28)" in msg_lower
                or "timeout" in exc_type_names
            )
            proxy_markers = (
                "curl: (5)",
                "curl: (97)",
                "couldn't resolve proxy",
                "could not resolve proxy",
                "failed to connect to proxy",
                "proxy connect aborted",
                "tunnel connection failed",
                "proxy tunnel",
                "received http code",
                "socks5",
                "socks4",
                "proxy",
            )
            is_proxy_exc = (
                "proxyerror" in exc_type_names
                or "invalidproxyurl" in exc_type_names
                or any(m in msg_lower for m in proxy_markers)
            )
            if is_proxy_exc and has_timeout:
                return BLOCKER_PROXY_TIMEOUT, False
            if is_proxy_exc:
                return BLOCKER_PROXY_CONNECT_ERROR, False

        return None, False

    return None, False


def _classify_upstream_for_failover(
    http_status: Optional[int],
    headers: Any,
    exc: Optional[BaseException],
    raw_error: str,
) -> str:
    """Lightweight upstream/transport classification used inside the failover loop."""
    h = _extract_headers_lower(headers)
    server_lower = h.get("server", "").strip().lower()
    if http_status is not None:
        if http_status == 403:
            if "awselb" in server_lower or "x-amzn-errortype" in h:
                return "aws_elb_waf"
            if "cloudflare" in server_lower:
                return "cloudflare_waf"
            if "nginx" in server_lower:
                return "origin_nginx"
        if http_status == 429:
            if "cloudflare" in server_lower:
                return "cloudflare_waf"
            return "rate_limit"
        if 400 <= http_status <= 499:
            return "http_4xx"
        if 500 <= http_status <= 599:
            return "http_5xx"

    exc_names = (
        " ".join(cls.__name__.lower() for cls in type(exc).__mro__)
        if exc is not None
        else ""
    )
    msg_lower = f"{raw_error} {exc or ''}".lower()
    has_timeout = "curl: (28)" in msg_lower or "timed out" in msg_lower or "timeout" in msg_lower
    connect_markers = (
        "connection timed out",
        "connect timeout",
        "connect() timed out",
        "ssl connection timeout",
        "connecting to",
        "failed to connect",
    )
    if "connecttimeout" in exc_names or (
        has_timeout and any(m in msg_lower for m in connect_markers)
    ):
        return "connect_timeout"
    if "readtimeout" in exc_names or "timeout" in exc_names or has_timeout:
        return "read_timeout"
    return "connection_error" if exc is not None else "other"


def _format_egress_trail(attempts: List[EgressAttempt]) -> str:
    return " -> ".join(attempt.format_step() for attempt in attempts)


def _build_worker_relay_request(
    target_url: str,
    worker: WorkerRelayConfig,
    headers: Optional[Mapping[str, str]],
) -> Tuple[str, Dict[str, str]]:
    encoded_target = urllib.parse.quote(target_url, safe="")
    relay_url = f"{worker.url}?url={encoded_target}"
    req_headers = sanitize_headers(headers)
    req_headers["X-Relay-Key"] = worker.secret
    return relay_url, req_headers


def execute_routed_get(
    url: str,
    *,
    portal_name: str,
    headers: Optional[Mapping[str, str]] = None,
    impersonate: Optional[str] = None,
    curl_options: Optional[Dict[Any, Any]] = None,
    timeout: Any = None,
    env: Optional[Mapping[str, str]] = None,
    **kwargs: Any,
) -> EgressExecutionResult:
    """Execute a GET request via the Selective Egress Router with failover and sticky host breaker."""
    config = resolve_egress_config(env=env)
    for warn in config.warnings:
        _log_once(f"warn:{warn}", logging.WARNING, warn)
    if config.info_note:
        _log_once(f"info:{config.info_note}", logging.INFO, config.info_note)

    if not is_portal_egress_routed(portal_name, config=config):
        backends = [EGRESS_DIRECT]
    else:
        backends = config.ordered_backends()

    hostname = (urllib.parse.urlsplit(url).hostname or "").strip().lower()
    if len(backends) > 1 and hostname:
        sticky = get_sticky_backend_for_host(hostname)
        if sticky is not None and sticky in backends and sticky != backends[0]:
            backends = [sticky]

    attempts: List[EgressAttempt] = []
    for idx, backend in enumerate(backends):
        attempt_start = time.monotonic()
        call_kwargs: Dict[str, Any] = dict(kwargs)
        if timeout is not None:
            call_kwargs["timeout"] = timeout
        if impersonate is not None:
            call_kwargs["impersonate"] = impersonate
        if curl_options is not None:
            call_kwargs["curl_options"] = curl_options

        req_url = url
        req_headers = headers
        if backend == EGRESS_CF_WORKER and config.worker is not None:
            req_url, req_headers = _build_worker_relay_request(url, config.worker, headers)
        elif backend == EGRESS_VPS_PROXY and config.proxy is not None:
            call_kwargs["proxies"] = {
                "http": config.proxy.url,
                "https": config.proxy.url,
            }

        try:
            response = get(req_url, headers=req_headers, **call_kwargs)
            elapsed_ms = max(0, int((time.monotonic() - attempt_start) * 1000))
            raw_status = getattr(response, "status_code", 200)
            status_code = (
                raw_status
                if isinstance(raw_status, int) and not isinstance(raw_status, bool)
                else 200
            )

            if status_code < 400:
                attempts.append(
                    EgressAttempt(
                        backend=backend,
                        http_status=status_code,
                        blocker_class="",
                        elapsed_ms=elapsed_ms,
                        is_worker_error=False,
                        failover_triggered=False,
                    )
                )
                if idx > 0 and hostname:
                    with _egress_lock:
                        _sticky_host_backends[hostname] = backend
                return EgressExecutionResult(
                    response=response,
                    exc=None,
                    egress_mode=backend,
                    egress_trail=_format_egress_trail(attempts),
                    attempts=tuple(attempts),
                    blocker_class="",
                )

            resp_headers = getattr(response, "headers", None)
            egress_cls, is_worker_err = classify_egress_error(
                http_status=status_code,
                headers=resp_headers,
                egress_backend=backend,
            )
            blocker_cls = (
                egress_cls
                if egress_cls is not None
                else _classify_upstream_for_failover(status_code, resp_headers, None, "")
            )
            is_trigger = (blocker_cls in FAILOVER_BLOCKER_CLASSES) or (
                is_worker_err and 500 <= status_code <= 599
            )
            should_failover = (idx + 1 < len(backends)) and is_trigger
            attempts.append(
                EgressAttempt(
                    backend=backend,
                    http_status=status_code,
                    blocker_class=blocker_cls,
                    elapsed_ms=elapsed_ms,
                    is_worker_error=is_worker_err,
                    failover_triggered=should_failover,
                )
            )
            if should_failover:
                continue

            if idx > 0 and not is_trigger and hostname:
                with _egress_lock:
                    _sticky_host_backends[hostname] = backend
            return EgressExecutionResult(
                response=response,
                exc=None,
                egress_mode=backend,
                egress_trail=_format_egress_trail(attempts),
                attempts=tuple(attempts),
                blocker_class=blocker_cls,
            )
        except Exception as exc:
            elapsed_ms = max(0, int((time.monotonic() - attempt_start) * 1000))
            exc_resp = getattr(exc, "response", None)
            raw_status = getattr(exc_resp, "status_code", None)
            exc_status = (
                raw_status
                if isinstance(raw_status, int) and not isinstance(raw_status, bool)
                else None
            )
            exc_headers = getattr(exc_resp, "headers", None) if exc_resp is not None else None
            egress_cls, is_worker_err = classify_egress_error(
                http_status=exc_status,
                headers=exc_headers,
                exc=exc,
                raw_error=str(exc),
                egress_backend=backend,
            )
            blocker_cls = (
                egress_cls
                if egress_cls is not None
                else _classify_upstream_for_failover(exc_status, exc_headers, exc, str(exc))
            )
            is_trigger = (blocker_cls in FAILOVER_BLOCKER_CLASSES) or (
                is_worker_err and exc_status is not None and 500 <= exc_status <= 599
            )
            should_failover = (idx + 1 < len(backends)) and is_trigger
            attempts.append(
                EgressAttempt(
                    backend=backend,
                    http_status=exc_status,
                    blocker_class=blocker_cls,
                    elapsed_ms=elapsed_ms,
                    is_worker_error=is_worker_err,
                    failover_triggered=should_failover,
                )
            )
            if should_failover:
                continue

            return EgressExecutionResult(
                response=exc_resp,
                exc=exc,
                egress_mode=backend,
                egress_trail=_format_egress_trail(attempts),
                attempts=tuple(attempts),
                blocker_class=blocker_cls,
            )

    # Unreachable defensively; return direct empty error result
    return EgressExecutionResult(
        response=None,
        exc=None,
        egress_mode=EGRESS_DIRECT,
        egress_trail=_format_egress_trail(attempts),
        attempts=tuple(attempts),
        blocker_class="other",
    )
