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
