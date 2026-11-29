# -*- coding: utf-8 -*-
"""Daily IT-jobs pipeline: scrape, merge duplicates, persist seen state, digest."""
import hashlib
import html
import json
import os
import traceback
from datetime import datetime, timedelta

import config
import jobs_ui
import utils
import web_style
from scrapers import job_boards

E = html.escape


# Job enrichment vocabularies. Kept explicit/hard-coded so every classifier is
# reviewable and fixture-testable (1.rule, 2.rule).
TECH_KEYWORDS = {
    "Python": ("python", "django", "flask", "fastapi"),
    "Java": ("java", "spring", "kotlin"),
    "JavaScript": ("javascript", "typescript", "node", "react", "vue", "angular"),
    ".NET": (".net", "c#", "aspnet", "asp.net"),
    "PHP": ("php", "laravel", "symfony"),
    "DevOps": ("devops", "kubernetes", "docker", "terraform", "aws", "azure", "gcp"),
    "Data": ("data engineer", "data scientist", "machine learning", "ml", "etl", "power bi"),
    "QA": ("qa", "test automation", "tester", "cypress", "selenium"),
    "Security": ("security", "soc", "penetration", "infosec"),
    "SAP": ("sap", "abap"),
}
LOCATION_ALIASES = {
    "rīga": "Riga", "riga": "Riga", "rigā": "Riga", "riga, centre": "Riga, Centre",
    "jūrmala": "Jurmala", "jurmala": "Jurmala", "liepāja": "Liepaja", "liepaja": "Liepaja",
    "valmiera": "Valmiera", "daugavpils": "Daugavpils", "jelgava": "Jelgava",
}
SENIORITY_PATTERNS = (
    ("Intern", ("intern", "internship", "praktik", "trainee")),
    ("Junior", ("junior", "jaunāk", "entry level", "graduate")),
    ("Lead", ("lead", "principal", "head of", "director", "team lead")),
    ("Senior", ("senior", "sr.", "vecāk", "experienced")),
    ("Mid", ("mid-level", "middle", "intermediate")),
)
EMPLOYMENT_PATTERNS = (
    ("Internship", ("internship", "intern", "prakse", "praktik")),
    ("Part-time", ("part-time", "part time", "nepilnu slodzi", "nepilns darba laiks")),
    ("Contract", ("contract", "freelance", "temporary", "project-based")),
    ("Full-time", ("full-time", "full time", "pilnu slodzi", "pilna slodze")),
)


def normalize_location(location):
    """Canonical spelling for filter facets while preserving useful detail."""
    text = " ".join(str(location or "").replace("/", " ").split())
    if not text:
        return ""
    low = text.lower().strip(" ,.")
    if low in LOCATION_ALIASES:
        return LOCATION_ALIASES[low]
    for key, value in sorted(LOCATION_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if low.startswith(key):
            return value + text[len(key):]
    return text[:1].upper() + text[1:]


def infer_work_mode(job):
    """Normalise remote/hybrid/onsite wording, inferring conservatively."""
    text = " ".join(str(job.get(k, "")) for k in ("work_mode", "location", "title", "snippet")).lower()
    if "hybrid" in text or "hibrid" in text:
        return "Hybrid"
    if "remote" in text or "attālin" in text or "tālm" in text or "work from home" in text:
        return "Remote"
    if "office" in text or "on-site" in text or "onsite" in text or "klātien" in text:
        return "On-site"
    # Unknown free text (e.g. ss.com working-time schedules like 'Workingdays
    # 9-17') is not a work mode — better an empty facet than a garbage one.
    return ""


def detect_seniority(job):
    title = str(job.get("title", "")).lower()
    for label, needles in SENIORITY_PATTERNS:
        if any(n in title for n in needles):
            return label
    return "Mid"


def detect_tech(job):
    text = " ".join(str(job.get(k, "")) for k in ("title", "snippet")).lower()
    return [label for label, needles in TECH_KEYWORDS.items()
            if any(n in text for n in needles)]


def detect_employment_type(job):
    text = " ".join(str(job.get(k, "")) for k in ("title", "snippet")).lower()
    for label, needles in EMPLOYMENT_PATTERNS:
        if any(n in text for n in needles):
            return label
    return ""


def detect_language(job):
    """Dominant script wins; ss.com poster tags ([Lv]/[Ru]/[En]) break ties.

    Counting beats any-Cyrillic-wins because many Latvian ads carry a short
    Russian translation in the title ('programmētājs / Программист').
    """
    hint = str(job.get("language_hint", "")).lower()
    text = " ".join(str(job.get(k, "")) for k in ("title", "snippet")).lower()
    cyr = sum(1 for c in text if "а" <= c <= "я" or c == "ё")
    latv = sum(1 for c in text if c in "āčēģīķļņšūž")
    latin = sum(1 for c in text if "a" <= c <= "z") + latv
    if cyr and cyr > latin:
        return "Russian"
    if cyr and hint == "ru":
        return "Russian"
    if latv or hint == "lv" or any(w in text for w in (" darb", "slodz", "prasm", "latvij")):
        return "Latvian"
    if hint == "ru":
        return "Russian"
    return "English" if text.strip() else ""


def normalise_salary(job):
    """Add monthly-comparable salary fields without changing displayed text.

    Period detection order matters: yearly/monthly markers win over the
    generic 'diena' substring, and Latvian inflections (gadā/gada, stundā,
    dienā) are covered. Net-vs-gross is not converted (tax-dependent).
    """
    lo, hi = job.get("salary_min"), job.get("salary_max")
    raw = str(job.get("salary_text", "")).lower()
    factor, period = 1.0, "month"
    if any(w in raw for w in ("/gadā", "/gada", "gadā ", "gada ", "per year",
                              "yearly", "annual", "/year", "/yr")):
        factor, period = 1.0 / 12.0, "year"
    elif any(w in raw for w in ("/hour", "per hour", "hourly", "eur/h",
                                "€/h", "stund")):
        factor, period = 160.0, "hour"
    elif any(w in raw for w in ("/day", "per day", "daily", "dienā", "diena")):
        factor, period = 21.0, "day"
    elif any(w in raw for w in ("/week", "weekly", "per week", "nedēļ")):
        factor, period = 52.0 / 12.0, "week"
    job["salary_period"] = period
    job["salary_month_min"] = round(lo * factor) if lo is not None else None
    job["salary_month_max"] = round(hi * factor) if hi is not None else None
    return job


def parse_job_dates(job, today):
    """Add coarse numeric sort keys for multilingual relative date labels."""
    today_d = datetime.strptime(str(today)[:10], "%Y-%m-%d").date()

    def iso_in(text):
        import re
        m = re.search(r"(20\d\d)[-.](\d{1,2})[-.](\d{1,2})", text)
        if not m:
            return None
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()
        except ValueError:
            return None

    def rel_days(text):
        import re
        low = text.lower()
        if any(w in low for w in ("today", "šodien", "sodien")):
            return 0
        if any(w in low for w in ("yesterday", "vakar")):
            return 1
        m = re.search(r"(\d+)", low)
        return int(m.group(1)) if m else None

    pub = str(job.get("published", ""))
    pub_d = iso_in(pub)
    pub_age = (today_d - pub_d).days if pub_d else rel_days(pub)
    job["published_age_days"] = pub_age
    job["published_sort"] = -pub_age if pub_age is not None else -99999

    deadline = str(job.get("deadline", ""))
    end_d = iso_in(deadline)
    if end_d:
        days = (end_d - today_d).days
    else:
        days = rel_days(deadline)
    job["deadline_days"] = days
    job["deadline_sort"] = days if days is not None else 99999
    return job


def enrich_job(job, today):
    """Derive filter/facet fields used by the interactive jobs digest."""
    job = dict(job)
    job["location_norm"] = normalize_location(job.get("location"))
    job["work_mode_norm"] = infer_work_mode(job)
    job["seniority"] = detect_seniority(job)
    job["tech"] = detect_tech(job)
    job["employment_type"] = detect_employment_type(job)
    job["language"] = detect_language(job)
    normalise_salary(job)
    parse_job_dates(job, today)
    return job


def enrich_jobs(rows, today):
    return [enrich_job(j, today) for j in rows]



def job_key(job):
    return f"{job.get('source')}:{job.get('id')}"


LEGAL_SUFFIXES = ("sia", "as", "ik", "gmbh", "ltd", "ou", "oü", "akf", "bf")


def normalize_company_key(company):
    """Punctuation/legal-form-insensitive company key for dedupe+grouping.

    'Ubiquiti (Latvia) SIA', 'Ubiquiti (Latvia), SIA' and 'Ubiquiti (Latvia)'
    all collapse together; trailing legal suffixes (SIA/AS/AKF...) are
    stripped repeatedly since sources include them inconsistently.
    """
    import re as _re
    text = " ".join(str(company or "").lower().split())
    text = _re.sub(r"[,.;]", "", text)
    text = utils.strip_diacritics(text)
    words = text.split()
    while words and words[-1] in LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


def canonical_key(job):
    """Repost identity: normalised title + company + primary city.

    The city is the first comma-separated part of the normalized location, so
    'Rīga', 'riga' and 'Rīga, Latvia' collapse together while genuinely
    different cities (Riga vs Jurmala) stay separate.
    """
    city = normalize_location(job.get("location", "")).split(",")[0].strip()
    base = "|".join([
        " ".join(str(job.get("title", "")).split()),
        normalize_company_key(job.get("company", "")),
        city])
    return utils.slugify(base)[:160]


def dedupe_jobs(jobs):
    """Merge exact cross-source reposts while retaining all source links."""
    by = {}
    out = []
    merged = 0
    for job in jobs:
        key = canonical_key(job)
        if key in by:
            first = by[key]
            merged += 1
            first.setdefault("other_sources", []).append({
                "source": job.get("source"), "url": job.get("url"), "id": job.get("id")})
            if not first.get("salary_text") and job.get("salary_text"):
                first["salary_text"] = job["salary_text"]
                first["salary_min"] = job.get("salary_min")
                first["salary_max"] = job.get("salary_max")
            continue
        job = dict(job)
        job["canonical_key"] = key
        by[key] = job
        out.append(job)
    return out, merged


def load_state():
    return utils.read_json(config.JOBS_STATE_JSON, {"version": 1, "jobs": {}})


def save_state(state):
    utils.write_json(config.JOBS_STATE_JSON, state, indent=None)


def fingerprint(job):
    stable = {k: job.get(k) for k in ("title", "company", "location", "salary_text", "deadline", "work_mode")}
    return hashlib.sha1(json.dumps(stable, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def annotate_badges(jobs, state, today):
    seen = state.setdefault("jobs", {})
    for job in jobs:
        ck = job.get("canonical_key") or canonical_key(job)
        fp = fingerprint(job)
        old = seen.get(ck)
        if not old:
            job["badge"] = "NEW"
        elif old.get("fp") != fp:
            job["badge"] = "CHANGED"
        else:
            job["badge"] = ""
        job["first_seen"] = (old or {}).get("first_seen", today)
        seen[ck] = {"fp": fp, "first_seen": job["first_seen"], "last_seen": today,
                    "key": job_key(job), "title": job.get("title", "")}
    cutoff = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=config.JOB_SEEN_TTL_DAYS)).date().isoformat()
    state["jobs"] = {k: v for k, v in seen.items() if (v or {}).get("last_seen", today) >= cutoff}
    state["version"] = 1
    return jobs


def _salary(job):
    if job.get("salary_text"):
        return E(job["salary_text"])
    if job.get("salary_min") is not None:
        lo = int(job["salary_min"]) if job["salary_min"] == int(job["salary_min"]) else job["salary_min"]
        hi = int(job["salary_max"]) if job["salary_max"] == int(job["salary_max"]) else job["salary_max"]
        return f"€{lo}" if lo == hi else f"€{lo}–{hi}"
    return "—"


def _row(job, idx):
    u = utils.safe_url(job.get("url"), allowed_hosts=config.JOB_ALLOWED_HOSTS)
    title = E(job.get("title", ""))
    link = f"<a href='{E(u)}' target='_blank' rel='noopener noreferrer'>{title}</a>" if u else title
    badge = f" <span class='badge badge-new'>{E(job.get('badge'))}</span>" if job.get("badge") else ""
    hay = E(" ".join(str(job.get(k, "")) for k in ("title", "company", "location", "work_mode", "snippet", "source")).lower())
    others = job.get("other_sources") or []
    other = ""
    if others:
        bits = []
        for o in others:
            ou = utils.safe_url(o.get("url"), allowed_hosts=config.JOB_ALLOWED_HOSTS)
            label = E(o.get("source", "source"))
            bits.append(f"<a href='{E(ou)}' target='_blank' rel='noopener noreferrer'>{label}</a>" if ou else label)
        other = "<br><span class='note'>also: " + ", ".join(bits) + "</span>"
    return (f"<tr class='job-row' data-search='{hay}'>"
            f"<td>{link}{badge}{other}</td>"
            f"<td>{E(job.get('company','') or '—')}</td>"
            f"<td>{E(job.get('location','') or '—')}</td>"
            f"<td>{E(job.get('work_mode','') or '—')}</td>"
            f"<td data-sort='{job.get('salary_max') or -1}' class='num'>{_salary(job)}</td>"
            f"<td>{E(job.get('published','') or '—')}</td>"
            f"<td>{E(job.get('deadline','') or '—')}</td>"
            f"<td>{E(job.get('source',''))}</td></tr>")


def build_html(jobs, today, errors=None, merged=0):
    """Render the interactive digest; implementation lives in jobs_ui.py."""
    return jobs_ui.build_html(jobs, today, errors=errors, merged=merged)


def save_digest(html_text, today):
    os.makedirs(config.DIGEST_DIR, exist_ok=True)
    path = os.path.join(config.DIGEST_DIR, f"{config.JOBS_DIGEST_PREFIX}{today}.html")
    utils.write_text(path, html_text)
    return path


def scrape_all(today):
    jobs, errors, counts = [], {}, {}
    for idx, (name, scraper) in enumerate(job_boards.SOURCES):
        if idx:
            import time
            time.sleep(config.JOB_REQUEST_DELAY_SECONDS)
        try:
            rows = scraper(today=today)
            counts[name] = len(rows)
            jobs.extend(rows)
        except Exception as exc:
            errors[name] = f"{type(exc).__name__}: {exc}"
            print(f"[jobs] {name} scrape failed: {exc}")
            traceback.print_exc()
    return jobs, errors, counts


def run(today=None, build_site=True):
    config.validate_config_or_raise()
    today = utils.today_iso(today)
    print(f"[jobs] IT jobs scan {today}")
    jobs, errors, counts = scrape_all(today)
    jobs, merged = dedupe_jobs(jobs)
    jobs = enrich_jobs(jobs, today)
    state = load_state()
    annotate_badges(jobs, state, today)
    jobs.sort(key=lambda j: (j.get("badge") != "NEW", -(j.get("salary_max") or 0), j.get("title", "")))
    html_text = build_html(jobs, today, errors, merged)
    path = save_digest(html_text, today)
    save_state(state)
    if build_site:
        try:
            import website
            website.build(today=today)
        except Exception as exc:
            print(f"[jobs] website.build failed: {exc}")
    msg = (f"jobs: {len(jobs)} IT ads ({counts}); {merged} cross-source duplicates merged; "
           f"digest saved to {path}")
    if errors:
        msg += "; outage: " + "; ".join(f"{k}: {v}" for k, v in sorted(errors.items()))
    print(f"[jobs] {msg}")
    return msg


if __name__ == "__main__":
    run()
