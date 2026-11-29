"""Source adapters for Japan Job Scout (pure Python stdlib).

Supports:
- Greenhouse public JSON API
- Lever public JSON API
- Ashby public job-board JSON API
- TokyoDev public SSR listing + schema.org JobPosting JSON-LD
- Japan Dev public SSR category pages + schema.org JobPosting JSON-LD
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import html as html_lib
import json
import re
import time
import urllib.error
import urllib.request
from typing import Any

from scout.models import Job

USER_AGENT = "JapanJobScout/1.0 (+https://github.com/amirahmedimtiaz/japan-job-scout)"

JAPAN_LOCATION_RE = re.compile(
    r"\b(japan|tokyo|osaka|fukuoka|kyoto|yokohama|shibuya|minato|roppongi|nihonbashi|shinjuku|shinagawa|chiyoda|susono|shizuoka|jpn)\b",
    re.I,
)

# Fast title pre-filter before fetching detail pages on TokyoDev / Japan Dev
CANDIDATE_TITLE_RE = re.compile(
    r"\b(data|analy|bi\b|business intelligence|backend|back-end|back end|software engineer|swe\b|platform engineer|distributed|golang|\bgo\b|java|python|spark|etl|elt|pipeline|warehouse|database|mlops|machine learning engineer|ai engineer|ai platform|full[- ]?stack)\b",
    re.I,
)

NON_TARGET_TITLE_RE = re.compile(
    r"\b(frontend|front-end|front end|ios\b|android\b|mobile engineer|flutter|react native|ui/ux|product designer|designer|recruiter|talent|sales|account executive|customer success|solutions consultant|marketing|legal|counsel|finance|accountant|payroll|hr\b|people\b|office manager|executive assistant|qa\b|quality assurance|test automation|sdet|hardware|embedded|firmware|robotics|mechanical|electrical|electronics|fpga|asic|quantum|security analyst|soc\b|it support|helpdesk|network engineer)\b",
    re.I,
)


def http_get(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json,text/html,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def strip_html(raw: str) -> str:
    if not raw:
        return ""
    text = html_lib.unescape(raw)
    text = re.sub(r"(?i)<\s*(br|p|div|li|tr|h[1-6])\b[^>]*>", "\n", text)
    text = re.sub(r"(?i)</\s*(p|div|li|tr|h[1-6])\s*>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def is_japan_location(loc_text: str) -> bool:
    return bool(JAPAN_LOCATION_RE.search(loc_text or ""))


def parse_jpy_range(raw: str) -> tuple[int | None, int | None]:
    """Parse salary strings like '¥8M ~ ¥20M', '¥7,500,000 - ¥12,000,000', '800万円〜1200万円'."""
    if not raw:
        return None, None
    s = raw.replace(",", "").replace("，", "")
    # Pattern 1: ¥8M ~ ¥20M or 8.5M - 12M
    m = re.findall(r"(?:¥|JPY\s*)?(\d+(?:\.\d+)?)\s*M\b", s, re.I)
    if m:
        vals = [int(float(x) * 1_000_000) for x in m if 2 <= float(x) <= 80]
        if vals:
            return min(vals), max(vals)
    # Pattern 2: 800万円 ~ 1200万円
    m_man = re.findall(r"(\d+(?:\.\d+)?)\s*万", s)
    if m_man:
        vals = [int(float(x) * 10_000) for x in m_man if 200 <= float(x) <= 8000]
        if vals:
            return min(vals), max(vals)
    # Pattern 3: Full yen integers e.g. ¥8000000 - ¥15000000
    m_full = re.findall(r"(?:¥|JPY\s*)(\d{7,8})\b", s, re.I)
    if m_full:
        vals = [int(x) for x in m_full if 2_000_000 <= int(x) <= 80_000_000]
        if vals:
            return min(vals), max(vals)
    return None, None


def extract_jsonld_jobposting(page_html: str) -> dict[str, Any] | None:
    for m in re.finditer(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page_html, re.S | re.I):
        blob = m.group(1).strip()
        if not blob:
            continue
        try:
            data = json.loads(blob)
        except json.JSONDecodeError:
            continue
        candidates = data if isinstance(data, list) else [data]
        for item in candidates:
            if isinstance(item, dict):
                t = item.get("@type", "")
                if t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t):
                    return item
    return None


def parse_jsonld_salary(jp: dict[str, Any]) -> tuple[int | None, int | None, str]:
    bs = jp.get("baseSalary")
    if not isinstance(bs, dict):
        return None, None, ""
    currency = (bs.get("currency") or "").upper()
    if currency and currency != "JPY":
        return None, None, f"{currency} (non-JPY)"
    val = bs.get("value")
    if isinstance(val, dict):
        lo = val.get("minValue")
        hi = val.get("maxValue")
        single = val.get("value")
        unit = (val.get("unitText") or "YEAR").upper()
        mult = 12 if unit == "MONTH" else 1
        try:
            lo_i = int(float(lo) * mult) if lo is not None else None
            hi_i = int(float(hi) * mult) if hi is not None else None
            if lo_i is None and hi_i is None and single is not None:
                lo_i = hi_i = int(float(single) * mult)
            if lo_i and hi_i:
                return lo_i, hi_i, f"¥{lo_i/1e6:.1f}M–¥{hi_i/1e6:.1f}M"
            if lo_i:
                return lo_i, lo_i, f"¥{lo_i/1e6:.1f}M+"
            if hi_i:
                return hi_i, hi_i, f"up to ¥{hi_i/1e6:.1f}M"
        except (TypeError, ValueError):
            pass
    return None, None, ""


# ---------------------------------------------------------------------------
# Tier 1: Direct Public ATS APIs
# ---------------------------------------------------------------------------

def fetch_greenhouse(slug: str, company: str, default_japan: bool = False) -> list[Job]:
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    try:
        data = json.loads(http_get(url, timeout=15))
    except Exception:
        return []
    out: list[Job] = []
    for item in data.get("jobs", []):
        loc = (item.get("location") or {}).get("name") or ""
        offices = " ".join((o.get("name") or "") for o in (item.get("offices") or []))
        combined_loc = f"{loc} {offices}".strip()
        if not default_japan and not is_japan_location(combined_loc):
            continue
        title = item.get("title") or ""
        desc = strip_html(item.get("content") or "")
        out.append(
            Job(
                source="greenhouse",
                external_id=f"{slug}:{item.get('id')}",
                company=company,
                title=title,
                url=item.get("absolute_url") or "",
                location=loc or offices or "Japan",
                description=desc,
                posted_at=(item.get("updated_at") or "")[:10],
            )
        )
    return out


def fetch_lever(slug: str, company: str) -> list[Job]:
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    try:
        data = json.loads(http_get(url, timeout=15))
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    out: list[Job] = []
    for item in data:
        cats = item.get("categories") or {}
        loc = cats.get("location") or ""
        all_locs = " ".join(cats.get("allLocations") or [])
        combined_loc = f"{loc} {all_locs}".strip()
        if not is_japan_location(combined_loc):
            continue
        lists_text = "\n".join(
            f"{lst.get('text', '')}\n{strip_html(lst.get('content', ''))}"
            for lst in (item.get("lists") or [])
        )
        desc = "\n".join(
            part for part in [
                strip_html(item.get("description") or ""),
                lists_text,
                strip_html(item.get("additional") or ""),
            ] if part
        )
        created_ms = item.get("createdAt")
        posted = time.strftime("%Y-%m-%d", time.gmtime(created_ms / 1000)) if isinstance(created_ms, (int, float)) else ""
        out.append(
            Job(
                source="lever",
                external_id=f"{slug}:{item.get('id')}",
                company=company,
                title=item.get("text") or "",
                url=item.get("hostedUrl") or item.get("applyUrl") or "",
                location=loc or all_locs or "Japan",
                remote_type=item.get("workplaceType") or "",
                description=desc,
                posted_at=posted,
            )
        )
    return out


def fetch_ashby(slug: str, company: str) -> list[Job]:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    try:
        data = json.loads(http_get(url, timeout=15))
    except Exception:
        return []
    out: list[Job] = []
    for item in data.get("jobs", []):
        loc = item.get("location") or ""
        sec_locs = " ".join((s.get("location") or "") for s in (item.get("secondaryLocations") or []) if isinstance(s, dict))
        combined_loc = f"{loc} {sec_locs}".strip()
        if not is_japan_location(combined_loc):
            continue
        desc = item.get("descriptionPlain") or strip_html(item.get("descriptionHtml") or "")
        out.append(
            Job(
                source="ashby",
                external_id=f"{slug}:{item.get('id')}",
                company=company,
                title=item.get("title") or "",
                url=item.get("jobUrl") or item.get("applyUrl") or "",
                location=loc or sec_locs or "Japan",
                remote_type=item.get("workplaceType") or ("Remote" if item.get("isRemote") else ""),
                description=desc,
                posted_at=(item.get("publishedAt") or "")[:10],
            )
        )
    return out


def fetch_workable(slug: str, company: str, default_japan: bool = False) -> list[Job]:
    """Fetch public Workable career widget JSON (e.g. Mercari, SmartNews)."""
    url = f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true"
    try:
        data = json.loads(http_get(url, timeout=20))
    except Exception:
        return []
    out: list[Job] = []
    for item in data.get("jobs", []):
        loc_parts = [
            item.get("city") or "",
            item.get("state") or "",
            item.get("country") or "",
        ]
        for extra in (item.get("locations") or []):
            if isinstance(extra, dict):
                loc_parts.extend([extra.get("city") or "", extra.get("country") or ""])
        combined_loc = " ".join(p for p in loc_parts if p).strip()
        if not default_japan and not is_japan_location(combined_loc):
            continue
        if default_japan and combined_loc and not is_japan_location(combined_loc):
            # Skip explicit US/India/UK roles at Mercari/SmartNews
            if re.search(r"\b(united states|usa|india|uk|united kingdom|singapore|germany|canada|china|taiwan|bengaluru|palo alto|san francisco|new york)\b", combined_loc, re.I):
                continue
        out.append(
            Job(
                source="workable",
                external_id=f"{slug}:{item.get('shortcode') or item.get('code')}",
                company=company,
                title=item.get("title") or "",
                url=item.get("url") or item.get("shortlink") or "",
                location=combined_loc or "Tokyo, Japan",
                remote_type="Remote" if item.get("telecommuting") else "",
                description=strip_html(item.get("description") or ""),
                posted_at=(item.get("published_on") or item.get("created_at") or "")[:10],
            )
        )
    return out


def fetch_smartrecruiters(slug: str, company: str, fetch_details: bool = True) -> list[Job]:
    """Fetch public SmartRecruiters JSON postings filtered to Japan/Tokyo."""
    url = f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=100&q=Tokyo"
    try:
        data = json.loads(http_get(url, timeout=15))
    except Exception:
        return []
    out: list[Job] = []
    for item in data.get("content", []):
        loc_obj = item.get("location") or {}
        country = (loc_obj.get("country") or "").lower()
        full_loc = loc_obj.get("fullLocation") or loc_obj.get("city") or ""
        if country != "jp" and not is_japan_location(full_loc):
            continue
        title = item.get("name") or ""
        pid = item.get("id") or ""
        desc = ""
        apply_url = f"https://jobs.smartrecruiters.com/{slug}/{pid}"
        if fetch_details and _is_prefilter_candidate(title, []):
            ref = item.get("ref")
            if ref:
                try:
                    detail = json.loads(http_get(ref, timeout=12))
                    apply_url = detail.get("postingUrl") or apply_url
                    sections = ((detail.get("jobAd") or {}).get("sections") or {})
                    parts = [
                        strip_html((sections.get(k) or {}).get("text") or "")
                        for k in ("companyDescription", "jobDescription", "qualifications", "additionalInformation")
                    ]
                    desc = "\n\n".join(p for p in parts if p)
                except Exception:
                    pass
        out.append(
            Job(
                source="smartrecruiters",
                external_id=f"{slug}:{pid}",
                company=company,
                title=title,
                url=apply_url,
                location=full_loc or "Tokyo, Japan",
                remote_type="Hybrid" if loc_obj.get("hybrid") else ("Remote" if loc_obj.get("remote") else ""),
                description=desc,
                posted_at=(item.get("releasedDate") or "")[:10],
            )
        )
    return out


# ---------------------------------------------------------------------------
# Tier 2: TokyoDev & Japan Dev (respects robots.txt, polite rate-limiting)
# ---------------------------------------------------------------------------

def _is_prefilter_candidate(title: str, tags: list[str]) -> bool:
    blob = f"{title} {' '.join(tags)}"
    if NON_TARGET_TITLE_RE.search(title) and not re.search(r"\b(data|backend|back-end|platform)\b", title, re.I):
        return False
    return bool(CANDIDATE_TITLE_RE.search(blob))


def fetch_tokyodev(urls: list[str], fetch_details: bool = True) -> list[Job]:
    seen_paths: dict[str, dict[str, Any]] = {}
    for page_url in urls:
        try:
            page = http_get(page_url, timeout=15)
        except Exception:
            continue
        # Match each job block: <a ... href="/companies/{comp}/jobs/{slug}">Title</a> followed by tags div
        pattern = re.compile(
            r'<a[^>]+href="(/companies/([^/"]+)/jobs/([^/"]+))"[^>]*>([^<]+)</a>(.*?)(?=<div class="relative first:mt-0|<details|</section>|\Z)',
            re.S,
        )
        for m in pattern.finditer(page):
            path, comp_slug, job_slug, title_raw, tail = m.groups()
            if path in seen_paths:
                continue
            title = html_lib.unescape(title_raw).strip()
            tag_texts = [
                re.sub(r"\s+", " ", strip_html(t)).replace(" jobs", "").strip()
                for t in re.findall(r'<a[^>]+class="[^"]*tag[^"]*"[^>]*>(.*?)</a>', tail, re.S)
            ]
            seen_paths[path] = {
                "path": path,
                "comp_slug": comp_slug,
                "job_slug": job_slug,
                "title": title,
                "tags": tag_texts,
            }

    jobs: list[Job] = []
    for path, meta in seen_paths.items():
        title = meta["title"]
        tags = meta["tags"]
        company = meta["comp_slug"].replace("-", " ").title()
        jp_tag = next((t for t in tags if "japanese" in t.lower()), "No Japanese required")
        remote_tag = next((t for t in tags if "remote" in t.lower()), "")
        visa_tag = next((t for t in tags if "abroad" in t.lower() or "japan" in t.lower()), "")
        job = Job(
            source="tokyodev",
            external_id=f"{meta['comp_slug']}:{meta['job_slug']}",
            company=company,
            title=title,
            url=f"https://www.tokyodev.com{path}",
            location="Japan",
            remote_type=remote_tag,
            japanese_tag=jp_tag,
            visa_tag=visa_tag,
            tags=tags,
        )
        if fetch_details and _is_prefilter_candidate(title, tags):
            time.sleep(0.35)
            try:
                detail_html = http_get(job.url, timeout=15)
                jp = extract_jsonld_jobposting(detail_html)
                if jp:
                    org = jp.get("hiringOrganization")
                    if isinstance(org, dict) and org.get("name"):
                        job.company = html_lib.unescape(str(org["name"])).strip()
                    job.description = strip_html(jp.get("description") or "")
                    job.posted_at = (jp.get("datePosted") or "")[:10]
                    lo, hi, raw = parse_jsonld_salary(jp)
                    if lo or hi:
                        job.salary_min_jpy, job.salary_max_jpy, job.salary_raw = lo, hi, raw
                # Fallback salary scrape from visible TokyoDev badge if JSON-LD omitted it
                if not job.salary_max_jpy:
                    sal_m = re.search(r"¥\s*\d+(?:\.\d+)?M\s*[~–-]\s*¥?\s*\d+(?:\.\d+)?M", detail_html)
                    if sal_m:
                        job.salary_raw = sal_m.group(0)
                        job.salary_min_jpy, job.salary_max_jpy = parse_jpy_range(job.salary_raw)
            except Exception:
                pass
        jobs.append(job)
    return jobs


def fetch_japandev(urls: list[str], fetch_details: bool = True, min_salary_jpy: int = 7_500_000) -> list[Job]:
    seen_paths: dict[str, dict[str, Any]] = {}
    for page_url in urls:
        time.sleep(0.3)
        try:
            page = http_get(page_url, timeout=15)
        except Exception:
            continue
        # Split on job-item__inner cards
        cards = page.split('<div class="job-item__inner">')[1:]
        for card in cards:
            chunk = card[:4500]
            m_title = re.search(r'<a[^>]+href="(/jobs/[^"]+)"[^>]+class="job-item__title"[^>]*>([^<]+)</a>', chunk)
            if not m_title:
                continue
            path, title_raw = m_title.groups()
            if path in seen_paths:
                continue
            m_comp = re.search(r'class="job-item__contract-type"[^>]*>([^<]+)<', chunk)
            raw_comp = html_lib.unescape(m_comp.group(1)).strip() if m_comp else path.split("/")[2].replace("-", " ").title()
            company = raw_comp.split("・")[0].strip()
            top_tags = [
                re.sub(r"\s+", " ", strip_html(t)).strip()
                for t in re.findall(r'<li[^>]*job-top-tag-list__job-top-tag[^>]*>(.*?)</li>', chunk, re.S)
            ]
            seen_paths[path] = {
                "path": path,
                "title": html_lib.unescape(title_raw).strip(),
                "company": company,
                "top_tags": top_tags,
            }

    jobs: list[Job] = []
    for path, meta in seen_paths.items():
        top_tags = meta["top_tags"]
        jp_tag = next((t for t in top_tags if "japanese" in t.lower()), "")
        # Skip cards explicitly marked Japanese Required before detail fetch
        if "japanese required" in jp_tag.lower() and "no japanese" not in jp_tag.lower():
            continue
        sal_tag = next((t for t in top_tags if "¥" in t), "")
        lo, hi = parse_jpy_range(sal_tag)
        if hi is not None and hi < min_salary_jpy:
            continue
        visa_tag = next((t for t in top_tags if "resident" in t.lower() or "abroad" in t.lower() or "overseas" in t.lower()), "")
        parts = [p for p in path.split("/") if p]
        ext_id = ":".join(parts[1:]) if len(parts) >= 3 else path
        job = Job(
            source="japandev",
            external_id=ext_id,
            company=meta["company"],
            title=meta["title"],
            url=f"https://japan-dev.com{path}",
            location="Japan",
            japanese_tag=jp_tag or "English-friendly",
            visa_tag=visa_tag,
            salary_min_jpy=lo,
            salary_max_jpy=hi,
            salary_raw=sal_tag,
            tags=top_tags,
        )
        if fetch_details and _is_prefilter_candidate(job.title, top_tags):
            time.sleep(0.35)
            try:
                detail_html = http_get(job.url, timeout=15)
                jp = extract_jsonld_jobposting(detail_html)
                if jp:
                    job.description = strip_html(jp.get("description") or "")
                    job.posted_at = (jp.get("datePosted") or "")[:10]
                    if not job.salary_max_jpy:
                        jlo, jhi, jraw = parse_jsonld_salary(jp)
                        if jlo or jhi:
                            job.salary_min_jpy, job.salary_max_jpy, job.salary_raw = jlo, jhi, jraw
                # Extract tech tags on detail page if present
                techs = re.findall(r'class="skill-tag[^"]*"[^>]*>([^<]+)<', detail_html)
                if techs:
                    job.tags.extend([html_lib.unescape(t).strip() for t in techs])
            except Exception:
                pass
        jobs.append(job)
    return jobs


def fetch_all_sources(config: dict[str, Any], fetch_details: bool = True) -> tuple[list[Job], dict[str, int]]:
    from scout.gmail_alerts import fetch_gmail_alerts

    sources_cfg = config.get("sources", {})
    min_sal = int(config.get("profile", {}).get("min_salary_jpy", 7_500_000))
    all_jobs: list[Job] = []
    counts: dict[str, int] = {
        "greenhouse": 0,
        "workable": 0,
        "lever": 0,
        "ashby": 0,
        "smartrecruiters": 0,
        "tokyodev": 0,
        "japandev": 0,
        "gmail_alerts": 0,
    }

    # Fetch ATS boards in parallel
    tasks = []
    with ThreadPoolExecutor(max_workers=10) as pool:
        for entry in sources_cfg.get("greenhouse", []):
            tasks.append(("greenhouse", pool.submit(fetch_greenhouse, entry["slug"], entry["company"], bool(entry.get("default_japan", False)))))
        for entry in sources_cfg.get("workable", []):
            tasks.append(("workable", pool.submit(fetch_workable, entry["slug"], entry["company"], bool(entry.get("default_japan", False)))))
        for entry in sources_cfg.get("lever", []):
            tasks.append(("lever", pool.submit(fetch_lever, entry["slug"], entry["company"])))
        for entry in sources_cfg.get("ashby", []):
            tasks.append(("ashby", pool.submit(fetch_ashby, entry["slug"], entry["company"])))
        for entry in sources_cfg.get("smartrecruiters", []):
            tasks.append(("smartrecruiters", pool.submit(fetch_smartrecruiters, entry["slug"], entry["company"], fetch_details)))

        for src, fut in tasks:
            try:
                res = fut.result()
                counts[src] += len(res)
                all_jobs.extend(res)
            except Exception:
                pass

    # Fetch curated Japan tech boards politely
    td_cfg = sources_cfg.get("tokyodev", {})
    if td_cfg.get("enabled", True):
        td_jobs = fetch_tokyodev(td_cfg.get("urls", []), fetch_details=fetch_details)
        counts["tokyodev"] = len(td_jobs)
        all_jobs.extend(td_jobs)

    jd_cfg = sources_cfg.get("japandev", {})
    if jd_cfg.get("enabled", True):
        jd_jobs = fetch_japandev(jd_cfg.get("urls", []), fetch_details=fetch_details, min_salary_jpy=min_sal)
        counts["japandev"] = len(jd_jobs)
        all_jobs.extend(jd_jobs)

    # Optional Gmail saved-search alert ingestion (LinkedIn / Indeed)
    gmail_cfg = sources_cfg.get("gmail_alerts", {})
    if gmail_cfg.get("enabled", False):
        g_jobs = fetch_gmail_alerts(gmail_cfg)
        counts["gmail_alerts"] = len(g_jobs)
        all_jobs.extend(g_jobs)

    return all_jobs, counts
