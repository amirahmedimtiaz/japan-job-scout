"""Unit tests for qualification filters, regex edge cases, env exclusions, and Gmail alert parsing."""

import json
import os
from pathlib import Path
import unittest

from scout.filter_score import evaluate_job, extract_yoe
from scout.gmail_alerts import parse_alert_email_body
from scout.models import Job
from scout.sources import parse_jpy_range

CONFIG = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text(encoding="utf-8"))


class TestFilterScore(unittest.TestCase):
    def test_excludes_env_secret_employer(self):
        old = os.environ.get("EXCLUDE_COMPANIES")
        os.environ["EXCLUDE_COMPANIES"] = "ExampleExcludeCorp,OtherBlocked"
        try:
            job = Job(
                source="japandev",
                external_id="1",
                company="ExampleExcludeCorp Japan",
                title="Data Engineer",
                url="https://example.com/1",
                salary_min_jpy=8_000_000,
                salary_max_jpy=12_000_000,
                description="Python, Spark, SQL, 3+ years of experience. No Japanese required.",
            )
            res = evaluate_job(job, CONFIG)
            self.assertEqual(res.reject_reason, "Excluded employer")
        finally:
            if old is None:
                os.environ.pop("EXCLUDE_COMPANIES", None)
            else:
                os.environ["EXCLUDE_COMPANIES"] = old

    def test_rejects_business_japanese_required_but_allows_nice_to_have(self):
        req_jp = Job(
            source="greenhouse",
            external_id="2",
            company="PayPay",
            title="Data Engineer",
            url="https://example.com/2",
            description="Requirements:\n- 3+ years of experience with Python and Spark\n- Business-level Japanese required",
        )
        self.assertTrue(evaluate_job(req_jp, CONFIG).reject_reason.startswith("Japanese required"))

        opt_jp = Job(
            source="greenhouse",
            external_id="3",
            company="PayPay",
            title="Data Engineer",
            url="https://example.com/3",
            description="Requirements:\n- 3+ years of experience with Python, SQL, and Spark\nNice to have:\n- Business-level Japanese is a plus",
        )
        res = evaluate_job(opt_jp, CONFIG)
        self.assertEqual(res.reject_reason, "")
        self.assertTrue(res.bucket.startswith("Tier A"))

    def test_go_word_boundary_does_not_match_good(self):
        job = Job(
            source="japandev",
            external_id="4",
            company="Example Tech",
            title="Data Engineer",
            url="https://example.com/4",
            salary_min_jpy=8_000_000,
            salary_max_jpy=11_000_000,
            description="Good communication skills. Python and SQL required. 2+ years of experience.",
        )
        res = evaluate_job(job, CONFIG)
        self.assertNotIn("go", res.core_skills_matched)
        self.assertIn("python", res.core_skills_matched)

        job_go = Job(
            source="japandev",
            external_id="5",
            company="Example Tech",
            title="Backend Engineer",
            url="https://example.com/5",
            salary_min_jpy=9_000_000,
            salary_max_jpy=12_000_000,
            description="Build microservices in Go and Java Spring Boot with PostgreSQL. 3+ years of experience.",
        )
        res_go = evaluate_job(job_go, CONFIG)
        self.assertIn("go", res_go.core_skills_matched)
        self.assertIn("java", res_go.core_skills_matched)
        self.assertIn("spring boot", res_go.core_skills_matched)

    def test_salary_floor_7_5m(self):
        low = Job(
            source="japandev",
            external_id="6",
            company="Small Startup",
            title="Data Analyst",
            url="https://example.com/6",
            salary_min_jpy=5_000_000,
            salary_max_jpy=7_000_000,
            description="SQL, Python, Domo, 2+ years of experience.",
        )
        self.assertIn("floor", evaluate_job(low, CONFIG).reject_reason)

        ok = Job(
            source="japandev",
            external_id="7",
            company="Mid Startup",
            title="Data Analyst",
            url="https://example.com/7",
            salary_min_jpy=7_500_000,
            salary_max_jpy=9_000_000,
            japanese_tag="No Japanese Required",
            description="SQL, Python, Domo, 2+ years of experience in analytics.",
        )
        res = evaluate_job(ok, CONFIG)
        self.assertEqual(res.reject_reason, "")
        self.assertEqual(res.bucket, "Tier B: ¥7.5M+ Qualified Match")

    def test_yoe_extraction_and_ceiling(self):
        desc = "Founded 15 years ago, we have 15 years of experience serving customers.\nRequirements:\n- At least 3 years of experience in data engineering\n- 2+ years of experience with Spark"
        lo, _ = extract_yoe(desc)
        self.assertEqual(lo, 3)

        too_senior = Job(
            source="greenhouse",
            external_id="8",
            company="Stripe",
            title="Data Engineer",
            url="https://example.com/8",
            description="Requirements:\n- 8+ years of experience building large-scale data pipelines in Python and Spark",
        )
        self.assertIn("YoE", evaluate_job(too_senior, CONFIG).reject_reason)

    def test_parse_jpy_range(self):
        self.assertEqual(parse_jpy_range("¥8M ~ ¥20M"), (8_000_000, 20_000_000))
        self.assertEqual(parse_jpy_range("750万円〜1100万円"), (7_500_000, 11_000_000))

    def test_excludes_special_quota_hr_ops_and_japanese_titles(self):
        for title in [
            "Data Engineer (Employment for People with Disabilities)",
            "HR Operations Analyst",
            "バックエンドエンジニア",
            "Software Engineer (C++), Heavy-machinery Automation",
        ]:
            job = Job(
                source="lever",
                external_id=title,
                company="Woven by Toyota",
                title=title,
                url="https://example.com/x",
                description="Python, SQL, Spark, 3+ years of experience.",
            )
            self.assertNotEqual(evaluate_job(job, CONFIG).reject_reason, "", f"Should reject: {title}")

    def test_parse_linkedin_alert_email(self):
        sample_html = """
        <div>
          <a href="https://www.linkedin.com/comm/jobs/view/4123456789/?trackingId=abc">Data Engineer (Spark/Python)</a>
          <p>Mercari · Tokyo, Japan</p>
        </div>
        """
        jobs = parse_alert_email_body("jobalerts-noreply@linkedin.com", "New Data Engineer jobs", sample_html, "2026-11-29")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].company, "Mercari")
        self.assertEqual(jobs[0].title, "Data Engineer (Spark/Python)")
        self.assertEqual(jobs[0].url, "https://www.linkedin.com/jobs/view/4123456789/")


if __name__ == "__main__":
    unittest.main()
