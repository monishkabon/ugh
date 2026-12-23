from datetime import datetime, timezone
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import html
import logging
import re
import smtplib
from typing import List, Optional, Union

from config.settings import (
    GMAIL_ADDRESS,
    GMAIL_APP_PASSWORD,
    NOTIFY_EMAIL,
    TREND_REPORT_EMAIL,
)
from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP, Job
from services.job_history import ALERT_TYPE_UNKNOWN
from services.run_reporter import (
    SEVERITY_DEGRADED,
    SEVERITY_ERROR,
    RunDiagnosticReport,
    truncate_log_attachment,
)
from services.trend_report import (
    ALL_CATEGORIES_KEY,
    TrendReport,
    WeeklyReport,
    format_comparison_text,
)
from utils.logging_config import redact_text
from utils.role_categories import ROLE_CATEGORIES

logger = logging.getLogger(__name__)

_SINGLE_EMAIL_RE = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")


def _extract_job_fields(job: Union[Job, dict]) -> tuple[str, str, str, str, str]:
    """Extract (title, company, url, source, alert_type) from a Job or dict."""
    if isinstance(job, Job):
        return (
            (job.title or "").strip(),
            (job.company or "").strip(),
            (job.url or "").strip(),
            (job.source or "").strip(),
            job.alert_type or ALERT_TYPE_INTERNSHIP,
        )
    return (
        str(job.get("title", "") or "").strip(),
        str(job.get("company", "") or "").strip(),
        str(job.get("url", "") or "").strip(),
        str(job.get("source", "") or "").strip(),
        str(job.get("alert_type", ALERT_TYPE_INTERNSHIP) or ALERT_TYPE_INTERNSHIP),
    )


def _partition_jobs(
    new_jobs: List[Union[Job, dict]],
) -> tuple[List[tuple[str, str, str, str]], List[tuple[str, str, str, str]]]:
    """Group valid jobs into deduplicated (internships, entry_level) lists with internship precedence."""
    parsed_items = []
    for job in new_jobs:
        title, company, url, source, alert_type = _extract_job_fields(job)
        if not title or not url:
            continue
        identity = Job.compute_job_id(title, company, url)
        parsed_items.append((identity, title, company, url, source, alert_type))

    internships: List[tuple[str, str, str, str]] = []
    internship_ids: set[str] = set()
    for identity, title, company, url, source, alert_type in parsed_items:
        if alert_type != ALERT_TYPE_ENTRY_LEVEL and identity not in internship_ids:
            internship_ids.add(identity)
            internships.append((title, company, url, source))

    entry_level: List[tuple[str, str, str, str]] = []
    entry_ids: set[str] = set()
    for identity, title, company, url, source, alert_type in parsed_items:
        if (
            alert_type == ALERT_TYPE_ENTRY_LEVEL
            and identity not in internship_ids
            and identity not in entry_ids
        ):
            entry_ids.add(identity)
            entry_level.append((title, company, url, source))

    return internships, entry_level


def _render_job_table(rows_data: List[tuple[str, str, str, str]]) -> str:
    """Render an HTML table for a list of (title, company, url, source) tuples."""
    job_rows = ""
    for i, (title, company, url, source) in enumerate(rows_data, 1):
        display_company = f" @ {company}" if company and company != source else ""
        job_rows += f"""
        <tr style="border-bottom: 1px solid #e0e0e0;">
            <td style="padding: 12px 8px; font-weight: bold; color: #1a1a2e; width: 30px;">{i}</td>
            <td style="padding: 12px 8px;">
                <a href="{url}" style="color: #0066cc; text-decoration: none; font-weight: 600;">
                    {title}
                </a>
                <span style="color: #666; font-size: 12px;">{display_company}</span>
            </td>
            <td style="padding: 12px 8px; color: #555;">{source}</td>
        </tr>"""

    return f"""
            <table style="width: 100%; border-collapse: collapse; font-size: 14px;">
                <thead>
                    <tr style="background: #f1f3f5; text-align: left;">
                        <th style="padding: 10px 8px; width: 30px;">#</th>
                        <th style="padding: 10px 8px;">Position</th>
                        <th style="padding: 10px 8px;">Source</th>
                    </tr>
                </thead>
                <tbody>
                    {job_rows}
                </tbody>
            </table>"""


def format_job_message(new_jobs: List[Union[Job, dict]]) -> str:
    """Format matched jobs into an HTML email body."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    internships, entry_level = _partition_jobs(new_jobs)

    internship_section = (
        f'<p style="color: #333; font-size: 16px; margin-top: 0;">Found <strong>{len(internships)}</strong> new internship posting(s):</p>'
        + (_render_job_table(internships) if internships else '<p style="color: #666; font-size: 14px; margin-top: 0;">No new internship postings found in this run.</p>')
    )

    entry_level_body = (
        f'<p style="color: #333; font-size: 15px; margin-top: 0;">Found <strong>{len(entry_level)}</strong> new entry-level job posting(s):</p>'
        + _render_job_table(entry_level)
        if entry_level
        else '<p style="color: #666; font-size: 14px; margin-top: 0;">No matching entry-level jobs found in this run.</p>'
    )
    entry_level_section = f"""
            <h2 style="margin: 24px 0 8px; font-size: 18px; color: #1a1a2e; border-top: 1px solid #e0e0e0; padding-top: 18px;">💼 Entry-Level Jobs</h2>
            {entry_level_body}"""

    html_body = f"""
    <div style="font-family: 'Segoe UI', Arial, sans-serif; max-width: 650px; margin: 0 auto; background: #f8f9fa; padding: 20px; border-radius: 12px;">
        <div style="color: #d32f2f; font-size: 11px; line-height: 1.5; text-align: center; margin-bottom: 12px; padding: 8px 14px; background-color: #fef2f2; border: 1px solid #fee2e2; border-radius: 6px;">
            ⚠️ <strong>Disclaimer / Scam Warning:</strong> Legitimate employers will never ask for payment, registration fees, or sensitive financial information during the hiring process. Always verify job postings independently and stay cautious of fraudulent offers. beware besafe :)
        </div>
        <div style="background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); color: white; padding: 24px; border-radius: 10px 10px 0 0; text-align: center;">
            <h1 style="margin: 0; font-size: 22px;">🔔 Internship Alert</h1>
            <p style="margin: 8px 0 0; opacity: 0.9; font-size: 14px;">{timestamp}</p>
        </div>
        <div style="background: white; padding: 24px; border-radius: 0 0 10px 10px; box-shadow: 0 2px 8px rgba(0,0,0,0.08);">
            {internship_section}
            {entry_level_section}
            <p style="color: #888; font-size: 13px; margin-top: 20px; text-align: center;">Good luck with your applications! 🍀</p>
        </div>
    </div>
    """
    return html_body


def send_email_notification(html_body: str, subject: str = "🔔 New Internship Postings Found!") -> bool:
    """
    Send an email notification via Gmail SMTP.
    Requires a Gmail App Password.
    """
    if not GMAIL_ADDRESS or not GMAIL_APP_PASSWORD:
        logger.warning(
            "Gmail credentials not configured. "
            "Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env"
        )
        return False

    recipient_email = NOTIFY_EMAIL if NOTIFY_EMAIL else GMAIL_ADDRESS
    recipients = [r.strip() for r in recipient_email.split(",") if r.strip()]

    if not recipients:
        logger.warning("No valid recipients configured for notification.")
        return False

    try:
        msg = MIMEMultipart("alternative")
        msg["From"] = GMAIL_ADDRESS
        # Protect recipient privacy: do not expose subscriber addresses in 'To' or 'Cc' headers.
        # Addressing the email to a display name with GMAIL_ADDRESS avoids spam filter penalties
        # for undisclosed recipients while keeping all subscriber emails completely hidden.
        msg["To"] = f"Internship Subscribers <{GMAIL_ADDRESS}>"
        msg["Subject"] = subject

        msg.attach(MIMEText(html_body, "html"))

        # Send via SMTP envelope BCC.
        # Batch chunking (up to 50 recipients per envelope) over a single SMTP connection as a scaling safeguard.
        BATCH_SIZE = 50
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
            for i in range(0, len(recipients), BATCH_SIZE):
                batch = recipients[i : i + BATCH_SIZE]
                server.sendmail(GMAIL_ADDRESS, batch, msg.as_string())

        logger.info(f"✅ Email notification sent to {len(recipients)} recipient(s) (BCC protected)!")
        return True

    except smtplib.SMTPAuthenticationError:
        logger.error(
            "Gmail authentication failed. Check your GMAIL_APP_PASSWORD. "
            "Make sure you're using an App Password, not your regular password."
        )
        return False
    except Exception as e:
        logger.error(f"Email notification error: {e}")
        return False


def _validate_single_trend_recipient(raw_recipient: Optional[str]) -> Optional[str]:
    """Validate that trend reporting targets exactly one personal email address."""
    if not raw_recipient or not isinstance(raw_recipient, str):
        return None
    candidate = raw_recipient.strip()
    if not candidate or "," in candidate or ";" in candidate:
        return None
    if not _SINGLE_EMAIL_RE.match(candidate):
        return None
    return candidate


def format_trend_digest_message(report: TrendReport) -> str:
    """Format a concise HTML summary email body for the monthly trend digest."""
    generated_label = report.generated_at.strftime("%Y-%m-%d %H:%M UTC")

    if report.total_observations == 0 or report.history_start_at is None:
        return f"""
        <div style="font-family:Arial,sans-serif;max-width:680px;margin:0 auto;padding:20px;background:#f8fafc;color:#1e293b;">
            <div style="background:#0f172a;color:#ffffff;padding:20px;border-radius:10px 10px 0 0;">
                <h1 style="margin:0;font-size:20px;">📊 Monthly Job Posting Trends Digest</h1>
                <p style="margin:6px 0 0;font-size:13px;opacity:0.85;">Generated: {html.escape(generated_label)}</p>
            </div>
            <div style="background:#ffffff;padding:20px;border:1px solid #e2e8f0;border-radius:0 0 10px 10px;">
                <div style="padding:14px;background:#fffbeb;border:1px solid #fcd34d;border-radius:6px;margin-bottom:14px;">
                    <strong>No Observation Data Yet:</strong> No relevant job postings have been recorded in trend history.
                    Trends will appear once postings are observed. Earlier activity before trend recording began is not backfilled.
                </div>
                <p style="font-size:13px;color:#475569;margin:0;">
                    Note: Dates represent when postings are first observed in UTC (not necessarily employer publish dates),
                    and counts measure newly discovered postings rather than historical open-job inventory.
                    The attached <code>job-posting-trends.html</code> file includes the full explanation.
                </p>
            </div>
        </div>
        """

    history_start_label = report.history_start_at.strftime("%Y-%m-%d %H:%M UTC")
    overall_weekly = report.weekly_summaries[ALL_CATEGORIES_KEY]
    overall_monthly = report.monthly_summaries[ALL_CATEGORIES_KEY]
    overall_comp = report.weekly_comparisons[ALL_CATEGORIES_KEY]

    weekly_peaks = ", ".join(p.display_label for p in overall_weekly.peak_periods)
    weekly_quiets = ", ".join(p.display_label for p in overall_weekly.quiet_periods)
    monthly_peaks = ", ".join(p.display_label for p in overall_monthly.peak_periods)
    monthly_quiets = ", ".join(p.display_label for p in overall_monthly.quiet_periods)

    cat_items = []
    for cat in ROLE_CATEGORIES:
        cat_summary = report.weekly_summaries[cat]
        cat_peaks = ", ".join(p.display_label for p in cat_summary.peak_periods)
        cat_quiets = ", ".join(p.display_label for p in cat_summary.quiet_periods)
        cat_comp = format_comparison_text(report.weekly_comparisons[cat])
        cat_items.append(
            f"<li style='margin-bottom:8px;'><strong>{html.escape(cat)}</strong> "
            f"(Total: {cat_summary.total_count}): "
            f"Peak {cat_summary.peak_count} [{html.escape(cat_peaks)}]; "
            f"Quiet {cat_summary.quiet_count} [{html.escape(cat_quiets)}]<br/>"
            f"<span style='color:#475569;font-size:12px;'>{html.escape(cat_comp)}</span></li>"
        )

    return f"""
    <div style="font-family:Arial,sans-serif;max-width:680px;margin:0 auto;padding:20px;background:#f8fafc;color:#1e293b;">
        <div style="background:#0f172a;color:#ffffff;padding:20px;border-radius:10px 10px 0 0;">
            <h1 style="margin:0;font-size:20px;">📊 Monthly Job Posting Trends Digest</h1>
            <p style="margin:6px 0 0;font-size:13px;opacity:0.85;">
                Generated: {html.escape(generated_label)} | History starts: {html.escape(history_start_label)}
            </p>
        </div>
        <div style="background:#ffffff;padding:20px;border:1px solid #e2e8f0;border-radius:0 0 10px 10px;">
            <p style="margin-top:0;font-size:14px;">
                Unique relevant postings recorded since history began: <strong>{report.total_observations}</strong>.
            </p>
            <div style="padding:12px 14px;background:#f1f5f9;border-radius:6px;margin-bottom:14px;font-size:13px;line-height:1.6;">
                <div><strong>Weekly Peak(s):</strong> {overall_weekly.peak_count} ({html.escape(weekly_peaks)})</div>
                <div><strong>Weekly Quietest:</strong> {overall_weekly.quiet_count} ({html.escape(weekly_quiets)})</div>
                <div><strong>Monthly Peak(s):</strong> {overall_monthly.peak_count} ({html.escape(monthly_peaks)})</div>
                <div><strong>Monthly Quietest:</strong> {overall_monthly.quiet_count} ({html.escape(monthly_quiets)})</div>
                <div><strong>Weekly Comparison:</strong> {html.escape(format_comparison_text(overall_comp))}</div>
            </div>
            <h2 style="font-size:15px;margin:14px 0 8px;">By Role Category (Weekly)</h2>
            <ul style="padding-left:18px;font-size:13px;line-height:1.5;margin:0 0 14px;">
                {''.join(cat_items)}
            </ul>
            <p style="font-size:12px;color:#475569;margin:0;">
                <strong>What this measures:</strong> Dates show when postings were first observed in UTC (not necessarily
                employer publish dates). Counts reflect newly observed unique postings, not historical open-job inventory.
                Open the attached <code>job-posting-trends.html</code> file for weekly and monthly line charts.
            </p>
        </div>
    </div>
    """


def send_trend_report_email(
    report: TrendReport,
    recipient: Optional[str] = None,
    subject: str = "📊 Monthly Job Posting Trends Digest",
    attachment_filename: str = "job-posting-trends.html",
) -> bool:
    """
    Send the monthly trend digest and HTML chart attachment ONLY to the dedicated personal recipient.
    Never falls back to or reuses NOTIFY_EMAIL.
    """
    if not GMAIL_ADDRESS or not GMAIL_APP_PASSWORD:
        logger.error(
            "Trend digest failed: Gmail credentials not configured. "
            "Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD."
        )
        return False

    configured_recipient = TREND_REPORT_EMAIL if recipient is None else recipient
    personal_recipient = _validate_single_trend_recipient(configured_recipient)
    if not personal_recipient:
        logger.error(
            "Trend digest aborted: TREND_REPORT_EMAIL must be set to one valid personal email address. "
            "Refusing to fall back to NOTIFY_EMAIL."
        )
        return False

    try:
        msg = MIMEMultipart("mixed")
        msg["From"] = GMAIL_ADDRESS
        msg["To"] = personal_recipient
        msg["Subject"] = subject

        summary_html = format_trend_digest_message(report)
        msg.attach(MIMEText(summary_html, "html", "utf-8"))

        attachment = MIMEText(report.html_report, "html", "utf-8")
        attachment.add_header("Content-Disposition", "attachment", filename=attachment_filename)
        msg.attach(attachment)

        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
            server.sendmail(GMAIL_ADDRESS, [personal_recipient], msg.as_string())

        logger.info(f"✅ Monthly trend digest sent to personal recipient {personal_recipient}!")
        return True

    except smtplib.SMTPAuthenticationError:
        logger.error(
            "Trend digest failed: Gmail authentication failed. Check your GMAIL_APP_PASSWORD."
        )
        return False
    except Exception as e:
        logger.error(f"Trend digest email error: {e}")
        return False


def format_weekly_report_message(report: WeeklyReport) -> str:
    """Format a concise HTML summary email body for the Monday weekly job report."""
    generated_label = report.generated_at.strftime("%Y-%m-%d %H:%M UTC")

    if report.total_observations == 0 or report.history_start_at is None or report.target_week is None:
        return f"""
        <div style="font-family:Arial,sans-serif;max-width:680px;margin:0 auto;padding:20px;background:#f8fafc;color:#1e293b;">
            <div style="background:#0f172a;color:#ffffff;padding:20px;border-radius:10px 10px 0 0;">
                <h1 style="margin:0;font-size:20px;">📊 Weekly Job Posting Report</h1>
                <p style="margin:6px 0 0;font-size:13px;opacity:0.85;">Generated: {html.escape(generated_label)}</p>
            </div>
            <div style="background:#ffffff;padding:20px;border:1px solid #e2e8f0;border-radius:0 0 10px 10px;">
                <div style="padding:14px;background:#fffbeb;border:1px solid #fcd34d;border-radius:6px;margin-bottom:14px;">
                    <strong>No Observation Data Yet:</strong> No qualifying job postings have been recorded in observation history.
                    Weekly summaries will appear once postings are observed.
                </div>
                <p style="font-size:13px;color:#475569;margin:0;">
                    Dates represent first-observed UTC timestamps (not necessarily employer publish dates), and counts measure
                    newly observed unique postings. See the attached <code>weekly-job-report.html</code> file for details.
                </p>
            </div>
        </div>
        """

    history_start_label = report.history_start_at.strftime("%Y-%m-%d %H:%M UTC")
    week_label = report.target_week.display_label
    intern_cnt = report.target_week_by_alert_type.get(ALERT_TYPE_INTERNSHIP, 0)
    entry_cnt = report.target_week_by_alert_type.get(ALERT_TYPE_ENTRY_LEVEL, 0)
    unknown_cnt = report.target_week_by_alert_type.get(ALERT_TYPE_UNKNOWN, 0)
    unknown_part = f" | Legacy/Unknown: <strong>{unknown_cnt}</strong>" if unknown_cnt > 0 else ""
    comp_text = (
        format_comparison_text(report.weekly_comparison)
        if report.weekly_comparison is not None
        else "Comparison not yet available"
    )

    cat_items = "".join(
        f"<li><strong>{html.escape(cat)}:</strong> {report.target_week_by_category.get(cat, 0)}</li>"
        for cat in ROLE_CATEGORIES
    )
    if report.target_week_by_source:
        src_items = "".join(
            f"<li><strong>{html.escape(src)}:</strong> {cnt}</li>"
            for src, cnt in report.target_week_by_source.items()
        )
    else:
        src_items = "<li>No new qualifying postings observed in target week.</li>"

    return f"""
    <div style="font-family:Arial,sans-serif;max-width:680px;margin:0 auto;padding:20px;background:#f8fafc;color:#1e293b;">
        <div style="background:#0f172a;color:#ffffff;padding:20px;border-radius:10px 10px 0 0;">
            <h1 style="margin:0;font-size:20px;">📊 Weekly Job Posting Report</h1>
            <p style="margin:6px 0 0;font-size:13px;opacity:0.85;">
                Week: {html.escape(week_label)} | Generated: {html.escape(generated_label)}
            </p>
        </div>
        <div style="background:#ffffff;padding:20px;border:1px solid #e2e8f0;border-radius:0 0 10px 10px;">
            <div style="padding:12px 14px;background:#f1f5f9;border-radius:6px;margin-bottom:14px;font-size:13px;line-height:1.6;">
                <div><strong>Target Week (UTC):</strong> {html.escape(week_label)}</div>
                <div><strong>Week Total:</strong> <strong>{report.target_week_total}</strong>
                    (Internships: <strong>{intern_cnt}</strong> | Entry-Level: <strong>{entry_cnt}</strong>{unknown_part})
                </div>
                <div><strong>Comparison:</strong> {html.escape(comp_text)}</div>
                <div><strong>All-Time Observed Since {html.escape(history_start_label)}:</strong> {report.total_observations}</div>
            </div>
            <h2 style="font-size:15px;margin:14px 0 6px;">By Role Category ({html.escape(week_label)})</h2>
            <ul style="padding-left:18px;font-size:13px;line-height:1.5;margin:0 0 14px;">{cat_items}</ul>
            <h2 style="font-size:15px;margin:14px 0 6px;">By Source Portal ({html.escape(week_label)})</h2>
            <ul style="padding-left:18px;font-size:13px;line-height:1.5;margin:0 0 14px;">{src_items}</ul>
            <p style="font-size:12px;color:#475569;margin:0;">
                <strong>What this measures:</strong> Dates reflect first-observed UTC timestamps (not necessarily employer publish dates).
                Counts measure newly observed unique qualifying postings rather than open-job inventory. Open the attached
                <code>weekly-job-report.html</code> file for the full logged job list and multi-week chart.
            </p>
        </div>
    </div>
    """


def send_weekly_report_email(
    report: WeeklyReport,
    recipient: Optional[str] = None,
    subject: Optional[str] = None,
    attachment_filename: str = "weekly-job-report.html",
) -> bool:
    """
    Send the dedicated Monday weekly job report and HTML attachment ONLY to the personal recipient.
    Never falls back to or reuses NOTIFY_EMAIL.
    """
    if not GMAIL_ADDRESS or not GMAIL_APP_PASSWORD:
        logger.error(
            "Weekly report failed: Gmail credentials not configured. "
            "Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD."
        )
        return False

    configured_recipient = TREND_REPORT_EMAIL if recipient is None else recipient
    personal_recipient = _validate_single_trend_recipient(configured_recipient)
    if not personal_recipient:
        logger.error(
            "Weekly report aborted: TREND_REPORT_EMAIL must be set to one valid personal email address. "
            "Refusing to fall back to NOTIFY_EMAIL."
        )
        return False

    resolved_subject = subject or (
        f"📊 Weekly Job Posting Report ({report.target_week.display_label})"
        if report.target_week is not None
        else "📊 Weekly Job Posting Report"
    )

    try:
        msg = MIMEMultipart("mixed")
        msg["From"] = GMAIL_ADDRESS
        msg["To"] = personal_recipient
        msg["Subject"] = resolved_subject

        summary_html = format_weekly_report_message(report)
        msg.attach(MIMEText(summary_html, "html", "utf-8"))

        attachment = MIMEText(report.html_report, "html", "utf-8")
        attachment.add_header("Content-Disposition", "attachment", filename=attachment_filename)
        msg.attach(attachment)

        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
            server.sendmail(GMAIL_ADDRESS, [personal_recipient], msg.as_string())

        logger.info(f"✅ Weekly job report sent to personal recipient {personal_recipient}!")
        return True

    except smtplib.SMTPAuthenticationError:
        logger.error(
            "Weekly report failed: Gmail authentication failed. Check your GMAIL_APP_PASSWORD."
        )
        return False
    except Exception as e:
        logger.error(f"Weekly report email error: {e}")
        return False


def _notifier_secrets() -> List[str]:
    secrets = [GMAIL_APP_PASSWORD, GMAIL_ADDRESS, TREND_REPORT_EMAIL]
    for entry in (NOTIFY_EMAIL or "").split(","):
        if entry.strip():
            secrets.append(entry.strip())
    return [s for s in secrets if s]


def _escape_redacted(text: str) -> str:
    return html.escape(redact_text(text or "", extra_secrets=_notifier_secrets()))


def format_run_report_message(report: RunDiagnosticReport) -> str:
    """Format a concise HTML diagnostic summary email body for a single scraper run."""
    sev = report.severity
    if sev == SEVERITY_ERROR:
        banner_bg = "#dc2626"
        heading = "🚨 Scraper Run Report — Error"
        status_label = "Error"
    elif sev == SEVERITY_DEGRADED:
        banner_bg = "#d97706"
        heading = "⚠️ Scraper Run Report — Degraded"
        status_label = "Degraded"
    else:
        banner_bg = "#16a34a"
        heading = "✅ Scraper Run Report — Healthy"
        status_label = "Healthy"

    started_utc = (
        report.started_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        if report.started_at.tzinfo is not None
        else report.started_at.strftime("%Y-%m-%d %H:%M:%S UTC")
    )
    ended_utc = (
        report.ended_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        if report.ended_at.tzinfo is not None
        else report.ended_at.strftime("%Y-%m-%d %H:%M:%S UTC")
    )
    stage_health = (
        "All OK"
        if not report.failed_stages
        else f"Failed: {', '.join(report.failed_stages)}"
    )

    error_items: List[str] = []
    recorded_stages = set()
    for err in report.errors:
        recorded_stages.add(err.stage)
        error_items.append(
            f"<li><strong>{_escape_redacted(err.stage)}</strong> "
            f"({_escape_redacted(err.error_type)}): {_escape_redacted(err.message)}</li>"
        )
    for failed_stage in report.failed_stages:
        if failed_stage not in recorded_stages:
            error_items.append(
                f"<li><strong>{_escape_redacted(failed_stage)}</strong>: Stage outcome reported failure.</li>"
            )
    errors_html = (
        f"<ul style='padding-left:18px;font-size:13px;line-height:1.5;margin:0 0 14px;'>{''.join(error_items)}</ul>"
        if error_items
        else "<p style='font-size:13px;color:#475569;margin:0 0 14px;'>None</p>"
    )

    degraded_items: List[str] = []
    for diag in report.degraded_portals:
        http_part = f"HTTP {diag.http_status}" if diag.http_status is not None else "HTTP n/a"
        note_part = f" — {_escape_redacted(diag.message)}" if diag.message else ""
        degraded_items.append(
            f"<li><strong>{_escape_redacted(diag.portal_name)}</strong> "
            f"[{_escape_redacted(diag.status)}, {html.escape(http_part)}]{note_part}</li>"
        )
    degraded_html = (
        f"<ul style='padding-left:18px;font-size:13px;line-height:1.5;margin:0 0 14px;'>{''.join(degraded_items)}</ul>"
        if degraded_items
        else "<p style='font-size:13px;color:#475569;margin:0 0 14px;'>None</p>"
    )

    attachment_note = (
        "See attached <code>run-report.log</code> for this run's redacted diagnostic log."
        if report.run_log and report.run_log.strip()
        else "No log lines were captured for this run."
    )

    return f"""
    <div style="font-family:Arial,sans-serif;max-width:680px;margin:0 auto;padding:20px;background:#f8fafc;color:#1e293b;">
        <div style="background:{banner_bg};color:#ffffff;padding:20px;border-radius:10px 10px 0 0;">
            <h1 style="margin:0;font-size:20px;">{heading}</h1>
            <p style="margin:6px 0 0;font-size:13px;opacity:0.9;">
                {html.escape(started_utc)} &rarr; {html.escape(ended_utc)}
            </p>
        </div>
        <div style="background:#ffffff;padding:20px;border:1px solid #e2e8f0;border-radius:0 0 10px 10px;">
            <div style="padding:12px 14px;background:#f1f5f9;border-radius:6px;margin-bottom:14px;font-size:13px;line-height:1.6;">
                <div><strong>Status:</strong> {html.escape(status_label)}</div>
                <div><strong>Trigger / Mode:</strong> {_escape_redacted(report.mode_label)}</div>
                <div><strong>Duration:</strong> {report.duration_seconds:.2f}s</div>
                <div><strong>Jobs Found:</strong> {report.total_jobs} total | <strong>{report.new_jobs} new</strong></div>
                <div><strong>Stage Health:</strong> {_escape_redacted(stage_health)}</div>
                <div><strong>Portals Checked:</strong> {len(report.portal_diagnostics)} ({len(report.degraded_portals)} degraded)</div>
            </div>
            <h2 style="font-size:15px;margin:14px 0 6px;">Errors / Exceptions</h2>
            {errors_html}
            <h2 style="font-size:15px;margin:14px 0 6px;">Degraded Portals</h2>
            {degraded_html}
            <p style="font-size:12px;color:#475569;margin:0;">{attachment_note}</p>
        </div>
    </div>
    """


def send_run_report_email(
    report: RunDiagnosticReport,
    recipient: Optional[str] = None,
    subject: Optional[str] = None,
    attachment_filename: str = "run-report.log",
) -> bool:
    """
    Send per-run diagnostic HTML summary and redacted run-report.log strictly to TREND_REPORT_EMAIL.
    Never falls back to NOTIFY_EMAIL.
    """
    if not GMAIL_ADDRESS or not GMAIL_APP_PASSWORD:
        logger.error(
            "Run report email failed: Gmail credentials not configured. "
            "Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD."
        )
        return False

    configured_recipient = TREND_REPORT_EMAIL if recipient is None else recipient
    personal_recipient = _validate_single_trend_recipient(configured_recipient)
    if not personal_recipient:
        logger.error(
            "Run report email aborted: TREND_REPORT_EMAIL must be set to one valid personal email address. "
            "Refusing to fall back to NOTIFY_EMAIL."
        )
        return False

    ended_label = (
        report.ended_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        if report.ended_at.tzinfo is not None
        else report.ended_at.strftime("%Y-%m-%d %H:%M UTC")
    )
    if report.severity == SEVERITY_ERROR:
        default_subject = f"🚨 [Error] Scraper Run Report ({ended_label})"
    elif report.severity == SEVERITY_DEGRADED:
        default_subject = f"⚠️ [Degraded] Scraper Run Report ({ended_label})"
    else:
        default_subject = f"✅ [Healthy] Scraper Run Report ({ended_label})"
    resolved_subject = subject or default_subject

    try:
        msg = MIMEMultipart("mixed")
        msg["From"] = GMAIL_ADDRESS
        msg["To"] = personal_recipient
        msg["Subject"] = resolved_subject

        summary_html = format_run_report_message(report)
        msg.attach(MIMEText(summary_html, "html", "utf-8"))

        attachment_bytes = truncate_log_attachment(
            report.run_log,
            extra_secrets=_notifier_secrets(),
        )
        if attachment_bytes:
            attachment = MIMEText(
                attachment_bytes.decode("utf-8", errors="replace"),
                "plain",
                "utf-8",
            )
            attachment.add_header(
                "Content-Disposition",
                "attachment",
                filename=attachment_filename,
            )
            msg.attach(attachment)

        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
            server.sendmail(GMAIL_ADDRESS, [personal_recipient], msg.as_string())

        logger.info("✅ Personal run diagnostic report email sent!")
        return True

    except smtplib.SMTPAuthenticationError:
        logger.error(
            "Run report email failed: Gmail authentication failed. Check your GMAIL_APP_PASSWORD."
        )
        return False
    except Exception as e:
        logger.error(
            f"Run report email error: {redact_text(str(e), extra_secrets=_notifier_secrets())}"
        )
        return False
