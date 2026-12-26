import unittest

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP
from utils.matcher import (
    assess_experience_eligibility,
    classify_job_alert_type,
    classify_job_with_basis,
    is_entry_level_job,
    is_relevant_job,
    matches_non_target_domain,
)


class TestMatcher(unittest.TestCase):
    def test_existing_internship_behavior_preserved(self):
        self.assertTrue(is_relevant_job("Software Engineering Intern"))
        self.assertTrue(is_relevant_job("Trainee Full-Stack Developer"))
        self.assertTrue(is_relevant_job("Data Analyst Trainee"))
        self.assertFalse(is_relevant_job("Logistics Intern"))
        self.assertFalse(is_relevant_job("Junior Software Engineer"))

    def test_explicit_entry_level_mode_with_title_signals(self):
        eligible_titles = [
            "Entry-Level Software Engineer",
            "Entry Level Data Analyst",
            "Graduate Software Engineer",
            "Fresh Graduate QA Engineer",
            "Junior Backend Developer",
            "Jr. DevOps Engineer",
            "Associate Software Engineer",
            "Fresher Full Stack Developer",
        ]
        for title in eligible_titles:
            with self.subTest(title=title):
                self.assertTrue(is_relevant_job(title, mode="entry_level"))
                self.assertTrue(is_entry_level_job(title))
                self.assertEqual(classify_job_alert_type(title), ALERT_TYPE_ENTRY_LEVEL)

    def test_details_signals_for_graduate_trainee_and_entry_level(self):
        self.assertTrue(
            is_entry_level_job(
                "Software Engineer",
                details="Ideal for recent graduates looking for an entry-level role.",
            )
        )
        self.assertTrue(
            is_entry_level_job(
                "Data Analyst",
                details="Join our graduate trainee program in Business Intelligence.",
            )
        )
        self.assertTrue(
            is_entry_level_job(
                "QA Engineer",
                details="Seniority level: Entry level",
            )
        )
        # Academic degree / mentoring prose must not falsely qualify unknown-experience roles
        self.assertFalse(
            is_entry_level_job(
                "Software Engineer",
                details="Bachelor's or graduate degree required. Mentor junior engineers.",
            )
        )
        self.assertFalse(
            is_entry_level_job(
                "Software Engineer",
                details="Associate degree in Computer Science required.",
            )
        )

    def test_experience_threshold_zero_to_two_years_and_over_two_years(self):
        within_two = [
            "0-1 years of experience",
            "0-2 years experience",
            "0–2 years of relevant experience",
            "1 to 2 years of experience",
            "2 years of experience required",
            "Up to 2 years of experience",
            "No more than 2 years of experience",
            "Less than 2 years experience",
            "No experience required",
            "6-12 months of experience",
            "18 months experience",
            "Two years of software engineering experience",
        ]
        for details in within_two:
            with self.subTest(details=details):
                self.assertTrue(assess_experience_eligibility(details))
                self.assertTrue(is_entry_level_job("Software Engineer", details=details))

        over_two = [
            "3 years of experience",
            "3+ years experience",
            "2+ years of experience",
            "1-3 years of experience",
            "2-4 years experience",
            "More than 2 years of experience",
            "Over 2 years experience",
            "Minimum 3 years of experience",
            "At least 3 years experience",
            "36 months of experience",
            "Three years of experience",
            "More than two years of experience",
        ]
        for details in over_two:
            with self.subTest(details=details):
                self.assertFalse(assess_experience_eligibility(details))
                # Even with an entry-level label, > 2 years must exclude
                self.assertFalse(is_entry_level_job("Entry-Level Software Engineer", details=details))
                self.assertFalse(is_entry_level_job("Junior Software Engineer", details=details))

    def test_unknown_experience_and_non_experience_numbers(self):
        # Unknown experience without explicit early-career label is excluded
        self.assertIsNone(assess_experience_eligibility("Celebrating 25 years in business."))
        self.assertIsNone(assess_experience_eligibility("Founded 15 years ago. Build Python 3 APIs."))
        self.assertFalse(
            is_entry_level_job(
                "Software Engineer",
                details="Celebrating 25 years in business. Build scalable Python 3 services.",
            )
        )
        # Non-experience company heritage numbers should not disqualify explicit junior roles
        self.assertTrue(
            is_entry_level_job(
                "Junior Software Engineer",
                details="With over 20 years in business, we build cloud systems.",
            )
        )

    def test_role_relevance_senior_managerial_and_internship_precedence(self):
        # Non-matching role areas are excluded even with entry-level/0-1 years signals
        self.assertFalse(is_entry_level_job("Entry-Level Accountant", details="0-1 years experience"))
        self.assertFalse(is_entry_level_job("Junior HR Executive", details="Fresh graduate"))
        self.assertIsNone(classify_job_alert_type("Graduate Marketing Coordinator", details="0-2 years"))

        # Explicitly senior or managerial roles are excluded even with <= 2 years
        for title in [
            "Senior Software Engineer",
            "Sr. Data Analyst",
            "Tech Lead",
            "Team Lead - QA",
            "Principal Software Engineer",
            "Staff Software Engineer",
            "Engineering Manager",
            "IT Director",
            "Head of Engineering",
            "Mid-Level Software Engineer",
            "Senior Associate Software Engineer",
        ]:
            with self.subTest(title=title):
                self.assertFalse(is_entry_level_job(title, details="0-2 years experience"))
                self.assertIsNone(classify_job_alert_type(title, details="0-2 years experience"))

        # Internship precedence: internship-eligible titles stay internship and never entry_level
        for intern_title in [
            "Software Engineering Intern",
            "Graduate Software Engineer Intern",
            "Trainee Software Engineer",
            "Junior QA Trainee",
            "Industrial Training - Software",
        ]:
            with self.subTest(title=intern_title):
                self.assertFalse(is_entry_level_job(intern_title, details="0-1 years experience"))
                self.assertEqual(
                    classify_job_alert_type(intern_title, details="0-1 years experience"),
                    ALERT_TYPE_INTERNSHIP,
                )

    def test_role_aliases_and_abbreviations(self):
        for title in [
            "ML Engineer",
            "AI/ML Ops Engineer",
            "Analytics Delivery Associate",
            "Data Analytics Intern",
            "Junior SDET",
            "Associate QE",
            "Trainee Systems Engineer",
            "IT Operations Intern",
            "Robotics Intern",
        ]:
            with self.subTest(title=title):
                self.assertIsNotNone(
                    classify_job_alert_type(title, details="0-1 years experience")
                )

    def test_generic_title_internship_matches_via_details_without_it_stopword(self):
        # Relevant BI/dashboard details should classify generic intern as internship
        self.assertEqual(
            classify_job_alert_type(
                "Intern - Dialog Enterprise",
                details="Sales Performance Monitoring (Business Intelligence): Dashboard Development with SQL.",
            ),
            ALERT_TYPE_INTERNSHIP,
        )
        self.assertTrue(
            is_relevant_job(
                "Intern - Dialog Enterprise",
                details="Build Business Intelligence dashboards and data pipelines.",
            )
        )
        # Non-tech internship whose prose uses English pronoun 'it' must NOT match
        self.assertIsNone(
            classify_job_alert_type(
                "Intern - Human Resources",
                details="Support onboarding coordination and help keep it running smoothly.",
            )
        )
        self.assertFalse(
            is_relevant_job(
                "Intern - Brand Management",
                details="Prepare creative briefs and coordinate it with external agencies.",
            )
        )

    def test_dual_level_titles_require_early_career_evidence(self):
        # Mixed non-senior / senior title eligible ONLY when details confirm <= 2 years or early-career
        self.assertEqual(
            classify_job_alert_type(
                "IFS Software Engineer / Senior IFS Software Engineer (IGT1)",
                details="Open to early career candidates with 0-2 years of experience.",
            ),
            ALERT_TYPE_ENTRY_LEVEL,
        )
        self.assertIsNone(
            classify_job_alert_type(
                "IFS Software Engineer / Senior IFS Software Engineer (IGT1)",
                details="Requires 4+ years of enterprise software engineering experience.",
            )
        )
        self.assertIsNone(
            classify_job_alert_type(
                "IFS Software Engineer / Senior IFS Software Engineer (IGT1)",
                details="Join our global delivery team.",
            )
        )
        # Purely senior slash title stays excluded even with <= 2 years
        self.assertIsNone(
            classify_job_alert_type(
                "Senior / Lead Software Engineer",
                details="0-2 years experience.",
            )
        )

    def test_non_experience_degree_age_and_heritage_boilerplate(self):
        self.assertIsNone(
            assess_experience_eligibility(
                "4-year Bachelor's degree in Computer Science. Minimum 18 years of age. Over 20 years of industry leadership."
            )
        )
        self.assertTrue(
            is_entry_level_job(
                "Associate Software Engineer",
                details="4-year Bachelor's degree required. 0-1 years of experience. Over 25 years of delivering excellence.",
            )
        )
        self.assertTrue(
            is_entry_level_job(
                "Junior Data Analyst",
                details="Bachelor's degree (3 to 4 years) in Statistics. Minimum 21 years of age.",
            )
        )

    def test_rejects_non_target_internships_even_with_boilerplate_descriptions(self):
        boilerplate_details = (
            "Dialog and MAS are leaders in digital transformation and information technology. "
            "Candidates will use Microsoft Office software, Excel analytics, data analytics, "
            "business analysis, and project management tools. Open to Business or Computer Science undergraduates."
        )
        non_target_titles = [
            "Intern - Human Resources",
            "Human Resource Intern",
            "Intern - Group HR",
            "Finance & Accounting Intern",
            "Junior Accountant/Internship",
            "Internal Audit Intern",
            "Marketing Intern",
            "Intern - Digital Marketing",
            "Social Media Intern",
            "Content Production Intern",
            "Management Trainee - Sales (Male)",
            "Business Development Intern",
            "Sales and Business Development Intern",
            "Graphic Design Intern",
            "Intern - Health & Safety",
            "Intern - Sourcing",
            "IT Procurement – Associate / Intern (Male)",
            "Intern - Material Development",
            "Intern - Autonomation",
            "Intern - Product Development (1)",
            "Intern - Research & Development",
            "Intern - Project Management",
            "Intern - Group Business Operations",
            "Intern - Operations",
            "Strategy Intern (Tai Labs)",
            "Intern - Strategy and Program Management (R277781)",
            "Intern - Business Process Re- engineering",
            "Quantity Surveying Intern | Technical Officer Intern",
            "Trainee - Science & Engineering (Soil Tech)",
            "Electrician / Technical Associate",
            "Technical Officer (Trainee)",
            "Junior Executive - Technical",
            "Business Associate - Knitting (Technical)",
            "Executive - Product Development (Yarn Dye)",
            "Assistant Lecturer - IT",
            "BPO Executives – Medical / Clinical Coding (Colombo, Sri Lanka)",
            "Process Associate - Data Digitizing (Non-IT Role) - (Night Shift) (2)",
        ]
        for title in non_target_titles:
            with self.subTest(title=title):
                self.assertFalse(is_relevant_job(title))
                self.assertFalse(is_relevant_job(title, details=boilerplate_details))
                self.assertIsNone(classify_job_alert_type(title, details=boilerplate_details))

    def test_vague_internship_titles_require_high_precision_detail_keywords(self):
        # Vague titles with only generic buzzwords must NOT match
        generic_prose = (
            "Join our digital transformation journey using modern office software, "
            "analytics dashboards, coding mindset, and project management."
        )
        for vague_title in [
            "Intern - Dialog Enterprise",
            "Intern - Converged Connectivity",
            "Intern - Innovation and Platform Business",
            "Management Trainee",
        ]:
            with self.subTest(title=vague_title):
                self.assertFalse(is_relevant_job(vague_title, details=generic_prose))
                self.assertIsNone(classify_job_alert_type(vague_title, details=generic_prose))

        # Vague titles whose description explicitly specifies a core technical role DO match with basis
        alert_type, basis = classify_job_with_basis(
            "Intern - Dialog Enterprise",
            details="Work on Business Intelligence reporting and Power BI dashboards.",
        )
        self.assertEqual(alert_type, ALERT_TYPE_INTERNSHIP)
        self.assertTrue(basis.startswith("detail_role:"))

        # Legitimate combined titles with core technical roles override soft words like 'Operations' or 'Compliance'
        self.assertTrue(is_relevant_job("Operations & IT Support Intern"))
        self.assertTrue(is_relevant_job("IT Operations Intern"))
        self.assertTrue(is_relevant_job("Trainee Business Analyst (Governance, Risk & Compliance)"))
        self.assertFalse(is_relevant_job("Intern/ Trainee SE"))
        self.assertTrue(
            is_relevant_job(
                "Intern/ Trainee SE",
                details="Software Engineering internship working with Python and React.",
            )
        )
        self.assertTrue(is_relevant_job("Intern UI / UX"))
        self.assertTrue(is_relevant_job("Intern - Quality Engineering (R276411)"))
        self.assertTrue(is_relevant_job("Data Science Intern"))
        self.assertTrue(is_relevant_job("AI Intern"))
        self.assertFalse(matches_non_target_domain("Operations & IT Support Intern"))

    def test_normalize_match_text_preserves_tech_tokens_and_cleans_delimiters(self):
        from utils.matcher import normalize_match_text

        self.assertEqual(
            normalize_match_text("Intern ? RPA Development [Robotic Process Automation (RPA)] (1)"),
            "intern rpa development robotic process automation rpa 1",
        )
        self.assertEqual(
            normalize_match_text("UI | UX &amp; Designer &ndash; Intern (Male)"),
            "ui ux designer intern male",
        )
        self.assertEqual(
            normalize_match_text("C++ / C# & .NET + Node.js / Next.js | ASP.NET (CI/CD)"),
            "c++ c# .net node.js next.js asp.net ci/cd",
        )
        # Idempotency check
        sample = "Associate - ASP.NET / C# / Node.js &amp; CI/CD Engineer (2)"
        once = normalize_match_text(sample)
        self.assertEqual(normalize_match_text(once), once)
        self.assertEqual(normalize_match_text(""), "")

    def test_must_match_sri_lankan_it_regression_titles_and_uniform_ui_ux(self):
        intern_must_match = [
            "IT Intern | Assistant",
            "Intern - Information Technology (Male)",
            "IT Help Desk - Intern (2)",
            "UI | UX Designer - Intern",
            "Intern ? RPA Development [Robotic Process Automation (RPA)] (1)",
            "UI/UX Designer Intern",
            "UI - UX Intern",
            "UX & UI Intern",
            "System Support Intern",
            "Systems Support Trainee",
            "Desktop Support Intern",
            "Helpdesk Intern",
            "Infrastructure Intern",
            "Sysadmin Trainee",
        ]
        for title in intern_must_match:
            with self.subTest(title=title):
                self.assertTrue(is_relevant_job(title))
                self.assertEqual(classify_job_alert_type(title), ALERT_TYPE_INTERNSHIP)

        # Associate - Network Support Engineer qualifies as entry-level
        self.assertTrue(is_entry_level_job("Associate - Network Support Engineer"))
        self.assertEqual(
            classify_job_alert_type("Associate - Network Support Engineer"),
            ALERT_TYPE_ENTRY_LEVEL,
        )

    def test_technical_symbol_preservation_matches_roles(self):
        tech_symbol_titles = [
            "C++ Developer Intern",
            "Intern - C# Developer",
            ".NET Intern",
            "Node.js Developer Intern",
            "Next.js Trainee",
            "ASP.NET Trainee",
            "CI/CD Intern",
            "Associate C++ Engineer",
            "Junior C# / .NET Engineer",
        ]
        for title in tech_symbol_titles:
            with self.subTest(title=title):
                self.assertIsNotNone(classify_job_alert_type(title))

    def test_must_reject_non_tech_titles(self):
        must_reject = [
            "Demi - Chef De Partie",
            "Senior Waiter",
            "Commi I - Baker",
            "Assistant Sales Manager",
            "Accounts Assistant Trainee",
            "Brand Intern",
            "Interior Draftsman | Trainee",
        ]
        for title in must_reject:
            with self.subTest(title=title):
                self.assertFalse(is_relevant_job(title))
                self.assertFalse(is_entry_level_job(title))
                self.assertIsNone(classify_job_alert_type(title))
                self.assertTrue(matches_non_target_domain(title))

    def test_word_boundary_prevents_short_token_false_positives(self):
        from utils.matcher import find_matching_role

        boundary_traps = [
            "Corporate Relations Intern",
            "Car Park Attendant",
            "Building Trainee",
            "Fluid Mechanics Intern",
            "Hospitality Intern",
            "Audit Trainee",
            "Credit Intern",
            "Senior Waiter",
        ]
        for title in boundary_traps:
            with self.subTest(title=title):
                self.assertIsNone(find_matching_role(title))
                self.assertFalse(is_relevant_job(title))
                self.assertIsNone(classify_job_alert_type(title))


if __name__ == "__main__":
    unittest.main()
