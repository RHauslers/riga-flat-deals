# -*- coding: utf-8 -*-
"""Offline tests for the IT-jobs pipeline and digest."""
import os
import tempfile
import unittest
from unittest import mock

import config
import jobs
import website
from scrapers import job_boards


CV_HTML = """
<div class="vacancy-item" data-testid="vacancy-item-123">
 <h2 class="vacancy-item__title"><a href="/vacancy/123/example/python-developer">Python Developer</a></h2>
 <a data-testid="vacancy-item-link-employer-123">Example SIA</a>
 <div data-testid="vacancy-item-location-123">Rīga<!-- --> / <!-- --><span>Hybrid</span></div>
 <div data-testid="vacancy-item-date-published-123">Published 2 days ago<span>Expires: 31.12.2026</span></div>
 <div data-testid="vacancy-item-salary-123"><span class="salary-label">€ 3000 – 4500</span></div>
</div>
"""

CVMARKET_HTML = """
<a class="jobad-url" href="/qa-specialist-riga-example-sia-1663504">
 <h2>QA Specialist</h2><span class="job-company">Example SIA</span>
 <div class="salary-block" data-salary-from="1640" data-salary-to="1840">1640 - 1840 €/mēn. bruto</div>
 <span><span class="location">Rīga</span> / Hibrīddarbs</span>
 <div class="flex items-center"><span>pirms 5 dienām</span></div>
</a>
"""

VISIDARBI_HTML = """
<div class="item"><div class="title"><h3><a class="long-title" href="/en/job-ad/it-support-systems-administrator/6b083d19880d5">IT Support &amp; Systems Administrator</a></h3></div>
<div class="details"><ul><li class="location"><span>Riga</span></li><li class="added"><span>3 days ago</span></li>
<li class="salary"><span>1600 - 2000 <small>(gross)</small></span></li><li class="company"><span>VLAVI Resurss SIA</span></li>
<li class="duedate"><span>Deadline <b>26.12</b></span></li></ul></div></div>
"""

SS_HTML = """
<table><tr id="tr_123"><td></td><td></td><td class="msg2"><div class="d1"><a class="am" href="/msg/en/work/are-required/programmer/abc.html">Programmētājs</a></div><div class="ads_region">Riga, Centre</div></td><td><b>Example SIA</b></td><td>Workingdays</td></tr></table>
"""


class TestJobParsers(unittest.TestCase):
    def test_cv_lv_card(self):
        rows = job_boards.parse_cv_lv(CV_HTML)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["id"], "123")
        self.assertEqual(row["title"], "Python Developer")
        self.assertEqual(row["company"], "Example SIA")
        self.assertEqual(row["location"], "Rīga")
        self.assertEqual(row["work_mode"], "Hybrid")
        self.assertEqual((row["salary_min"], row["salary_max"]), (3000.0, 4500.0))
        self.assertEqual(row["deadline"], "31.12.2026")
        self.assertTrue(row["url"].startswith("https://www.cv.lv/vacancy/123"))

    def test_cvmarket_card(self):
        rows = job_boards.parse_cvmarket(CVMARKET_HTML)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["title"], "QA Specialist")
        self.assertEqual(row["source"], "cvmarket.lv")
        self.assertEqual(row["work_mode"], "Hibrīddarbs")
        self.assertEqual((row["salary_min"], row["salary_max"]), (1640.0, 1840.0))

    def test_visidarbi_card(self):
        rows = job_boards.parse_visidarbi(VISIDARBI_HTML)
        self.assertEqual(len(rows), 1)
        self.assertTrue(job_boards.looks_it_related(rows[0]))
        self.assertEqual(rows[0]["company"], "VLAVI Resurss SIA")
        self.assertEqual(rows[0]["deadline"], "26.12")

    def test_ss_com_row(self):
        rows = job_boards.parse_ss_com(SS_HTML)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "abc")
        self.assertEqual(rows[0]["company"], "Example SIA")
        self.assertEqual(rows[0]["location"], "Riga, Centre")




class TestJobFetchAndState(unittest.TestCase):
    def test_fetch_retries_429_then_succeeds(self):
        import requests
        first = mock.Mock(status_code=429, headers={"Retry-After": "0"}, text="")
        first.raise_for_status.side_effect = requests.HTTPError("429", response=first)
        second = mock.Mock(status_code=200, headers={}, text="ok")
        second.raise_for_status.return_value = None
        with mock.patch.object(job_boards.requests, "get", side_effect=[first, second]) as get,              mock.patch.object(job_boards.time, "sleep", return_value=None):
            self.assertEqual(job_boards._fetch("https://www.cv.lv/x"), "ok")
        self.assertEqual(get.call_count, 2)

    def test_paged_stops_on_short_page_and_dedupes(self):
        pages = iter(["A", "B"])
        with mock.patch.object(job_boards, "_fetch", side_effect=lambda url: next(pages)),              mock.patch.object(job_boards, "parse_cv_lv", side_effect=[
                 [{"source": "cv.lv", "id": "1", "url": "u"}],
                 [{"source": "cv.lv", "id": "1", "url": "u"}]]):
            rows = job_boards._paged(lambda p: f"u{p}", job_boards.parse_cv_lv)
        self.assertEqual(len(rows), 1)

    def test_paged_stops_on_repeated_page(self):
        full = [{"source": "cv.lv", "id": str(i), "url": f"u{i}"} for i in range(25)]
        calls = []
        def fake_fetch(url):
            calls.append(url)
            return "page"
        with mock.patch.object(job_boards, "_fetch", side_effect=fake_fetch),              mock.patch.object(job_boards, "parse_cv_lv", return_value=full),              mock.patch.object(job_boards.time, "sleep", return_value=None):
            rows = job_boards._paged(lambda p: f"u{p}", job_boards.parse_cv_lv)
        self.assertEqual(len(rows), 25)
        self.assertEqual(len(calls), 2, "page 2 is all duplicates -> stop")

    def test_paged_caps_at_max_pages(self):
        full = [{"source": "cv.lv", "id": "x", "url": "u"}]
        n = [0]
        def parser(_html):
            n[0] += 1
            return [{"source": "cv.lv", "id": f"p{n[0]}-{i}", "url": f"u{n[0]}-{i}"}
                    for i in range(25)]
        with mock.patch.object(job_boards, "_fetch", return_value="page"),              mock.patch.object(job_boards.time, "sleep", return_value=None):
            rows = job_boards._paged(lambda p: f"u{p}", parser)
        self.assertEqual(len(rows), 25 * config.JOB_MAX_PAGES)

    def test_ss_com_malformed_rows_are_skipped(self):
        html = "<table><tr id='tr_bad'><td>no link</td></tr>" + SS_HTML + "</table>"
        rows = job_boards.parse_ss_com(html)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["company"], "Example SIA")

    def test_load_state_recovers_corrupt_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "jobs_seen.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write("{not json")
            with mock.patch.object(config, "JOBS_STATE_JSON", path):
                state = jobs.load_state()
        self.assertEqual(state, {"version": 1, "jobs": {}})

    def test_it_relevance_positive_and_negative(self):
        self.assertTrue(job_boards.looks_it_related({"title": "Backend Engineer"}))
        self.assertTrue(job_boards.looks_it_related({"title": "Sistēmu administrators"}))
        self.assertFalse(job_boards.looks_it_related({"title": "Sales manager"}))

class TestJobEnrichment(unittest.TestCase):
    def test_facets_salary_and_dates(self):
        row = jobs.enrich_job({
            "title": "Senior Python Developer remote",
            "location": "rīga", "salary_min": 20, "salary_max": 30,
            "salary_text": "20-30 EUR/hour", "published": "today",
            "deadline": "atlikušas 5 dienas"}, "2026-11-29")
        self.assertEqual(row["location_norm"], "Riga")
        self.assertEqual(row["work_mode_norm"], "Remote")
        self.assertEqual(row["seniority"], "Senior")
        self.assertIn("Python", row["tech"])
        self.assertEqual(row["salary_month_max"], 4800)
        self.assertEqual(row["published_age_days"], 0)
        self.assertEqual(row["deadline_days"], 5)
        self.assertEqual(row["language"], "English")

    def test_employment_language_and_tech_matrix(self):
        row = jobs.enrich_job({"title": "QA test automation internship"}, "2026-11-29")
        self.assertEqual(row["employment_type"], "Internship")
        self.assertEqual(row["seniority"], "Intern")
        self.assertIn("QA", row["tech"])
        lat = jobs.enrich_job({"title": "Sistēmu administrators pilnu slodzi"}, "2026-11-29")
        self.assertEqual(lat["language"], "Latvian")
        self.assertEqual(lat["employment_type"], "Full-time")

    def test_hour_day_month_salary_normalisation(self):
        hourly = jobs.enrich_job({"salary_min": 10, "salary_max": 10,
                                  "salary_text": "10 EUR/hour"}, "2026-11-29")
        daily = jobs.enrich_job({"salary_min": 100, "salary_max": 100,
                                 "salary_text": "100 EUR/day"}, "2026-11-29")
        monthly = jobs.enrich_job({"salary_min": 2000, "salary_max": 2000,
                                   "salary_text": "2000 EUR/month"}, "2026-11-29")
        self.assertEqual(hourly["salary_month_min"], 1600)
        self.assertEqual(daily["salary_month_min"], 2100)
        self.assertEqual(monthly["salary_month_min"], 2000)

class TestJobPipeline(unittest.TestCase):
    def test_dedupe_merges_cross_source_repost(self):
        a = {"source": "cv.lv", "id": "1", "title": "Python Developer",
             "company": "Example SIA", "location": "Rīga", "url": "https://www.cv.lv/x"}
        b = {"source": "visidarbi.lv", "id": "2", "title": "Python Developer",
             "company": "Example SIA", "location": "Rīga", "url": "https://www.visidarbi.lv/x"}
        out, merged = jobs.dedupe_jobs([a, b])
        self.assertEqual((len(out), merged), (1, 1))
        self.assertEqual(out[0]["other_sources"][0]["source"], "visidarbi.lv")

    def test_badges_new_then_changed_then_stable(self):
        state = {"version": 1, "jobs": {}}
        row = {"source": "cv.lv", "id": "1", "title": "Python Developer",
               "company": "Example SIA", "location": "Rīga", "url": "https://www.cv.lv/x",
               "canonical_key": "python-dev"}
        jobs.annotate_badges([row], state, "2026-11-29")
        self.assertEqual(row["badge"], "NEW")
        row = dict(row, badge="", salary_text="4000")
        jobs.annotate_badges([row], state, "2026-11-30")
        self.assertEqual(row["badge"], "CHANGED")
        row = dict(row, badge="")
        jobs.annotate_badges([row], state, "2026-12-01")
        self.assertEqual(row["badge"], "")

    def test_digest_has_sortable_headers_search_and_safe_links(self):
        row = {"source": "cv.lv", "id": "1", "title": "Python <Developer>",
               "company": "Example SIA", "location": "Rīga", "work_mode": "Hybrid",
               "salary_min": 3000, "salary_max": 4500, "salary_text": "3000 - 4500",
               "published": "today", "deadline": "soon", "url": "https://evil.example/x"}
        html = jobs.build_html([row], "2026-11-29")
        self.assertIn("sortTable('jobs-table',0)", html)
        self.assertIn("id='job-q'", html)
        self.assertIn("Python &lt;Developer&gt;", html)
        self.assertNotIn("evil.example", html)
        self.assertIn("<tr class='job-row'", html)

    def test_yearly_salary_normalised_to_monthly(self):
        row = jobs.normalise_salary({"salary_min": 16000, "salary_max": 19000,
                                     "salary_text": "16000 - 19000 €/gadā bruto"})
        self.assertEqual(row["salary_period"], "year")
        self.assertEqual(row["salary_month_min"], 1333)
        self.assertEqual(row["salary_month_max"], 1583)

    def test_ss_title_split_from_body_and_language_tag(self):
        html = ("<table><tr id='tr_1'><td></td><td></td><td class='msg2'><div class='d1'>"
                "<a class='am' href='/msg/en/work/are-required/programmer/abc.html'>"
                "1С programmētājs / Программист 1С \r\n\r\nAicinām darbā</a></div>"
                "<div class='ads_region'>Riga</div></td><td><b>X SIA</b></td>"
                "<td>Workingdays 9-17</td></tr>"
                "<tr id='tr_2'><td></td><td></td><td class='msg2'><div class='d1'>"
                "<a class='am' href='/msg/en/work/are-required/programmer/def.html'>"
                "[Lv] Sveiki teksts</a></div></td><td></td><td></td></tr></table>")
        rows = job_boards.parse_ss_com(html)
        self.assertEqual(rows[0]["title"], "1С programmētājs / Программист 1С")
        self.assertIn("Aicinām darbā", rows[0]["snippet"])
        self.assertIn("Schedule: Workingdays 9-17", rows[0]["snippet"])
        self.assertEqual(rows[0].get("work_mode"), "")
        self.assertEqual(rows[1]["title"], "Sveiki teksts")
        self.assertEqual(rows[1]["language_hint"], "lv")

    def test_schedule_text_is_not_a_work_mode(self):
        row = jobs.enrich_job({"title": "Programmētājs", "work_mode": "",
                               "snippet": "Schedule: Workingdays 9-17"}, "2026-11-29")
        self.assertEqual(row["work_mode_norm"], "")

    def test_company_key_merges_punctuation_and_legal_variants(self):
        a = {"title": "Dev", "company": "Ubiquiti (Latvia) SIA", "location": "Riga"}
        b = {"title": "Dev", "company": "Ubiquiti (Latvia), SIA", "location": "Rīga"}
        self.assertEqual(jobs.canonical_key(a), jobs.canonical_key(b))
        c = dict(b, company="Redwire Defense Tech Riga")
        d = dict(b, company="Redwire Defense Tech Riga, SIA")
        self.assertEqual(jobs.canonical_key(c), jobs.canonical_key(d))

    def test_majority_script_language_detection(self):
        mixed = {"title": "1С programmētājs / Программист 1С",
                 "snippet": "Aicinām darbā 1C programmētāju. Pienākumi: uzturēt sistēmas"}
        self.assertEqual(jobs.detect_language(mixed), "Latvian")
        ru = {"title": "Требуется программист", "snippet": "работа в офисе полный день"}
        self.assertEqual(jobs.detect_language(ru), "Russian")

    def test_error_banner_surfaces_source_failures(self):
        html = jobs.build_html([], "2026-11-29",
                               errors={"cv.lv": "boom", "ss.com": "timeout"})
        self.assertIn("Some job sources failed", html)
        self.assertIn("cv.lv: boom", html)
        self.assertIn("ss.com: timeout", html)

    def test_summary_sections_render(self):
        rows = [jobs.enrich_job({
            "canonical_key": "k", "source": "cv.lv", "id": "1",
            "title": "Python Developer", "company": "Alpha SIA", "location": "Rīga",
            "url": "https://www.cv.lv/x", "badge": "NEW", "first_seen": "2026-11-29",
            "deadline": "atlikušas 2 dienas"}, "2026-11-29")]
        html = jobs.build_html(rows, "2026-11-29")
        for needle in ("New today", "Closing soon", "Top employers",
                       "Source coverage", "job-company-filter", "Alpha SIA"):
            self.assertIn(needle, html)
        self.assertIn('digest-summary', html)

    def test_xss_strings_escaped_everywhere(self):
        evil = "<script>alert(1)</script>"
        row = jobs.enrich_job({
            "canonical_key": "k", "source": "cv.lv", "id": "1",
            "title": evil, "company": evil, "location": evil,
            "url": "https://www.cv.lv/x", "snippet": evil,
            "published": evil, "deadline": evil, "work_mode": evil},
            "2026-11-29")
        html = jobs.build_html([row], "2026-11-29")
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_site_copies_jobs_tab_and_archive_listing(self):
        with tempfile.TemporaryDirectory() as tmp:
            digests = os.path.join(tmp, "digests")
            docs = os.path.join(tmp, "docs")
            archive = os.path.join(docs, "archive")
            os.makedirs(digests)
            os.makedirs(archive)
            with open(os.path.join(digests, "digest_2026-11-29.html"), "w", encoding="utf-8") as f:
                f.write("<html><body>flat</body></html>")
            with open(os.path.join(digests, "cars_2026-11-29.html"), "w", encoding="utf-8") as f:
                f.write("<html><body>car</body></html>")
            with open(os.path.join(digests, "jobs_2026-11-29.html"), "w", encoding="utf-8") as f:
                f.write("<html><body>jobs</body></html>")
            with mock.patch.object(config, "DIGEST_DIR", digests), \
                 mock.patch.object(website, "DOCS_DIR", docs), \
                 mock.patch.object(website, "ARCHIVE_DIR", archive), \
                 mock.patch.object(website.car_market, "build_page", return_value="<html><body>market</body></html>"):
                website.build(today="2026-11-29")
            self.assertTrue(os.path.exists(os.path.join(docs, "jobs.html")))
            self.assertTrue(os.path.exists(os.path.join(archive, "jobs_2026-11-29.html")))
            with open(os.path.join(docs, "archive.html"), encoding="utf-8") as f:
                text = f.read()
            self.assertIn("IT job digests (1 total)", text)
            self.assertIn("jobs_2026-11-29.html", text)
            with open(os.path.join(docs, "jobs.html"), encoding="utf-8") as f:
                self.assertIn("IT jobs", f.read())


    def test_jobs_daynav_uses_job_archive(self):
        """Regression: job archive nav must not reuse car dates/paths."""
        with tempfile.TemporaryDirectory() as tmp:
            digest_dir = os.path.join(tmp, "digests")
            docs = os.path.join(tmp, "docs")
            arch = os.path.join(docs, "archive")
            os.makedirs(digest_dir)
            os.makedirs(arch)
            for day in ("2026-11-28", "2026-11-29"):
                with open(os.path.join(digest_dir, f"jobs_{day}.html"), "w",
                          encoding="utf-8") as f:
                    f.write("<html><body>jobs</body></html>")
            with open(os.path.join(digest_dir, "digest_2026-11-29.html"), "w",
                      encoding="utf-8") as f:
                f.write("<html><body><p>1 new/changed, 0 still active</p></body></html>")
            with mock.patch.object(config, "DIGEST_DIR", digest_dir),                  mock.patch.object(website, "DOCS_DIR", docs),                  mock.patch.object(website, "ARCHIVE_DIR", arch):
                website.build(today="2026-11-29")
            with open(os.path.join(docs, "jobs.html"), encoding="utf-8") as f:
                live = f.read()
            with open(os.path.join(arch, "jobs_2026-11-28.html"), encoding="utf-8") as f:
                old = f.read()
            self.assertIn("archive/jobs_2026-11-28.html", live)
            self.assertIn("jobs_2026-11-29.html", old)
            self.assertNotIn("cars_2026", live)


if __name__ == "__main__":
    unittest.main()


class TestJobDigestQuality(unittest.TestCase):
    def test_dedupe_normalisation_matrix(self):
        variants = [
            {"source": "cv.lv", "id": str(i), "title": t, "company": c,
             "location": loc, "url": f"https://www.cv.lv/{i}"}
            for i, (t, c, loc) in enumerate([
                ("Python Developer", "Example SIA", "Rīga"),
                ("python developer", "example sia", "riga"),
                ("Python  Developer", "Example  SIA", "Riga"),
                ("Python Developer", "Example SIA", "Rīga, Latvia"),
            ])]
        out, merged = jobs.dedupe_jobs(variants)
        self.assertEqual(len(out), 1, f"expected all variants to merge: {len(out)}")
        self.assertEqual(merged, 3)

    def test_dedupe_distinct_jobs_not_merged(self):
        rows = [
            {"source": "cv.lv", "id": "1", "title": "Python Developer",
             "company": "Alpha SIA", "location": "Rīga", "url": "https://www.cv.lv/1"},
            {"source": "cv.lv", "id": "2", "title": "Java Developer",
             "company": "Alpha SIA", "location": "Rīga", "url": "https://www.cv.lv/2"}]
        out, merged = jobs.dedupe_jobs(rows)
        self.assertEqual((len(out), merged), (2, 0))

    def test_digest_size_regression_guard(self):
        rows = []
        for i in range(300):
            rows.append(jobs.enrich_job({
                "canonical_key": f"k{i}", "source": "cv.lv", "id": str(i),
                "title": f"Senior Python Developer number {i}",
                "company": f"Company {i} SIA", "location": "Rīga",
                "url": f"https://www.cv.lv/v/{i}", "salary_min": 3000 + i,
                "salary_max": 4000 + i, "salary_text": "3000 - 4000",
                "published": "today", "deadline": "atlikušas 5 dienas",
                "badge": "NEW", "first_seen": "2026-11-29",
                "snippet": "x" * 300}, "2026-11-29"))
        html = jobs.build_html(rows, "2026-11-29")
        per_row = (len(html) - 30000) / len(rows)
        print(f"[guard] 300-row digest: {len(html)/1024:.0f} KiB, {per_row:.0f} B/row")
        # Thresholds reflect worst-case rows (240-char snippet in details):
        # ~1.0-1.2 kB/row is the designed cost of the interactive markup.
        # A regression that duplicates row text (like the removed data-search
        # attribute, +350 B/row) or re-inlines the snippet would blow past these.
        self.assertLess(len(html), 450 * 1024, "300-row digest should stay under 450 KiB")
        self.assertLess(per_row, 1350, "per-row markup grew beyond 1350 B")

    def test_jobs_archive_build_idempotent_bytes(self):
        row = jobs.enrich_job({
            "canonical_key": "k", "source": "cv.lv", "id": "1",
            "title": "Python Developer", "company": "Alpha", "location": "Rīga",
            "url": "https://www.cv.lv/x", "badge": "", "first_seen": "2026-11-29"},
            "2026-11-29")
        html = jobs.build_html([row], "2026-11-29")
        import config as cfg
        with tempfile.TemporaryDirectory() as tmp:
            dig = os.path.join(tmp, "digests"); os.makedirs(dig)
            docs = os.path.join(tmp, "docs"); arch = os.path.join(docs, "archive")
            os.makedirs(arch)
            with open(os.path.join(dig, "digest_2026-11-29.html"), "w", encoding="utf-8") as f:
                f.write("<html><body>flat</body></html>")
            with open(os.path.join(dig, "jobs_2026-11-29.html"), "w", encoding="utf-8") as f:
                f.write(html)
            def build_once():
                with mock.patch.object(cfg, "DIGEST_DIR", dig),                      mock.patch.object(website, "DOCS_DIR", docs),                      mock.patch.object(website, "ARCHIVE_DIR", arch):
                    website.build("2026-11-29")
            build_once()
            first = {}
            for root, _, files in os.walk(docs):
                for fn in files:
                    fp = os.path.join(root, fn)
                    first[os.path.relpath(fp, docs)] = open(fp, "rb").read()
            build_once()
            for rel, data in first.items():
                fp = os.path.join(docs, rel)
                self.assertEqual(open(fp, "rb").read(), data, f"{rel} changed on rebuild")

