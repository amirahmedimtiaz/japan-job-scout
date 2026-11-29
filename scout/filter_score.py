"""Qualification filtering, YoE/language/salary extraction, and match scoring."""

from __future__ import annotations

import os
import re
from typing import Any

from scout.models import Job
from scout.sources import parse_jpy_range

# Role classification regexes
DATA_ENG_TITLE_RE = re.compile(
    r"\b(data engineer|analytics engineer|data platform|big data|etl|data pipeline|data infrastructure|bi engineer|business intelligence engineer|databricks|snowflake|spark engineer)\b",
    re.I,
)
DATA_ANALYST_TITLE_RE = re.compile(
    r"\b(data analyst|business analyst|product analyst|bi analyst|business intelligence analyst|analytics specialist|data scientist|decision scientist|marketing analyst|operations analyst|risk analyst|insights analyst)\b",
    re.I,
)
BACKEND_TITLE_RE = re.compile(
    r"\b(backend|back-end|back end|server[- ]?side|api engineer|platform engineer|distributed systems|microservices|golang|go engineer|java engineer|python engineer|software engineer|software developer|swe\b|application engineer|core engineer)\b",
    re.I,
)

# Titles we reject unless clearly data/backend
EXCLUDE_TITLE_RE = re.compile(
    r"\b(principal|distinguished|fellow|director|vp\b|vice president|head of|chief|cto\b|cpo\b|engineering manager|em\b|people manager|staff\b|solutions architect|sales engineer|pre[- ]?sales|field engineer|forward deployed|customer engineer|support engineer|technical account|solutions engineer|frontend|front-end|front end|ios\b|android\b|mobile\b|flutter|react native|qa\b|quality assurance|sdet|test engineer|automation qa|security engineer|infosec|appsec|devsecops|site reliability|sre\b|devops|infrastructure engineer|network engineer|embedded|firmware|hardware|robotics|robotic arm|mechanical|electrical|electronics|driving planning|teammate driving|heavy[- ]machinery|perception|designer|recruiter|intern\b|internship|new grad|graduate|student|hr operations|people operations|sales operations|marketing operations|disabilities|c\+\+)\b",
    re.I,
)

# Japanese language requirement detection (distinguishing mandatory vs nice-to-have)
JP_HARD_REQUIRE_PATTERNS = [
    re.compile(r"\b(business[- ]level|fluent|native|proficient|conversational)\s+(japanese|nihongo)\b(?![^\n.]{0,50}\b(plus|preferred|bonus|nice to have|optional|advantage|not required)\b)", re.I),
    re.compile(r"\b(japanese|nihongo)\s*[:\-]?\s*(business[- ]level|fluent|native|required|mandatory|must|jlpt\s*n[12])\b(?![^\n.]{0,50}\b(plus|preferred|bonus|nice to have|optional|advantage)\b)", re.I),
    re.compile(r"\bjlpt\s*n[12]\b(?![^\n.]{0,60}\b(plus|preferred|bonus|nice to have|optional|advantage)\b)", re.I),
    re.compile(r"\b(must|required to)\s+(speak|read|write|communicate in)\s+japanese\b", re.I),
    re.compile(r"日本語[^\n。]{0,25}(必須|ビジネスレベル|ネイティブ|流暢)"),
    re.compile(r"(ビジネスレベル|ネイティブレベル)[^\n。]{0,15}日本語"),
]

JP_NOT_REQUIRED_RE = re.compile(
    r"\b(no japanese required|japanese (is )?not required|english[- ]only|0% japanese|no japanese needed)\b",
    re.I,
)

# Experience extraction: matches "3+ years of experience", "at least 5 years", "2-5 years experience"
YOE_PATTERNS = [
    re.compile(r"(?:at least|minimum(?: of)?|min\.?)\s*(\d{1,2})\+?\s*(?:years?|yrs?)\b[^\n.;]{0,60}\b(experience|engineering|development|software|data|analytics|backend|python|java|go|sql|industry|professional|production)", re.I),
    re.compile(r"\b(\d{1,2})\s*(?:\+|plus)\s*(?:years?|yrs?)\s*(?:of\s+)?(?:hands-on\s+|relevant\s+|professional\s+|industry\s+|commercial\s+|production\s+|practical\s+|proven\s+|direct\s+|work\s+)?(?:experience|in\s+software|in\s+data|in\s+backend|engineering|developing|building)", re.I),
    re.compile(r"\b(\d{1,2})\s*[-–~to]+\s*(\d{1,2})\s*(?:years?|yrs?)\s*(?:of\s+)?(?:hands-on\s+|relevant\s+|professional\s+|industry\s+|work\s+)?experience\b", re.I),
]

# Boilerplate lines that mention company age (e.g. "Over 15 years of experience serving customers")
COMPANY_BOILERPLATE_RE = re.compile(
    r"\b(founded|established|for over \d+ years|serving customers|our company|track record|leader for)\b",
    re.I,
)


def _skill_regex(skill: str) -> re.Pattern[str]:
    s = skill.lower().strip()
    if s == "go":
        return re.compile(r"(?:(?<![a-zA-Z0-9])Go(?![a-zA-Z0-9])|\bGolang\b)", 0)  # case-sensitive 'Go' or 'Golang'
    if s == "sql":
        return re.compile(r"\bSQL\b", re.I)
    if s == "java":
        return re.compile(r"\bJava\b(?!\s*Script)", re.I)
    return re.compile(r"\b" + re.escape(s) + r"\b", re.I)


def classify_role(job: Job) -> str | None:
    title = job.title or ""
    # Reject titles written primarily in Japanese or statutory disability-quota postings
    if len(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]", title)) >= 3:
        return None
    if re.search(r"(people with disabilities|障がい者|\bhr operations\b|\bpeople operations\b|\bsales operations\b|\brobotic arm\b|\bdriving planning\b|\bteammate driving\b|\bheavy[- ]machinery\b|\(c\+\+\))", title, re.I):
        return None
    # Always allow Data Engineer / Analytics Engineer / Data Platform even if "Platform" overlaps
    if DATA_ENG_TITLE_RE.search(title):
        if re.search(r"\b(principal|distinguished|director|vp\b|head of|manager|staff|intern)\b", title, re.I):
            return None
        return "Data Engineer"
    if DATA_ANALYST_TITLE_RE.search(title):
        if re.search(r"\b(principal|director|vp\b|head of|manager|staff|intern|research scientist)\b", title, re.I):
            return None
        return "Data Analyst / BI"
    if EXCLUDE_TITLE_RE.search(title):
        return None
    if BACKEND_TITLE_RE.search(title):
        # If generic "Software Engineer", check it's not clearly frontend/mobile/embedded in description
        if re.search(r"^\s*(senior\s+|mid[- ]level\s+)?software engineer\s*$", title, re.I):
            desc_head = (job.description or "")[:1500]
            if re.search(r"\b(iOS|Swift|Kotlin|Android|React Native|CSS|Figma|embedded C\+\+|firmware)\b", desc_head) and not re.search(r"\b(backend|Go|Golang|Java|Python|Spring|Spark|SQL|microservices|distributed|data pipeline)\b", desc_head, re.I):
                return None
        return "Backend Engineer"
    return None


def detect_japanese_requirement(job: Job) -> tuple[bool, str]:
    tag_l = (job.japanese_tag or "").lower()
    if "no japanese" in tag_l:
        # Still check JD for accidental contradiction
        pass
    elif "japanese required" in tag_l or "business" in tag_l or "fluent" in tag_l or "native" in tag_l:
        return True, f"Tag: {job.japanese_tag}"

    desc = job.description or ""
    if not desc:
        if JP_NOT_REQUIRED_RE.search(job.japanese_tag or ""):
            return False, "No Japanese required (tag)"
        return False, "Unstated (English title)"

    # Check ratio of Japanese characters (Hiragana/Katakana/Kanji)
    jp_chars = len(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]", desc))
    if len(desc) > 200 and (jp_chars / len(desc)) > 0.15:
        # Some JDs are bilingual (English + Japanese translation). Only reject if predominantly Japanese (>45%)
        if (jp_chars / len(desc)) > 0.45:
            return True, "JD written primarily in Japanese"

    # Line-by-line check so "preferred / nice to have" lines don't trigger false positives
    in_preferred_section = False
    for line in desc.splitlines():
        l = line.strip()
        if not l:
            continue
        if re.match(r"^(nice to have|preferred|bonus|desired|plus|good to have|optional)\b", l, re.I):
            in_preferred_section = True
            continue
        if re.match(r"^(requirements|qualifications|minimum qualifications|required|what you bring|must have|responsibilities)\b", l, re.I):
            in_preferred_section = False
            continue
        if in_preferred_section:
            continue
        if JP_NOT_REQUIRED_RE.search(l):
            return False, "Explicitly no Japanese required"
        for pat in JP_HARD_REQUIRE_PATTERNS:
            if pat.search(l):
                return True, f"JD requires Japanese: '{l[:90]}'"

    if JP_NOT_REQUIRED_RE.search(job.japanese_tag or "") or JP_NOT_REQUIRED_RE.search(desc):
        return False, "Explicitly no Japanese required"
    return False, "English JD (no Japanese requirement found)"


def extract_yoe(desc: str) -> tuple[int | None, int | None]:
    if not desc:
        return None, None
    found_mins: list[int] = []
    found_maxs: list[int] = []
    in_preferred_section = False
    for line in desc.splitlines():
        l = line.strip()
        if not l or COMPANY_BOILERPLATE_RE.search(l):
            continue
        if re.match(r"^(nice to have|preferred|bonus|desired|good to have)\b", l, re.I):
            in_preferred_section = True
            continue
        if re.match(r"^(requirements|qualifications|minimum qualifications|required|must have|who you are)\b", l, re.I):
            in_preferred_section = False
            continue
        if in_preferred_section:
            continue
        for pat in YOE_PATTERNS:
            for m in pat.finditer(l):
                nums = [int(g) for g in m.groups() if g and g.isdigit()]
                if not nums:
                    continue
                lo = nums[0]
                hi = nums[1] if len(nums) > 1 else lo
                if 1 <= lo <= 15:
                    found_mins.append(lo)
                    found_maxs.append(hi)
    if not found_mins:
        return None, None
    # Use the highest required minimum in the requirements section (e.g. "3+ yrs Python, 5+ yrs SWE" -> 5)
    # Wait: filter out outliers > 12 which are usually unrelated
    sensible = [x for x in found_mins if x <= 12]
    if not sensible:
        return None, None
    return max(sensible), max(found_maxs) if found_maxs else max(sensible)


def lookup_company_comp_tier(company: str, tiers_cfg: dict[str, Any]) -> tuple[int | None, int | None, str]:
    c = (company or "").lower().strip()
    for _, tier in tiers_cfg.items():
        for name in tier.get("companies", []):
            if name in c or c in name:
                return int(tier["est_min_jpy"]), int(tier["est_max_jpy"]), tier["label"]
    return None, None, ""


def evaluate_job(job: Job, config: dict[str, Any]) -> Job:
    profile = config.get("profile", {})
    tiers_cfg = config.get("company_comp_tiers", {})
    min_sal = int(profile.get("min_salary_jpy", 7_500_000))
    target_sal = int(profile.get("target_salary_jpy", 10_000_000))
    max_yoe_direct = int(profile.get("max_yoe_direct", 4))
    max_yoe_stretch = int(profile.get("max_yoe_stretch", 6))

    # 1. Exclude configured / env-secret companies (never echo secret employer names in public reports)
    comp_l = (job.company or "").lower()
    env_excludes = [x.strip() for x in os.environ.get("EXCLUDE_COMPANIES", "").split(",") if x.strip()]
    all_excludes = list(profile.get("exclude_companies", [])) + env_excludes
    for ex in all_excludes:
        if ex.lower() in comp_l:
            job.reject_reason = "Excluded employer"
            return job

    # 2. Role category check
    role_cat = classify_role(job)
    if not role_cat:
        job.reject_reason = "Outside target role scope"
        return job
    job.role_category = role_cat

    # 3. Japanese language requirement check
    jp_req, jp_note = detect_japanese_requirement(job)
    job.japanese_required = jp_req
    job.japanese_notes = jp_note
    if jp_req:
        job.reject_reason = f"Japanese required ({jp_note})"
        return job

    # 4. Experience extraction & seniority gate
    yoe_min, yoe_max = extract_yoe(job.description)
    job.yoe_min, job.yoe_max = yoe_min, yoe_max
    if yoe_min is not None and yoe_min > max_yoe_stretch:
        job.reject_reason = f"Requires {yoe_min}+ YoE (above stretch ceiling of {max_yoe_stretch})"
        return job

    # 5. Salary extraction / inference
    if not job.salary_max_jpy and job.description:
        # Try extracting JPY salary from JD text
        sal_m = re.search(
            r"(?:¥|JPY\s*)\d+(?:,\d{3})*(?:\.\d+)?\s*(?:M|million|万|万円)?(?:\s*[-~–to]+\s*(?:¥|JPY\s*)?\d+(?:,\d{3})*(?:\.\d+)?\s*(?:M|million|万|万円)?)?",
            job.description,
            re.I,
        )
        if sal_m:
            lo, hi = parse_jpy_range(sal_m.group(0))
            if hi:
                job.salary_min_jpy, job.salary_max_jpy = lo, hi
                job.salary_raw = sal_m.group(0).strip()

    if job.salary_max_jpy is not None:
        if job.salary_max_jpy < min_sal:
            job.reject_reason = f"Max salary ¥{job.salary_max_jpy/1e6:.1f}M < ¥{min_sal/1e6:.1f}M floor"
            return job
    else:
        est_lo, est_hi, tier_label = lookup_company_comp_tier(job.company, tiers_cfg)
        if est_hi is not None:
            job.salary_min_jpy = est_lo
            job.salary_max_jpy = est_hi
            job.salary_inferred = True
            job.salary_tier_label = tier_label
            job.salary_raw = f"Est. ¥{est_lo/1e6:.1f}M–¥{est_hi/1e6:.1f}M ({tier_label.split('(')[0].strip()})"

    # 6. Tech stack matching
    searchable = f"{job.title}\n{' '.join(job.tags)}\n{job.description}"
    core_hits = [s for s in profile.get("core_skills", []) if _skill_regex(s).search(searchable)]
    adj_hits = [s for s in profile.get("adjacent_skills", []) if _skill_regex(s).search(searchable)]
    job.core_skills_matched = core_hits
    job.adjacent_skills_matched = adj_hits

    # For generic Backend Engineer roles with a full JD, ensure at least 1 core or relevant backend/data skill matches
    if role_cat == "Backend Engineer" and len(job.description) > 300 and not core_hits and len(adj_hits) < 2:
        job.reject_reason = "Backend role with no stack overlap (Python/Go/Java/SQL/Spark)"
        return job

    # 7. Weighted Scoring (0–100)
    score = 0

    # Role alignment (max 25)
    if role_cat == "Data Engineer":
        score += 25
    elif role_cat == "Backend Engineer":
        score += 21
    elif role_cat == "Data Analyst / BI":
        score += 18

    # Experience alignment (max 20)
    is_senior_title = bool(re.search(r"\b(senior|sr\.?|lead)\b", job.title, re.I))
    if yoe_min is not None:
        if yoe_min <= max_yoe_direct:
            score += 20
        elif yoe_min == 5:
            score += 12
        else:  # 6
            score += 6
    else:
        score += 11 if is_senior_title else 16

    # Tech stack match (max 30)
    # Each core skill (Python, Go, Java, Spring Boot, Spark, SQL, Domo) = 7 pts (up to 22)
    # Adjacent skills = 2 pts each (up to 8)
    score += min(22, len(core_hits) * 7)
    score += min(8, len(adj_hits) * 2)

    # Language & Visa clarity (max 15)
    if "no japanese" in (job.japanese_notes or "").lower() or "no japanese" in (job.japanese_tag or "").lower():
        score += 12
    else:
        score += 8
    if "resident" in (job.visa_tag or "").lower():
        score += 3  # Existing Japan visa reduces competition

    # Compensation confidence (max 10)
    if job.salary_max_jpy is not None and not job.salary_inferred:
        score += 10 if job.salary_max_jpy >= target_sal else 7
    elif job.salary_inferred and (job.salary_max_jpy or 0) >= target_sal:
        score += 8
    else:
        score += 3

    job.score = min(100, score)

    # 8. Bucket Assignment
    is_stretch_yoe = (yoe_min is not None and yoe_min > max_yoe_direct)
    qualifies_10m_tier = (
        job.salary_max_jpy is not None
        and (
            job.salary_max_jpy >= 11_000_000
            or (job.salary_max_jpy >= target_sal and (job.salary_min_jpy or 0) >= 8_500_000)
            or (job.salary_inferred and job.salary_max_jpy >= target_sal)
        )
    )
    if job.salary_max_jpy is None:
        if job.score >= 55:
            job.bucket = "Tier C: Stretch / Verify Salary"
        else:
            job.reject_reason = f"Low fit score ({job.score}) with unlisted salary"
            return job
    elif not is_stretch_yoe and qualifies_10m_tier and job.score >= 68:
        job.bucket = "Tier A: ¥10M+ Priority Match"
    elif not is_stretch_yoe and job.salary_max_jpy >= min_sal and job.score >= 60:
        job.bucket = "Tier B: ¥7.5M+ Qualified Match"
    elif job.score >= 55:
        job.bucket = "Tier C: Stretch / Verify Salary"
    else:
        job.reject_reason = f"Below score threshold ({job.score})"
        return job

    # Build concise fit summary
    notes = []
    if core_hits:
        notes.append("Core: " + ", ".join(core_hits[:5]))
    if adj_hits:
        notes.append("Plus: " + ", ".join(adj_hits[:4]))
    if yoe_min is not None:
        notes.append(f"Asks {yoe_min}+ YoE" + (" (stretch)" if is_stretch_yoe else " (fits 3 YoE)"))
    elif is_senior_title:
        notes.append("Senior title (YoE unstated)")
    if job.salary_inferred:
        notes.append("Salary inferred from comp tier")
    job.fit_summary = " | ".join(notes)
    return job
