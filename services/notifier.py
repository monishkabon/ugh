from datetime import datetime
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
from models.job import Job
from services.trend_report import (
    ALL_CATEGORIES_KEY,
    TrendReport,
    format_comparison_text,
)
from utils.role_categories import ROLE_CATEGORIES

logger = logging.getLogger(__name__)

_SINGLE_EMAIL_RE = re.compile(r"^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$")


def format_job_message(new_jobs: List[Union[Job, dict]]) -> str:
    """Format matched jobs into an HTML email body."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")

    job_rows = ""
    for i, job in enumerate(new_jobs, 1):
        # Support both Job objects and dictionaries
        title = job.title if isinstance(job, Job) else job.get("title", "")
        company = job.company if isinstance(job, Job) else job.get("company", "")
        url = job.url if isinstance(job, Job) else job.get("url", "")
        source = job.source if isinstance(job, Job) else job.get("source", "")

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
            <p style="color: #333; font-size: 16px; margin-top: 0;">Found <strong>{len(new_jobs)}</strong> new internship posting(s):</p>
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
            </table>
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
