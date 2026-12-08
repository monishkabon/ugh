"""Services package."""
from .storage import load_seen_jobs, save_seen_jobs
from .notifier import (
    format_job_message,
    format_trend_digest_message,
    send_email_notification,
    send_trend_report_email,
)
from .job_history import (
    JobHistoryError,
    JobObservation,
    load_job_history,
    record_job_observations,
)
from .trend_report import (
    ALL_CATEGORIES_KEY,
    CategorySummary,
    PeriodInfo,
    TrendReport,
    TrendReportError,
    WeeklyComparison,
    build_trend_report,
    generate_trend_report_html,
    write_trend_report,
)

__all__ = [
    "load_seen_jobs",
    "save_seen_jobs",
    "format_job_message",
    "format_trend_digest_message",
    "send_email_notification",
    "send_trend_report_email",
    "JobHistoryError",
    "JobObservation",
    "load_job_history",
    "record_job_observations",
    "ALL_CATEGORIES_KEY",
    "CategorySummary",
    "PeriodInfo",
    "TrendReport",
    "TrendReportError",
    "WeeklyComparison",
    "build_trend_report",
    "generate_trend_report_html",
    "write_trend_report",
]
