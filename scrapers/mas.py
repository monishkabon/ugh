from scrapers.oracle_hcm import OracleHcmScraper


class MasScraper(OracleHcmScraper):
    """
    Scrapes job postings from MAS Holdings via their Oracle Cloud HCM
    Candidate Experience REST API.
    """

    BASE_API_URL = (
        "https://egmh.fa.us6.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    )
    JOB_BASE_URL = (
        "https://egmh.fa.us6.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job"
    )

    def __init__(self, page_limit: int = 100):
        super().__init__(
            name="MAS Holdings",
            base_api_url=self.BASE_API_URL,
            job_base_url=self.JOB_BASE_URL,
            site_number="CX_1",
            default_company="MAS Holdings",
            log_label="MAS Holdings",
            page_limit=page_limit,
        )
