import unittest

from models.job import ALERT_TYPE_ENTRY_LEVEL, ALERT_TYPE_INTERNSHIP
from utils.matcher import (
    assess_experience_eligibility,
    classify_job_alert_type,
    is_entry_level_job,
    is_relevant_job,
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


if __name__ == "__main__":
    unittest.main()
