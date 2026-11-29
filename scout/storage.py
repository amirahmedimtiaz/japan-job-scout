"""SQLite storage, cross-source deduplication, and Markdown report generation."""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import sqlite3
from typing import Any

from scout.models import Job

JST = timezone(timedelta(hours=9))

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    dedupe_key TEXT PRIMARY KEY,
    uid TEXT NOT NULL,
    source TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    location TEXT,
    remote_type TEXT,
    role_category TEXT,
    salary_min_jpy INTEGER,
    salary_max_jpy INTEGER,
    salary_raw TEXT,
    salary_inferred INTEGER DEFAULT 0,
    yoe_min INTEGER,
    japanese_notes TEXT,
    core_skills TEXT,
    adjacent_skills TEXT,
    score INTEGER,
    bucket TEXT,
    fit_summary TEXT,
    posted_at TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    is_active INTEGER DEFAULT 1,
    application_status TEXT DEFAULT 'new'
);
"""


def dedupe_jobs(jobs: list[Job]) -> list[Job]:
    """Deduplicate across sources, keeping the richest/highest-scoring record per (company, title)."""
    best: dict[str, Job] = {}
    for job in jobs:
        key = job.dedupe_key
        prev = best.get(key)
        if prev is None:
            best[key] = job
            continue
        # Prefer explicit salary over inferred, then higher score, then longer description
        prev_rank = (0 if prev.salary_inferred else (1 if prev.salary_max_jpy else -1), prev.score, len(prev.description))
        curr_rank = (0 if job.salary_inferred else (1 if job.salary_max_jpy else -1), job.score, len(job.description))
        if curr_rank > prev_rank:
            best[key] = job
    return list(best.values())


def sync_to_db(db_path: Path, qualified_jobs: list[Job]) -> tuple[list[Job], list[Job]]:
    """Upsert active qualified jobs into SQLite. Returns (new_jobs, all_active_jobs)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")

    conn = sqlite3.connect(db_path)
    conn.execute(SCHEMA_SQL)
    existing_keys = {row[0] for row in conn.execute("SELECT dedupe_key FROM jobs")}

    # Mark all existing as inactive; reactivate those seen in this run
    conn.execute("UPDATE jobs SET is_active = 0")

    new_jobs: list[Job] = []
    for job in qualified_jobs:
        is_new = job.dedupe_key not in existing_keys
        if is_new:
            new_jobs.append(job)
        conn.execute(
            """
            INSERT INTO jobs (
                dedupe_key, uid, source, company, title, url, location, remote_type,
                role_category, salary_min_jpy, salary_max_jpy, salary_raw, salary_inferred,
                yoe_min, japanese_notes, core_skills, adjacent_skills, score, bucket,
                fit_summary, posted_at, first_seen_at, last_seen_at, is_active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
            ON CONFLICT(dedupe_key) DO UPDATE SET
                uid=excluded.uid,
                source=excluded.source,
                url=excluded.url,
                location=excluded.location,
                remote_type=excluded.remote_type,
                role_category=excluded.role_category,
                salary_min_jpy=excluded.salary_min_jpy,
                salary_max_jpy=excluded.salary_max_jpy,
                salary_raw=excluded.salary_raw,
                salary_inferred=excluded.salary_inferred,
                yoe_min=excluded.yoe_min,
                japanese_notes=excluded.japanese_notes,
                core_skills=excluded.core_skills,
                adjacent_skills=excluded.adjacent_skills,
                score=excluded.score,
                bucket=excluded.bucket,
                fit_summary=excluded.fit_summary,
                posted_at=excluded.posted_at,
                last_seen_at=excluded.last_seen_at,
                is_active=1
            """,
            (
                job.dedupe_key,
                job.uid,
                job.source,
                job.company,
                job.title,
                job.url,
                job.location,
                job.remote_type,
                job.role_category,
                job.salary_min_jpy,
                job.salary_max_jpy,
                job.salary_raw,
                1 if job.salary_inferred else 0,
                job.yoe_min,
                job.japanese_notes,
                json.dumps(job.core_skills_matched),
                json.dumps(job.adjacent_skills_matched),
                job.score,
                job.bucket,
                job.fit_summary,
                job.posted_at,
                now_iso,
                now_iso,
            ),
        )
    conn.commit()
    conn.close()
    return new_jobs, qualified_jobs


def _fmt_salary(job: Job) -> str:
    if job.salary_raw:
        return job.salary_raw.replace("\n", " ").strip()
    if job.salary_min_jpy and job.salary_max_jpy:
        prefix = "Est. " if job.salary_inferred else ""
        return f"{prefix}¥{job.salary_min_jpy/1e6:.1f}M–¥{job.salary_max_jpy/1e6:.1f}M"
    if job.salary_max_jpy:
        return f"Up to ¥{job.salary_max_jpy/1e6:.1f}M"
    return "Unlisted"


def render_markdown_report(
    jobs: list[Job],
    new_jobs: list[Job],
    source_counts: dict[str, int],
    reject_stats: dict[str, int],
    config: dict[str, Any],
) -> str:
    now_str = datetime.now(JST).strftime("%Y-%m-%d %H:%M JST")
    profile = config.get("profile", {})
    min_m = profile.get("min_salary_jpy", 7_500_000) / 1e6
    target_m = profile.get("target_salary_jpy", 10_000_000) / 1e6
    new_keys = {j.dedupe_key for j in new_jobs}

    buckets_order = [
        "Tier A: ¥10M+ Priority Match",
        "Tier B: ¥7.5M+ Qualified Match",
        "Tier C: Stretch / Verify Salary",
    ]
    by_bucket: dict[str, list[Job]] = {b: [] for b in buckets_order}
    for j in jobs:
        by_bucket.setdefault(j.bucket, []).append(j)
    for b in by_bucket:
        by_bucket[b].sort(key=lambda x: (-x.score, -(x.salary_max_jpy or 0), x.company))

    lines = [
        "# Japan Job Scout — Live English-Only Matches",
        "",
        f"**Run timestamp:** {now_str}  ",
        f"**Profile criteria:** Mid-level (~3 YoE) | English-only | Floor ¥{min_m:.1f}M (Priority ¥{target_m:.0f}M+) | Roles: Data Engineer, Data Analyst/BI, Backend SWE",
        "",
        "## Run Summary",
        f"- **Raw Japan/English postings scanned:** {sum(source_counts.values())} "
        + "(" + ", ".join(f"{k}: {v}" for k, v in source_counts.items()) + ")",
        f"- **Qualified deduplicated matches:** **{len(jobs)}** (`{len(new_jobs)}` newly discovered this run)",
        f"  - **{buckets_order[0]}:** {len(by_bucket[buckets_order[0]])}",
        f"  - **{buckets_order[1]}:** {len(by_bucket[buckets_order[1]])}",
        f"  - **{buckets_order[2]}:** {len(by_bucket[buckets_order[2]])}",
        "",
    ]

    for b in buckets_order:
        items = by_bucket.get(b, [])
        lines.append(f"## {b} ({len(items)})")
        lines.append("")
        if not items:
            lines.append("_No active matches in this tier._")
            lines.append("")
            continue
        lines.append("| Score | Company | Role | Category | Salary | YoE | Matched Skills | Source |")
        lines.append("| :---: | :--- | :--- | :--- | :--- | :---: | :--- | :--- |")
        for j in items:
            badge = "🆕 " if j.dedupe_key in new_keys else ""
            title_link = f"[{j.title.replace('|', '/')}]({j.url})"
            yoe_str = f"{j.yoe_min}+ yrs" if j.yoe_min else "Unstated"
            skills = ", ".join((j.core_skills_matched + j.adjacent_skills_matched)[:6]) or "—"
            lines.append(
                f"| **{j.score}** | {badge}{j.company.replace('|', '/')} | {title_link} | {j.role_category} | {_fmt_salary(j)} | {yoe_str} | {skills} | `{j.source}` |"
            )
        lines.append("")

    if reject_stats:
        lines.append("## Filtering Breakdown (Excluded Raw Postings)")
        lines.append("")
        for reason, cnt in sorted(reject_stats.items(), key=lambda kv: -kv[1])[:12]:
            lines.append(f"- {reason}: {cnt}")
        lines.append("")

    lines.append("## Notes & Caveats")
    lines.append("- **Inferred salaries (`Est.`):** Major global/international tech companies rarely print JPY bands on ATS job descriptions; tier estimates reflect public Tokyo mid-level TC benchmarks and should be confirmed with the recruiter.")
    lines.append("- **Polite scraping:** Only public JSON ATS APIs (Greenhouse, Workable, Lever, Ashby, SmartRecruiters) and `robots.txt`-permitted SSR pages (TokyoDev, Japan Dev) are queried—no login walls or anti-bot bypasses.")
    lines.append("")
    return "\n".join(lines)
