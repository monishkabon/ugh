"""Deterministic title-to-primary-role classification for weekly and monthly reporting."""
import re
from typing import Tuple

ROLE_SOFTWARE_DEV = "Software Development"
ROLE_DATA_AI = "Data/AI"
ROLE_CYBERSECURITY = "Cybersecurity"
ROLE_CLOUD_DEVOPS = "Cloud/DevOps"
ROLE_QA_TESTING = "QA/Testing"
ROLE_IT_SUPPORT = "IT Support"
ROLE_UNCATEGORIZED = "Uncategorized"

ROLE_CATEGORIES: Tuple[str, ...] = (
    ROLE_SOFTWARE_DEV,
    ROLE_DATA_AI,
    ROLE_CYBERSECURITY,
    ROLE_CLOUD_DEVOPS,
    ROLE_QA_TESTING,
    ROLE_IT_SUPPORT,
    ROLE_UNCATEGORIZED,
)

VALID_ROLE_CATEGORIES = frozenset(ROLE_CATEGORIES)


def _compile_pattern(terms: Tuple[str, ...]) -> re.Pattern:
    """Compile case-insensitive token-bounded regex from keyword terms."""
    parts = []
    for term in terms:
        escaped = re.escape(term)
        if term == "it" or term.startswith("it "):
            parts.append(rf"(?<!non-)(?<!non\s)(?<![a-z0-9]){escaped}(?![a-z0-9])")
        elif term == "coding":
            parts.append(rf"(?<!medical\s)(?<!clinical\s)(?<![a-z0-9]){escaped}(?![a-z0-9])")
        elif term in ("system engineer", "systems engineer"):
            parts.append(rf"(?<!embedded\s)(?<![a-z0-9]){escaped}(?![a-z0-9])")
        else:
            parts.append(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])")
    return re.compile("|".join(parts), re.IGNORECASE)


_NON_TECH_CATEGORY_EXCLUSION_RE = re.compile(
    r"(?<![a-z0-9])(?:non-it|non\s+it|medical\s+coding|clinical\s+coding|medical\s*/\s*clinical\s+coding|business\s+development)(?![a-z0-9])",
    re.IGNORECASE,
)

# Precedence order:
# Cybersecurity > QA/Testing > Data/AI > Cloud/DevOps > IT Support (explicit) >
# Software Development > IT Support (generic IT fallback) > Uncategorized
_CATEGORY_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    (
        ROLE_CYBERSECURITY,
        _compile_pattern(
            (
                "cybersecurity",
                "cyber security",
                "cyber defense",
                "information security",
                "infosec",
                "network security",
                "security operations",
                "digital forensics",
                "vulnerability assessment",
                "penetration testing",
                "pentesting",
                "pentest",
                "incident handling",
                "incident response",
                "secure software",
                "secure system",
                "secure systems",
                "platform security",
                "cloud security",
                "application security",
                "appsec",
                "security pre-sales",
                "data privacy",
                "health information security",
                "iot security",
                "industrial security",
                "hardware security",
                "security analyst",
                "security engineer",
                "security architect",
                "security intern",
                "offensive security",
                "devsecops",
                "soc",
                "ciso",
                "security",
            )
        ),
    ),
    (
        ROLE_QA_TESTING,
        _compile_pattern(
            (
                "quality assurance",
                "quality engineer",
                "quality engineering",
                "quality analyst",
                "software quality",
                "software testing",
                "software testing - manual",
                "software testing - automation",
                "test engineer",
                "test automation",
                "automation testing",
                "manual testing",
                "automation engineer",
                "qa engineer",
                "qa engineering",
                "qa analyst",
                "qa intern",
                "tester",
                "sdet",
                "qa",
                "qe",
            )
        ),
    ),
    (
        ROLE_DATA_AI,
        _compile_pattern(
            (
                "data scientist",
                "data science",
                "data analyst",
                "data analytics",
                "analytics",
                "data engineer",
                "data engineering",
                "data architect",
                "data intelligence",
                "data warehouse",
                "data visualization",
                "data mining",
                "big data",
                "machine learning",
                "artificial intelligence",
                "ai engineer",
                "ai/ml",
                "ml engineer",
                "mlops",
                "deep learning",
                "natural language processing",
                "nlp",
                "computer vision",
                "business intelligence",
                "business intelligence engineering",
                "business analytics",
                "power bi",
                "tableau",
                "etl",
                "generative ai",
                "genai",
                "llm",
                "ai",
                "ml",
                "bi",
            )
        ),
    ),
    (
        ROLE_CLOUD_DEVOPS,
        _compile_pattern(
            (
                "devops",
                "dev ops",
                "cloud engineer",
                "cloud computing",
                "cloud architect",
                "cloud infrastructure",
                "cloud",
                "site reliability",
                "sre",
                "platform engineer",
                "infrastructure engineer",
                "kubernetes",
                "docker",
                "terraform",
                "aws",
                "azure",
                "gcp",
                "ci/cd",
                "release engineer",
            )
        ),
    ),
    (
        ROLE_IT_SUPPORT,
        _compile_pattern(
            (
                "it support",
                "it support specialist",
                "technical support",
                "tech support",
                "application support",
                "application support engineer",
                "help desk",
                "helpdesk",
                "service desk",
                "desktop support",
                "erp support",
                "support engineer",
                "support specialist",
                "support analyst",
                "system admin",
                "systems admin",
                "system administrator",
                "systems administrator",
                "sysadmin",
                "network admin",
                "network engineer",
                "system engineer",
                "systems engineer",
                "it technician",
                "it operations",
                "it service",
                "it intern",
                "information technology intern",
            )
        ),
    ),
    (
        ROLE_SOFTWARE_DEV,
        _compile_pattern(
            (
                "software developer",
                "software development",
                "software engineer",
                "software engineering",
                "software intern",
                "software",
                "full stack",
                "full-stack",
                "fullstack",
                "back-end",
                "backend",
                "front-end",
                "frontend",
                "front end",
                "web developer",
                "web development",
                "web dev",
                "web engineer",
                "mobile developer",
                "mobile development",
                "application developer",
                "application development",
                "app developer",
                "app development",
                "ui developer",
                "ux developer",
                "ui/ux engineer",
                "ui/ux engineering",
                "ui/ux designer",
                "ui/ux",
                "ui / ux",
                "ux/ui",
                "ux / ui",
                "ux designer",
                "ui designer",
                "developer",
                "programmer",
                "programming",
                "coding",
                "java",
                "python",
                "javascript",
                "typescript",
                "react",
                "angular",
                "node",
                "nodejs",
                "golang",
                ".net",
                "c#",
                "c++",
                "ruby",
                "php",
                "flutter",
                "android",
                "ios",
                "sql developer",
                "embedded",
                "firmware",
                "blockchain",
                "power platform",
                "robotics",
                "trainee se",
                "intern se",
                "se",
            )
        ),
    ),
    (
        ROLE_IT_SUPPORT,
        _compile_pattern(
            (
                "information technology",
                "managed services",
                "implementation consultant",
                "it associate",
                "it specialist",
                "it executive",
                "it officer",
                "it internship",
                "hardware",
                "it",
            )
        ),
    ),
)


def classify_role_category(title: str) -> str:
    """Assign at most one primary role category to a posting title."""
    if not title or not isinstance(title, str):
        return ROLE_UNCATEGORIZED

    normalized = title.strip()
    if not normalized:
        return ROLE_UNCATEGORIZED

    if _NON_TECH_CATEGORY_EXCLUSION_RE.search(normalized):
        return ROLE_UNCATEGORIZED

    for category, pattern in _CATEGORY_PATTERNS:
        if pattern.search(normalized):
            return category

    return ROLE_UNCATEGORIZED
