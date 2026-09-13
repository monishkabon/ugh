import logging
import requests
from bs4 import BeautifulSoup
from typing import List, Optional

from scrapers.base import BaseScraper
from models.job import Job
from utils.text import clean_text
from utils.matcher import is_relevant_job
from config.settings import DEFAULT_HEADERS

logger = logging.getLogger(__name__)


class LinkedInScraper(BaseScraper):
    """
    Scrapes LinkedIn public job postings for Sri Lanka posted within the last 24 hours.
    Queries role-matched internship and trainee terms against LinkedIn's guest jobs search endpoint.
    """

    SEARCH_API_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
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

    def __init__(self, location: str = DEFAULT_LOCATION, queries: Optional[List[str]] = None):
        super().__init__("LinkedIn")
        self.location = location
        self.queries = queries or self.DEFAULT_ROLE_QUERIES

    def scrape(self) -> List[Job]:
        found_jobs: List[Job] = []
        seen_urls = set()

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

                    # Filter with project role and internship matching rules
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

            except requests.RequestException as e:
                self.logger.warning(f"LinkedIn request failed for query '{query}': {e}")
            except Exception as e:
                self.logger.error(f"LinkedIn parsing error for query '{query}': {e}")

        return found_jobs
