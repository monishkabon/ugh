"""Period aggregation and self-contained HTML/SVG trend report generation."""
import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import html
import os
from typing import Dict, List, Optional, Sequence, Tuple

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP
from services.job_history import ALERT_TYPE_UNKNOWN, JobObservation
from utils.role_categories import ROLE_CATEGORIES

ALL_CATEGORIES_KEY = "All Categories"
ALERT_TYPES_ORDER: Tuple[str, ...] = (
    ALERT_TYPE_INTERNSHIP,
    ALERT_TYPE_ENTRY_LEVEL,
    ALERT_TYPE_UNKNOWN,
)
_ALERT_TYPE_LABELS: Dict[str, str] = {
    ALERT_TYPE_INTERNSHIP: "Internship",
    ALERT_TYPE_ENTRY_LEVEL: "Entry-Level",
    ALERT_TYPE_UNKNOWN: "Legacy / Unknown",
}

_CATEGORY_COLORS: Dict[str, str] = {
    "Software Development": "#2563eb",
    "Data/AI": "#7c3aed",
    "Cybersecurity": "#dc2626",
    "Cloud/DevOps": "#059669",
    "QA/Testing": "#d97706",
    "IT Support": "#0891b2",
    "Uncategorized": "#4b5563",
}


class TrendReportError(Exception):
    """Raised when trend report inputs or output paths are invalid."""


@dataclass(frozen=True)
class PeriodInfo:
    """Metadata for a single UTC reporting period (week or calendar month)."""

    key: str
    label: str
    short_label: str
    start_date: date
    end_date: date
    is_in_progress: bool

    @property
    def display_label(self) -> str:
        return f"{self.label} (in progress)" if self.is_in_progress else self.label


@dataclass(frozen=True)
class CategorySummary:
    """Peak and quiet period summary for one category across a sequence of periods."""

    category: str
    total_count: int
    peak_count: int
    peak_periods: Tuple[PeriodInfo, ...]
    quiet_count: int
    quiet_periods: Tuple[PeriodInfo, ...]


@dataclass(frozen=True)
class WeeklyComparison:
    """Weekly count comparison against previous week and prior four completed weeks."""

    category: str
    target_period: PeriodInfo
    target_count: int
    previous_period: Optional[PeriodInfo]
    previous_count: Optional[int]
    diff_from_previous: Optional[int]
    prior_four_avg: Optional[float]
    diff_from_four_week_avg: Optional[float]


@dataclass(frozen=True)
class TrendReport:
    """Aggregated trend analytics and self-contained HTML report."""

    generated_at: datetime
    history_start_at: Optional[datetime]
    total_observations: int
    weekly_periods: Tuple[PeriodInfo, ...]
    monthly_periods: Tuple[PeriodInfo, ...]
    weekly_series: Dict[str, Tuple[int, ...]]
    monthly_series: Dict[str, Tuple[int, ...]]
    weekly_totals: Tuple[int, ...]
    monthly_totals: Tuple[int, ...]
    weekly_summaries: Dict[str, CategorySummary]
    monthly_summaries: Dict[str, CategorySummary]
    weekly_comparisons: Dict[str, WeeklyComparison]
    html_report: str


@dataclass(frozen=True)
class WeeklyReport:
    """Dedicated Monday-Sunday UTC weekly report with type, category, source, and job breakdowns."""

    generated_at: datetime
    history_start_at: Optional[datetime]
    target_week: Optional[PeriodInfo]
    total_observations: int
    target_week_total: int
    target_week_by_alert_type: Dict[str, int]
    target_week_by_category: Dict[str, int]
    target_week_by_source: Dict[str, int]
    target_week_jobs: Tuple[JobObservation, ...]
    weekly_periods: Tuple[PeriodInfo, ...]
    weekly_series: Dict[str, Tuple[int, ...]]
    weekly_totals: Tuple[int, ...]
    weekly_by_alert_type: Dict[str, Tuple[int, ...]]
    weekly_comparison: Optional[WeeklyComparison]
    html_report: str


def _ensure_utc(dt: Optional[datetime]) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise TrendReportError("reference_time must be timezone-aware.")
    return dt.astimezone(timezone.utc)


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _build_weekly_periods(
    first_date: date, last_date: date, current_week_start: date
) -> Tuple[PeriodInfo, ...]:
    start = _week_start(first_date)
    end = max(_week_start(last_date), current_week_start)
    periods: List[PeriodInfo] = []
    cursor = start
    while cursor <= end:
        week_end = cursor + timedelta(days=6)
        label = f"{cursor.isoformat()} to {week_end.isoformat()}"
        periods.append(
            PeriodInfo(
                key=cursor.isoformat(),
                label=label,
                short_label=cursor.strftime("%m-%d"),
                start_date=cursor,
                end_date=week_end,
                is_in_progress=(cursor == current_week_start),
            )
        )
        cursor += timedelta(days=7)
    return tuple(periods)


def _build_monthly_periods(
    first_date: date, last_date: date, current_month: Tuple[int, int]
) -> Tuple[PeriodInfo, ...]:
    start_ym = (first_date.year, first_date.month)
    end_ym = max((last_date.year, last_date.month), current_month)
    periods: List[PeriodInfo] = []
    year, month = start_ym
    while (year, month) <= end_ym:
        last_day = calendar.monthrange(year, month)[1]
        m_start = date(year, month, 1)
        m_end = date(year, month, last_day)
        key = f"{year:04d}-{month:02d}"
        periods.append(
            PeriodInfo(
                key=key,
                label=key,
                short_label=key,
                start_date=m_start,
                end_date=m_end,
                is_in_progress=((year, month) == current_month),
            )
        )
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return tuple(periods)


def _summarize_series(
    category: str, periods: Tuple[PeriodInfo, ...], counts: Tuple[int, ...]
) -> CategorySummary:
    peak_count = max(counts)
    quiet_count = min(counts)
    peak_periods = tuple(p for p, c in zip(periods, counts) if c == peak_count)
    quiet_periods = tuple(p for p, c in zip(periods, counts) if c == quiet_count)
    return CategorySummary(
        category=category,
        total_count=sum(counts),
        peak_count=peak_count,
        peak_periods=peak_periods,
        quiet_count=quiet_count,
        quiet_periods=quiet_periods,
    )


def _compute_weekly_comparison(
    category: str,
    periods: Tuple[PeriodInfo, ...],
    counts: Tuple[int, ...],
    current_week_start: date,
) -> WeeklyComparison:
    completed_indices = [
        idx
        for idx, p in enumerate(periods)
        if not p.is_in_progress and p.start_date < current_week_start
    ]
    if not completed_indices:
        # Only current in-progress week exists; no completed baseline yet.
        return WeeklyComparison(
            category=category,
            target_period=periods[-1],
            target_count=counts[-1],
            previous_period=None,
            previous_count=None,
            diff_from_previous=None,
            prior_four_avg=None,
            diff_from_four_week_avg=None,
        )

    target_idx = completed_indices[-1]
    target_period = periods[target_idx]
    target_count = counts[target_idx]

    if target_idx >= 1:
        prev_period = periods[target_idx - 1]
        prev_count = counts[target_idx - 1]
        diff_prev = target_count - prev_count
    else:
        prev_period = None
        prev_count = None
        diff_prev = None

    if target_idx >= 4:
        prior_four = counts[target_idx - 4 : target_idx]
        prior_four_avg = sum(prior_four) / 4.0
        diff_four = target_count - prior_four_avg
    else:
        prior_four_avg = None
        diff_four = None

    return WeeklyComparison(
        category=category,
        target_period=target_period,
        target_count=target_count,
        previous_period=prev_period,
        previous_count=prev_count,
        diff_from_previous=diff_prev,
        prior_four_avg=prior_four_avg,
        diff_from_four_week_avg=diff_four,
    )


def _format_signed_int(value: int) -> str:
    return f"+{value}" if value > 0 else str(value)


def _format_signed_float(value: float) -> str:
    return f"+{value:.2f}" if value > 0 else f"{value:.2f}"


def format_comparison_text(comp: WeeklyComparison) -> str:
    """Format a human-readable weekly comparison string without misleading percentage-only metrics."""
    target_label = comp.target_period.display_label
    if comp.previous_count is None or comp.previous_period is None or comp.diff_from_previous is None:
        prev_part = "Previous week: not yet available (no prior week in history)"
    else:
        prev_part = (
            f"Previous week ({comp.previous_period.label}): {comp.previous_count} "
            f"(diff {_format_signed_int(comp.diff_from_previous)})"
        )

    if comp.prior_four_avg is None or comp.diff_from_four_week_avg is None:
        four_part = "Prior 4 completed weeks avg: not yet available (fewer than 4 prior completed weeks)"
    else:
        four_part = (
            f"Prior 4 completed weeks avg: {comp.prior_four_avg:.2f} "
            f"(diff {_format_signed_float(comp.diff_from_four_week_avg)})"
        )

    return f"{target_label}: {comp.target_count} | {prev_part} | {four_part}"


def _render_line_chart_svg(
    title: str,
    periods: Tuple[PeriodInfo, ...],
    series: Dict[str, Tuple[int, ...]],
) -> str:
    """Render an inline SVG multi-series line chart with integer axes and visible counts."""
    width = 880
    height = 360
    pad_left = 54
    pad_right = 28
    pad_top = 34
    pad_bottom = 78
    plot_w = width - pad_left - pad_right
    plot_h = height - pad_top - pad_bottom

    max_val = max(
        (max(counts) for counts in series.values() if counts),
        default=0,
    )
    y_max = max(max_val, 1)
    tick_steps = min(y_max, 5)

    parts: List[str] = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" '
        f'aria-label="{html.escape(title)}" '
        f'style="background:#ffffff;border:1px solid #e5e7eb;border-radius:8px;font-family:Arial,sans-serif;">'
    ]

    # Gridlines and Y-axis labels
    for i in range(tick_steps + 1):
        val = round(y_max * i / tick_steps)
        y = pad_top + plot_h - (val / y_max) * plot_h
        parts.append(
            f'<line x1="{pad_left}" y1="{y:.1f}" x2="{width - pad_right}" y2="{y:.1f}" '
            f'stroke="#e5e7eb" stroke-width="1" />'
        )
        parts.append(
            f'<text x="{pad_left - 8}" y="{y + 4:.1f}" text-anchor="end" '
            f'font-size="11" fill="#4b5563">{val}</text>'
        )

    # Axes
    parts.append(
        f'<line x1="{pad_left}" y1="{pad_top}" x2="{pad_left}" y2="{pad_top + plot_h}" '
        f'stroke="#9ca3af" stroke-width="1.5" />'
    )
    parts.append(
        f'<line x1="{pad_left}" y1="{pad_top + plot_h}" x2="{width - pad_right}" y2="{pad_top + plot_h}" '
        f'stroke="#9ca3af" stroke-width="1.5" />'
    )

    n = len(periods)

    def x_for_index(idx: int) -> float:
        if n == 1:
            return pad_left + plot_w / 2.0
        return pad_left + (idx / (n - 1)) * plot_w

    # X-axis labels (thin if many periods)
    label_stride = max(1, (n + 11) // 12)
    for idx, period in enumerate(periods):
        if idx % label_stride != 0 and idx != n - 1:
            continue
        x = x_for_index(idx)
        tick_label = f"{period.short_label}*" if period.is_in_progress else period.short_label
        parts.append(
            f'<text x="{x:.1f}" y="{pad_top + plot_h + 18}" text-anchor="end" '
            f'transform="rotate(-30 {x:.1f} {pad_top + plot_h + 18})" '
            f'font-size="10" fill="#374151">{html.escape(tick_label)}</text>'
        )

    # Series lines, points, and count labels
    for cat_idx, category in enumerate(ROLE_CATEGORIES):
        counts = series[category]
        color = _CATEGORY_COLORS[category]
        coords: List[Tuple[float, float, int, PeriodInfo]] = []
        for idx, (period, count) in enumerate(zip(periods, counts)):
            x = x_for_index(idx)
            y = pad_top + plot_h - (count / y_max) * plot_h
            coords.append((x, y, count, period))

        if len(coords) >= 2:
            points_attr = " ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in coords)
            parts.append(
                f'<polyline fill="none" stroke="{color}" stroke-width="2.2" points="{points_attr}" />'
            )

        # Slight vertical offset per category for non-zero point labels to minimize overlap
        label_dy = -7 - (cat_idx % 3) * 8
        for x, y, count, period in coords:
            tooltip = f"{category} | {period.display_label}: {count}"
            parts.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.8" fill="{color}" stroke="#ffffff" stroke-width="1">'
                f"<title>{html.escape(tooltip)}</title></circle>"
            )
            if count > 0 or n <= 8:
                parts.append(
                    f'<text x="{x:.1f}" y="{max(14.0, y + label_dy):.1f}" text-anchor="middle" '
                    f'font-size="9" font-weight="600" fill="{color}">{count}</text>'
                )

    parts.append("</svg>")
    return "\n".join(parts)


def _render_legend_html() -> str:
    items = []
    for category in ROLE_CATEGORIES:
        color = _CATEGORY_COLORS[category]
        items.append(
            f'<span style="display:inline-flex;align-items:center;margin:4px 12px 4px 0;font-size:13px;">'
            f'<span style="display:inline-block;width:12px;height:12px;border-radius:2px;'
            f'background:{color};margin-right:6px;"></span>{html.escape(category)}</span>'
        )
    return "".join(items)


def _render_counts_table(
    periods: Tuple[PeriodInfo, ...],
    series: Dict[str, Tuple[int, ...]],
    totals: Tuple[int, ...],
) -> str:
    headers = "".join(
        f'<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;font-size:12px;">'
        f"{html.escape(p.display_label)}</th>"
        for p in periods
    )
    rows: List[str] = []
    for category in ROLE_CATEGORIES:
        cells = "".join(
            f'<td style="padding:8px;border:1px solid #e5e7eb;text-align:right;">{c}</td>'
            for c in series[category]
        )
        rows.append(
            f'<tr><td style="padding:8px;border:1px solid #e5e7eb;font-weight:600;white-space:nowrap;">'
            f"{html.escape(category)}</td>{cells}</tr>"
        )
    total_cells = "".join(
        f'<td style="padding:8px;border:1px solid #e5e7eb;text-align:right;font-weight:700;">{t}</td>'
        for t in totals
    )
    rows.append(
        f'<tr style="background:#f3f4f6;"><td style="padding:8px;border:1px solid #e5e7eb;font-weight:700;">'
        f"{ALL_CATEGORIES_KEY}</td>{total_cells}</tr>"
    )
    return (
        '<div style="overflow-x:auto;margin-top:12px;">'
        '<table style="width:100%;border-collapse:collapse;font-size:13px;">'
        f'<thead><tr><th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Role Category</th>{headers}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div>"
    )


def _render_peak_quiet_table(summaries: Dict[str, CategorySummary]) -> str:
    keys = [ALL_CATEGORIES_KEY, *ROLE_CATEGORIES]
    rows: List[str] = []
    for key in keys:
        s = summaries[key]
        peaks = ", ".join(p.display_label for p in s.peak_periods)
        quiets = ", ".join(p.display_label for p in s.quiet_periods)
        rows.append(
            "<tr>"
            f'<td style="padding:8px;border:1px solid #e5e7eb;font-weight:600;">{html.escape(key)}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;text-align:right;">{s.total_count}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;"><strong>{s.peak_count}</strong> ({html.escape(peaks)})</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;"><strong>{s.quiet_count}</strong> ({html.escape(quiets)})</td>'
            "</tr>"
        )
    return (
        '<table style="width:100%;border-collapse:collapse;font-size:13px;margin-top:10px;">'
        "<thead><tr>"
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Category</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:right;">Total Observed</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Peak Period(s) (incl. ties)</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Quiet Period(s) (incl. ties)</th>'
        "</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table>"
    )


def _render_weekly_comparison_table(comparisons: Dict[str, WeeklyComparison]) -> str:
    keys = [ALL_CATEGORIES_KEY, *ROLE_CATEGORIES]
    rows: List[str] = []
    for key in keys:
        comp = comparisons[key]
        if comp.previous_count is None or comp.diff_from_previous is None or comp.previous_period is None:
            prev_cell = "Not yet available (no prior week)"
        else:
            prev_cell = (
                f"{comp.previous_count} ({_format_signed_int(comp.diff_from_previous)} vs "
                f"{html.escape(comp.previous_period.label)})"
            )
        if comp.prior_four_avg is None or comp.diff_from_four_week_avg is None:
            four_cell = "Not yet available (need 4 prior completed weeks)"
        else:
            four_cell = f"{comp.prior_four_avg:.2f} ({_format_signed_float(comp.diff_from_four_week_avg)})"
        rows.append(
            "<tr>"
            f'<td style="padding:8px;border:1px solid #e5e7eb;font-weight:600;">{html.escape(key)}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;">{html.escape(comp.target_period.display_label)}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;text-align:right;">{comp.target_count}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;">{prev_cell}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;">{four_cell}</td>'
            "</tr>"
        )
    return (
        '<table style="width:100%;border-collapse:collapse;font-size:13px;margin-top:10px;">'
        "<thead><tr>"
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Category</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Compared Week</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:right;">Count</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Previous Week (Count &amp; Diff)</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Prior 4 Completed Weeks Avg (Diff)</th>'
        "</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table>"
    )


def _render_methodology_notes(history_start_at: Optional[datetime]) -> str:
    if history_start_at is None:
        start_text = "No observations recorded yet."
    else:
        start_text = (
            f"{history_start_at.strftime('%Y-%m-%d %H:%M UTC')} "
            "(earlier activity before trend recording began is not included or inferred)."
        )

    return (
        '<section style="margin-top:24px;padding:16px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;">'
        '<h2 style="margin:0 0 8px;font-size:16px;color:#0f172a;">How to Read This Report</h2>'
        '<ul style="margin:0;padding-left:20px;line-height:1.6;color:#334155;font-size:14px;">'
        "<li><strong>First-observed dates (UTC):</strong> All dates and periods reflect when the scraper "
        "first observed each unique relevant posting in UTC, not necessarily the employer's original publish date.</li>"
        f"<li><strong>History coverage starts:</strong> {html.escape(start_text)}</li>"
        "<li><strong>New discoveries vs. active inventory:</strong> Counts measure newly observed unique postings "
        "in each period, not the total number of historical listings still open or active during that period.</li>"
        "<li><strong>Period boundaries &amp; partial periods:</strong> Weeks run Monday–Sunday UTC and months follow "
        "UTC calendar boundaries. Any current incomplete week or month is labeled <em>(in progress)</em>.</li>"
        "</ul></section>"
    )


def _render_empty_html(generated_at: datetime) -> str:
    notes = _render_methodology_notes(None)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Job Posting Trends Report</title>
</head>
<body style="margin:0;padding:24px;background:#f1f5f9;font-family:Arial,sans-serif;color:#1e293b;">
<main style="max-width:940px;margin:0 auto;background:#ffffff;padding:28px;border-radius:12px;box-shadow:0 1px 4px rgba(0,0,0,0.08);">
  <h1 style="margin:0 0 6px;font-size:24px;color:#0f172a;">Job Posting Trends Report</h1>
  <p style="margin:0 0 20px;color:#64748b;font-size:13px;">Generated: {generated_at.strftime('%Y-%m-%d %H:%M UTC')}</p>
  <section style="padding:20px;background:#fffbeb;border:1px solid #fcd34d;border-radius:8px;">
    <h2 style="margin:0 0 8px;font-size:18px;color:#92400e;">No Observation Data Available Yet</h2>
    <p style="margin:0;line-height:1.6;color:#78350f;font-size:14px;">
      No relevant job postings have been recorded in trend history yet. Weekly and monthly charts will appear
      after postings are first observed during scheduled scraper runs. Historical activity prior to enabling
      observation recording is not backfilled.
    </p>
  </section>
  {notes}
</main>
</body>
</html>"""


def _render_populated_html(
    generated_at: datetime,
    history_start_at: datetime,
    total_observations: int,
    weekly_periods: Tuple[PeriodInfo, ...],
    monthly_periods: Tuple[PeriodInfo, ...],
    weekly_series: Dict[str, Tuple[int, ...]],
    monthly_series: Dict[str, Tuple[int, ...]],
    weekly_totals: Tuple[int, ...],
    monthly_totals: Tuple[int, ...],
    weekly_summaries: Dict[str, CategorySummary],
    monthly_summaries: Dict[str, CategorySummary],
    weekly_comparisons: Dict[str, WeeklyComparison],
) -> str:
    weekly_svg = _render_line_chart_svg(
        "Weekly First-Observed Job Postings by Role Category (UTC)",
        weekly_periods,
        weekly_series,
    )
    monthly_svg = _render_line_chart_svg(
        "Monthly First-Observed Job Postings by Role Category (UTC)",
        monthly_periods,
        monthly_series,
    )
    legend = _render_legend_html()
    notes = _render_methodology_notes(history_start_at)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Job Posting Trends Report</title>
</head>
<body style="margin:0;padding:24px;background:#f1f5f9;font-family:Arial,sans-serif;color:#1e293b;">
<main style="max-width:960px;margin:0 auto;background:#ffffff;padding:28px;border-radius:12px;box-shadow:0 1px 4px rgba(0,0,0,0.08);">
  <h1 style="margin:0 0 6px;font-size:24px;color:#0f172a;">Job Posting Trends Report</h1>
  <p style="margin:0 0 18px;color:#475569;font-size:13px;">
    Generated: {generated_at.strftime('%Y-%m-%d %H:%M UTC')} |
    History starts: {history_start_at.strftime('%Y-%m-%d %H:%M UTC')} |
    Unique postings observed: <strong>{total_observations}</strong>
  </p>

  <div style="margin-bottom:16px;">{legend}</div>

  <section style="margin-bottom:28px;">
    <h2 style="margin:0 0 10px;font-size:18px;color:#0f172a;">Weekly Posting Trends (Monday–Sunday UTC)</h2>
    {weekly_svg}
    <p style="margin:6px 0 0;font-size:12px;color:#64748b;">* Current period is in progress and reflects partial observations so far.</p>
    {_render_counts_table(weekly_periods, weekly_series, weekly_totals)}
  </section>

  <section style="margin-bottom:28px;">
    <h2 style="margin:0 0 10px;font-size:18px;color:#0f172a;">Weekly Peak &amp; Quiet Periods</h2>
    {_render_peak_quiet_table(weekly_summaries)}
  </section>

  <section style="margin-bottom:28px;">
    <h2 style="margin:0 0 10px;font-size:18px;color:#0f172a;">Weekly Comparisons (Completed Weeks)</h2>
    {_render_weekly_comparison_table(weekly_comparisons)}
  </section>

  <section style="margin-bottom:28px;">
    <h2 style="margin:0 0 10px;font-size:18px;color:#0f172a;">Monthly Posting Trends (Calendar Months UTC)</h2>
    {monthly_svg}
    {_render_counts_table(monthly_periods, monthly_series, monthly_totals)}
  </section>

  <section style="margin-bottom:28px;">
    <h2 style="margin:0 0 10px;font-size:18px;color:#0f172a;">Monthly Peak &amp; Quiet Periods</h2>
    {_render_peak_quiet_table(monthly_summaries)}
  </section>

  {notes}
</main>
</body>
</html>"""


def build_trend_report(
    observations: Sequence[JobObservation],
    reference_time: Optional[datetime] = None,
) -> TrendReport:
    """Aggregate job observations into weekly/monthly series, summaries, and HTML."""
    now_utc = _ensure_utc(reference_time)

    # Deduplicate by job_id defensively, retaining earliest encounter order
    unique_by_id: Dict[str, JobObservation] = {}
    for obs in observations:
        if obs.job_id not in unique_by_id:
            unique_by_id[obs.job_id] = obs
    unique_obs = list(unique_by_id.values())

    if not unique_obs:
        return TrendReport(
            generated_at=now_utc,
            history_start_at=None,
            total_observations=0,
            weekly_periods=(),
            monthly_periods=(),
            weekly_series={cat: () for cat in ROLE_CATEGORIES},
            monthly_series={cat: () for cat in ROLE_CATEGORIES},
            weekly_totals=(),
            monthly_totals=(),
            weekly_summaries={},
            monthly_summaries={},
            weekly_comparisons={},
            html_report=_render_empty_html(now_utc),
        )

    utc_timestamps = [obs.first_seen_at.astimezone(timezone.utc) for obs in unique_obs]
    history_start_at = min(utc_timestamps)
    latest_obs_at = max(utc_timestamps)

    current_week_start = _week_start(now_utc.date())
    current_month = (now_utc.year, now_utc.month)

    weekly_periods = _build_weekly_periods(
        history_start_at.date(), latest_obs_at.date(), current_week_start
    )
    monthly_periods = _build_monthly_periods(
        history_start_at.date(), latest_obs_at.date(), current_month
    )

    weekly_counts: Dict[Tuple[str, str], int] = defaultdict(int)
    monthly_counts: Dict[Tuple[str, str], int] = defaultdict(int)
    for obs, obs_dt in zip(unique_obs, utc_timestamps):
        obs_date = obs_dt.date()
        wk_key = _week_start(obs_date).isoformat()
        mo_key = f"{obs_date.year:04d}-{obs_date.month:02d}"
        weekly_counts[(obs.role_category, wk_key)] += 1
        monthly_counts[(obs.role_category, mo_key)] += 1

    weekly_series: Dict[str, Tuple[int, ...]] = {
        cat: tuple(weekly_counts[(cat, p.key)] for p in weekly_periods)
        for cat in ROLE_CATEGORIES
    }
    monthly_series: Dict[str, Tuple[int, ...]] = {
        cat: tuple(monthly_counts[(cat, p.key)] for p in monthly_periods)
        for cat in ROLE_CATEGORIES
    }

    weekly_totals = tuple(
        sum(weekly_series[cat][idx] for cat in ROLE_CATEGORIES)
        for idx in range(len(weekly_periods))
    )
    monthly_totals = tuple(
        sum(monthly_series[cat][idx] for cat in ROLE_CATEGORIES)
        for idx in range(len(monthly_periods))
    )

    weekly_summaries: Dict[str, CategorySummary] = {
        ALL_CATEGORIES_KEY: _summarize_series(ALL_CATEGORIES_KEY, weekly_periods, weekly_totals)
    }
    monthly_summaries: Dict[str, CategorySummary] = {
        ALL_CATEGORIES_KEY: _summarize_series(ALL_CATEGORIES_KEY, monthly_periods, monthly_totals)
    }
    weekly_comparisons: Dict[str, WeeklyComparison] = {
        ALL_CATEGORIES_KEY: _compute_weekly_comparison(
            ALL_CATEGORIES_KEY, weekly_periods, weekly_totals, current_week_start
        )
    }

    for cat in ROLE_CATEGORIES:
        weekly_summaries[cat] = _summarize_series(cat, weekly_periods, weekly_series[cat])
        monthly_summaries[cat] = _summarize_series(cat, monthly_periods, monthly_series[cat])
        weekly_comparisons[cat] = _compute_weekly_comparison(
            cat, weekly_periods, weekly_series[cat], current_week_start
        )

    html_report = _render_populated_html(
        generated_at=now_utc,
        history_start_at=history_start_at,
        total_observations=len(unique_obs),
        weekly_periods=weekly_periods,
        monthly_periods=monthly_periods,
        weekly_series=weekly_series,
        monthly_series=monthly_series,
        weekly_totals=weekly_totals,
        monthly_totals=monthly_totals,
        weekly_summaries=weekly_summaries,
        monthly_summaries=monthly_summaries,
        weekly_comparisons=weekly_comparisons,
    )

    return TrendReport(
        generated_at=now_utc,
        history_start_at=history_start_at,
        total_observations=len(unique_obs),
        weekly_periods=weekly_periods,
        monthly_periods=monthly_periods,
        weekly_series=weekly_series,
        monthly_series=monthly_series,
        weekly_totals=weekly_totals,
        monthly_totals=monthly_totals,
        weekly_summaries=weekly_summaries,
        monthly_summaries=monthly_summaries,
        weekly_comparisons=weekly_comparisons,
        html_report=html_report,
    )


def generate_trend_report_html(
    observations: Sequence[JobObservation],
    reference_time: Optional[datetime] = None,
) -> str:
    """Convenience helper returning only the self-contained HTML report."""
    return build_trend_report(observations, reference_time=reference_time).html_report


def write_trend_report(html_content: str, output_path: str) -> str:
    """Write a generated trend report to disk, raising TrendReportError on failure."""
    if not output_path or not isinstance(output_path, str):
        raise TrendReportError("Report output path must be a non-empty string.")
    if os.path.isdir(output_path):
        raise TrendReportError(f"Report output path is a directory, not a file: {output_path}")
    try:
        parent_dir = os.path.dirname(os.path.abspath(output_path))
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as handle:
            handle.write(html_content)
        return output_path
    except OSError as exc:
        raise TrendReportError(f"Unable to write trend report to {output_path}: {exc}") from exc


def _render_empty_weekly_html(generated_at: datetime) -> str:
    notes = _render_methodology_notes(None)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Weekly Job Posting Report</title>
</head>
<body style="margin:0;padding:24px;background:#f1f5f9;font-family:Arial,sans-serif;color:#1e293b;">
<main style="max-width:960px;margin:0 auto;background:#ffffff;padding:28px;border-radius:12px;box-shadow:0 1px 4px rgba(0,0,0,0.08);">
  <h1 style="margin:0 0 6px;font-size:24px;color:#0f172a;">Weekly Job Posting Report</h1>
  <p style="margin:0 0 20px;color:#64748b;font-size:13px;">Generated: {generated_at.strftime('%Y-%m-%d %H:%M UTC')}</p>
  <section style="padding:20px;background:#fffbeb;border:1px solid #fcd34d;border-radius:8px;">
    <h2 style="margin:0 0 8px;font-size:18px;color:#92400e;">No Observation Data Available Yet</h2>
    <p style="margin:0;line-height:1.6;color:#78350f;font-size:14px;">
      No qualifying job postings have been recorded in observation history yet. Weekly summaries and logged job tables
      will appear once relevant postings are first observed during scheduled scraper runs.
    </p>
  </section>
  {notes}
</main>
</body>
</html>"""


def _render_weekly_counts_with_types_table(
    periods: Tuple[PeriodInfo, ...],
    series: Dict[str, Tuple[int, ...]],
    by_alert_type: Dict[str, Tuple[int, ...]],
    totals: Tuple[int, ...],
) -> str:
    headers = "".join(
        f'<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;font-size:12px;">'
        f"{html.escape(p.display_label)}</th>"
        for p in periods
    )
    rows: List[str] = []
    for category in ROLE_CATEGORIES:
        cells = "".join(
            f'<td style="padding:8px;border:1px solid #e5e7eb;text-align:right;">{c}</td>'
            for c in series[category]
        )
        rows.append(
            f'<tr><td style="padding:8px;border:1px solid #e5e7eb;font-weight:600;white-space:nowrap;">'
            f"{html.escape(category)}</td>{cells}</tr>"
        )

    for alert_type in ALERT_TYPES_ORDER:
        counts = by_alert_type[alert_type]
        if alert_type == ALERT_TYPE_UNKNOWN and sum(counts) == 0:
            continue
        label = f"Type: {_ALERT_TYPE_LABELS[alert_type]}"
        cells = "".join(
            f'<td style="padding:8px;border:1px solid #e5e7eb;text-align:right;color:#334155;">{c}</td>'
            for c in counts
        )
        rows.append(
            f'<tr style="background:#f8fafc;"><td style="padding:8px;border:1px solid #e5e7eb;font-weight:600;white-space:nowrap;">'
            f"{html.escape(label)}</td>{cells}</tr>"
        )

    total_cells = "".join(
        f'<td style="padding:8px;border:1px solid #e5e7eb;text-align:right;font-weight:700;">{t}</td>'
        for t in totals
    )
    rows.append(
        f'<tr style="background:#f3f4f6;"><td style="padding:8px;border:1px solid #e5e7eb;font-weight:700;">'
        f"{ALL_CATEGORIES_KEY}</td>{total_cells}</tr>"
    )
    return (
        '<div style="overflow-x:auto;margin-top:12px;">'
        '<table style="width:100%;border-collapse:collapse;font-size:13px;">'
        f'<thead><tr><th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Breakdown</th>{headers}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div>"
    )


def _render_target_week_jobs_table(jobs: Tuple[JobObservation, ...]) -> str:
    if not jobs:
        return (
            '<div style="padding:14px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;font-size:13px;color:#475569;">'
            "No new qualifying postings were observed during this week."
            "</div>"
        )

    rows: List[str] = []
    for idx, obs in enumerate(jobs, start=1):
        safe_title = html.escape(obs.title)
        if obs.url and obs.url.startswith(("https://", "http://")):
            title_cell = (
                f'<a href="{html.escape(obs.url)}" style="color:#1d4ed8;text-decoration:none;font-weight:600;">'
                f"{safe_title}</a>"
            )
        else:
            title_cell = f"<strong>{safe_title}</strong>"

        type_label = _ALERT_TYPE_LABELS.get(obs.alert_type, "Legacy / Unknown")
        basis_label = obs.match_basis if obs.match_basis else "legacy (not recorded)"
        seen_label = obs.first_seen_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        rows.append(
            "<tr>"
            f'<td style="padding:8px;border:1px solid #e5e7eb;text-align:right;">{idx}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;">{title_cell}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;">{html.escape(obs.company)}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;">{html.escape(obs.source)}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;">{html.escape(type_label)}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;">{html.escape(obs.role_category)}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;font-size:12px;color:#475569;">{html.escape(basis_label)}</td>'
            f'<td style="padding:8px;border:1px solid #e5e7eb;white-space:nowrap;font-size:12px;">{html.escape(seen_label)}</td>'
            "</tr>"
        )

    return (
        '<div style="overflow-x:auto;margin-top:10px;">'
        '<table style="width:100%;border-collapse:collapse;font-size:13px;">'
        "<thead><tr>"
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:right;">#</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Position</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Company</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Source</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Type</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Role Category</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Match Basis</th>'
        '<th style="padding:8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">First Observed</th>'
        "</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table></div>"
    )


def _render_populated_weekly_html(
    generated_at: datetime,
    history_start_at: datetime,
    target_week: PeriodInfo,
    total_observations: int,
    target_week_total: int,
    target_week_by_alert_type: Dict[str, int],
    target_week_by_category: Dict[str, int],
    target_week_by_source: Dict[str, int],
    target_week_jobs: Tuple[JobObservation, ...],
    weekly_periods: Tuple[PeriodInfo, ...],
    weekly_series: Dict[str, Tuple[int, ...]],
    weekly_totals: Tuple[int, ...],
    weekly_by_alert_type: Dict[str, Tuple[int, ...]],
    weekly_comparison: WeeklyComparison,
) -> str:
    weekly_svg = _render_line_chart_svg(
        "Weekly First-Observed Job Postings by Role Category (UTC)",
        weekly_periods,
        weekly_series,
    )
    legend = _render_legend_html()
    notes = _render_methodology_notes(history_start_at)
    comp_line = format_comparison_text(weekly_comparison)

    intern_cnt = target_week_by_alert_type[ALERT_TYPE_INTERNSHIP]
    entry_cnt = target_week_by_alert_type[ALERT_TYPE_ENTRY_LEVEL]
    unknown_cnt = target_week_by_alert_type[ALERT_TYPE_UNKNOWN]
    unknown_badge = (
        f" | Legacy / Unknown: <strong>{unknown_cnt}</strong>" if unknown_cnt > 0 else ""
    )

    cat_rows = "".join(
        f'<tr><td style="padding:6px 8px;border:1px solid #e5e7eb;">{html.escape(cat)}</td>'
        f'<td style="padding:6px 8px;border:1px solid #e5e7eb;text-align:right;font-weight:600;">{target_week_by_category[cat]}</td></tr>'
        for cat in ROLE_CATEGORIES
    )
    if target_week_by_source:
        src_rows = "".join(
            f'<tr><td style="padding:6px 8px;border:1px solid #e5e7eb;">{html.escape(src)}</td>'
            f'<td style="padding:6px 8px;border:1px solid #e5e7eb;text-align:right;font-weight:600;">{cnt}</td></tr>'
            for src, cnt in target_week_by_source.items()
        )
    else:
        src_rows = (
            '<tr><td colspan="2" style="padding:6px 8px;border:1px solid #e5e7eb;color:#64748b;">'
            "No portals observed new qualifying postings this week.</td></tr>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Weekly Job Posting Report - {html.escape(target_week.display_label)}</title>
</head>
<body style="margin:0;padding:24px;background:#f1f5f9;font-family:Arial,sans-serif;color:#1e293b;">
<main style="max-width:980px;margin:0 auto;background:#ffffff;padding:28px;border-radius:12px;box-shadow:0 1px 4px rgba(0,0,0,0.08);">
  <h1 style="margin:0 0 6px;font-size:24px;color:#0f172a;">Weekly Job Posting Report</h1>
  <p style="margin:0 0 18px;color:#475569;font-size:13px;">
    Target Week (UTC): <strong>{html.escape(target_week.display_label)}</strong> |
    Generated: {generated_at.strftime('%Y-%m-%d %H:%M UTC')} |
    History starts: {history_start_at.strftime('%Y-%m-%d %H:%M UTC')} |
    All-time unique observations: <strong>{total_observations}</strong>
  </p>

  <section style="margin-bottom:24px;padding:16px;background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;">
    <h2 style="margin:0 0 8px;font-size:17px;color:#0f172a;">Week Summary: {html.escape(target_week.display_label)}</h2>
    <p style="margin:0 0 8px;font-size:14px;">
      Total Newly Observed Qualifying Jobs: <strong>{target_week_total}</strong>
      (Internships: <strong>{intern_cnt}</strong> | Entry-Level: <strong>{entry_cnt}</strong>{unknown_badge})
    </p>
    <p style="margin:0;font-size:13px;color:#334155;">
      <strong>Comparison:</strong> {html.escape(comp_line)}
    </p>
  </section>

  <section style="margin-bottom:26px;display:flex;flex-wrap:wrap;gap:20px;">
    <div style="flex:1 1 300px;">
      <h2 style="margin:0 0 8px;font-size:16px;color:#0f172a;">By Role Category ({html.escape(target_week.display_label)})</h2>
      <table style="width:100%;border-collapse:collapse;font-size:13px;">
        <thead><tr>
          <th style="padding:6px 8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Category</th>
          <th style="padding:6px 8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:right;">Count</th>
        </tr></thead>
        <tbody>{cat_rows}</tbody>
      </table>
    </div>
    <div style="flex:1 1 300px;">
      <h2 style="margin:0 0 8px;font-size:16px;color:#0f172a;">By Source Portal ({html.escape(target_week.display_label)})</h2>
      <table style="width:100%;border-collapse:collapse;font-size:13px;">
        <thead><tr>
          <th style="padding:6px 8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;">Source Portal</th>
          <th style="padding:6px 8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:right;">Count</th>
        </tr></thead>
        <tbody>{src_rows}</tbody>
      </table>
    </div>
  </section>

  <section style="margin-bottom:28px;">
    <h2 style="margin:0 0 10px;font-size:18px;color:#0f172a;">Logged Qualifying Jobs ({html.escape(target_week.display_label)})</h2>
    {_render_target_week_jobs_table(target_week_jobs)}
  </section>

  <div style="margin-bottom:14px;">{legend}</div>

  <section style="margin-bottom:28px;">
    <h2 style="margin:0 0 10px;font-size:18px;color:#0f172a;">Multi-Week Trend Context (Monday–Sunday UTC)</h2>
    {weekly_svg}
    <p style="margin:6px 0 0;font-size:12px;color:#64748b;">* Current period is in progress and reflects partial observations so far.</p>
    {_render_weekly_counts_with_types_table(weekly_periods, weekly_series, weekly_by_alert_type, weekly_totals)}
  </section>

  {notes}
</main>
</body>
</html>"""


def build_weekly_report(
    observations: Sequence[JobObservation],
    reference_time: Optional[datetime] = None,
) -> WeeklyReport:
    """Build a dedicated Monday-Sunday UTC weekly report focusing on the latest completed week."""
    now_utc = _ensure_utc(reference_time)

    unique_by_id: Dict[str, JobObservation] = {}
    for obs in observations:
        if obs.job_id not in unique_by_id:
            unique_by_id[obs.job_id] = obs
    unique_obs = list(unique_by_id.values())

    if not unique_obs:
        return WeeklyReport(
            generated_at=now_utc,
            history_start_at=None,
            target_week=None,
            total_observations=0,
            target_week_total=0,
            target_week_by_alert_type={t: 0 for t in ALERT_TYPES_ORDER},
            target_week_by_category={cat: 0 for cat in ROLE_CATEGORIES},
            target_week_by_source={},
            target_week_jobs=(),
            weekly_periods=(),
            weekly_series={cat: () for cat in ROLE_CATEGORIES},
            weekly_totals=(),
            weekly_by_alert_type={t: () for t in ALERT_TYPES_ORDER},
            weekly_comparison=None,
            html_report=_render_empty_weekly_html(now_utc),
        )

    utc_timestamps = [obs.first_seen_at.astimezone(timezone.utc) for obs in unique_obs]
    history_start_at = min(utc_timestamps)
    latest_obs_at = max(utc_timestamps)

    current_week_start = _week_start(now_utc.date())
    weekly_periods = _build_weekly_periods(
        history_start_at.date(), latest_obs_at.date(), current_week_start
    )

    completed_periods = [p for p in weekly_periods if not p.is_in_progress]
    target_week = completed_periods[-1] if completed_periods else weekly_periods[-1]

    weekly_counts: Dict[Tuple[str, str], int] = defaultdict(int)
    weekly_type_counts: Dict[Tuple[str, str], int] = defaultdict(int)
    target_jobs_list: List[JobObservation] = []
    source_counter: Dict[str, int] = defaultdict(int)

    for obs, obs_dt in zip(unique_obs, utc_timestamps):
        wk_key = _week_start(obs_dt.date()).isoformat()
        norm_type = (
            obs.alert_type
            if obs.alert_type in ALERT_TYPES_ORDER
            else ALERT_TYPE_UNKNOWN
        )
        weekly_counts[(obs.role_category, wk_key)] += 1
        weekly_type_counts[(norm_type, wk_key)] += 1
        if wk_key == target_week.key:
            target_jobs_list.append(obs)
            source_counter[obs.source] += 1

    target_jobs_list.sort(
        key=lambda o: (
            o.first_seen_at.astimezone(timezone.utc),
            o.source.lower(),
            o.title.lower(),
        )
    )

    weekly_series: Dict[str, Tuple[int, ...]] = {
        cat: tuple(weekly_counts[(cat, p.key)] for p in weekly_periods)
        for cat in ROLE_CATEGORIES
    }
    weekly_by_alert_type: Dict[str, Tuple[int, ...]] = {
        t: tuple(weekly_type_counts[(t, p.key)] for p in weekly_periods)
        for t in ALERT_TYPES_ORDER
    }
    weekly_totals = tuple(
        sum(weekly_series[cat][idx] for cat in ROLE_CATEGORIES)
        for idx in range(len(weekly_periods))
    )

    target_idx = next(i for i, p in enumerate(weekly_periods) if p.key == target_week.key)
    target_week_total = weekly_totals[target_idx]
    target_week_by_alert_type = {
        t: weekly_by_alert_type[t][target_idx] for t in ALERT_TYPES_ORDER
    }
    target_week_by_category = {
        cat: weekly_series[cat][target_idx] for cat in ROLE_CATEGORIES
    }
    target_week_by_source = dict(
        sorted(source_counter.items(), key=lambda kv: (-kv[1], kv[0].lower()))
    )

    weekly_comparison = _compute_weekly_comparison(
        ALL_CATEGORIES_KEY, weekly_periods, weekly_totals, current_week_start
    )

    html_report = _render_populated_weekly_html(
        generated_at=now_utc,
        history_start_at=history_start_at,
        target_week=target_week,
        total_observations=len(unique_obs),
        target_week_total=target_week_total,
        target_week_by_alert_type=target_week_by_alert_type,
        target_week_by_category=target_week_by_category,
        target_week_by_source=target_week_by_source,
        target_week_jobs=tuple(target_jobs_list),
        weekly_periods=weekly_periods,
        weekly_series=weekly_series,
        weekly_totals=weekly_totals,
        weekly_by_alert_type=weekly_by_alert_type,
        weekly_comparison=weekly_comparison,
    )

    return WeeklyReport(
        generated_at=now_utc,
        history_start_at=history_start_at,
        target_week=target_week,
        total_observations=len(unique_obs),
        target_week_total=target_week_total,
        target_week_by_alert_type=target_week_by_alert_type,
        target_week_by_category=target_week_by_category,
        target_week_by_source=target_week_by_source,
        target_week_jobs=tuple(target_jobs_list),
        weekly_periods=weekly_periods,
        weekly_series=weekly_series,
        weekly_totals=weekly_totals,
        weekly_by_alert_type=weekly_by_alert_type,
        weekly_comparison=weekly_comparison,
        html_report=html_report,
    )
