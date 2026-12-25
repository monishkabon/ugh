"""Centralized curl_cffi HTTP client with browser TLS/HTTP2 impersonation for scrapers."""
import os
from typing import Any, Dict, Mapping, Optional

from curl_cffi import requests as cffi_requests

from config.settings import DEFAULT_HEADERS, SCRAPER_IMPERSONATE

RequestException = cffi_requests.exceptions.RequestException
HTTPError = cffi_requests.exceptions.HTTPError
ConnectTimeout = cffi_requests.exceptions.ConnectTimeout
Session = cffi_requests.Session
Response = cffi_requests.Response

__all__ = [
    "ConnectTimeout",
    "HTTPError",
    "RequestException",
    "Response",
    "Session",
    "create_session",
    "get",
    "post",
    "resolve_impersonate",
    "sanitize_headers",
]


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
