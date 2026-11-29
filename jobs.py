# -*- coding: utf-8 -*-
"""Daily IT-jobs pipeline: scrape, merge duplicates, persist seen state, digest."""
import hashlib
import html
import json
import os
import traceback
from datetime import datetime, timedelta

import config
import utils
import web_style
from scrapers import job_boards

E = html.escape


def job_key(job):
    return f"{job.get('source')}:{job.get('id')}"


def canonical_key(job):
    base = "|".join([job.get("title", ""), job.get("company", ""), job.get("location", "")])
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
    rows = "\n".join(_row(j, i) for i, j in enumerate(jobs))
    errors = errors or {}
    banner = ""
    if errors:
        banner = "<div class='error-banner'><b>Some job sources failed:</b> " + E("; ".join(f"{k}: {v}" for k, v in sorted(errors.items()))) + "</div>"
    companies = len({(j.get("company") or "").lower() for j in jobs if j.get("company")})
    new_count = sum(1 for j in jobs if j.get("badge") == "NEW")
    sal_count = sum(1 for j in jobs if j.get("salary_min") is not None)
    table_id = "jobs-table"
    search_js = """
<script>
(function(){
 var q=document.getElementById('job-q'), rows=[].slice.call(document.querySelectorAll('.job-row')), n=document.getElementById('job-count');
 function apply(){var s=(q.value||'').trim().toLowerCase(),shown=0;rows.forEach(function(r){var ok=!s||r.getAttribute('data-search').indexOf(s)>=0;r.style.display=ok?'':'none';if(ok)shown++});n.textContent=shown+' shown';}
 q.addEventListener('input',apply);apply();
})();
</script>"""
    body = f"""
<h1>IT jobs — {E(today)}</h1>
{banner}
<div class='kpis'>
{web_style.kpi('Open ads', len(jobs))}{web_style.kpi('New today', new_count)}
{web_style.kpi('Employers', companies)}{web_style.kpi('With salary', sal_count)}
{web_style.kpi('Merged dupes', merged)}
</div>
<div class='card'><b>Search titles, keywords, companies, locations:</b>
<input id='job-q' type='search' placeholder='python, java, devops, remote, riga…' style='width:100%;padding:9px;margin-top:7px;border:1px solid var(--border);border-radius:6px;background:var(--bg);color:var(--fg)'>
<span class='note' id='job-count'></span></div>
<div class='card'><table id='{table_id}' data-sortable='1'><tr>
<th class='sort-th' onclick="sortTable('{table_id}',0)">Title</th>
<th class='sort-th' onclick="sortTable('{table_id}',1)">Company</th>
<th class='sort-th' onclick="sortTable('{table_id}',2)">Location</th>
<th class='sort-th' onclick="sortTable('{table_id}',3)">Mode</th>
<th class='sort-th' onclick="sortTable('{table_id}',4)">Salary</th>
<th class='sort-th' onclick="sortTable('{table_id}',5)">Published</th>
<th class='sort-th' onclick="sortTable('{table_id}',6)">Deadline</th>
<th class='sort-th' onclick="sortTable('{table_id}',7)">Source</th>
</tr>{rows}</table></div>
<p class='note'>Sources: cv.lv, CV Market, VisiDarbi.lv (an aggregator across Latvian job boards) and ss.com programmer vacancies. Click a column header to sort; click again to reverse.</p>
{search_js}
"""
    _summary = E(f"{len(jobs)} open ads, {new_count} new")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>IT jobs — {E(today)}</title>
<meta name="digest-summary" content="{_summary}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,">
{web_style.style_block()}
<script>
{web_style.SORT_JS}
</script>
</head><body>
{web_style.THEME_TOGGLE_HTML}
{web_style.TOP_BTN_HTML}
{body}
</body></html>"""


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
