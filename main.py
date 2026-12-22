import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import logging
import os
import sys
import time
from typing import List, Optional

from config.settings import JOB_HISTORY_FILE, SCRAPER_LOG_FILE
from models.job import ALERT_TYPE_ENTRY_LEVEL, Job
from scrapers.base import PortalDiagnostic
from services.job_history import (
    JobHistoryError,
    clean_job_history,
    load_job_history,
    record_job_observations,
)
from services.notifier import (
    format_job_message,
    send_email_notification,
    send_trend_report_email,
    send_weekly_report_email,
)
from services.storage import load_seen_jobs, save_seen_jobs
from services.trend_report import TrendReportError, build_trend_report, build_weekly_report
from utils.logging_config import (
    cleanup_log_handlers,
    flush_logging_handlers,
    format_portal_diagnostics,
    setup_logging,
)
from scrapers import (
    TopJobsScraper,
    RoosterScraper,
    WSO2Scraper,
    CodeGenScraper,
    NinetyNineXScraper,
    SmartRecruitersScraper,
    WorkdayScraper,
    ITProScraper,
    PlaywrightScraper,
    LinkedInScraper,
    XpressJobsScraper,
    HayleysScraper,
    KeellsScraper,
    MasScraper,
    SoftSoraScraper,
    MitespScraper,
    SingerScraper,
    CargillsScraper,
    OctaveScraper,
    CodimiteScraper,
    DialogScraper,
    AscenticScraper,
    HnbScraper,
    VirtusaScraper,
)

# Logger configured in run_scraper() via utils.logging_config.setup_logging
logger = logging.getLogger(__name__)


def _should_send_trend_report(send_trend_report: Optional[bool]) -> bool:
    if send_trend_report is not None:
        return bool(send_trend_report)
    return os.getenv("SEND_TREND_REPORT", "").strip().lower() in ("1", "true", "yes")


def _should_send_weekly_report(send_weekly_report: Optional[bool]) -> bool:
    if send_weekly_report is not None:
        return bool(send_weekly_report)
    return os.getenv("SEND_WEEKLY_REPORT", "").strip().lower() in ("1", "true", "yes")


def _should_clean_history(clean_history: Optional[bool]) -> bool:
    if clean_history is not None:
        return bool(clean_history)
    return os.getenv("CLEAN_JOB_HISTORY", "").strip().lower() in ("1", "true", "yes")


def _should_dry_run(dry_run: Optional[bool]) -> bool:
    if dry_run is not None:
        return bool(dry_run)
    return os.getenv("SCRAPER_DRY_RUN", "").strip().lower() in ("1", "true", "yes")


def run_scraper(
    send_trend_report: Optional[bool] = None,
    history_file: Optional[str] = None,
    observed_at: Optional[datetime] = None,
    log_file: Optional[str] = None,
    clean_history: Optional[bool] = None,
    send_weekly_report: Optional[bool] = None,
    dry_run: Optional[bool] = None,
) -> bool:
    """Main entry point — orchestrates concurrent scrapers, deduplicates, records history, and notifies."""
    active_log_file = setup_logging(log_file=log_file)
    is_dry_run = _should_dry_run(dry_run)
    start_time = time.time()
    logger.info("=" * 60)
    logger.info("🚀 Starting Internship Job Scraper (Modular & Concurrent)")
    logger.info(f"📝 Diagnostic log file: {active_log_file}")
    if is_dry_run:
        logger.info("🧪 Dry-run mode enabled: outbound emails and state file updates will be skipped.")
    logger.info("=" * 60)

    seen_jobs = load_seen_jobs()
    all_found_jobs: List[Job] = []
    portal_diagnostics = []

    # 1. Concurrent HTTP & API scrapers
    http_scrapers = [
        TopJobsScraper(),
        RoosterScraper(),
        WSO2Scraper(),
        CodeGenScraper(),
        NinetyNineXScraper(),
        SmartRecruitersScraper(),
        WorkdayScraper(),
        ITProScraper(),
        LinkedInScraper(),
        XpressJobsScraper(),
        HayleysScraper(),
        KeellsScraper(),
        MasScraper(),
        SoftSoraScraper(),
        MitespScraper(),
        SingerScraper(),
        CargillsScraper(),
        OctaveScraper(),
        CodimiteScraper(),
        DialogScraper(),
        AscenticScraper(),
        HnbScraper(),
        VirtusaScraper(),
    ]

    logger.info(f"⚡ Launching {len(http_scrapers)} HTTP/API scrapers in parallel...")
    http_start = time.time()

    with ThreadPoolExecutor(max_workers=len(http_scrapers)) as executor:
        future_to_scraper = {executor.submit(s.scrape): s for s in http_scrapers}
        for future in as_completed(future_to_scraper):
            scraper = future_to_scraper[future]
            try:
                results = future.result()
                diag = getattr(scraper, "last_diagnostic", None)
                if isinstance(diag, PortalDiagnostic):
                    portal_diagnostics.append(diag)
                logger.info(f"  ✓ {scraper.name}: Found {len(results)} matching job(s)")
                all_found_jobs.extend(results)
            except Exception as e:
                logger.error(f"  ✗ {scraper.name} scraper threw an exception: {e}")

    logger.info(f"⚡ HTTP/API scraping completed in {time.time() - http_start:.2f}s")

    # 2. Browser-based scrapers (Playwright)
    playwright_scraper = PlaywrightScraper()
    logger.info(f"🌐 Running browser-based scraper ({playwright_scraper.name})...")
    browser_start = time.time()
    try:
        browser_results = playwright_scraper.scrape()
        browser_diag = getattr(playwright_scraper, "last_diagnostic", None)
        if isinstance(browser_diag, PortalDiagnostic):
            portal_diagnostics.append(browser_diag)
        logger.info(f"  ✓ Browser scraper: Found {len(browser_results)} matching job(s)")
        all_found_jobs.extend(browser_results)
    except Exception as e:
        logger.error(f"  ✗ Browser scraper failed: {e}")
    logger.info(f"🌐 Browser scraping completed in {time.time() - browser_start:.2f}s")

    if portal_diagnostics:
        logger.info("\n📋 Per-portal diagnostic summary:")
        for line in format_portal_diagnostics(sorted(portal_diagnostics, key=lambda d: d.portal_name.lower())):
            if line.startswith("DEGRADED PORTALS"):
                logger.warning(f"   {line}")
            else:
                logger.info(f"   {line}")

    # 3. Deduplicate and detect new jobs (process internships first so internship classification wins)
    logger.info("\n🔍 Processing and deduplicating results...")
    prioritized_jobs = sorted(
        all_found_jobs,
        key=lambda job: 1 if job.alert_type == ALERT_TYPE_ENTRY_LEVEL else 0,
    )
    new_jobs: List[Job] = []
    for job in prioritized_jobs:
        if job.job_id not in seen_jobs:
            new_jobs.append(job)
            seen_jobs.add(job.job_id)

    logger.info(f"   Total matching jobs found: {len(all_found_jobs)}")
    logger.info(f"   New (unseen) jobs:        {len(new_jobs)}")

    # 4. Notify if new jobs found (skipped in dry-run mode)
    if is_dry_run:
        if new_jobs:
            logger.info("\n🧪 Dry-run mode: previewing new jobs (email skipped):")
            for job in new_jobs:
                logger.info(f"   🆕 {job.title} @ {job.source}")
                logger.info(f"      {job.url}")
        else:
            logger.info("\n✅ Dry-run mode: no new internship or entry-level postings found.")

        total_duration = time.time() - start_time
        logger.info("=" * 60)
        logger.info(f"🏁 Dry-run finished in {total_duration:.2f}s!")
        logger.info("=" * 60)
        flush_logging_handlers()
        return True

    if new_jobs:
        logger.info("\n📧 Sending notification for new jobs...")
        for job in new_jobs:
            logger.info(f"   🆕 {job.title} @ {job.source}")
            logger.info(f"      {job.url}")

        html_body = format_job_message(new_jobs)
        entry_count = sum(1 for job in new_jobs if job.alert_type == ALERT_TYPE_ENTRY_LEVEL)
        intern_count = len(new_jobs) - entry_count
        if entry_count == 0:
            subject = f"🔔 {len(new_jobs)} New Internship(s) Found!"
        elif intern_count == 0:
            subject = f"🔔 {entry_count} New Entry-Level Job(s) Found!"
        else:
            subject = f"🔔 {intern_count} New Internship(s) & {entry_count} Entry-Level Job(s) Found!"
        send_email_notification(html_body, subject)
    else:
        logger.info("\n✅ No new internship or entry-level postings found. Will check again next run.")

    # 5. Persist seen jobs
    save_seen_jobs(seen_jobs)

    # 6. Optionally clean legacy/polluted history and record first observations without blocking alerts
    target_history_file = JOB_HISTORY_FILE if history_file is None else history_file
    history_ok = True
    try:
        if _should_clean_history(clean_history):
            kept_obs, removed_cnt, updated_cnt = clean_job_history(file_path=target_history_file)
            logger.info(
                f"🧹 Cleaned trend history: kept={len(kept_obs)}, removed={removed_cnt}, updated={updated_cnt}."
            )
        new_observations = record_job_observations(
            all_found_jobs,
            file_path=target_history_file,
            observed_at=observed_at,
        )
        logger.info(f"📈 Recorded {len(new_observations)} new job observation(s) to trend history.")
    except JobHistoryError as e:
        history_ok = False
        logger.error(f"❌ Failed to record trend history: {e}")

    # 7. Send weekly personal report and/or monthly personal trend digest only when scheduled/requested
    want_weekly = _should_send_weekly_report(send_weekly_report)
    want_monthly = _should_send_trend_report(send_trend_report)
    loaded_observations = None

    weekly_ok = True
    if want_weekly:
        logger.info("\n📊 Generating weekly job posting report...")
        if not history_ok:
            weekly_ok = False
            logger.error(
                "❌ Weekly job report aborted: job history could not be read/updated cleanly."
            )
        else:
            try:
                loaded_observations = load_job_history(file_path=target_history_file)
                weekly_report = build_weekly_report(
                    loaded_observations, reference_time=observed_at
                )
                weekly_ok = send_weekly_report_email(weekly_report)
                if not weekly_ok:
                    logger.error("❌ Weekly job report email delivery failed.")
            except (JobHistoryError, TrendReportError, Exception) as e:
                weekly_ok = False
                logger.error(f"❌ Weekly job report failed: {e}")

    trend_ok = True
    if want_monthly:
        logger.info("\n📊 Generating monthly job posting trends digest...")
        if not history_ok:
            trend_ok = False
            logger.error(
                "❌ Monthly trend digest aborted: job history could not be read/updated cleanly."
            )
        else:
            try:
                observations = (
                    loaded_observations
                    if loaded_observations is not None
                    else load_job_history(file_path=target_history_file)
                )
                report = build_trend_report(observations, reference_time=observed_at)
                trend_ok = send_trend_report_email(report)
                if not trend_ok:
                    logger.error("❌ Monthly trend digest email delivery failed.")
            except (JobHistoryError, TrendReportError, Exception) as e:
                trend_ok = False
                logger.error(f"❌ Monthly trend digest failed: {e}")

    total_duration = time.time() - start_time
    logger.info("=" * 60)
    logger.info(f"🏁 Finished in {total_duration:.2f}s!")
    logger.info("=" * 60)
    flush_logging_handlers()
    return history_ok and trend_ok and weekly_ok


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run internship job scraper.")
    parser.add_argument(
        "--send-trend-report",
        action="store_true",
        default=None,
        help="Generate and send the monthly personal job posting trends digest.",
    )
    parser.add_argument(
        "--send-weekly-report",
        action="store_true",
        default=None,
        help="Generate and send the dedicated weekly personal job posting report.",
    )
    parser.add_argument(
        "--clean-history",
        action="store_true",
        default=None,
        help="Clean non-matching entries and re-classify existing job observation history in place.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=None,
        help="Run all scrapers and write diagnostic logs without sending emails or modifying state files.",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    args = _parse_args()
    ok = run_scraper(
        send_trend_report=args.send_trend_report,
        clean_history=args.clean_history,
        send_weekly_report=args.send_weekly_report,
        dry_run=args.dry_run,
    )
    if not ok:
        sys.exit(1)
