# -*- coding: utf-8 -*-
"""IT-job scrapers for cv.lv, VisiDarbi.lv and ss.com.

The parsers are deliberately fixture-friendly: parse_* functions accept HTML
and never touch the network; scrape_* functions perform the bounded live fetch.
"""
import re
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

import config
import utils

USER_AGENT = config.SS_COM_USER_AGENT
CV_IT_URL = "https://www.cv.lv/en/search-landing/it-jobs"
VISIDARBI_IT_URL = "https://www.visidarbi.lv/en/job-ads/what:it"
CVMARKET_IT_URL = "https://www.cvmarket.lv/information-technology-darba-piedavajumi-8"
SS_PROGRAMMER_URL = "https://www.ss.com/en/work/are-required/programmer/"


def _fetch(url):
    """Fetch one jobs page with bounded retries for transient failures."""
    headers = {"User-Agent": USER_AGENT}
    last = None
    for attempt in range(config.JOB_RETRY_ATTEMPTS):
        try:
            r = requests.get(url, headers=headers,
                             timeout=config.JOB_SOURCE_TIMEOUT_SECONDS)
            if r.status_code in (429, 500, 502, 503, 504) and attempt + 1 < config.JOB_RETRY_ATTEMPTS:
                delay = utils.retry_after_seconds(r)
                if delay is None:
                    delay = config.JOB_RETRY_BACKOFF_SECONDS * (attempt + 1)
                print(f"[jobs] {r.status_code} on {url} — retrying in {delay:.0f}s")
                time.sleep(delay)
                continue
            r.raise_for_status()
            return r.text
        except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as exc:
            last = exc
            status = getattr(getattr(exc, "response", None), "status_code", None)
            retryable = isinstance(exc, (requests.ConnectionError, requests.Timeout)) or status in (429, 500, 502, 503, 504)
            if not retryable or attempt + 1 >= config.JOB_RETRY_ATTEMPTS:
                raise
            delay = config.JOB_RETRY_BACKOFF_SECONDS * (attempt + 1)
            print(f"[jobs] fetch failed for {url} ({exc}); retrying in {delay:.0f}s")
            time.sleep(delay)
    raise last


def _clean(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _money(text):
    """Extract (min, max, display) from salary text; missing values are None."""
    raw = _clean(text).replace("\u202f", " ").replace("&nbsp;", " ")
    nums = []
    for m in re.finditer(r"\d+(?:[.,]\d+)?", raw):
        try:
            nums.append(float(m.group(0).replace(",", ".")))
        except ValueError:
            pass
    if not nums:
        return None, None, ""
    lo = nums[0]
    hi = nums[1] if len(nums) > 1 else nums[0]
    return lo, hi, raw


def _job(source, id_, title, url, company="", location="", work_mode="",
         salary_text="", published="", deadline="", snippet=""):
    lo, hi, sal = _money(salary_text)
    return {
        "source": source, "id": str(id_ or utils.slugify(title)[:80]),
        "title": _clean(title), "company": _clean(company),
        "location": _clean(location), "work_mode": _clean(work_mode),
        "salary_min": lo, "salary_max": hi, "salary_text": sal,
        "published": _clean(published), "deadline": _clean(deadline),
        "url": url, "snippet": _clean(snippet),
    }


def parse_cv_lv(html, base_url=CV_IT_URL):
    """Parse cv.lv's server-rendered IT vacancy cards."""
    soup = BeautifulSoup(html, "lxml")
    out = []
    for item in soup.select("div.vacancy-item"):
        a = item.select_one("h2.vacancy-item__title a[href*='/vacancy/']")
        if not a:
            continue
        href = urljoin(base_url, a.get("href"))
        m = re.search(r"/vacancy/(\d+)", href)
        emp = item.select_one("[data-testid*='link-employer']")
        loc = item.select_one("[data-testid*='location']")
        date = item.select_one("[data-testid*='date-published']")
        salary = item.select_one("[data-testid*='salary']")
        loc_text = _clean(loc.get_text(" ", strip=True)) if loc else ""
        place, mode = loc_text, ""
        if "/" in loc_text:
            place, mode = [_clean(x) for x in loc_text.split("/", 1)]
        pub = _clean(date.get_text(" ", strip=True)) if date else ""
        deadline = ""
        dm = re.search(r"Expires:\s*([^|]+?)(?:\s*€|$)", pub)
        if dm:
            deadline = _clean(dm.group(1))
            pub = _clean(pub[:dm.start()])
        out.append(_job(
            "cv.lv", m.group(1) if m else href, a.get_text(" ", strip=True), href,
            company=emp.get_text(" ", strip=True) if emp else "",
            location=place, work_mode=mode,
            salary_text=salary.get_text(" ", strip=True) if salary else "",
            published=pub, deadline=deadline))
    return out


def parse_visidarbi(html, base_url=VISIDARBI_IT_URL):
    """Parse VisiDarbi vacancy cards (an aggregator over multiple job boards)."""
    soup = BeautifulSoup(html, "lxml")
    out = []
    for item in soup.select("div.item"):
        a = item.select_one("h3 a[href*='/job-ad/'], a.long-title[href*='/job-ad/']")
        if not a:
            continue
        href = urljoin(base_url, a.get("href"))
        idm = re.search(r"/([0-9a-f]{10,})(?:[/?#]|$)", href)
        def field(cls):
            tag = item.select_one(f"li.{cls} span")
            return tag.get_text(" ", strip=True) if tag else ""
        deadline = _clean(field("duedate"))
        deadline = re.sub(r"^Deadline\s*", "", deadline, flags=re.I)
        out.append(_job(
            "visidarbi.lv", idm.group(1) if idm else href,
            a.get_text(" ", strip=True), href,
            company=field("company"), location=field("location"),
            salary_text=field("salary"), published=field("added"),
            deadline=deadline))
    return out


def parse_cvmarket(html, base_url=CVMARKET_IT_URL):
    """Parse CV Market's server-rendered IT category cards."""
    soup = BeautifulSoup(html, "lxml")
    out = []
    for a in soup.select("a.jobad-url[href]"):
        href = urljoin(base_url, a.get("href"))
        idm = re.search(r"-(\d+)(?:[/?#]|$)", href)
        h2 = a.select_one("h2")
        company = a.select_one(".job-company")
        salary = a.select_one(".salary-block[data-salary-from]")
        loc = a.select_one("span.location")
        loc_parent = loc.find_parent("span") if loc else None
        loc_text = _clean(loc_parent.get_text(" ", strip=True)) if loc_parent else (
            _clean(loc.get_text(" ", strip=True)) if loc else "")
        place, mode = loc_text, ""
        if "/" in loc_text:
            place, mode = [_clean(x) for x in loc_text.split("/", 1)]
        # Date/remaining-time chips are short Lithuanian/Latvian phrases in the
        # first flex row; keeping both makes sorting/searching useful even
        # before normalising them to ISO dates.
        chips = [_clean(x.get_text(" ", strip=True)) for x in
                 a.select(".flex.items-center span")]
        published = next((x for x in chips if x.startswith("pirms")), "")
        deadline = next((x for x in chips if x.startswith("atlikušas")), "")
        out.append(_job(
            "cvmarket.lv", idm.group(1) if idm else href,
            h2.get_text(" ", strip=True) if h2 else "", href,
            company=company.get_text(" ", strip=True) if company else "",
            location=place, work_mode=mode,
            salary_text=salary.get_text(" ", strip=True) if salary else "",
            published=published, deadline=deadline))
    return [j for j in out if j.get("title")]


def _paged(url_for_page, parser, max_pages=None):
    """Fetch paginated listing pages until an empty page or configured cap."""
    max_pages = max_pages or config.JOB_MAX_PAGES
    rows, seen = [], set()
    for page in range(max_pages):
        html = _fetch(url_for_page(page))
        batch = parser(html)
        new = [j for j in batch if job_identity(j) not in seen]
        rows.extend(new)
        seen.update(job_identity(j) for j in new)
        # Stop on an empty page, a short (last) page, or a page whose rows
        # were all seen before — some boards repeat the last page instead of
        # returning empty, which would otherwise paginate to the cap.
        if not batch or len(batch) < 20 or not new:
            break
        if page + 1 < max_pages:
            time.sleep(config.JOB_REQUEST_DELAY_SECONDS)
    return rows


def job_identity(job):
    return (job.get("source"), job.get("id"), job.get("url"))


def parse_ss_com(html, base_url=SS_PROGRAMMER_URL):
    """Parse ss.com programmer vacancy rows."""
    soup = BeautifulSoup(html, "lxml")
    out = []
    for tr in soup.select("tr[id^='tr_']"):
        a = tr.select_one("a.am[href*='/msg/']")
        if not a:
            continue
        href = urljoin(base_url, a.get("href"))
        idm = re.search(r"/([a-z0-9]+)\.html", href)
        cells = tr.find_all("td")
        main = cells[2] if len(cells) > 2 else tr
        region = main.select_one(".ads_region")
        company = cells[3].get_text(" ", strip=True) if len(cells) > 3 else ""
        # cells[4] is the poster's free-text work-time entry ("Workingdays
        # 9-17", "Mixed 10-20") — a schedule, not a remote/hybrid mode.
        schedule = cells[4].get_text(" ", strip=True) if len(cells) > 4 else ""
        # ss.com does not separate title from body for these ads: the anchor
        # holds the first ad line(s) with literal newlines, truncated mid-word
        # at ~88 chars. Split at the first line break — leading line is the
        # closest thing to a title, the rest is body snippet text.
        raw = a.get_text()
        lines = [ln.strip() for ln in re.split(r"\r\n|\r|\n", raw) if ln.strip()]
        title = _clean(lines[0]) if lines else _clean(raw)
        # Leading [Lv]/[Ru]/[En] poster language tags are structured data,
        # not title text (the opening bracket is often missing on ss.com).
        lang_tag = ""
        tm = re.match(r"^\[?(lv|ru|en|eng|rus|lat)\][\s:.-]*", title, re.I)
        if tm:
            lang_tag = tm.group(1).lower()[:2]
            title = title[tm.end():].strip() or title
        body = _clean(" ".join(lines[1:]))
        row_text = _clean(main.get_text(" ", strip=True))
        snippet = body or row_text
        if schedule:
            snippet = (snippet + " · Schedule: " + schedule).strip(" ·")
        row = _job(
            "ss.com", idm.group(1) if idm else (tr.get("id") or href),
            title, href, company=company,
            location=region.get_text(" ", strip=True) if region else "",
            snippet=snippet)
        if lang_tag:
            row["language_hint"] = lang_tag
        out.append(row)
    return out


IT_TITLE_RE = re.compile(
    r"\b(it\b|developer\w*|programmer\w*|software|engineer\w*|devops|qa\b|tester\w*|"
    r"backend\w*|front.?end\w*|full.?stack|web\b|cloud|network\w*|systems?\w*|support|"
    r"security|database\w*|analyst\w*|architect\w*|administrator\w*|programm\w*|"
    r"izstr\w*|inženier\w*|dator\w*|sist\w*|tehni\w*|data\s+(analyst|engineer|scientist)\w*)", re.I)


def looks_it_related(job):
    """Conservative title/company keyword filter for keyword-search aggregators."""
    text = " ".join(str(job.get(k, "")) for k in ("title", "company", "snippet"))
    return bool(IT_TITLE_RE.search(text))


def scrape_cv_lv(today=None):
    return _paged(
        lambda page: CV_IT_URL if page == 0 else f"{CV_IT_URL}?offset={page * 20}",
        parse_cv_lv)


def scrape_visidarbi(today=None):
    # VisiDarbi's keyword endpoint aggregates broadly; keep only IT-looking ads.
    return [j for j in parse_visidarbi(_fetch(VISIDARBI_IT_URL))
            if looks_it_related(j)]


def scrape_cvmarket(today=None):
    return _paged(
        lambda page: CVMARKET_IT_URL if page == 0 else f"{CVMARKET_IT_URL}?start={page * 25}",
        parse_cvmarket)


def scrape_ss_com(today=None):
    return parse_ss_com(_fetch(SS_PROGRAMMER_URL))


SOURCES = (
    ("cv.lv", scrape_cv_lv),
    ("cvmarket.lv", scrape_cvmarket),
    ("visidarbi.lv", scrape_visidarbi),
    ("ss.com", scrape_ss_com),
)
