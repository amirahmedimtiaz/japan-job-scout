"""Data models for Japan Job Scout."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import re


def normalize_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


@dataclass
class Job:
    source: str
    external_id: str
    company: str
    title: str
    url: str
    location: str = "Tokyo, Japan"
    remote_type: str = ""
    japanese_tag: str = ""
    visa_tag: str = ""
    salary_min_jpy: int | None = None
    salary_max_jpy: int | None = None
    salary_raw: str = ""
    salary_inferred: bool = False
    salary_tier_label: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)
    posted_at: str = ""

    # Populated during filtering / scoring
    role_category: str = ""
    yoe_min: int | None = None
    yoe_max: int | None = None
    japanese_required: bool = False
    japanese_notes: str = ""
    core_skills_matched: list[str] = field(default_factory=list)
    adjacent_skills_matched: list[str] = field(default_factory=list)
    score: int = 0
    bucket: str = ""
    reject_reason: str = ""
    fit_summary: str = ""

    @property
    def dedupe_key(self) -> str:
        """Stable cross-source deduplication hash on normalized (company, title)."""
        comp = normalize_key(self.company)
        # Strip common suffixes like inc, corp, corporation, k k, ltd
        comp = re.sub(r"\b(inc|corp|corporation|co|ltd|llc|kk|k k|japan|g k)\b", "", comp).strip()
        title = normalize_key(self.title)
        raw = f"{comp}::{title}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    @property
    def uid(self) -> str:
        return f"{self.source}:{self.external_id}"
