from datetime import datetime, timedelta, timezone
import os
import tempfile
import time
import unittest

from services.job_history import JobObservation
from services.trend_report import (
    ALL_CATEGORIES_KEY,
    TrendReportError,
    build_trend_report,
    format_comparison_text,
    write_trend_report,
)
from utils.role_categories import (
    ROLE_DATA_AI,
    ROLE_SOFTWARE_DEV,
    ROLE_UNCATEGORIZED,
)


def _obs(job_id: str, category: str, dt: datetime) -> JobObservation:
    return JobObservation(
        job_id=job_id,
        title=f"{category} Intern",
        company="Example Co",
        url=f"https://example.com/{job_id}",
        source="Example",
        role_category=category,
        first_seen_at=dt,
    )


class TestTrendReport(unittest.TestCase):
    def test_empty_history_renders_explicit_no_data_state(self):
        now = datetime(2026, 12, 7, 3, 37, tzinfo=timezone.utc)
        report = build_trend_report([], reference_time=now)

        self.assertEqual(report.total_observations, 0)
        self.assertIsNone(report.history_start_at)
        self.assertEqual(report.weekly_periods, ())
        self.assertEqual(report.monthly_periods, ())
        self.assertIn("No Observation Data Available Yet", report.html_report)
        self.assertIn("first observed each unique relevant posting in UTC", report.html_report)
        self.assertIn("not the total number of historical listings still open", report.html_report)
        self.assertNotIn("<svg", report.html_report)

    def test_weekly_monthly_counts_ties_zero_periods_and_comparisons(self):
        # Reference run: Monday 2026-12-07 03:37 UTC (week of 2026-12-07 is in progress)
        # Completed weeks before it:
        # W1: 2026-10-26 (2 SW)
        # W2: 2026-11-02 (0 - zero-count period!)
        # W3: 2026-11-09 (2 SW -> tied peak with W1 for SW!)
        # W4: 2026-11-16 (1 Data/AI, 1 Uncategorized)
        # W5: 2026-11-23 (0 - tied quiet zero-count period with W2!)
        # W6: 2026-11-30 (1 SW, 2 Data/AI -> latest completed week, total=3)
        # W7: 2026-12-07 (1 SW -> current week in progress)
        observations = [
            _obs("j1", ROLE_SOFTWARE_DEV, datetime(2026, 10, 27, 10, 0, tzinfo=timezone.utc)),
            _obs("j2", ROLE_SOFTWARE_DEV, datetime(2026, 11, 1, 23, 59, tzinfo=timezone.utc)),  # Still W1 Sun UTC
            _obs("j3", ROLE_SOFTWARE_DEV, datetime(2026, 11, 9, 0, 0, tzinfo=timezone.utc)),    # W3 Mon UTC
            _obs("j4", ROLE_SOFTWARE_DEV, datetime(2026, 11, 12, 12, 0, tzinfo=timezone.utc)),
            _obs("j5", ROLE_DATA_AI, datetime(2026, 11, 18, 8, 0, tzinfo=timezone.utc)),
            _obs("j6", ROLE_UNCATEGORIZED, datetime(2026, 11, 19, 8, 0, tzinfo=timezone.utc)),
            _obs("j7", ROLE_SOFTWARE_DEV, datetime(2026, 11, 30, 14, 0, tzinfo=timezone.utc)),
            _obs("j8", ROLE_DATA_AI, datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc)),
            _obs("j9", ROLE_DATA_AI, datetime(2026, 12, 5, 16, 0, tzinfo=timezone.utc)),
            _obs("j10", ROLE_SOFTWARE_DEV, datetime(2026, 12, 7, 1, 0, tzinfo=timezone.utc)),
            # Duplicate job_id should not double-count
            _obs("j10", ROLE_SOFTWARE_DEV, datetime(2026, 12, 7, 2, 0, tzinfo=timezone.utc)),
        ]
        now = datetime(2026, 12, 7, 3, 37, tzinfo=timezone.utc)
        report = build_trend_report(observations, reference_time=now)

        self.assertEqual(report.total_observations, 10)
        self.assertEqual(report.history_start_at, datetime(2026, 10, 27, 10, 0, tzinfo=timezone.utc))

        # 7 weekly periods from 2026-10-26 through 2026-12-07
        self.assertEqual([p.key for p in report.weekly_periods], [
            "2026-10-26",
            "2026-11-02",
            "2026-11-09",
            "2026-11-16",
            "2026-11-23",
            "2026-11-30",
            "2026-12-07",
        ])
        self.assertTrue(report.weekly_periods[-1].is_in_progress)
        self.assertFalse(report.weekly_periods[-2].is_in_progress)

        self.assertEqual(report.weekly_series[ROLE_SOFTWARE_DEV], (2, 0, 2, 0, 0, 1, 1))
        self.assertEqual(report.weekly_series[ROLE_DATA_AI], (0, 0, 0, 1, 0, 2, 0))
        self.assertEqual(report.weekly_series[ROLE_UNCATEGORIZED], (0, 0, 0, 1, 0, 0, 0))
        self.assertEqual(report.weekly_totals, (2, 0, 2, 2, 0, 3, 1))

        # Monthly periods: 2026-10, 2026-11, 2026-12 (in progress)
        self.assertEqual([p.key for p in report.monthly_periods], ["2026-10", "2026-11", "2026-12"])
        self.assertTrue(report.monthly_periods[-1].is_in_progress)
        self.assertEqual(report.monthly_series[ROLE_SOFTWARE_DEV], (1, 4, 1))
        self.assertEqual(report.monthly_series[ROLE_DATA_AI], (0, 1, 2))
        self.assertEqual(report.monthly_totals, (1, 6, 3))

        # Tied peaks and zero-count quiets
        sw_summary = report.weekly_summaries[ROLE_SOFTWARE_DEV]
        self.assertEqual(sw_summary.peak_count, 2)
        self.assertEqual([p.key for p in sw_summary.peak_periods], ["2026-10-26", "2026-11-09"])
        self.assertEqual(sw_summary.quiet_count, 0)
        self.assertEqual(
            [p.key for p in sw_summary.quiet_periods],
            ["2026-11-02", "2026-11-16", "2026-11-23"],
        )

        # Weekly comparison anchors on latest completed week W6 (2026-11-30, total=3)
        # Previous week W5 (2026-11-23, total=0) -> diff +3 (no misleading percentage!)
        # Prior 4 completed weeks (W2..W5): [0, 2, 2, 0] -> avg 1.00, diff +2.00
        all_comp = report.weekly_comparisons[ALL_CATEGORIES_KEY]
        self.assertEqual(all_comp.target_period.key, "2026-11-30")
        self.assertEqual(all_comp.target_count, 3)
        self.assertEqual(all_comp.previous_count, 0)
        self.assertEqual(all_comp.diff_from_previous, 3)
        self.assertAlmostEqual(all_comp.prior_four_avg, 1.0)
        self.assertAlmostEqual(all_comp.diff_from_four_week_avg, 2.0)
        comp_text = format_comparison_text(all_comp)
        self.assertIn("diff +3", comp_text)
        self.assertNotIn("%", comp_text)

        # Self-contained HTML assertions
        self.assertEqual(report.html_report.count("<svg"), 2)
        self.assertNotIn("https://", report.html_report)
        self.assertNotIn("http://", report.html_report)
        self.assertIn("(in progress)", report.html_report)
        self.assertIn("2026-10-27 10:00 UTC", report.html_report)

    def test_insufficient_baseline_displays_not_yet_available(self):
        now = datetime(2026, 12, 7, 3, 37, tzinfo=timezone.utc)
        observations = [
            _obs("j1", ROLE_SOFTWARE_DEV, datetime(2026, 12, 7, 1, 0, tzinfo=timezone.utc)),
        ]
        report = build_trend_report(observations, reference_time=now)
        comp = report.weekly_comparisons[ALL_CATEGORIES_KEY]
        self.assertIsNone(comp.previous_count)
        self.assertIsNone(comp.prior_four_avg)
        self.assertIn("Not yet available", report.html_report)

    def test_performance_10000_observations_under_5_seconds(self):
        base = datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc)
        observations = [
            _obs(f"job-{i}", ROLE_SOFTWARE_DEV, base + timedelta(hours=i % 4000))
            for i in range(10000)
        ]
        start = time.perf_counter()
        report = build_trend_report(
            observations, reference_time=datetime(2026, 12, 7, 3, 37, tzinfo=timezone.utc)
        )
        elapsed = time.perf_counter() - start
        self.assertEqual(report.total_observations, 10000)
        self.assertLess(elapsed, 5.0)

    def test_write_trend_report_raises_on_invalid_path(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(TrendReportError):
                write_trend_report("<html></html>", tmpdir)


if __name__ == "__main__":
    unittest.main()
