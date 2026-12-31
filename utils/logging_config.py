"""Persistent rotating logging and per-portal diagnostic formatting."""
import logging
from logging.handlers import RotatingFileHandler
import os
import re
from typing import List, Optional, Sequence
import urllib.parse

from config.settings import (
    DISCORD_WEBHOOK_URL,
    GMAIL_ADDRESS,
    GMAIL_APP_PASSWORD,
    LOG_LEVEL,
    NOTIFY_EMAIL,
    SCRAPER_LOG_FILE,
    TREND_REPORT_EMAIL,
)

_CREDENTIALED_URL_RE = re.compile(
    r"(?:https?|socks5h?|socks5|socks4a?)://[^/\s:@]+:[^/\s@]+@[^\s\"'<>|]+",
    re.IGNORECASE,
)
_RELAY_KEY_HEADER_RE = re.compile(
    r"(?i)(x-relay-key\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;}\]]+)"
)


def _extract_url_sensitive_tokens(raw_url: str, *, include_host: bool = True) -> List[str]:
    """Extract full URL, credentials, and optionally private host/netloc tokens for redaction."""
    tokens: List[str] = []
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return tokens
    tokens.append(cleaned)
    try:
        parsed = urllib.parse.urlsplit(cleaned)
        if parsed.username:
            if len(parsed.username) >= 3:
                tokens.append(parsed.username)
            unquoted_user = urllib.parse.unquote(parsed.username)
            if len(unquoted_user) >= 3:
                tokens.append(unquoted_user)
        if parsed.password:
            if len(parsed.password) >= 3:
                tokens.append(parsed.password)
            unquoted_pass = urllib.parse.unquote(parsed.password)
            if len(unquoted_pass) >= 3:
                tokens.append(unquoted_pass)
        if include_host:
            if parsed.netloc and len(parsed.netloc) >= 4:
                tokens.append(parsed.netloc)
            if parsed.hostname and len(parsed.hostname) >= 4:
                tokens.append(parsed.hostname)
    except Exception:
        pass
    return tokens


def _collect_secret_values() -> List[str]:
    """Collect configured sensitive values to redact from emitted log records."""
    candidates = [
        GMAIL_APP_PASSWORD,
        GMAIL_ADDRESS,
        TREND_REPORT_EMAIL,
        DISCORD_WEBHOOK_URL,
        os.getenv("GMAIL_APP_PASSWORD", ""),
        os.getenv("GMAIL_ADDRESS", ""),
        os.getenv("TREND_REPORT_EMAIL", ""),
        os.getenv("DISCORD_WEBHOOK_URL", ""),
        os.getenv("EGRESS_RELAY_SECRET", ""),
    ]
    raw_notify = f"{NOTIFY_EMAIL},{os.getenv('NOTIFY_EMAIL', '')}"
    for entry in raw_notify.split(","):
        if entry.strip():
            candidates.append(entry.strip())

    candidates.extend(
        _extract_url_sensitive_tokens(os.getenv("EGRESS_RELAY_URL", ""), include_host=True)
    )
    candidates.extend(
        _extract_url_sensitive_tokens(os.getenv("PORTAL_EGRESS_PROXY_URL", ""), include_host=True)
    )

    # Deduplicate and keep longest strings first so partial substrings do not leak.
    unique = {val.strip() for val in candidates if val and val.strip()}
    return sorted(unique, key=len, reverse=True)


def redact_text(text: str, extra_secrets: Optional[Sequence[str]] = None) -> str:
    """Replace all configured secrets, extra secrets, credentialed proxy URIs, and relay keys."""
    if not text:
        return text
    secret_set = set(_collect_secret_values())
    for val in extra_secrets or ():
        if isinstance(val, str) and val.strip():
            secret_set.add(val.strip())

    redacted = text
    if secret_set:
        ordered_secrets = sorted(secret_set, key=len, reverse=True)
        for secret in ordered_secrets:
            if secret in redacted:
                redacted = redacted.replace(secret, "[REDACTED]")

    redacted = _CREDENTIALED_URL_RE.sub("[REDACTED_PROXY]", redacted)
    redacted = _RELAY_KEY_HEADER_RE.sub(r"\1[REDACTED]", redacted)
    return redacted


class RedactingFilter(logging.Filter):
    """Logging filter that replaces configured credentials, webhooks, and emails with [REDACTED]."""

    def __init__(self, extra_secrets: Optional[Sequence[str]] = None):
        super().__init__()
        self._extra_secrets = list(extra_secrets or ())

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            return True

        redacted = redact_text(rendered, extra_secrets=self._extra_secrets)
        if redacted != rendered:
            record.msg = redacted
            record.args = ()
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text, extra_secrets=self._extra_secrets)
        return True


class RunLogBufferHandler(logging.Handler):
    """Thread-safe in-memory log handler capturing redacted lines for a single scraper run."""

    def __init__(
        self,
        level: int = logging.INFO,
        extra_secrets: Optional[Sequence[str]] = None,
    ):
        super().__init__(level=level)
        self._extra_secrets = list(extra_secrets or ())
        self._lines: List[str] = []
        self.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        self.addFilter(RedactingFilter(extra_secrets=self._extra_secrets))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            formatted = self.format(record)
            redacted = redact_text(formatted, extra_secrets=self._extra_secrets)
            self._lines.append(redacted)
        except Exception:
            self.handleError(record)

    def get_value(self) -> str:
        """Return all captured redacted log lines for this run joined with newlines."""
        self.acquire()
        try:
            if not self._lines:
                return ""
            return "\n".join(self._lines) + "\n"
        finally:
            self.release()


def attach_run_log_handler(
    level: Optional[int] = None,
    extra_secrets: Optional[Sequence[str]] = None,
) -> RunLogBufferHandler:
    """Attach a fresh per-run log capture handler to the root logger."""
    root_logger = logging.getLogger()
    resolved_level = (
        level
        if level is not None
        else (root_logger.level if root_logger.level != logging.NOTSET else logging.INFO)
    )
    handler = RunLogBufferHandler(level=resolved_level, extra_secrets=extra_secrets)
    root_logger.addHandler(handler)
    return handler


def detach_run_log_handler(handler: Optional[RunLogBufferHandler]) -> str:
    """Detach and close a per-run log handler, returning its captured redacted log text."""
    if handler is None:
        return ""
    root_logger = logging.getLogger()
    if handler in root_logger.handlers:
        root_logger.removeHandler(handler)
    content = handler.get_value()
    try:
        handler.close()
    except Exception:
        pass
    return content


def cleanup_log_handlers(log_file: Optional[str] = None) -> None:
    """Remove and close RotatingFileHandler instances on the root logger."""
    root_logger = logging.getLogger()
    target = os.path.abspath(log_file) if log_file else None
    for handler in list(root_logger.handlers):
        if not isinstance(handler, RotatingFileHandler):
            continue
        handler_path = os.path.abspath(getattr(handler, "baseFilename", ""))
        if target is None or handler_path == target:
            root_logger.removeHandler(handler)
            try:
                handler.flush()
            except Exception:
                pass
            try:
                handler.close()
            except Exception:
                pass


def flush_logging_handlers() -> None:
    """Flush all handlers currently attached to the root logger."""
    root_logger = logging.getLogger()
    for handler in list(root_logger.handlers):
        try:
            handler.flush()
        except Exception:
            pass


def setup_logging(
    log_file: Optional[str] = None,
    level: Optional[str] = None,
    max_bytes: int = 2 * 1024 * 1024,
    backup_count: int = 5,
) -> str:
    """Configure root logging with console output and a rotating diagnostic log file."""
    env_log_file = os.getenv("SCRAPER_LOG_FILE", "").strip()
    if log_file and (not env_log_file or log_file != SCRAPER_LOG_FILE):
        resolved_path = log_file
    else:
        resolved_path = env_log_file or log_file or SCRAPER_LOG_FILE
    target_file = os.path.abspath(resolved_path)

    resolved_level_name = (level or os.getenv("LOG_LEVEL", "").strip() or LOG_LEVEL or "INFO").upper()
    resolved_level = getattr(logging, resolved_level_name, logging.INFO)

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    redactor = RedactingFilter()

    root_logger = logging.getLogger()
    root_logger.setLevel(resolved_level)

    # Ensure at least one console handler exists without duplicating on repeated calls.
    has_console = any(
        isinstance(h, logging.StreamHandler)
        and not isinstance(h, (logging.FileHandler, RunLogBufferHandler))
        for h in root_logger.handlers
    )
    if not has_console:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(resolved_level)
        console_handler.setFormatter(formatter)
        console_handler.addFilter(redactor)
        root_logger.addHandler(console_handler)

    # Close stale RotatingFileHandlers targeting other paths before attaching target_file.
    for handler in list(root_logger.handlers):
        if (
            isinstance(handler, RotatingFileHandler)
            and os.path.abspath(getattr(handler, "baseFilename", "")) != target_file
        ):
            root_logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass

    # Ensure a rotating file handler exists for target_file without duplicating.
    has_file = any(
        isinstance(h, RotatingFileHandler)
        and os.path.abspath(getattr(h, "baseFilename", "")) == target_file
        for h in root_logger.handlers
    )
    if not has_file:
        try:
            os.makedirs(os.path.dirname(target_file), exist_ok=True)
            file_handler = RotatingFileHandler(
                target_file,
                maxBytes=max_bytes,
                backupCount=backup_count,
                encoding="utf-8",
            )
            file_handler.setLevel(resolved_level)
            file_handler.setFormatter(formatter)
            file_handler.addFilter(redactor)
            root_logger.addHandler(file_handler)
        except OSError as exc:
            root_logger.error(f"Failed to configure rotating log file at {target_file}: {exc}")

    return target_file


def format_portal_diagnostics(diagnostics: Sequence[object]) -> List[str]:
    """Format per-portal diagnostic objects into structured summary lines."""
    lines: List[str] = []
    degraded = []
    for diag in diagnostics:
        if diag is None:
            continue
        lines.append(diag.format_line())
        if getattr(diag, "is_degraded", False):
            degraded.append(f"{diag.portal_name} ({diag.status})")

    if degraded:
        lines.append(f"DEGRADED PORTALS ({len(degraded)}): {', '.join(degraded)}")
    return lines
