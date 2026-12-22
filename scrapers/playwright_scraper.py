import urllib.parse
from typing import Dict, List, Optional

from scrapers.base import (
    STATUS_BLOCKED,
    STATUS_LAYOUT_MISMATCH,
    STATUS_NETWORK_ERROR,
    BaseScraper,
)
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job


class PlaywrightScraper(BaseScraper):
    """
    Playwright scraper for JavaScript-rendered sites.
    Idles cleanly without launching Chromium when no target sites are configured,
    uses Chromium's native User-Agent, and preserves CSS/font/image asset loads.
    """

    TARGET_SITES: List[Dict[str, str]] = []

    def __init__(self, target_sites: Optional[List[Dict[str, str]]] = None):
        super().__init__("PlaywrightBrowser", max_detail_fetches=10)
        self.target_sites = (
            list(self.TARGET_SITES) if target_sites is None else list(target_sites)
        )

    @staticmethod
    def _should_block_resource(url: str) -> bool:
        lower = (url or "").lower()
        blocked_extensions = (".mp4", ".mp3", ".avi", ".mov", ".webm")
        blocked_domains = (
            "google-analytics.com",
            "googletagmanager.com",
            "facebook.net",
            "ads.linkedin.com",
            "doubleclick.net",
        )
        if any(lower.endswith(ext) or f"{ext}?" in lower for ext in blocked_extensions):
            return True
        return any(domain in lower for domain in blocked_domains)

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        diag = self.reset_diagnostic()

        if not self.target_sites:
            self.logger.info("No browser-rendered target sites configured; skipping Playwright launch.")
            self.finalize_diagnostic(
                empty_confirmed=True,
                note="No browser-rendered target sites configured; skipped browser launch.",
            )
            return found_jobs

        try:
            from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
        except ImportError:
            self.logger.warning("Playwright is not installed. Skipping browser-based scrapers.")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, "Playwright is not installed.")
            return found_jobs

        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    headless=True,
                    args=[
                        "--disable-blink-features=AutomationControlled",
                        "--no-sandbox",
                        "--disable-dev-shm-usage",
                    ],
                )
                context = browser.new_context(
                    viewport={"width": 1280, "height": 720},
                )

                def block_unnecessary_resources(route):
                    if self._should_block_resource(route.request.url):
                        route.abort()
                    else:
                        route.continue_()

                context.route("**/*", block_unnecessary_resources)
                page = context.new_page()

                for site in self.target_sites:
                    site_name = site["name"]
                    site_url = site["url"]
                    self.logger.info(f"Visiting {site_name} ({site_url})...")

                    try:
                        nav_response = page.goto(site_url, wait_until="domcontentloaded", timeout=20000)
                        nav_status = getattr(nav_response, "status", None)
                        if isinstance(nav_status, int):
                            diag.http_status = nav_status
                            if nav_status in (401, 403) or self.is_cloudflare_challenge(nav_response):
                                self.logger.warning(
                                    f"{site_name} blocked automated access (HTTP {nav_status}) at {site_url}."
                                )
                                self.set_diagnostic_status(
                                    STATUS_BLOCKED,
                                    f"{site_name} returned HTTP {nav_status} (access blocked).",
                                    http_status=nav_status,
                                )
                                continue
                            if nav_status >= 400:
                                self.logger.error(
                                    f"{site_name} returned HTTP {nav_status} at {site_url}."
                                )
                                self.set_diagnostic_status(
                                    STATUS_NETWORK_ERROR,
                                    f"{site_name} returned HTTP {nav_status}.",
                                    http_status=nav_status,
                                )
                                continue

                        page.wait_for_timeout(2000)

                        try:
                            main_page_text = clean_text(page.inner_text("body") or "")
                        except Exception:
                            main_page_text = ""

                        raw_links = []
                        for link in page.query_selector_all("a"):
                            try:
                                raw_links.append(
                                    (clean_text(link.inner_text()), link.get_attribute("href") or "")
                                )
                            except Exception:
                                continue

                        diag.raw_count += len(raw_links)
                        if not raw_links:
                            self.logger.warning(
                                f"{site_name} rendered 0 links at {site_url}."
                            )
                            self.set_diagnostic_status(
                                STATUS_LAYOUT_MISMATCH,
                                f"{site_name} rendered 0 links.",
                                http_status=diag.http_status,
                            )
                            continue

                        seen_titles = set()
                        for link_text, href in raw_links:
                            if not link_text:
                                continue
                            if link_text.lower() in seen_titles:
                                diag.record_skip("duplicate")
                                continue

                            job_url = href
                            if href and not href.startswith("http"):
                                base_parts = urllib.parse.urlparse(site_url)
                                base_url = f"{base_parts.scheme}://{base_parts.netloc}"
                                job_url = urllib.parse.urljoin(base_url, href)
                            resolved_url = job_url or site_url

                            if is_relevant_job(link_text):
                                seen_titles.add(link_text.lower())
                                job = Job(
                                    title=link_text,
                                    company=site_name,
                                    url=resolved_url,
                                    source=site_name,
                                )
                                found_jobs.append(job)
                                diag.record_match(job.alert_type)
                                continue

                            if not self.needs_detail_evaluation(link_text):
                                diag.record_skip(self.classify_skip_reason(link_text))
                                continue

                            details = ""
                            if resolved_url != site_url:
                                if diag.detail_fetches_used < self.max_detail_fetches:
                                    diag.detail_fetches_used += 1
                                    try:
                                        page.goto(resolved_url, wait_until="domcontentloaded", timeout=15000)
                                        detail_body = clean_text(page.inner_text("body") or "")
                                        if detail_body and detail_body != main_page_text:
                                            details = detail_body
                                    except Exception as detail_err:
                                        self.logger.warning(
                                            f"Playwright detail fetch failed for {resolved_url}: {detail_err}"
                                        )
                                else:
                                    diag.detail_fetches_skipped_cap += 1

                            job = self.build_classified_job(
                                title=link_text,
                                company=site_name,
                                url=resolved_url,
                                source=site_name,
                                details=details,
                            )
                            if job:
                                seen_titles.add(link_text.lower())
                                found_jobs.append(job)
                                diag.record_match(job.alert_type)
                            else:
                                diag.record_skip(self.classify_skip_reason(link_text, details=details))

                    except PlaywrightTimeout:
                        self.logger.warning(f"Timeout loading {site_name} at {site_url}")
                        self.set_diagnostic_status(STATUS_NETWORK_ERROR, f"Timeout loading {site_name}.")
                    except Exception as e:
                        self.logger.error(f"Error scraping {site_name}: {e}")
                        self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

                browser.close()

        except Exception as e:
            self.logger.error(f"Playwright execution failed: {e}")
            self.set_diagnostic_status(STATUS_NETWORK_ERROR, str(e))

        self.finalize_diagnostic()
        return found_jobs
