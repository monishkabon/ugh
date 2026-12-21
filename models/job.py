import hashlib
from dataclasses import dataclass, field


ALERT_TYPE_INTERNSHIP = "internship"
ALERT_TYPE_ENTRY_LEVEL = "entry_level"
VALID_ALERT_TYPES = frozenset({ALERT_TYPE_INTERNSHIP, ALERT_TYPE_ENTRY_LEVEL})


@dataclass
class Job:
    """Represents a single job posting."""
    title: str
    company: str
    url: str
    source: str
    job_id: str = field(default="")
    alert_type: str = field(default=ALERT_TYPE_INTERNSHIP)
    match_basis: str = field(default="")

    def __post_init__(self):
        if not self.alert_type:
            self.alert_type = ALERT_TYPE_INTERNSHIP
        elif self.alert_type not in VALID_ALERT_TYPES:
            raise ValueError(f"Invalid alert_type: {self.alert_type!r}")
        self.match_basis = str(self.match_basis or "").strip()
        if not self.job_id:
            self.job_id = self.compute_job_id(self.title, self.company, self.url)

    @staticmethod
    def compute_job_id(title: str, company: str, url: str = "") -> str:
        """Create a unique MD5 hash for a job matching the original format."""
        raw_string = f"{title.strip().lower()}|{company.strip().lower()}|{url.strip().lower()}"
        return hashlib.md5(raw_string.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict:
        """Serialize job to dictionary."""
        return {
            "title": self.title,
            "company": self.company,
            "url": self.url,
            "source": self.source,
            "job_id": self.job_id,
            "alert_type": self.alert_type,
            "match_basis": self.match_basis,
        }
