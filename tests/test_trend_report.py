from datetime import datetime, timedelta, timezone
import os
import tempfile
import time
import unittest

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP
from services.job_history import ALERT_TYPE_UNKNOWN, JobObservation
from services.trend_report import (
    ALL_CATEGORIES_KEY,
    TrendReportError,
    WeeklyReport,
    build_trend_report,
    build_weekly_report,
    format_comparison_text,
    write_trend_report,
)
from utils.role_categories import (
    ROLE_CYBERSECURITY,
    ROLE_DATA_AI,
    ROLE_QA_TESTING,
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

    def test_build_weekly_report_splits_categories_sources_zero_weeks_and_legacy(self):
        # Reference run: Monday 2026-12-21 03:27 UTC
        # W1 (2026-11-30): 1 legacy unknown-type Software observation
        # W2 (2026-12-07): 0 observations (explicit zero-count week!)
        # W3 (2026-12-14): Target completed week -> 2 internships + 1 entry_level + 1 unknown = 4
        # W4 (2026-12-21): Current in-progress week -> 1 internship
        obs = [
            JobObservation(
                job_id="leg-1",
                title="Software Engineer Intern",
                company="LegacyCorp",
                url="https://example.com/leg1",
                source="TopJobs",
                role_category=ROLE_SOFTWARE_DEV,
                first_seen_at=datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc),
            ),
            JobObservation(
                job_id="w3-1",
                title="Intern - Offensive Security",
                company="NodeRisk",
                url="https://rooster.jobs/jobs/515464",
                source="Rooster",
                role_category=ROLE_CYBERSECURITY,
                first_seen_at=datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc),
                alert_type=ALERT_TYPE_INTERNSHIP,
                match_basis="title_role:security",
            ),
            JobObservation(
                job_id="w3-2",
                title="QA Engineer Intern",
                company="Ceylon Digital",
                url="https://linkedin.com/jobs/view/2",
                source="LinkedIn",
                role_category=ROLE_QA_TESTING,
                first_seen_at=datetime(2026, 12, 17, 14, 0, tzinfo=timezone.utc),
                alert_type=ALERT_TYPE_INTERNSHIP,
                match_basis="title_role:qa",
            ),
            JobObservation(
                job_id="w3-3",
                title="Associate Data Analyst",
                company="Codimite",
                url="https://codimite.ai/jobs/3",
                source="Codimite",
                role_category=ROLE_DATA_AI,
                first_seen_at=datetime(2026, 12, 18, 11, 0, tzinfo=timezone.utc),
                alert_type=ALERT_TYPE_ENTRY_LEVEL,
                match_basis="entry_level:data analyst:<=2yr_exp",
            ),
            JobObservation(
                job_id="w3-4",
                title="Legacy Software Intern",
                company="OldCo",
                url="https://rooster.jobs/jobs/4",
                source="Rooster",
                role_category=ROLE_SOFTWARE_DEV,
                first_seen_at=datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc),
                alert_type=ALERT_TYPE_UNKNOWN,
                match_basis="",
            ),
            JobObservation(
                job_id="w4-1",
                title="Web Developer Intern",
                company="Durowave",
                url="https://linkedin.com/jobs/view/5",
                source="LinkedIn",
                role_category=ROLE_SOFTWARE_DEV,
                first_seen_at=datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc),
                alert_type=ALERT_TYPE_INTERNSHIP,
                match_basis="title_role:web develop",
            ),
        ]
        ref_now = datetime(2026, 12, 21, 3, 27, tzinfo=timezone.utc)
        weekly = build_weekly_report(obs, reference_time=ref_now)
        self.assertIsInstance(weekly, WeeklyReport)
        self.assertEqual(weekly.total_observations, 6)
        self.assertIsNotNone(weekly.target_week)
        self.assertEqual(weekly.target_week.key, "2026-12-14")
        self.assertFalse(weekly.target_week.is_in_progress)

        # Contiguous weeks include zero-count week 2026-12-07
        self.assertEqual(
            [p.key for p in weekly.weekly_periods],
            ["2026-11-30", "2026-12-07", "2026-12-14", "2026-12-21"],
        )
        self.assertEqual(weekly.weekly_totals, (1, 0, 4, 1))

        # Target-week splits sum to target_week_total == 4
        self.assertEqual(weekly.target_week_total, 4)
        self.assertEqual(
            weekly.target_week_by_alert_type,
            {
                ALERT_TYPE_INTERNSHIP: 2,
                ALERT_TYPE_ENTRY_LEVEL: 1,
                ALERT_TYPE_UNKNOWN: 1,
            },
        )
        self.assertEqual(sum(weekly.target_week_by_alert_type.values()), weekly.target_week_total)
        self.assertEqual(sum(weekly.target_week_by_category.values()), weekly.target_week_total)
        self.assertEqual(sum(weekly.target_week_by_source.values()), weekly.target_week_total)
        self.assertEqual(weekly.target_week_by_source["Rooster"], 2)
        self.assertEqual(weekly.target_week_by_source["LinkedIn"], 1)
        self.assertEqual(weekly.target_week_by_source["Codimite"], 1)
        self.assertEqual(len(weekly.target_week_jobs), 4)

        # Weekly comparison vs prior zero-count week W2 (diff +4, no %)
        self.assertIsNotNone(weekly.weekly_comparison)
        self.assertEqual(weekly.weekly_comparison.previous_count, 0)
        self.assertEqual(weekly.weekly_comparison.diff_from_previous, 4)

        # HTML assertions: SVG chart, target-week jobs table, legacy basis label
        self.assertIn("<svg", weekly.html_report)
        self.assertIn("2026-12-14 to 2026-12-20", weekly.html_report)
        self.assertIn("2026-12-07 to 2026-12-13", weekly.html_report)
        self.assertIn("Intern - Offensive Security", weekly.html_report)
        self.assertIn("Associate Data Analyst", weekly.html_report)
        self.assertIn("title_role:security", weekly.html_report)
        self.assertIn("legacy", weekly.html_report.lower())

    def test_build_weekly_report_empty_history_and_zero_target_week(self):
        ref_now = datetime(2026, 12, 21, 3, 27, tzinfo=timezone.utc)
        empty_weekly = build_weekly_report([], reference_time=ref_now)
        self.assertEqual(empty_weekly.total_observations, 0)
        self.assertIsNone(empty_weekly.target_week)
        self.assertIn("No Observation Data Available Yet", empty_weekly.html_report)

        # History exists from 2 weeks ago, but latest completed week had 0 jobs
        older_obs = [
            _obs("old-1", ROLE_SOFTWARE_DEV, datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc))
        ]
        zero_target = build_weekly_report(older_obs, reference_time=ref_now)
        self.assertEqual(zero_target.target_week.key, "2026-12-14")
        self.assertEqual(zero_target.target_week_total, 0)
        self.assertEqual(len(zero_target.target_week_jobs), 0)
        self.assertIn("No new qualifying postings were observed during this week", zero_target.html_report)


if __name__ == "__main__":
    unittest.main()
