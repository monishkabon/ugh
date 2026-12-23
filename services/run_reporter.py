"""Per-run diagnostic data model, report-mode policy, Discord webhook, and GitHub summary helpers."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
import os
from typing import Any, Dict, List, Optional, Sequence

import requests

from config.settings import DISCORD_WEBHOOK_URL
from scrapers.base import PortalDiagnostic
from utils.logging_config import redact_text

logger = logging.getLogger(__name__)

SEVERITY_HEALTHY = "healthy"
SEVERITY_DEGRADED = "degraded"
SEVERITY_ERROR = "error"

DISCORD_COLOR_HEALTHY = 0x2ECC71   # Green
DISCORD_COLOR_DEGRADED = 0xF39C12  # Orange
DISCORD_COLOR_ERROR = 0xE74C3C     # Red

REPORT_MODE_ALWAYS = "always"
REPORT_MODE_ERRORS = "errors"
REPORT_MODE_NEVER = "never"
VALID_REPORT_MODES = (REPORT_MODE_ALWAYS, REPORT_MODE_ERRORS, REPORT_MODE_NEVER)

MAX_ATTACHMENT_BYTES = 512 * 1024  # 512 KB (safely under Discord's 10 MB upload limit)
_TRUNCATION_HEADER = (
    "[... run log truncated to fit attachment size cap; showing latest entries ...]\n"
)

DISCORD_MAX_CONTENT_LEN = 2000
DISCORD_MAX_TITLE_LEN = 256
DISCORD_MAX_DESC_LEN = 4096
DISCORD_MAX_FIELD_NAME_LEN = 256
DISCORD_MAX_FIELD_VALUE_LEN = 1024
DISCORD_MAX_FOOTER_LEN = 2048
DISCORD_MAX_EMBED_TOTAL = 6000
DISCORD_MAX_FIELDS = 25


@dataclass
class RunErrorRecord:
    """Concise record of a caught failure captured during a single scraper run."""

    stage: str
    error_type: str
    message: str


@dataclass
class RunDiagnosticReport:
    """Structured per-run diagnostic summary produced at the end of run_scraper()."""

    started_at: datetime
    ended_at: datetime
    duration_seconds: float
    trigger: str = "manual"
    mode: str = "normal"
    total_jobs: int = 0
    new_jobs: int = 0
    history_ok: bool = True
    weekly_ok: bool = True
    trend_ok: bool = True
    errors: List[RunErrorRecord] = field(default_factory=list)
    portal_diagnostics: List[PortalDiagnostic] = field(default_factory=list)
    run_log: str = ""

    @property
    def degraded_portals(self) -> List[PortalDiagnostic]:
        return sorted(
            [d for d in self.portal_diagnostics if getattr(d, "is_degraded", False)],
            key=lambda d: d.portal_name.lower(),
        )

    @property
    def failed_stages(self) -> List[str]:
        failed: List[str] = []
        if not self.history_ok:
            failed.append("job_history")
        if not self.weekly_ok:
            failed.append("weekly_report")
        if not self.trend_ok:
            failed.append("trend_report")
        return failed

    @property
    def has_failure(self) -> bool:
        return bool(self.errors) or not (self.history_ok and self.weekly_ok and self.trend_ok)

    @property
    def severity(self) -> str:
        if self.has_failure:
            return SEVERITY_ERROR
        if self.degraded_portals:
            return SEVERITY_DEGRADED
        return SEVERITY_HEALTHY

    @property
    def is_alertable(self) -> bool:
        return self.severity != SEVERITY_HEALTHY

    @property
    def mode_label(self) -> str:
        return f"{self.trigger} / {self.mode}"


def detect_run_trigger(env_event_name: Optional[str] = None) -> str:
    """Resolve run trigger label from GITHUB_EVENT_NAME or default to 'manual'."""
    raw = (
        env_event_name
        if env_event_name is not None
        else os.getenv("GITHUB_EVENT_NAME", "")
    )
    cleaned = (raw or "").strip()
    return cleaned if cleaned else "manual"


def resolve_report_mode(
    explicit_value: Optional[str],
    env_var: str,
    default: str,
) -> str:
    """Resolve and validate a report mode ('always', 'errors', 'never')."""
    raw = explicit_value if explicit_value is not None else os.getenv(env_var, "")
    candidate = (raw or "").strip().lower()
    if not candidate:
        return default
    if candidate in VALID_REPORT_MODES:
        return candidate
    logger.warning(
        f"Invalid report mode '{redact_text(candidate)}' for {env_var}; falling back to '{default}'."
    )
    return default


def should_send_report(
    mode: str,
    is_dry_run: bool,
    report: RunDiagnosticReport,
    explicit_override: bool = False,
) -> bool:
    """Return True when a report channel should dispatch for this run."""
    normalized = (mode or "").strip().lower()
    if normalized == REPORT_MODE_NEVER:
        return False
    if is_dry_run and not explicit_override:
        return False
    if normalized == REPORT_MODE_ALWAYS:
        return True
    if normalized == REPORT_MODE_ERRORS:
        return report.is_alertable
    return False


def truncate_log_attachment(
    log_text: str,
    max_bytes: int = MAX_ATTACHMENT_BYTES,
    extra_secrets: Optional[Sequence[str]] = None,
) -> bytes:
    """Encode redacted run log to UTF-8 bytes capped safely below Discord's 10 MB limit."""
    if not log_text or not log_text.strip() or max_bytes <= 0:
        return b""

    redacted = redact_text(log_text, extra_secrets=extra_secrets)
    encoded = redacted.encode("utf-8")
    if len(encoded) <= max_bytes:
        return encoded

    header_bytes = _TRUNCATION_HEADER.encode("utf-8")
    if max_bytes <= len(header_bytes):
        return encoded[-max_bytes:].decode("utf-8", errors="ignore").encode("utf-8")

    budget = max_bytes - len(header_bytes)
    tail_text = encoded[-budget:].decode("utf-8", errors="ignore")
    newline_idx = tail_text.find("\n")
    if 0 <= newline_idx < len(tail_text) - 1:
        tail_text = tail_text[newline_idx + 1 :]
    return header_bytes + tail_text.encode("utf-8")


def _truncate_str(value: str, limit: int, suffix: str = "… (truncated)") -> str:
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    if limit <= len(suffix):
        return value[:limit]
    return value[: limit - len(suffix)] + suffix


def compute_embed_total_chars(embed: Dict[str, Any]) -> int:
    """Compute total character count across all Discord embed text fields."""
    total = len(str(embed.get("title", "") or ""))
    total += len(str(embed.get("description", "") or ""))
    footer = embed.get("footer") or {}
    total += len(str(footer.get("text", "") or ""))
    author = embed.get("author") or {}
    total += len(str(author.get("name", "") or ""))
    for fld in embed.get("fields") or []:
        total += len(str(fld.get("name", "") or ""))
        total += len(str(fld.get("value", "") or ""))
    return total


def enforce_discord_limits(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministically enforce Discord content, per-field, and 6000-char embed limits."""
    result: Dict[str, Any] = {}
    if "content" in payload and payload["content"] is not None:
        result["content"] = _truncate_str(str(payload["content"]), DISCORD_MAX_CONTENT_LEN)

    bounded_embeds: List[Dict[str, Any]] = []
    for raw_embed in payload.get("embeds") or []:
        embed: Dict[str, Any] = dict(raw_embed)
        if "title" in embed and embed["title"] is not None:
            embed["title"] = _truncate_str(str(embed["title"]), DISCORD_MAX_TITLE_LEN)
        if "description" in embed and embed["description"] is not None:
            embed["description"] = _truncate_str(str(embed["description"]), DISCORD_MAX_DESC_LEN)
        if isinstance(embed.get("footer"), dict):
            footer = dict(embed["footer"])
            if "text" in footer and footer["text"] is not None:
                footer["text"] = _truncate_str(str(footer["text"]), DISCORD_MAX_FOOTER_LEN)
            embed["footer"] = footer
        if isinstance(embed.get("author"), dict):
            author = dict(embed["author"])
            if "name" in author and author["name"] is not None:
                author["name"] = _truncate_str(str(author["name"]), DISCORD_MAX_TITLE_LEN)
            embed["author"] = author

        raw_fields = list(embed.get("fields") or [])[:DISCORD_MAX_FIELDS]
        bounded_fields: List[Dict[str, Any]] = []
        for fld in raw_fields:
            name = _truncate_str(str(fld.get("name", "") or "Field"), DISCORD_MAX_FIELD_NAME_LEN)
            val = _truncate_str(str(fld.get("value", "") or "—"), DISCORD_MAX_FIELD_VALUE_LEN)
            bounded_fields.append(
                {
                    "name": name or "Field",
                    "value": val or "—",
                    "inline": bool(fld.get("inline", False)),
                }
            )
        if bounded_fields or "fields" in embed:
            embed["fields"] = bounded_fields

        while compute_embed_total_chars(embed) > DISCORD_MAX_EMBED_TOTAL:
            excess = compute_embed_total_chars(embed) - DISCORD_MAX_EMBED_TOTAL
            desc = str(embed.get("description", "") or "")
            fields = embed.get("fields") or []
            footer_text = str((embed.get("footer") or {}).get("text", "") or "")

            if len(desc) > 128:
                target_len = max(128, len(desc) - excess - 20)
                embed["description"] = _truncate_str(desc, target_len)
                continue

            shrinkable = [f for f in fields if len(f["value"]) > 48]
            if shrinkable:
                longest = max(shrinkable, key=lambda f: len(f["value"]))
                target_len = max(48, len(longest["value"]) - excess - 20)
                longest["value"] = _truncate_str(longest["value"], target_len)
                continue

            if len(footer_text) > 48:
                target_len = max(48, len(footer_text) - excess - 20)
                embed["footer"]["text"] = _truncate_str(footer_text, target_len)
                continue

            if fields:
                fields.pop()
                continue

            if desc:
                embed["description"] = _truncate_str(desc, max(0, len(desc) - excess))
            break

        bounded_embeds.append(embed)

    result["embeds"] = bounded_embeds
    return result


def _format_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _build_error_lines(
    report: RunDiagnosticReport,
    extra_secrets: Optional[Sequence[str]] = None,
) -> List[str]:
    lines: List[str] = []
    recorded_stages = set()
    for err in report.errors:
        recorded_stages.add(err.stage)
        stage = redact_text(err.stage, extra_secrets=extra_secrets)
        err_type = redact_text(err.error_type, extra_secrets=extra_secrets)
        msg = redact_text(err.message, extra_secrets=extra_secrets)
        lines.append(f"• [{stage}] {err_type}: {msg}")
    for failed_stage in report.failed_stages:
        if failed_stage not in recorded_stages:
            lines.append(f"• [{failed_stage}] Stage outcome reported failure")
    return lines


def _build_degraded_lines(
    report: RunDiagnosticReport,
    extra_secrets: Optional[Sequence[str]] = None,
) -> List[str]:
    lines: List[str] = []
    for diag in report.degraded_portals:
        http_part = f"HTTP {diag.http_status}" if diag.http_status is not None else "HTTP n/a"
        note = redact_text(diag.message or "", extra_secrets=extra_secrets).strip()
        note_part = f" — {note}" if note else ""
        portal = redact_text(diag.portal_name, extra_secrets=extra_secrets)
        lines.append(f"• {portal} [{diag.status}, {http_part}]{note_part}")
    return lines


def build_discord_payload(
    report: RunDiagnosticReport,
    extra_secrets: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Build a color-coded, redacted, size-bounded Discord webhook embed payload."""
    sev = report.severity
    if sev == SEVERITY_ERROR:
        color = DISCORD_COLOR_ERROR
        status_label = "Error"
        title = "🚨 Scraper Run: Error"
    elif sev == SEVERITY_DEGRADED:
        color = DISCORD_COLOR_DEGRADED
        status_label = "Degraded"
        title = f"⚠️ Scraper Run: Degraded ({len(report.degraded_portals)} portal(s))"
    else:
        color = DISCORD_COLOR_HEALTHY
        status_label = "Healthy"
        title = "✅ Scraper Run: Healthy"

    mode_label = redact_text(report.mode_label, extra_secrets=extra_secrets)
    description = (
        f"Completed `{mode_label}` run in **{report.duration_seconds:.2f}s** — "
        f"**{report.total_jobs}** matching job(s), **{report.new_jobs}** new."
    )

    stage_health = (
        "All OK"
        if not report.failed_stages
        else f"Failed: {', '.join(report.failed_stages)}"
    )
    error_lines = _build_error_lines(report, extra_secrets=extra_secrets)
    degraded_lines = _build_degraded_lines(report, extra_secrets=extra_secrets)

    fields = [
        {"name": "Status", "value": status_label, "inline": True},
        {"name": "Duration", "value": f"{report.duration_seconds:.2f}s", "inline": True},
        {"name": "Trigger / Mode", "value": mode_label, "inline": True},
        {
            "name": "Jobs (Total / New)",
            "value": f"Total: {report.total_jobs} | New: {report.new_jobs}",
            "inline": True,
        },
        {"name": "Stage Health", "value": stage_health, "inline": True},
        {
            "name": "Portals Checked",
            "value": f"{len(report.portal_diagnostics)} ({len(report.degraded_portals)} degraded)",
            "inline": True,
        },
        {
            "name": "Errors / Exceptions",
            "value": "\n".join(error_lines) if error_lines else "None",
            "inline": False,
        },
        {
            "name": "Degraded Portals",
            "value": "\n".join(degraded_lines) if degraded_lines else "None",
            "inline": False,
        },
    ]

    raw_payload: Dict[str, Any] = {
        "embeds": [
            {
                "title": title,
                "description": description,
                "color": color,
                "fields": fields,
                "footer": {"text": f"Ended {_format_utc(report.ended_at)}"},
            }
        ]
    }
    return enforce_discord_limits(raw_payload)


def send_discord_run_report(
    report: RunDiagnosticReport,
    webhook_url: Optional[str] = None,
    timeout: int = 15,
) -> bool:
    """Post per-run diagnostic embed and optional redacted run-report.log to Discord."""
    raw_url = (
        webhook_url
        if webhook_url is not None
        else (os.getenv("DISCORD_WEBHOOK_URL", "") or DISCORD_WEBHOOK_URL)
    )
    resolved_url = (raw_url or "").strip()
    if not resolved_url:
        logger.info("Discord run report skipped: DISCORD_WEBHOOK_URL is not configured.")
        return False

    try:
        payload = build_discord_payload(report, extra_secrets=[resolved_url])
        attachment_bytes = truncate_log_attachment(
            report.run_log,
            extra_secrets=[resolved_url],
        )

        if attachment_bytes:
            response = requests.post(
                resolved_url,
                data={"payload_json": json.dumps(payload)},
                files={
                    "files[0]": (
                        "run-report.log",
                        attachment_bytes,
                        "text/plain; charset=utf-8",
                    )
                },
                timeout=timeout,
            )
        else:
            response = requests.post(
                resolved_url,
                json=payload,
                timeout=timeout,
            )

        status_code = getattr(response, "status_code", 0)
        if isinstance(status_code, int) and 200 <= status_code < 300:
            logger.info("✅ Discord run diagnostic report sent.")
            return True

        preview = redact_text(
            str(getattr(response, "text", "") or "")[:300],
            extra_secrets=[resolved_url],
        )
        logger.warning(f"Discord run report returned HTTP {status_code}: {preview}")
        return False
    except Exception as exc:
        safe_err = redact_text(str(exc), extra_secrets=[resolved_url])
        logger.warning(f"Discord run report delivery failed: {safe_err}")
        return False


def _escape_md_cell(value: str) -> str:
    cleaned = redact_text(value or "")
    return cleaned.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def format_github_step_summary(report: RunDiagnosticReport) -> str:
    """Render a concise Markdown diagnostic summary and per-portal table for GitHub Actions."""
    sev = report.severity
    if sev == SEVERITY_ERROR:
        heading = "## 🚨 Internship Scraper Run Summary — Error"
        status_label = "Error"
    elif sev == SEVERITY_DEGRADED:
        heading = "## ⚠️ Internship Scraper Run Summary — Degraded"
        status_label = "Degraded"
    else:
        heading = "## ✅ Internship Scraper Run Summary — Healthy"
        status_label = "Healthy"

    error_lines = _build_error_lines(report)
    degraded_lines = _build_degraded_lines(report)

    lines = [
        heading,
        "",
        f"- **Status**: `{status_label}`",
        f"- **Trigger / Mode**: `{_escape_md_cell(report.mode_label)}`",
        f"- **Duration**: `{report.duration_seconds:.2f}s` ({_format_utc(report.started_at)} → {_format_utc(report.ended_at)})",
        f"- **Matching Jobs**: **{report.total_jobs}** total | **{report.new_jobs}** new",
        (
            f"- **Stage Health**: `history_ok={report.history_ok}`, "
            f"`weekly_ok={report.weekly_ok}`, `trend_ok={report.trend_ok}`"
        ),
        "",
        "### Errors / Exceptions",
    ]
    if error_lines:
        lines.extend(redact_text(line).replace("\r", " ").replace("\n", " ") for line in error_lines)
    else:
        lines.append("None")

    lines.extend(["", "### Degraded Portals"])
    if degraded_lines:
        lines.extend(
            redact_text(line).replace("\r", " ").replace("\n", " ") for line in degraded_lines
        )
    else:
        lines.append("None")

    lines.extend(["", "### Per-Portal Diagnostics"])
    sorted_diags = sorted(report.portal_diagnostics, key=lambda d: d.portal_name.lower())
    if not sorted_diags:
        lines.append("_No portal diagnostics recorded._")
    else:
        lines.extend(
            [
                "| Portal | Status | HTTP | Raw | Matched | Intern | Entry | Details | Note |",
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for diag in sorted_diags:
            http_val = str(diag.http_status) if diag.http_status is not None else "n/a"
            note_val = _escape_md_cell(diag.message) or "—"
            portal_val = _escape_md_cell(diag.portal_name)
            status_val = _escape_md_cell(diag.status)
            lines.append(
                f"| {portal_val} | `{status_val}` | {http_val} | {diag.raw_count} | "
                f"{diag.total_matched} | {diag.matched_internships} | {diag.matched_entry_level} | "
                f"{diag.detail_fetches_used} | {note_val} |"
            )

    return "\n".join(lines) + "\n"


def write_github_step_summary(
    report: RunDiagnosticReport,
    summary_path: Optional[str] = None,
) -> bool:
    """Append Markdown run summary to GITHUB_STEP_SUMMARY when configured."""
    target = (
        summary_path
        if summary_path is not None
        else os.getenv("GITHUB_STEP_SUMMARY", "")
    )
    resolved_path = (target or "").strip()
    if not resolved_path:
        return False

    try:
        markdown = format_github_step_summary(report)
        with open(resolved_path, "a", encoding="utf-8") as handle:
            handle.write(markdown)
        return True
    except OSError as exc:
        logger.warning(f"Failed to write GitHub step summary: {redact_text(str(exc))}")
        return False
