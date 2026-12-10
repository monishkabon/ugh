import logging
import re
import requests
from bs4 import BeautifulSoup
from typing import List, Optional

from scrapers.base import BaseScraper, extract_html_detail_text
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_early_career_candidate, is_relevant_job
from config.settings import DEFAULT_HEADERS

logger = logging.getLogger(__name__)


class LinkedInScraper(BaseScraper):
    """
    Scrapes LinkedIn public job postings for Sri Lanka posted within the last 24 hours.
    Queries role-matched internship, trainee, and bounded early-career terms against
    LinkedIn's guest jobs search endpoint.
    """

    SEARCH_API_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
    DETAIL_API_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"
    DEFAULT_LOCATION = "Sri Lanka"
    # f_TPR=r86400 limits results to postings within the past 24 hours (86,400 seconds)
    TIME_POSTED_RANGE = "r86400"

    # Search queries matching 'intern' and 'trainee' with the target role domains in the list
    DEFAULT_ROLE_QUERIES = [
        "software intern",
        "trainee software",
        "qa intern",
        "trainee qa",
        "data intern",
        "data science intern",
        "full stack intern",
        "trainee full stack",
        "frontend intern",
        "backend intern",
        "devops intern",
        "cloud intern",
        "cyber security intern",
        "network intern",
        "it intern",
        "ui ux intern",
    ]

    DEFAULT_EARLY_CAREER_QUERIES = [
        "junior software engineer",
        "associate software engineer",
        "graduate software engineer",
        "entry level software engineer",
        "junior data analyst",
        "associate qa engineer",
        "junior devops engineer",
        "junior cyber security",
        "junior it support",
    ]

    def __init__(self, location: str = DEFAULT_LOCATION, queries: Optional[List[str]] = None):
        super().__init__("LinkedIn")
        self.location = location
        self.queries = queries if queries is not None else [
            *self.DEFAULT_ROLE_QUERIES,
            *self.DEFAULT_EARLY_CAREER_QUERIES,
        ]

    def _build_detail_url(self, job_url: str) -> str:
        match = re.search(r"-(\d+)(?:/)?$", job_url)
        if match:
            return self.DETAIL_API_URL.format(job_id=match.group(1))
        return job_url

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls = set()
        detail_fetches = 0

        headers = {
            **DEFAULT_HEADERS,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Referer": "https://www.linkedin.com/jobs/search",
        }

        session = requests.Session()
        session.headers.update(headers)

        for query in self.queries:
            try:
                params = {
                    "keywords": query,
                    "location": self.location,
                    "f_TPR": self.TIME_POSTED_RANGE,
                    "start": 0,
                }
                response = session.get(
                    self.SEARCH_API_URL,
                    params=params,
                    timeout=15,
                )

                if response.status_code == 429:
                    self.logger.warning(
                        f"LinkedIn rate limit reached (HTTP 429) for query '{query}'. Skipping query."
                    )
                    continue

                response.raise_for_status()

                soup = BeautifulSoup(response.text, "html.parser")
                cards = soup.find_all("li")

                for card in cards:
                    # Job title: in <h3> tag
                    title_tag = card.find("h3")
                    if not title_tag:
                        continue
                    title = clean_text(title_tag.get_text())

                    # Company name: in <h4> tag
                    company_tag = card.find("h4")
                    company = clean_text(company_tag.get_text()) if company_tag else "Unknown Company"

                    # Link: anchor tag with job url
                    link_tag = card.find("a", class_="base-card__full-link") or card.find("a")
                    if not link_tag or not link_tag.get("href"):
                        continue

                    # Clean tracking query parameters (?position=...&refId=...&trackingId=...)
                    # to keep job URLs stable and ensure reliable deduplication
                    raw_url = link_tag["href"]
                    clean_url = raw_url.split("?")[0].strip()

                    if not clean_url or clean_url in seen_urls:
                        continue

                    if is_relevant_job(title):
                        seen_urls.add(clean_url)
                        found_jobs.append(
                            Job(
                                title=title,
                                company=company,
                                url=clean_url,
                                source="LinkedIn",
                            )
                        )
                        continue

                    if not is_early_career_candidate(title):
                        continue

                    details = ""
                    if detail_fetches < self.max_detail_fetches:
                        detail_fetches += 1
                        details = self.fetch_detail_text(
                            self._build_detail_url(clean_url),
                            headers=headers,
                            listing_html=response.text if isinstance(response.text, str) else "",
                            session=session,
                        )
                    if not details:
                        snippet = card.find(class_="job-search-card__snippet")
                        if snippet:
                            details = extract_html_detail_text(str(snippet))

                    job = self.build_classified_job(
                        title=title,
                        company=company,
                        url=clean_url,
                        source="LinkedIn",
                        details=details,
                    )
                    if job:
                        seen_urls.add(clean_url)
                        found_jobs.append(job)

            except requests.RequestException as e:
                self.logger.warning(f"LinkedIn request failed for query '{query}': {e}")
            except Exception as e:
                self.logger.error(f"LinkedIn parsing error for query '{query}': {e}")

        return found_jobs
