from scrapers.oracle_hcm import OracleHcmScraper


class HayleysScraper(OracleHcmScraper):
    """
    Scrapes job postings from Hayleys Group via their Oracle Cloud HCM
    Candidate Experience REST API.
    """

    BASE_API_URL = (
        "https://emdm.fa.ap1.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    )
    JOB_BASE_URL = (
        "https://emdm.fa.ap1.oraclecloud.com/hcmUI/CandidateExperience/en/sites/hayleys-careers/job"
    )

    def __init__(self):
        super().__init__(
            name="Hayleys",
            base_api_url=self.BASE_API_URL,
            job_base_url=self.JOB_BASE_URL,
            site_number="CX_23001",
            default_company="Hayleys Group",
            log_label="Hayleys",
            page_limit=100,
        )
