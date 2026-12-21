import unittest

from utils.role_categories import (
    ROLE_CLOUD_DEVOPS,
    ROLE_CYBERSECURITY,
    ROLE_DATA_AI,
    ROLE_IT_SUPPORT,
    ROLE_SOFTWARE_DEV,
    ROLE_QA_TESTING,
    ROLE_UNCATEGORIZED,
    classify_role_category,
)


class TestRoleCategories(unittest.TestCase):
    def test_primary_categories(self):
        cases = [
            ("Software Engineer Intern", ROLE_SOFTWARE_DEV),
            ("Full Stack Developer Trainee", ROLE_SOFTWARE_DEV),
            ("Data Science Intern", ROLE_DATA_AI),
            ("Machine Learning & AI Intern", ROLE_DATA_AI),
            ("Cybersecurity Analyst Intern", ROLE_CYBERSECURITY),
            ("Information Security Operations Intern", ROLE_CYBERSECURITY),
            ("Cloud & DevOps Intern", ROLE_CLOUD_DEVOPS),
            ("Site Reliability Engineering Intern", ROLE_CLOUD_DEVOPS),
            ("QA Automation Engineer Intern", ROLE_QA_TESTING),
            ("Software Testing Trainee", ROLE_QA_TESTING),
            ("IT Support Specialist Intern", ROLE_IT_SUPPORT),
            ("Help Desk Technician Trainee", ROLE_IT_SUPPORT),
        ]
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(classify_role_category(title), expected)

    def test_precedence_for_overlapping_titles(self):
        self.assertEqual(
            classify_role_category("Cloud Security Software Intern"),
            ROLE_CYBERSECURITY,
        )
        self.assertEqual(
            classify_role_category("QA Automation Software Developer Intern"),
            ROLE_QA_TESTING,
        )
        self.assertEqual(
            classify_role_category("Data Engineering & Cloud Platform Intern"),
            ROLE_DATA_AI,
        )
        self.assertEqual(
            classify_role_category("AWS DevOps Software Engineer Intern"),
            ROLE_CLOUD_DEVOPS,
        )
        self.assertEqual(
            classify_role_category("Technical Support & Software Intern"),
            ROLE_IT_SUPPORT,
        )
        self.assertEqual(
            classify_role_category("Software Engineer Intern (IT)"),
            ROLE_SOFTWARE_DEV,
        )

    def test_uncategorized_fallback_and_ai_word_boundary(self):
        self.assertEqual(classify_role_category("Intern - Digitalization"), ROLE_UNCATEGORIZED)
        self.assertEqual(classify_role_category("Business Analyst Trainee"), ROLE_UNCATEGORIZED)
        self.assertEqual(classify_role_category("Trainee"), ROLE_UNCATEGORIZED)
        self.assertEqual(classify_role_category(""), ROLE_UNCATEGORIZED)

    def test_upgraded_categories_for_se_uiux_qe_it_and_embedded(self):
        upgraded_cases = [
            ("Intern/ Trainee SE", ROLE_SOFTWARE_DEV),
            ("Intern UI / UX", ROLE_SOFTWARE_DEV),
            ("UI/UX Designer - Internship", ROLE_SOFTWARE_DEV),
            ("Embedded Systems Engineer Intern", ROLE_SOFTWARE_DEV),
            ("Associate Engineer / Engineering Intern, Power Platform", ROLE_SOFTWARE_DEV),
            ("Intern - Quality Engineering (R276411)", ROLE_QA_TESTING),
            ("Intern - Information Technology", ROLE_IT_SUPPORT),
            ("Intern ? Information Technology (1)", ROLE_IT_SUPPORT),
            ("IT Internship", ROLE_IT_SUPPORT),
            ("Intern - IT (1)", ROLE_IT_SUPPORT),
            ("IT Associate-Hardware (1)", ROLE_IT_SUPPORT),
            ("Intern - Managed Services", ROLE_IT_SUPPORT),
            ("Implementation Consultant - Trainee", ROLE_IT_SUPPORT),
            ("Analytics Delivery Associate", ROLE_DATA_AI),
        ]
        for title, expected in upgraded_cases:
            with self.subTest(title=title):
                self.assertEqual(classify_role_category(title), expected)

        # Ensure non-target business dev and clinical coding do not falsely classify as Software Development
        self.assertEqual(classify_role_category("Business Development Intern"), ROLE_UNCATEGORIZED)
        self.assertEqual(
            classify_role_category("BPO Executives – Medical / Clinical Coding"),
            ROLE_UNCATEGORIZED,
        )
        self.assertEqual(
            classify_role_category("Process Associate - Data Digitizing (Non-IT Role)"),
            ROLE_UNCATEGORIZED,
        )


if __name__ == "__main__":
    unittest.main()
