"""Persistent rotating logging and per-portal diagnostic formatting."""
import logging
from logging.handlers import RotatingFileHandler
import os
from typing import List, Optional, Sequence

from config.settings import (
    GMAIL_ADDRESS,
    GMAIL_APP_PASSWORD,
    LOG_LEVEL,
    NOTIFY_EMAIL,
    SCRAPER_LOG_FILE,
    TREND_REPORT_EMAIL,
)


def _collect_secret_values() -> List[str]:
    """Collect configured sensitive values to redact from emitted log records."""
    candidates = [
        GMAIL_APP_PASSWORD,
        GMAIL_ADDRESS,
        TREND_REPORT_EMAIL,
        os.getenv("GMAIL_APP_PASSWORD", ""),
        os.getenv("GMAIL_ADDRESS", ""),
        os.getenv("TREND_REPORT_EMAIL", ""),
    ]
    raw_notify = f"{NOTIFY_EMAIL},{os.getenv('NOTIFY_EMAIL', '')}"
    for entry in raw_notify.split(","):
        if entry.strip():
            candidates.append(entry.strip())

    # Deduplicate and keep longest strings first so partial substrings do not leak.
    unique = {val.strip() for val in candidates if val and val.strip()}
    return sorted(unique, key=len, reverse=True)


class RedactingFilter(logging.Filter):
    """Logging filter that replaces configured credentials and email addresses with [REDACTED]."""

    def __init__(self, extra_secrets: Optional[Sequence[str]] = None):
        super().__init__()
        self._extra_secrets = list(extra_secrets or ())

    def filter(self, record: logging.LogRecord) -> bool:
        secrets = _collect_secret_values()
        for val in self._extra_secrets:
            if val and val.strip() and val.strip() not in secrets:
                secrets.append(val.strip())
        if not secrets:
            return True

        try:
            rendered = record.getMessage()
        except Exception:
            return True

        redacted = rendered
        for secret in secrets:
            if secret in redacted:
                redacted = redacted.replace(secret, "[REDACTED]")
        if redacted != rendered:
            record.msg = redacted
            record.args = ()
        return True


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
        isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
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
