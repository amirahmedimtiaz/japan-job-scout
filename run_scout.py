#!/usr/bin/env python3
"""Entry point for Japan Job Scout."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from scout.filter_score import evaluate_job
from scout.sources import fetch_all_sources
from scout.storage import dedupe_jobs, render_markdown_report, sync_to_db


def main() -> int:
    parser = argparse.ArgumentParser(description="Scrape, filter, and score English-only Japan tech jobs.")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    parser.add_argument("--db", default="data/jobs.db", help="Path to SQLite database")
    parser.add_argument("--report", default="reports/latest.md", help="Path to Markdown report output")
    parser.add_argument("--new-json", default="reports/new_matches.json", help="Path to JSON of brand-new Tier A/B matches")
    parser.add_argument("--no-detail-fetch", action="store_true", help="Skip fetching detail pages (faster dry run)")
    args = parser.parse_args()

    config_path = Path(args.config)
    config = json.loads(config_path.read_text(encoding="utf-8"))

    print("Fetching live job boards and public ATS APIs...", flush=True)
    raw_jobs, source_counts = fetch_all_sources(config, fetch_details=not args.no_detail_fetch)
    print(f"Fetched {len(raw_jobs)} raw Japan/English postings: {source_counts}", flush=True)

    qualified = []
    reject_counter: Counter[str] = Counter()
    for job in raw_jobs:
        evaluated = evaluate_job(job, config)
        if evaluated.reject_reason:
            bucket_reason = evaluated.reject_reason.split("(")[0].strip()
            reject_counter[bucket_reason] += 1
        else:
            qualified.append(evaluated)

    deduped = dedupe_jobs(qualified)
    deduped.sort(key=lambda j: (-j.score, -(j.salary_max_jpy or 0), j.company))

    new_jobs, all_active = sync_to_db(Path(args.db), deduped)
    report_md = render_markdown_report(all_active, new_jobs, source_counts, dict(reject_counter), config)

    report_path = Path(args.report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report_md, encoding="utf-8")

    # Export brand-new Tier A/B matches for cloud notification workflows
    new_priority = [
        {
            "company": j.company,
            "title": j.title,
            "url": j.url,
            "bucket": j.bucket,
            "score": j.score,
            "role_category": j.role_category,
            "salary": j.salary_raw,
            "yoe_min": j.yoe_min,
            "skills": (j.core_skills_matched + j.adjacent_skills_matched)[:6],
            "source": j.source,
        }
        for j in new_jobs
        if j.bucket.startswith("Tier A") or j.bucket.startswith("Tier B")
    ]
    new_json_path = Path(args.new_json)
    new_json_path.parent.mkdir(parents=True, exist_ok=True)
    new_json_path.write_text(json.dumps(new_priority, indent=2, ensure_ascii=False), encoding="utf-8")

    print(
        f"Done! {len(all_active)} qualified active matches ({len(new_jobs)} new; {len(new_priority)} new Tier A/B). "
        f"Report saved to {report_path}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
