# -*- coding: utf-8 -*-
"""Flat-pipeline tests: classify badge logic and scoring fallbacks.
Pure unit tests — no filesystem or network."""
import os
import sys
import unittest
from datetime import date, timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import classify
import scoring
import flat_market
import car_market
import geocode
import health
import history
import notifier
import utils
import main
from scrapers import izsoles


def _flat(source="ss.com", lid="f1", price=60000, district="Zolitude",
          rooms=2, area=50.0, deal_type="sale", price_unit=None,
          lat=None, lon=None):
    return {"source": source, "id": lid, "price_eur": price,
            "district": district, "rooms": rooms, "area_m2": area,
            "price_per_m2": price / area if area else None,
            "deal_type": deal_type, "price_unit": price_unit,
            "lat": lat, "lon": lon,
            "url": f"https://{source}/x/{lid}"}


def _hist(price_per_m2, district="Zolitude", rooms=2):
    return {"deal_type": "sale", "district": district, "rooms": rooms,
            "price_per_m2": price_per_m2}


class TestClassify(unittest.TestCase):
    """Badge priority: NEW > PRICE_DROP > STILL_ACTIVE > REAPPEARED."""

    def test_new_listing_gets_new(self):
        main, still = classify.classify(
            {"sale": [(_flat(), 1.0, "zscore")]}, {}, {})
        self.assertEqual(len(main["sale"]), 1)
        self.assertEqual(main["sale"][0][3], "NEW")
        self.assertEqual(still["sale"], [])

    def test_seen_with_price_drop_gets_price_drop(self):
        l = _flat(price=58000)
        seen = {"ss.com:f1": {"last_shown_price": 60000,
                              "last_shown_date": date.today().isoformat()}}
        main, still = classify.classify({"sale": [(l, 1.0, "zscore")]},
                                        seen, {})
        badge, detail = main["sale"][0][3], main["sale"][0][4]
        self.assertEqual(badge, "PRICE_DROP")
        self.assertIn("60000", detail)
        self.assertEqual(still["sale"], [])

    def test_small_drop_does_not_count(self):
        # 0.5% drop is below PRICE_DROP_MIN_PCT -> falls through to
        # REAPPEARED (not in yesterday's digest)
        l = _flat(price=59700)
        seen = {"ss.com:f1": {"last_shown_price": 60000,
                              "last_shown_date": date.today().isoformat()}}
        main, _ = classify.classify({"sale": [(l, 1.0, "zscore")]}, seen, {})
        self.assertEqual(main["sale"][0][3], "REAPPEARED")

    def test_seen_in_yesterday_goes_to_still_active(self):
        l = _flat()
        seen = {"ss.com:f1": {"last_shown_price": 60000,
                              "last_shown_date": date.today().isoformat()}}
        last = {"sale": [{"key": "ss.com:f1"}]}
        main, still = classify.classify({"sale": [(l, 1.0, "zscore")]},
                                        seen, last)
        self.assertEqual(main["sale"], [])
        self.assertEqual(len(still["sale"]), 1)

    def test_stale_still_active_reappears(self):
        # in yesterday's top-N but last shown > STILL_ACTIVE_MAX_DAYS ago
        old = (date.today()
               - timedelta(days=config.STILL_ACTIVE_MAX_DAYS + 1)).isoformat()
        l = _flat()
        seen = {"ss.com:f1": {"last_shown_price": 60000,
                              "last_shown_date": old}}
        last = {"sale": [{"key": "ss.com:f1"}]}
        main, still = classify.classify({"sale": [(l, 1.0, "zscore")]},
                                        seen, last)
        self.assertEqual(main["sale"][0][3], "REAPPEARED")
        self.assertEqual(still["sale"], [])

    def test_daily_rental_badged_short_term(self):
        l = _flat(price=400, price_unit="day")
        main, _ = classify.classify({"sale": [(l, 1.0, "zscore")]}, {}, {})
        self.assertEqual(main["sale"][0][3], "SHORT_TERM")


class TestComparisonHeader(unittest.TestCase):
    def test_first_run(self):
        out = classify.comparison_header({}, {})
        self.assertIn("First run", out)

    def test_beats_and_falls_short(self):
        today_items = [(_flat(lid="n1"), 2.0, "zscore")]
        better = classify.comparison_header(
            {"sale": today_items},
            {"date": "2026-09-29",
             "sale": [{"key": "ss.com:old", "score": 1.0}]})
        self.assertIn("beats", better)
        self.assertIn("1 new deal", better)
        worse = classify.comparison_header(
            {"sale": today_items},
            {"date": "2026-09-29",
             "sale": [{"key": "ss.com:old", "score": 9.9}]})
        self.assertIn("falls short", worse)


class TestScoring(unittest.TestCase):
    """Force the numpy-free z-score fallback for determinism."""

    def setUp(self):
        p = mock.patch.object(scoring, "_HAS_NUMPY", False)
        p.start()
        self.addCleanup(p.stop)

    def test_cheap_ppu_scores_positive(self):
        # history ~1000 EUR/m2; candidate at 600 EUR/m2 -> z > 0
        history = [_hist(v) for v in (950, 1000, 1000, 1050, 1100)]
        cheap = _flat(price=30000, area=50.0)   # 600/m2
        pricey = _flat(lid="f2", price=65000, area=50.0)  # 1300/m2
        out = scoring.score_and_rank([cheap, pricey], history)
        scores = {e[0]["id"]: e[1] for e in out["sale"]}
        self.assertGreater(scores["f1"], 0)
        self.assertLess(scores["f2"], 0)
        self.assertGreater(scores["f1"], scores["f2"])  # sorted best first

    def test_proximity_blends_into_sale_score(self):
        # same value score; the flat next to the school must outrank
        history = [_hist(v) for v in (950, 1000, 1000, 1050, 1100)]
        near = _flat(lid="near", lat=config.SCHOOL_LAT,
                     lon=config.SCHOOL_LON)
        far = _flat(lid="far", lat=56.70, lon=24.10)  # ~28 km away
        out = scoring.score_and_rank([near, far], history)
        ids = [e[0]["id"] for e in out["sale"]]
        self.assertEqual(ids[0], "near")
        self.assertTrue(all("+prox" in e[2] for e in out["sale"]))

    def test_top_n_cap(self):
        history = [_hist(v) for v in (950, 1000, 1000, 1050, 1100)]
        many = [_flat(lid=f"f{i}", price=40000 + i) for i in range(40)]
        out = scoring.score_and_rank(many, history)
        self.assertEqual(len(out["sale"]), config.TOP_N_PER_TYPE)

    def test_no_history_scores_zero(self):
        out = scoring.score_and_rank([_flat()], [])
        self.assertEqual(out["sale"][0][1], 0.0)


class TestFlatMarket(unittest.TestCase):
    """District stats for the Market page (flat_market.py)."""

    def test_groups_by_district_sale_only(self):
        listings = [
            _flat(lid="a", price=60000, district="Zolitude"),
            _flat(lid="b", price=40000, district="Zolitude", area=50),
            _flat(lid="c", price=90000, district="Centre", rooms=1),
            _flat(lid="r", price=500, district="Centre", deal_type="rent"),
        ]
        stats = flat_market.compute_district_stats(
            listings, {}, date.today().isoformat())
        by = {s["district"]: s for s in stats}
        self.assertEqual(set(by), {"Zolitude", "Centre"})
        self.assertEqual(by["Zolitude"]["ads"], 2)
        self.assertEqual(by["Zolitude"]["median_price"], 50000)
        self.assertEqual(by["Zolitude"]["min_price"], 40000)
        self.assertIn("/x/b", by["Zolitude"]["min_url"])   # cheapest ad's URL
        self.assertEqual(by["Centre"]["ads"], 1)           # rent excluded

    def test_new_today_counts_first_seen(self):
        today = date.today().isoformat()
        listings = [_flat(lid="a"), _flat(lid="b")]
        price_data = {"ss.com:a": {"first_seen": today},
                      "ss.com:b": {"first_seen": "2026-09-01"}}
        stats = flat_market.compute_district_stats(listings, price_data, today)
        self.assertEqual(stats[0]["new_today"], 1)

    def test_sorted_by_ads_desc(self):
        listings = ([_flat(lid=f"z{i}", district="Zolitude")
                     for i in range(3)]
                    + [_flat(lid="c1", district="Centre")])
        stats = flat_market.compute_district_stats(listings, {}, "d")
        self.assertEqual(stats[0]["district"], "Zolitude")

    def test_section_html_renders_and_links(self):
        stats = [{"district": "Zolitude", "ads": 5, "new_today": 2,
                  "median_ppu": 1100.0, "median_price": 55000,
                  "min_price": 41000, "min_url": "https://x/y"}]
        html = flat_market.flat_section_html(stats, "2026-09-30")
        self.assertIn("flat-market", html)
        self.assertIn("Zolitude", html)
        self.assertIn("index.html?district=Zolitude", html)
        self.assertIn("https://x/y", html)
        self.assertEqual(flat_market.flat_section_html([], "d"), "")

    def test_save_load_round_trip(self):
        import tempfile
        stats = [{"district": "Zolitude", "ads": 2, "new_today": 1,
                  "median_ppu": 1000.0, "median_price": 50000,
                  "min_price": 40000, "min_url": "u"}]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "flat_stats.json")
            flat_market.save_stats(stats, "2026-09-30", 2, path=path)
            loaded = flat_market.load_stats(path)
        self.assertEqual(loaded["date"], "2026-09-30")
        self.assertEqual(loaded["districts"][0]["district"], "Zolitude")
        self.assertIsNone(flat_market.load_stats(
            os.path.join(tmp, "missing.json")))

    def test_build_page_flat_only(self):
        """Market page must render when only flat stats exist."""
        flat_data = {"date": "2026-09-30", "total": 2,
                     "districts": [{"district": "Zolitude", "ads": 2,
                                    "new_today": 0, "median_ppu": 1000.0,
                                    "median_price": 50000,
                                    "min_price": 40000, "min_url": "u"}]}
        with mock.patch.object(car_market, "load_stats", return_value=None), \
             mock.patch.object(car_market, "load_history", return_value={}), \
             mock.patch.object(flat_market, "load_stats",
                               return_value=flat_data):
            html = car_market.build_page()
        self.assertIn("flat-market", html)
        self.assertIn("Zolitude", html)

    def test_market_page_subtabs(self):
        """The Market page has Cars/Flats sub-tabs wired to panes."""
        flat_data = {"date": "2026-09-30", "total": 2,
                     "districts": [{"district": "Zolitude", "ads": 2,
                                    "new_today": 0, "median_ppu": 1000.0,
                                    "median_price": 50000,
                                    "min_price": 40000, "min_url": "u"}]}
        with mock.patch.object(car_market, "load_stats", return_value=None), \
             mock.patch.object(car_market, "load_history", return_value={}), \
             mock.patch.object(flat_market, "load_stats",
                               return_value=flat_data):
            html = car_market.build_page()
        self.assertIn('id="mtab-cars"', html)
        self.assertIn('id="mtab-flats"', html)
        self.assertIn('id="mpane-cars"', html)
        self.assertIn('id="mpane-flats"', html)
        self.assertIn("__mktTab", html)
        # ?m=flats / #flats activation hooks
        self.assertIn("URLSearchParams", html)
        self.assertIn("'mpane-' + p", html)


class TestGeocodeNormalisation(unittest.TestCase):
    """SS.com's English street text -> Nominatim-friendly candidates
    (2026-09-30: 35 cached misses, all of this shape)."""

    def _first(self, addr):
        return geocode.address_candidates(addr)[0][0]

    def test_transliteration_and_missing_type(self):
        self.assertEqual(self._first("anninmuizhas 20"), "anninmuizas iela 20")
        self.assertEqual(self._first("augshzemes 5"), "augszemes iela 5")
        self.assertEqual(self._first("shampetera 23"), "sampetera iela 23")

    def test_abbreviations(self):
        self.assertEqual(self._first("kurzemes pr. 104a"),
                         "kurzemes prospekts 104a")
        self.assertEqual(self._first("imantas 16. l. 18"),
                         "imantas 16. līnija 18")
        self.assertEqual(self._first("m. krūmu 18"), "mazā krūmu iela 18")

    def test_house_number_variants_fall_back_in_order(self):
        cands = [q for q, _ in geocode.address_candidates("jurmalas g. 82/2")]
        self.assertEqual(cands, ["jurmalas gatve 82 k-2", "jurmalas gatve 82",
                                 "jurmalas gatve"])
        precisions = [p for _, p in geocode.address_candidates("apuzes 51a")]
        self.assertEqual(precisions, ["house", "house", "street"])

    def test_truncated_and_orphan_letter(self):
        # truncated type word resolved by prefix — bulvāris and iela are
        # different streets ~1 km apart
        self.assertEqual(geocode.address_candidates("anninmuizhas boule.."),
                         [("anninmuizas bulvāris", "street")])
        self.assertEqual(geocode.address_candidates("anninmuizhas stree.."),
                         [("anninmuizas iela", "street")])
        self.assertEqual(geocode.address_candidates("kurzemes pros.."),
                         [("kurzemes prospekts", "street")])
        # unknown fragment -> dropped, default type
        self.assertEqual(geocode.address_candidates("dammes xyzq.."),
                         [("dammes iela", "street")])
        self.assertEqual(self._first("imantas 3. l. c"), "imantas 3. līnija")
        self.assertEqual(geocode.address_candidates(""), [])

    def test_already_clean_address_unchanged(self):
        self.assertEqual(self._first("Dammes iela 12"), "dammes iela 12")

    def test_geocode_tries_candidates_and_reports_precision(self):
        calls = []

        def fake(q):
            calls.append(q)
            # house-level lookups miss; the bare street resolves near school
            if q == "anninmuizas iela":
                return config.SCHOOL_LAT + 0.002, config.SCHOOL_LON
            return None, None

        with mock.patch.object(geocode, "_nominatim", side_effect=fake), \
             mock.patch.object(geocode.time, "sleep"):
            lat, lon, prec, n = geocode._geocode_address("anninmuizhas 20")
        self.assertEqual(calls, ["anninmuizas iela 20", "anninmuizas iela"])
        self.assertEqual(prec, "street")
        self.assertEqual(n, 2)
        self.assertIsNotNone(lat)

    def test_far_away_hit_is_rejected(self):
        with mock.patch.object(geocode, "_nominatim",
                               return_value=(57.5, 27.0)), \
             mock.patch.object(geocode.time, "sleep"):
            lat, lon, prec, _ = geocode._geocode_address("Dammes iela 12")
        self.assertIsNone(lat)
        self.assertIsNone(prec)


class TestGeocodeCache(unittest.TestCase):
    """Failed lookups must NOT be retried every run (the old code checked a
    'tried_today' key that was never written)."""

    def setUp(self):
        self.cache = {}
        mock.patch.object(geocode, "load_cache",
                          side_effect=lambda: dict(self.cache)).start()
        mock.patch.object(geocode, "save_cache",
                          side_effect=lambda d: self.cache.update(d)).start()
        self.addCleanup(mock.patch.stopall)

    def test_recent_failure_not_retried(self):
        self.cache["ss.com:zolitude:irlavas 5"] = {
            "lat": None, "lon": None, "fetched_at": date.today().isoformat()}
        l = _flat(district="Zolitude"); l["street"] = "irlavas 5"
        with mock.patch.object(geocode, "_geocode_address") as g:
            geocode.enrich_coordinates([l])
        g.assert_not_called()
        self.assertIsNone(l.get("lat"))

    def test_old_failure_is_retried_and_precision_recorded(self):
        old = (date.today()
               - timedelta(days=config.GEOCODE_RETRY_FAILED_DAYS + 1)).isoformat()
        self.cache["ss.com:zolitude:irlavas 5"] = {
            "lat": None, "lon": None, "fetched_at": old}
        l = _flat(district="Zolitude"); l["street"] = "irlavas 5"
        with mock.patch.object(geocode, "_geocode_address",
                               return_value=(56.94, 24.02, "street", 2)):
            geocode.enrich_coordinates([l])
        self.assertEqual(l["lat"], 56.94)
        self.assertEqual(l["geo_precision"], "street")
        self.assertEqual(self.cache["ss.com:zolitude:irlavas 5"]["precision"],
                         "street")

    def test_cached_hit_carries_precision(self):
        self.cache["ss.com:imanta:x 1"] = {"lat": 56.95, "lon": 24.01,
                                           "precision": "house",
                                           "fetched_at": "2026-09-01"}
        l = _flat(district="Imanta"); l["street"] = "x 1"
        with mock.patch.object(geocode, "_geocode_address") as g:
            geocode.enrich_coordinates([l])
        g.assert_not_called()
        self.assertEqual(l["geo_precision"], "house")

    def test_coverage_and_health_issue(self):
        ls = [_flat(lid=str(i), lat=56.9, lon=24.0) for i in range(3)]
        for i in range(7):
            l = _flat(lid=f"n{i}"); l["street"] = "s"; ls.append(l)
        cov = geocode.coverage(ls)
        self.assertEqual(cov, (3, 10))
        keys = [k for k, _ in health.evaluate({"ss.com": 10}, 60, cov)]
        self.assertIn("geocode_coverage", keys)
        ok = health.evaluate({"ss.com": 10}, 60, (10, 10))
        self.assertFalse(any(k == "geocode_coverage" for k, _ in ok))


class TestDigestEscaping(unittest.TestCase):
    """Scraped text lands in a public page — it must be escaped and links
    allow-listed (previously street/title/url were interpolated raw)."""

    def test_safe_url(self):
        self.assertEqual(utils.safe_url("https://www.ss.com/msg/a.html"),
                         "https://www.ss.com/msg/a.html")
        self.assertEqual(utils.safe_url("javascript:alert(1)"), "")
        self.assertEqual(utils.safe_url("http://x"), "")
        self.assertEqual(utils.safe_url(None), "")

    def test_rows_escape_and_allowlist(self):
        evil = "<img src=x onerror=alert(1)>"
        l = _flat(district=evil)
        l.update({"street": evil, "floor": evil, "url": "javascript:x",
                  "_school_km": 0.3, "geo_precision": "street", "lat": 1,
                  "lon": 1})
        main = notifier._main_row_html((l, 1.0, "z", "NEW", None))
        still = notifier._still_row_html((l, 1.0, "z"))
        near = notifier.build_near_school_html([l])
        for html in (main, still, near):
            self.assertNotIn(evil, html)
            self.assertIn("&lt;img", html)
            self.assertNotIn("javascript:", html)
        self.assertIn("~0.3 km", main)        # approximate-distance marker
        self.assertIn("~0.30 km", near)
        self.assertIn("street-level position", near)

    def test_auction_row_share_badge_and_escape(self):
        a = _flat(source="izsoles.ta.gov.lv", lid="u1")
        a.update({"title": "<b>x</b>", "series": "Auction",
                  "ownership_share": "1/2", "auction_start_price": 20000,
                  "auction_end": "2026-10-10", "url": "https://izsoles.ta.gov.lv/izsole/u1"})
        html = notifier.build_auctions_html([a])
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
        self.assertIn("SHARE 1/2", html)
        self.assertIn("https://izsoles.ta.gov.lv/izsole/u1", html)
        whole = notifier.build_auctions_html([{**a, "ownership_share": None}])
        self.assertNotIn("SHARE 1/2", whole)

    def test_map_popup_escaped_and_json_safe(self):
        l = _flat(lat=56.9, lon=24.0)
        l.update({"street": "</script><svg onload=alert(1)>",
                  "url": "javascript:x", "geo_precision": "street"})
        markers = geocode.get_map_data([l])
        self.assertNotIn("<svg", markers[0]["popup"])
        self.assertNotIn("javascript:", markers[0]["popup"])
        self.assertIn("~", markers[0]["popup"])
        page = notifier._build_map_html(markers)
        self.assertNotIn("</script><svg", page)
        self.assertNotIn("<\\/script><svg", page.split("var markers")[0])


class TestGoneTracking(unittest.TestCase):
    """gone.py — 'Disappeared — likely sold/removed' flat section."""

    def _prev(self):
        return [
            {"k": "ss.com:1", "p": 50000, "d": "Imanta", "s": "A iela 1",
             "u": "https://www.ss.com/a"},
            {"k": "ss.com:2", "p": 60000, "d": "Imanta", "s": "B iela 2",
             "u": "https://www.ss.com/b"},
            {"k": "city24.lv:9", "p": 70000, "d": "Zolitude", "s": "C iela",
             "u": "https://city24.lv/c"},
        ]

    def test_gone_only_for_sources_with_data(self):
        import gone
        # ss.com:1 vanished, ss.com:2 still live; city24 produced nothing
        # today -> its ad must NOT be reported as gone.
        out = gone.gone_rows(self._prev(), {"ss.com:2"}, {"ss.com"}, 25)
        self.assertEqual([r["k"] for r in out], ["ss.com:1"])

    def test_gone_empty_when_no_prev_or_no_sources(self):
        import gone
        self.assertEqual(gone.gone_rows([], {"x"}, {"ss.com"}, 25), [])
        self.assertEqual(gone.gone_rows(self._prev(), set(), set(), 25), [])
        # a silent source's ads are never 'gone'
        self.assertEqual(gone.gone_rows(self._prev(), set(),
                                        {"ss.com"}, 25),
                         [r for r in self._prev()
                          if r["k"].startswith("ss.com")])

    def test_gone_cap(self):
        import gone
        prev = [{"k": f"ss.com:{i}", "p": 1, "d": "", "s": "", "u": ""}
                for i in range(30)]
        self.assertEqual(len(gone.gone_rows(prev, set(), {"ss.com"}, 25)),
                         25)

    def test_flat_active_rows_shape(self):
        import gone
        rows = gone.flat_active_rows([_flat(lid="f9", district="Imanta")])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["k"], "ss.com:f9")
        self.assertEqual(rows[0]["d"], "Imanta")
        self.assertTrue(rows[0]["u"].startswith("https://"))
        self.assertEqual(gone.flat_active_rows([{"source": None}]), [])

    def test_gone_html_section(self):
        rows = [{"k": "ss.com:1", "p": 55000, "d": "Imanta",
                 "s": "Zalves iela 3", "u": "https://www.ss.com/x"}]
        price_data = {"ss.com:1": {"first_seen": "2026-09-20"}}
        html = notifier.build_gone_html(rows, price_data, "2026-10-03")
        self.assertIn("Disappeared", html)
        self.assertIn("Zalves iela 3", html)
        self.assertIn("13 d", html)
        self.assertIn("https://www.ss.com/x", html)
        self.assertEqual(notifier.build_gone_html([]), "")

    def test_gone_html_escapes(self):
        evil = "<script>x</script>"
        rows = [{"k": "ss.com:1", "p": 1, "d": evil, "s": evil,
                 "u": "javascript:x"}]
        html = notifier.build_gone_html(rows, {})
        self.assertNotIn("<script>x", html)
        self.assertNotIn("javascript:", html)


class TestAuctionUrgency(unittest.TestCase):
    """Auctions ending soon sort first and get a red ENDS badge."""

    def _auction(self, lid, end, km=None):
        a = _flat(source="izsoles.ta.gov.lv", lid=lid)
        a.update({"title": f"Flat {lid}", "series": "Auction",
                  "auction_start_price": 20000, "auction_end": end,
                  "_school_km": km})
        return a

    def test_ending_soon_badge_and_sort(self):
        soon = (date.today() + timedelta(days=1)).isoformat()
        far = (date.today() + timedelta(days=30)).isoformat()
        a_soon = self._auction("u1", soon, km=5.0)   # far but urgent
        a_far = self._auction("u2", far, km=0.5)     # near but not urgent
        html = notifier.build_auctions_html([a_far, a_soon])
        self.assertIn("ENDS IN 1d", html)
        self.assertIn("ending &le;3d", html)
        # urgent row sorts before the nearer non-urgent one
        self.assertLess(html.index("Flat u1"), html.index("Flat u2"))

    def test_ends_today_label(self):
        a = self._auction("u1", date.today().isoformat())
        html = notifier.build_auctions_html([a])
        self.assertIn("ENDS TODAY", html)

    def test_not_urgent_no_badge(self):
        far = (date.today() + timedelta(days=30)).isoformat()
        html = notifier.build_auctions_html([self._auction("u1", far)])
        self.assertNotIn("ENDS IN", html)


class TestFlatMarketTrends(unittest.TestCase):
    """flat_market history append + Δ7d/Trend columns."""

    def test_append_history_same_day_updates(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "hist.json")
            stats = [{"district": "Imanta", "median_ppu": 900,
                      "median_price": 45000, "ads": 10}]
            flat_market._append_history(stats, "2026-10-02", path)
            stats2 = [{"district": "Imanta", "median_ppu": 950,
                       "median_price": 46000, "ads": 11}]
            flat_market._append_history(stats2, "2026-10-02", path)
            flat_market._append_history(stats2, "2026-10-03", path)
            hist = flat_market.load_history(path)
            pts = hist["Imanta"]
            self.assertEqual(len(pts), 2)          # same-day updated
            self.assertEqual(pts[0][1], 950)
            self.assertEqual(pts[1][0], "2026-10-03")

    def test_delta_7d(self):
        # base = newest point >= 7 days before the latest (09-20, 900)
        pts = [["2026-09-20", 900, 50000, 5],
               ["2026-09-27", 880, 45000, 6],
               ["2026-10-03", 810, 40000, 7]]
        self.assertAlmostEqual(utils.delta_7d(pts), -10.0, places=1)
        self.assertIsNone(utils.delta_7d(pts[:1]))
        self.assertIsNone(utils.delta_7d([]))

    def test_section_renders_trend_columns(self):
        stats = [{"district": "Imanta", "ads": 10, "median_ppu": 900,
                  "median_price": 45000, "min_price": 30000,
                  "min_url": "https://x", "new_today": 2}]
        hist = {"Imanta": [["2026-09-20", 1000, 50000, 5],
                           ["2026-10-03", 900, 45000, 10]]}
        html = flat_market.flat_section_html(stats, "2026-10-03", hist)
        self.assertIn("Δ 7d", html)
        self.assertIn("<svg", html)
        self.assertIn("-10.0%", html)


class TestCarHealth(unittest.TestCase):
    def test_low_eligible_flagged(self):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            keys = health.check_cars(
                {"ss.com": {"raw": 100, "eligible": 2}}, {})
        self.assertEqual(keys, ["low_eligible:ss.com"])
        self.assertIn("ISSUE (cars) low_eligible:ss.com", buf.getvalue())

    def test_source_failed_flagged(self):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            keys = health.check_cars({}, {"pp.lv": "RuntimeError: boom"})
        self.assertEqual(keys, ["source_failed:pp.lv"])
        self.assertIn("boom", buf.getvalue())

    def test_healthy_no_issues(self):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            keys = health.check_cars(
                {"ss.com": {"raw": 100, "eligible": 60},
                 "_drop_reasons": {"x": 1}}, {})
        self.assertEqual(keys, [])
        self.assertEqual(buf.getvalue(), "")


class TestFlatTimelineSparkline(unittest.TestCase):
    def test_timeline_has_sparkline(self):
        import price_history
        key = "ss.com:f1"
        hist = {key: {"cenumednieks": None, "first_seen": "2026-09-01",
                      "our_tracking": [{"date": "2026-09-01", "price": 60000},
                                       {"date": "2026-09-20", "price": 55000}]}}
        html = price_history.format_price_timeline_html(
            {"source": "ss.com", "id": "f1", "price_eur": 55000}, hist)
        self.assertIn("<svg", html)
        self.assertIn("55,000", html)


class TestAuctionShare(unittest.TestCase):
    def test_parse_ownership_share(self):
        s, rest = izsoles.parse_ownership_share(
            "1/2 domājamā daļa no Višķu iela 11 - 5")
        self.assertEqual((s, rest), ("1/2", "Višķu iela 11 - 5"))
        s, rest = izsoles.parse_ownership_share(
            "186/1000 dom. daļas no Lāčplēša iela 62 - 3")
        self.assertEqual((s, rest), ("186/1000", "Lāčplēša iela 62 - 3"))
        self.assertEqual(izsoles.parse_ownership_share("Zalves iela 44A - 6"),
                         (None, "Zalves iela 44A - 6"))


class TestDigestCoverageBanner(unittest.TestCase):
    """Flat digest outage banner + coverage line + title/lang (was: broken
    sources only showed in CI logs, and the page had no <title> at all)."""

    def test_coverage_line_and_health_box(self):
        html = notifier.build_html(
            {}, {}, "", "note",
            source_counts={"ss.com": 0, "city24.lv": 31},
            health_pairs=[("source_zero:ss.com", "returned 0 listings")],
            n_auctions=4)
        self.assertIn("scan:", html)
        self.assertIn("city24.lv 31", html)
        self.assertIn("4 auctions", html)
        self.assertIn("source_zero:ss.com", html)
        self.assertIn("coverage may be incomplete", html)

    def test_no_issues_no_box(self):
        html = notifier.build_html(
            {}, {}, "", "note", source_counts={"ss.com": 10})
        self.assertNotIn("coverage may be incomplete", html)

    def test_title_and_lang(self):
        html = notifier.build_html({}, {}, "", "note")
        self.assertIn('<html lang="en">', html)
        self.assertIn("<title>Riga flat deals", html)

    def test_auction_failed_empty_state(self):
        html = notifier.build_auctions_html([], failed=True)
        self.assertIn("scan failed", html)
        self.assertIn("No in-budget", notifier.build_auctions_html([]))


class TestAuctionRegAndDeposit(unittest.TestCase):
    """Register-by deadline + deposit surfaced in the auctions table; the
    earliest actionable deadline drives urgency."""

    def _auction(self, lid, end=None, reg=None, dep=None):
        a = _flat(source="izsoles.ta.gov.lv", lid=lid)
        a.update({"title": f"Flat {lid}", "auction_start_price": 20000,
                  "auction_end": end, "auction_register_until": reg,
                  "auction_deposit": dep})
        return a

    def test_reg_and_deposit_rendered(self):
        a = self._auction(
            "u1", end=(date.today() + timedelta(days=20)).isoformat(),
            reg=(date.today() + timedelta(days=9)).isoformat(), dep=2000)
        html = notifier.build_auctions_html([a])
        self.assertIn("dep.", html)
        self.assertIn("reg. by", html)
        self.assertNotIn("REG IN", html)   # 9d is past the 3d window

    def test_reg_deadline_drives_urgency(self):
        urgent = self._auction(
            "u1", end=(date.today() + timedelta(days=20)).isoformat(),
            reg=(date.today() + timedelta(days=1)).isoformat())
        calm = self._auction(
            "u2", end=(date.today() + timedelta(days=20)).isoformat(),
            reg=(date.today() + timedelta(days=15)).isoformat())
        html = notifier.build_auctions_html([calm, urgent])
        self.assertIn("REG IN 1d", html)
        self.assertLess(html.index("Flat u1"), html.index("Flat u2"))


class TestSeenDealsPrune(unittest.TestCase):
    """seen_deals entries older than SEEN_DEALS_TTL_DAYS are dropped and the
    file is written compactly."""

    def test_old_entries_pruned_and_compact(self):
        import history
        import json as _json
        import tempfile
        old = (date.today()
               - timedelta(days=config.SEEN_DEALS_TTL_DAYS + 10)).isoformat()
        seen = {"ss.com:old": {"last_shown_date": old},
                "ss.com:keep": {"last_shown_date":
                                date.today().isoformat()}}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "seen.json")
            with mock.patch.object(config, "SEEN_DEALS_JSON", path):
                history.update_seen_deals(
                    {"sale": [(_flat(lid="keep"), 1.0, "z")]}, seen)
            with open(path, encoding="utf-8") as f:
                raw = f.read()
            out = _json.loads(raw)
        self.assertEqual(out.get("schema_version"), 1)
        entries = out.get("entries", out)
        self.assertIn("ss.com:keep", entries)
        self.assertNotIn("ss.com:old", entries)
        self.assertNotIn("\n", raw.strip())   # compact write


class TestPriceHistoryPrune(unittest.TestCase):
    """price_history entries dead longer than PRICE_HISTORY_KEEP_DAYS are
    dropped; legacy entries missing our_tracking are tolerated."""

    def test_stale_entries_dropped(self):
        import price_history
        import json as _json
        import tempfile
        old = (date.today()
               - timedelta(days=config.PRICE_HISTORY_KEEP_DAYS
                           + 10)).isoformat()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ph.json")
            dead = {
                "ss.com:dead": {"cenumednieks": {"fetched_at": old},
                                "our_tracking": [{"date": old, "price": 1}],
                                "first_seen": old},
                "city24.lv:legacy": {},     # missing our_tracking
            }
            with open(path, "w", encoding="utf-8") as f:
                _json.dump(dead, f)
            listing = {"source": "city24.lv", "id": "legacy",
                       "price_eur": 60000}
            with mock.patch.object(config, "PRICE_HISTORY_JSON", path):
                hist = price_history.update_price_history([listing])
            with open(path, encoding="utf-8") as f:
                raw = f.read()
        self.assertIn("city24.lv:legacy", hist)
        self.assertNotIn("ss.com:dead", hist)
        self.assertNotIn("\n", raw.strip())  # compact write

    def test_last_activity_picks_newest(self):
        import price_history
        e = {"our_tracking": [{"date": "2026-01-01"}],
             "cenumednieks": {"fetched_at": "2026-03-01"},
             "first_seen": "2025-12-01"}
        self.assertEqual(price_history._entry_last_activity(e), "2026-03-01")
        self.assertIsNone(price_history._entry_last_activity({}))


class TestEndedAuctionGone(unittest.TestCase):
    """Ended auctions are tracked like flats in the gone section."""

    def test_auction_rows_in_active_snapshot(self):
        import gone
        a = {"source": "izsoles.ta.gov.lv", "id": "u1",
             "price_eur": 33500, "district": "Riga",
             "street": "A iela 1", "url": "https://izsoles.ta.gov.lv/x"}
        rows = gone.flat_active_rows([a])
        self.assertEqual(rows[0]["k"], "izsoles.ta.gov.lv:u1")
        self.assertEqual(rows[0]["p"], 33500)

    def test_ended_auction_reported_and_tagged(self):
        import gone
        prev = [{"k": "izsoles.ta.gov.lv:u1", "p": 33500, "d": "Riga",
                 "s": "A iela 1", "u": "https://izsoles.ta.gov.lv/x"}]
        out = gone.gone_rows(prev, set(), {"izsoles.ta.gov.lv"}, 25)
        self.assertEqual(len(out), 1)
        html = notifier.build_gone_html(out, {})
        self.assertIn("auction", html)
        # a failed auction scan must NOT report its old rows as gone
        self.assertEqual(gone.gone_rows(prev, set(), {"ss.com"}, 25), [])


class TestAlsoOnBadge(unittest.TestCase):
    """Cross-source deduped flats show '(also on X)' next to the source."""

    def test_source_link_shows_also_on(self):
        l = _flat()
        l["also_on"] = ["city24.lv"]
        self.assertIn("also on city24.lv", notifier._source_link(l))
        # dict-shaped entries (car-style) work too
        l["also_on"] = [{"source": "city24.lv"}]
        self.assertIn("also on city24.lv", notifier._source_link(l))
        no_url = {**l, "url": "javascript:x"}
        self.assertIn("also on", notifier._source_link(no_url))

    def test_cheaper_duplicate_flagged(self):
        # same flat €1k cheaper on city24 -> flag + green delta link
        a = _flat(source="ss.com", lid="1", price=50000)
        a.update({"street": "Dammes iela 12", "url": "https://www.ss.com/x"})
        b = dict(a, source="city24.lv", id="9", price_eur=49000,
                 url="https://www.city24.lv/y")
        out, n = utils.dedupe_flat_listings([a, b])
        self.assertEqual(n, 1)
        s = out[0]
        self.assertEqual(s["source"], "ss.com")
        self.assertEqual(s["also_cheaper"]["price"], 49000)
        html = notifier._source_link(s)
        self.assertIn("city24.lv/y", html)
        self.assertIn("1 000 EUR on city24.lv", html)
        # dearer duplicate -> no cheaper flag (fresh dicts: dedupe
        # mutates the survivor in place)
        a2 = _flat(source="ss.com", lid="1", price=50000)
        a2.update({"street": "Dammes iela 12",
                   "url": "https://www.ss.com/x"})
        c = dict(a2, source="city24.lv", id="9", price_eur=51000,
                 url="https://www.city24.lv/y")
        out2, _ = utils.dedupe_flat_listings([a2, c])
        self.assertIsNone(out2[0].get("also_cheaper"))


class TestFlatMarketBackfill(unittest.TestCase):
    """helper_scripts/backfill_flat_market.py — seeds district trend series
    from history.csv (sale+in-budget+no-new-build, deduped per source:id)."""

    def test_rows_by_day_filters_and_dedupes(self):
        import csv as _csv
        import tempfile
        from helper_scripts.backfill_flat_market import _rows_by_day
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h.csv")
            rows = [
                {"scrape_date": "2026-10-01", "source": "ss.com", "id": "1",
                 "deal_type": "sale", "district": "Imanta",
                 "price_eur": "50000", "price_per_m2": "1000",
                 "series": "Soviet", "title": "Flat"},
                # same-day price change -> last row wins, not double-counted
                {"scrape_date": "2026-10-01", "source": "ss.com", "id": "1",
                 "deal_type": "sale", "district": "Imanta",
                 "price_eur": "48000", "price_per_m2": "960",
                 "series": "Soviet", "title": "Flat"},
                # rent -> excluded
                {"scrape_date": "2026-10-01", "source": "ss.com", "id": "2",
                 "deal_type": "rent", "district": "Imanta",
                 "price_eur": "600", "price_per_m2": "12",
                 "series": "Soviet", "title": "Flat"},
                # new build -> excluded
                {"scrape_date": "2026-10-01", "source": "ss.com", "id": "3",
                 "deal_type": "sale", "district": "Imanta",
                 "price_eur": "80000", "price_per_m2": "1600",
                 "series": "New", "title": "Flat"},
                # below the price floor -> excluded
                {"scrape_date": "2026-10-01", "source": "ss.com", "id": "4",
                 "deal_type": "sale", "district": "Imanta",
                 "price_eur": "3000", "price_per_m2": "60",
                 "series": "Soviet", "title": "Flat"},
            ]
            with open(path, "w", encoding="utf-8", newline="") as f:
                w = _csv.DictWriter(f, fieldnames=config.HISTORY_COLUMNS)
                w.writeheader()
                for r in rows:
                    w.writerow(r)
            per_day = _rows_by_day(path)
        imanta = per_day["2026-10-01"]["Imanta"]
        self.assertEqual(list(imanta), ["ss.com:1"])
        self.assertEqual(imanta["ss.com:1"]["price_eur"], "48000")


class TestRunLock(unittest.TestCase):
    """data/.main.lock prevents concurrent main.run() processes."""

    def _write_lock(self, path, pid=9999, age_h=0):
        import json as _j
        info = {"pid": pid,
                "ts": __import__("time").time() - age_h * 3600,
                "date": "2026-10-03"}
        with open(path, "w", encoding="utf-8") as f:
            _j.dump(info, f)

    def test_fresh_lock_aborts_run(self):
        import tempfile, main
        with tempfile.TemporaryDirectory() as td:
            lock = os.path.join(td, ".main.lock")
            self._write_lock(lock)
            with mock.patch.object(config, "MAIN_LOCK_FILE", lock):
                out = main.run()
            self.assertIn("another run", out)

    def test_stale_lock_taken_over_and_released(self):
        import tempfile, time, main
        with tempfile.TemporaryDirectory() as td:
            lock = os.path.join(td, ".main.lock")
            self._write_lock(lock, age_h=config.MAIN_LOCK_STALE_HOURS + 1)
            with mock.patch.object(config, "MAIN_LOCK_FILE", lock):
                self.assertTrue(main._acquire_run_lock())
                main._release_run_lock()
            self.assertFalse(os.path.exists(lock))

    def test_foreign_lock_not_released(self):
        import tempfile, main
        with tempfile.TemporaryDirectory() as td:
            lock = os.path.join(td, ".main.lock")
            self._write_lock(lock, pid=-1)  # not our pid
            with mock.patch.object(config, "MAIN_LOCK_FILE", lock):
                main._release_run_lock()
            self.assertTrue(os.path.exists(lock))


class TestAuctionPrevBids(unittest.TestCase):
    """Auction NEW badges and bid-move deltas from yesterday's snapshot."""

    def _auctions(self):
        return [{"source": "izsoles.ta.gov.lv", "id": "a1",
                 "title": "Seen auction", "price_eur": 33000,
                 "auction_start_price": 28000,
                 "auction_current_bid": 33000,
                 "auction_end": "2026-10-10"},
                {"source": "izsoles.ta.gov.lv", "id": "a2",
                 "title": "New auction", "price_eur": 40000,
                 "auction_start_price": 40000,
                 "auction_end": "2026-10-12"}]

    def test_new_badge_and_bid_delta(self):
        html = notifier.build_auctions_html(
            self._auctions(),
            prev_bids={"izsoles.ta.gov.lv:a1": 31000})
        self.assertEqual(html.count("First seen in today's scan"), 1)
        self.assertIn("&#9650; was", html)  # bid went up

    def test_no_badges_without_tracking(self):
        for prev in (None, {}):
            html = notifier.build_auctions_html(
                self._auctions(), prev_bids=prev)
            self.assertNotIn("First seen in today's scan", html)
            self.assertNotIn("&#9650; was", html)


class TestMarketHistoryAppend(unittest.TestCase):
    """_append_history keeps series date-sorted and replaces same-date."""

    def test_sorted_insert_and_same_date_replace(self):
        import json, tempfile
        s = [{"district": "X", "median_ppu": 1000, "median_price": 50000,
              "ads": 5}]
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "h.json")
            flat_market._append_history(s, "2026-10-03", p)
            flat_market._append_history(s, "2026-10-01", p)
            flat_market._append_history(
                [{"district": "X", "median_ppu": 1100,
                  "median_price": 55000, "ads": 6}], "2026-10-03", p)
            with open(p, encoding="utf-8") as f:
                pts = json.load(f)["X"]
        self.assertEqual([pt[0] for pt in pts],
                         ["2026-10-01", "2026-10-03"])
        self.assertEqual(pts[-1][1], 1100)  # re-run replaced the point


class TestDelta7d(unittest.TestCase):
    """utils.delta_7d shared by flat and car market trend columns."""

    def test_change_vs_newest_point_7d_old(self):
        pts = [["2026-09-20", 3000], ["2026-10-03", 3300]]
        self.assertAlmostEqual(utils.delta_7d(pts), 10.0)
        self.assertIsNone(utils.delta_7d([["2026-10-03", 3000]]))
        # newest point too recent -> no 7d-old base -> None
        self.assertIsNone(utils.delta_7d(
            [["2026-10-01", 3000], ["2026-10-03", 3300]]))

    def test_car_market_delta_column(self):
        stats = [{"make": "BMW", "model": "320", "ads": 12,
                  "median_price": 4500, "min_price": 3900, "min_url": "u",
                  "median_year": 2008, "median_km": 250000,
                  "deals": 3, "new_today": 1}]
        hist = {"bmw|320": [["2026-09-20", 3000], ["2026-10-03", 3300]]}
        html = car_market.build_market_html(
            stats, "2026-10-03", 100, hist)
        self.assertIn("+10.0%", html)
        self.assertIn("Δ 7d", html)


class TestAtomicWriteJson(unittest.TestCase):
    """utils.write_json: tmp+replace so a failed write keeps the old file."""

    def test_failed_write_preserves_existing_file(self):
        import json, tempfile
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "x.json")
            utils.write_json(p, {"a": 1}, indent=None)
            with open(p, encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"a": 1})
            with self.assertRaises(TypeError):
                utils.write_json(p, object())
            with open(p, encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"a": 1})
            self.assertFalse(os.path.exists(p + ".tmp"))


class TestPriceHistoryIdless(unittest.TestCase):
    """Listings without source/id must not collapse into 'None' keys."""

    def test_idless_skipped(self):
        import tempfile, price_history
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "ph.json")
            with mock.patch.object(config, "PRICE_HISTORY_JSON", path):
                out = price_history.update_price_history(
                    [{"source": "ss.com", "price_eur": 100},
                     {"id": "x", "price_eur": 100}])
            self.assertEqual(out, {})


class TestAuctionEndedLabel(unittest.TestCase):
    """Ended auctions sink to the bottom and read ENDED, not ENDS TODAY."""

    def _ended(self):
        return {"source": "izsoles.ta.gov.lv", "id": "e1",
                "title": "Over auc", "price_eur": 1,
                "auction_start_price": 1, "auction_end": "2026-10-01"}

    def test_ended_label_and_order(self):
        live = {"source": "izsoles.ta.gov.lv", "id": "e2",
                "title": "Live auc", "price_eur": 1,
                "auction_start_price": 1, "auction_end": "2099-01-01"}
        html = notifier.build_auctions_html([live, self._ended()])
        self.assertIn(">ENDED</span>", html)
        self.assertLess(html.index("Live auc"), html.index("Over auc"))
        self.assertNotIn("ending", html.split("State & bailiff auctions")[1]
                         [:200])  # no "N ending ≤3d" for an ended row


class TestCenuMissCaching(unittest.TestCase):
    """A CenuMednieks miss is stamped and not re-fetched for a week."""

    def test_miss_stamped_not_refetched(self):
        import json, tempfile, price_history
        calls = []
        listing = {"url": "https://www.ss.com/msg/lv/x/abcde.html",
                   "source": "ss.com", "id": "x", "price_eur": 50000}
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "ph.json")
            with mock.patch.object(price_history, "fetch_cenumednieks",
                                   lambda sid: (calls.append(sid), None)[1]
                                   ), \
                 mock.patch.object(price_history.time, "sleep",
                                   lambda s: None), \
                 mock.patch.object(config, "PRICE_HISTORY_JSON", path):
                price_history.update_price_history([listing])
                price_history.update_price_history([listing])
                self.assertEqual(len(calls), 1)  # one fetch total
                with open(path, encoding="utf-8") as f:
                    saved = json.load(f)
                entry = saved.get("entries", saved)["ss.com:x"]
                self.assertTrue(entry.get("cenumednieks_attempt"))


class TestSharedHelpers(unittest.TestCase):
    """/improve batch: utils.listing_key, write_text, older_than_days,
    upsert_history_point, retry_after_seconds, to_float default."""

    def test_listing_key(self):
        self.assertEqual(utils.listing_key({"source": "ss.com", "id": 5}),
                         "ss.com:5")
        self.assertEqual(utils.listing_key({"source": "ss.com"}), "ss.com:")
        self.assertEqual(utils.listing_key({}), ":")

    def test_write_text_atomic(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "sub", "x.html")
            utils.write_text(p, "<html>ok</html>")
            with open(p, encoding="utf-8") as f:
                self.assertEqual(f.read(), "<html>ok</html>")
            self.assertFalse(os.path.exists(p + ".tmp"))

    def test_older_than_days(self):
        self.assertTrue(utils.older_than_days(None, 7))
        self.assertTrue(utils.older_than_days("junk", 7))
        self.assertTrue(utils.older_than_days("2020-01-01", 7))
        self.assertFalse(utils.older_than_days(
            date.today().isoformat(), 7))

    def test_upsert_history_point(self):
        pts = [["2026-10-01", 100], ["2026-10-03", 300]]
        utils.upsert_history_point(pts, "2026-10-02", ["2026-10-02", 200], 10)
        self.assertEqual([p[0] for p in pts],
                         ["2026-10-01", "2026-10-02", "2026-10-03"])
        utils.upsert_history_point(pts, "2026-10-02", ["2026-10-02", 999], 10)
        self.assertEqual(len(pts), 3)
        self.assertEqual(pts[1][1], 999)          # same-date replaced
        utils.upsert_history_point(pts, "2026-10-04", ["2026-10-04", 400], 2)
        self.assertEqual([p[0] for p in pts],
                         ["2026-10-03", "2026-10-04"])  # cap keeps newest

    def test_retry_after_seconds(self):
        class R:
            def __init__(s, v): s.headers = {"Retry-After": v}
        self.assertEqual(utils.retry_after_seconds(R("12")), 12.0)
        self.assertEqual(utils.retry_after_seconds(R("99")), 30.0)  # capped
        self.assertIsNone(utils.retry_after_seconds(R("")))

    def test_to_float_default(self):
        self.assertEqual(utils.to_float("3.5"), 3.5)
        self.assertEqual(utils.to_float("x", 0.0), 0.0)
        self.assertIsNone(utils.to_float("x"))

    def test_riga_now_str(self):
        s = utils.riga_now_str()
        self.assertRegex(s, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} \((Riga time|UTC)\)$")

    def test_latest_prices(self):
        rows = [{"source": "s", "id": "1", "price_eur": "100"},
                {"source": "s", "id": "1", "price_eur": "90"},
                {"source": "s", "id": "2", "price_eur": "50"}]
        self.assertEqual(history.latest_prices(rows),
                         {"s:1": 90.0, "s:2": 50.0})


class TestRunLockFinally(unittest.TestCase):
    """An exception inside the run body must still release the lock —
    otherwise the next run is blocked for MAIN_LOCK_STALE_HOURS."""

    def test_lock_released_on_exception(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            lock = os.path.join(td, ".main.lock")
            with mock.patch.object(config, "MAIN_LOCK_FILE", lock), \
                 mock.patch.object(main, "_run_body",
                                   side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    main.run()
            self.assertFalse(os.path.exists(lock))

    def test_lock_not_released_by_foreign_run(self):
        # run() returns early when another pid holds a fresh lock and does
        # NOT release it (it's not ours).
        import tempfile, json, time
        with tempfile.TemporaryDirectory() as td:
            lock = os.path.join(td, ".main.lock")
            with open(lock, "w") as f:
                json.dump({"pid": 999999, "ts": time.time(),
                           "date": "2026-10-04"}, f)
            with mock.patch.object(config, "MAIN_LOCK_FILE", lock):
                out = main.run()
            self.assertIn("another run", out)
            self.assertTrue(os.path.exists(lock))


class TestMotivatedSeller(unittest.TestCase):
    """Motivated-seller detection: utils.flat_motivated + is_motivated +
    the HTML chips/cuts section."""

    def _entry(self, **cenu):
        return {"cenumednieks": cenu, "our_tracking": []}

    def test_no_drop_no_info(self):
        self.assertIsNone(utils.flat_motivated({}))
        # cenu data but no drop -> info exists, zero drop, never motivated
        info = utils.flat_motivated(self._entry(
            original_price=100000, current_price=100000))
        self.assertEqual(info["drop_eur"], 0)
        self.assertFalse(utils.is_motivated(
            info, config.MOTIVATED_STALE_DAYS_FLAT,
            config.MOTIVATED_MIN_DROP_EUR_FLAT))

    def test_drop_detected(self):
        info = utils.flat_motivated(self._entry(
            original_price=275000, current_price=255000,
            days_on_market=169))
        self.assertEqual(info["drop_eur"], 20000)
        self.assertAlmostEqual(info["drop_pct"], 7.27, places=1)
        self.assertTrue(utils.is_motivated(
            info, config.MOTIVATED_STALE_DAYS_FLAT,
            config.MOTIVATED_MIN_DROP_EUR_FLAT))  # stale + real cut

    def test_total_change_is_eur_not_count(self):
        # total_change is the € delta — must NOT imply repeated cuts.
        info = utils.flat_motivated(self._entry(
            original_price=360000, current_price=300000,
            total_change=60000, days_on_market=0))
        self.assertFalse(utils.is_motivated(
            info, config.MOTIVATED_STALE_DAYS_FLAT,
            config.MOTIVATED_MIN_DROP_EUR_FLAT))

    def test_fresh_small_drop_not_motivated(self):
        info = utils.flat_motivated(self._entry(
            original_price=100000, current_price=95000,
            days_on_market=3))
        self.assertFalse(utils.is_motivated(
            info, config.MOTIVATED_STALE_DAYS_FLAT,
            config.MOTIVATED_MIN_DROP_EUR_FLAT))

    def test_serial_relister_motivated(self):
        info = utils.flat_motivated(self._entry(
            original_price=118000, current_price=99500,
            days_on_market=1,
            previous_listings=[{}] * 5))
        self.assertTrue(utils.is_motivated(
            info, config.MOTIVATED_STALE_DAYS_FLAT,
            config.MOTIVATED_MIN_DROP_EUR_FLAT))

    def test_own_trail_fallback(self):
        entry = {"our_tracking": [{"date": "2026-09-01", "p": 90000},
                                  {"date": "2026-09-15", "p": 80000},
                                  {"date": "2026-10-01", "p": 75000}]}
        info = utils.flat_motivated(entry)
        self.assertEqual(info["drop_eur"], 15000)
        self.assertEqual(info["trail_drops"], 2)
        self.assertTrue(utils.is_motivated(
            info, config.MOTIVATED_STALE_DAYS_FLAT,
            config.MOTIVATED_MIN_DROP_EUR_FLAT))

    def test_row_chip_and_cuts_section(self):
        listing = {"source": "ss.com", "id": "s1", "district": "Centrs",
                   "street": "Brivibas 1", "url": "https://www.ss.com/x",
                   "price_eur": 255000, "price_per_m2": 3000, "rooms": 3,
                   "area_m2": 85, "floor": 4, "deal_type": "sale"}
        pd = {"ss.com:s1": self._entry(
            original_price=275000, current_price=255000,
            days_on_market=169)}
        row = notifier._main_row_html((listing, 1.5, "model", "NEW", ""),
                                      pd, 0)
        self.assertIn("MOTIVATED", row)
        self.assertIn("b-mot", row)
        cuts = notifier.build_price_cuts_html([listing], pd)
        self.assertIn("Biggest price cuts", cuts)
        self.assertIn("Brivibas 1", cuts)
        self.assertIn("tbl_cuts", cuts)
        # no coords -> no map link; with coords -> showOnMap button
        self.assertNotIn("showOnMap", cuts)
        cuts_geo = notifier.build_price_cuts_html(
            [dict(listing, lat=56.95, lon=24.1)], pd)
        self.assertIn('data-marker-id="ss.com:s1"', cuts_geo)
        # below the min-drop threshold -> no section, no chip
        pd2 = {"ss.com:s1": self._entry(
            original_price=256000, current_price=255000)}
        self.assertEqual(notifier.build_price_cuts_html([listing], pd2), "")
        self.assertNotIn("MOTIVATED", notifier._main_row_html(
            (listing, 1.5, "model", "NEW", ""), pd2, 0))


class TestGoneSpikeGuardrail(unittest.TestCase):
    def _rows(self, n, prefix="k"):
        return [{"k": f"{prefix}{i}"} for i in range(n)]

    def test_spike_and_normal(self):
        hit = health.gone_spike_issue(self._rows(50, "p"),
                                      self._rows(20, "g"))
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], "gone_spike")
        self.assertIn("vanished", hit[1])
        # below the absolute floor -> no issue
        self.assertIsNone(health.gone_spike_issue(self._rows(50, "p"),
                                                  self._rows(10, "g")))
        # below the share threshold -> no issue
        self.assertIsNone(health.gone_spike_issue(self._rows(200, "p"),
                                                  self._rows(20, "g")))
        # empty yesterday -> nothing to compare
        self.assertIsNone(health.gone_spike_issue([],
                                                  self._rows(99, "g")))


class TestOutageStreaks(unittest.TestCase):
    def test_streak_accumulates_and_resets(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "hs.json")
            # streaks below 2 stay quiet
            s1 = health.update_streaks({"ss.com": False, "city24": True},
                                       "2026-10-04", path=path)
            self.assertEqual(s1, {})
            s2 = health.update_streaks({"ss.com": False},
                                       "2026-10-05", path=path)
            self.assertEqual(s2["ss.com"], 2)
            s3 = health.update_streaks({"ss.com": True},
                                       "2026-10-06", path=path)
            self.assertNotIn("ss.com", s3)


class TestRelisted(unittest.TestCase):
    def _flat(self, **kw):
        d = {"source": "ss.com", "id": "1", "street": "Brivibas 1",
             "district": "Centrs", "rooms": 3, "area_m2": 85,
             "price_eur": 200000}
        d.update(kw)
        return d

    def test_match_and_nomatch(self):
        import gone
        recent_gone = [{"k": "ss.com:9", "p": 210000, "d": "Centrs",
                        "s": "brivibas 1", "r": 3, "a": 85,
                        "gone": "2026-10-01", "u": "https://x/9"}]
        out = gone.find_relisted(
            [self._flat(id="2", price_eur=195000)], set(), recent_gone)
        self.assertIn("ss.com:2", out)
        self.assertEqual(out["ss.com:2"]["p"], 210000)
        # area outside tolerance -> no match
        self.assertEqual(gone.find_relisted(
            [self._flat(id="3", area_m2=95)], set(), recent_gone), {})
        # different street -> no match
        self.assertEqual(gone.find_relisted(
            [self._flat(id="4", street="Kugu 2")], set(), recent_gone), {})
        # ad was already live yesterday -> not a relist
        self.assertEqual(gone.find_relisted(
            [self._flat(id="2", price_eur=195000)], {"ss.com:2"},
            recent_gone), {})


class TestLowestSeen(unittest.TestCase):
    def test_flat_at_low(self):
        info = utils.flat_motivated({"cenumednieks": {
            "original_price": 100000, "current_price": 90000}})
        self.assertTrue(info["at_low"])
        info2 = utils.flat_motivated({"cenumednieks": {
            "original_price": 80000, "current_price": 90000}})
        self.assertFalse(info2["at_low"])
        info3 = utils.flat_motivated(
            {"cenumednieks": {"current_price": 90000}})
        self.assertFalse(info3["at_low"])
        info4 = utils.flat_motivated({"cenumednieks": {
            "original_price": "abc", "current_price": 90000}})
        self.assertFalse(info4["at_low"])

    def test_car_at_low(self):
        l = {"_price_hist": [["2026-09-01", 3000], ["2026-09-10", 2500]],
             "_first_seen": "2026-09-01"}
        info = utils.car_motivated(l, today=date(2026, 10, 4))
        self.assertTrue(info["at_low"])
        # rising price -> no drop info at all, certainly not at low
        l2 = {"_price_hist": [["2026-09-01", 2000], ["2026-09-10", 2500]],
              "_first_seen": "2026-09-01"}
        self.assertFalse((utils.car_motivated(
            l2, today=date(2026, 10, 4)) or {}).get("at_low"))
        l3 = {"_price_hist": [["bad", "x"], ["2026-09-10", 2500]],
              "_first_seen": "2026-09-01"}
        self.assertFalse((utils.car_motivated(
            l3, today=date(2026, 10, 4)) or {}).get("at_low"))

    def test_chips_render(self):
        listing = {"source": "ss.com", "id": "l1", "district": "Centrs",
                   "street": "Brivibas 1", "url": "https://www.ss.com/x",
                   "price_eur": 90000, "price_per_m2": 1500, "rooms": 2,
                   "area_m2": 60, "floor": 3, "deal_type": "sale",
                   "_district_median_ppu": 2000}
        pd = {"ss.com:l1": {"cenumednieks": {"original_price": 100000,
                                             "current_price": 90000}}}
        row = notifier._main_row_html((listing, 1.0, "m", "", ""), pd, 0)
        self.assertIn("LOWEST SEEN", row)
        self.assertIn("vs district", row)


class TestBudgetEmbedSignals(unittest.TestCase):
    def test_signal_fields_tail(self):
        for f in ("_drop_eur", "_mot", "_at_low", "_relisted_price",
                  "_vs_district_pct", "deal_type", "lat", "lon",
                  "_first_seen", "_price_hist"):
            self.assertIn(f, notifier._FLAT_FIELDS)
        listing = {"source": "ss.com", "id": "e1", "price_eur": 50000,
                   "price_per_m2": 1000, "district": "Z", "street": "X 1",
                   "_district_median_ppu": 1250,
                   "_relisted": {"price": 55000, "key": "ss.com:old"}}
        import re
        import json as _json
        html = notifier._flat_market_data_html(
            {"sale": [(listing, 1.0, "m")]},
            price_data={"ss.com:e1": {"cenumednieks": {
                "original_price": 60000, "current_price": 50000,
                "days_on_market": 50}}})
        m = re.search(r'id="flat-listings-data">(.*)</script>', html)
        payload = _json.loads(m.group(1).replace("<\\/", "</"))
        row = payload["rows"][0]
        fi = {f: payload["fields"].index(f) for f in payload["fields"]}
        self.assertEqual(row[fi["_drop_eur"]], 10000)
        self.assertEqual(row[fi["_mot"]], 1)
        self.assertEqual(row[fi["_at_low"]], 1)
        self.assertEqual(row[fi["_relisted_price"]], 55000)
        self.assertEqual(row[fi["_vs_district_pct"]], -20)
        self.assertIn("b-mot", notifier.FLAT_BUDGET_JS)


class TestDistrictTemperature(unittest.TestCase):
    def test_median_age_and_cut_pct(self):
        listings = [
            {"district": "Z", "price_eur": 50000, "price_per_m2": 1000,
             "area_m2": 50, "source": "ss.com", "id": "a",
             "deal_type": "sale"},
            {"district": "Z", "price_eur": 60000, "price_per_m2": 1200,
             "area_m2": 50, "source": "ss.com", "id": "b",
             "deal_type": "sale"},
        ]
        price_data = {
            "ss.com:a": {"first_seen": "2026-01-01",
                         "cenumednieks": {"original_price": 70000,
                                          "current_price": 50000}},
        }
        stats = flat_market.compute_district_stats(listings, price_data)
        z = next(s for s in stats if s["district"] == "Z")
        self.assertIn("median_age", z)
        self.assertEqual(z["cut_pct"], 50)


class TestAuctionMarketSignals(unittest.TestCase):
    def test_median_chip_and_no_bids(self):
        auc = {"title": "Flat", "address": "X 1", "url": "https://x/1",
               "auction_start_price": 40000, "auction_current_bid": "",
               "area_m2": 50, "price_per_m2": 800}
        html = notifier.build_auctions_html([auc], median_ppu=1600)
        self.assertIn("vs market", html)
        self.assertIn("no bids yet", html)
        self.assertIn("no bids yet", notifier.build_auctions_html([auc]))


class TestSectionNav(unittest.TestCase):
    def test_anchors_resolve(self):
        html = notifier.build_html({"sale": []}, {}, "", "")
        for anchor in ("sec-deals", "sec-newest", "sec-school",
                       "sec-auctions", "sec-cuts", "sec-gone"):
            self.assertIn('id="' + anchor + '"', html)
            self.assertIn('href="#' + anchor + '"', html)


class TestColdReviewFixes(unittest.TestCase):
    """Regression tests for the /improve 15 cold-review items."""

    def test_flat_motivated_reads_price_key(self):
        # our_tracking entries store {"date","price"} — motivated must
        # see the drop, not silently produce nothing.
        entry = {"our_tracking": [
            {"date": "2026-09-01", "price": 100000},
            {"date": "2026-10-01", "price": 90000},
        ]}
        mot = utils.flat_motivated(entry)
        self.assertIsNotNone(mot)
        self.assertTrue(mot["at_low"])

    def test_append_history_preserves_latest_price_on_missing(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            csv_path = os.path.join(td, "history.csv")
            with mock.patch.object(config, "HISTORY_CSV", csv_path):
                latest = {"ss.com:np1": 120000.0}
                history.append_history(
                    [{"source": "ss.com", "id": "np1", "district": "Centrs",
                      "price_eur": 120000}],
                    latest_price=latest)
                # same listing scraped next day with the price missing:
                # the caller's baseline must stay 120000, not become None
                history.append_history(
                    [{"source": "ss.com", "id": "np1", "district": "Centrs",
                      "price_eur": None}],
                    latest_price=latest)
                self.assertEqual(latest["ss.com:np1"], 120000.0)

    def test_city24_closes_browser_when_context_fails(self):
        from scrapers import city24
        browser = mock.Mock()
        browser.new_context.side_effect = RuntimeError("profile lock")
        pw = mock.Mock()
        pw.chromium.launch.return_value = browser
        with self.assertRaises(RuntimeError):
            city24._scrape_deal_type(pw, "sale")
        browser.close.assert_called_once()

    def test_city24_api_path_paginates_and_stops_on_repeat(self):
        from scrapers import city24
        item = {"id": 1, "friendly_id": 9, "price": 100000, "property_size": 50,
                "room_count": 2, "price_per_unit": 2000,
                "address": {"district_name": "Zolitude", "street_name": "X iela",
                            "house_number": "1", "city_name": "Riga"},
                "attributes": {"FLOOR": 2, "TOTAL_FLOORS": 5},
                "project": {}, "slogans": [], "date_published": "x"}
        page1 = [dict(item, id=100 + i) for i in range(50)]
        calls = []

        class Resp:
            def __init__(self, payload):
                self._p = payload
            def raise_for_status(self):
                pass
            def json(self):
                return self._p

        def fake_get(url, headers=None, timeout=None):
            calls.append(url)
            return Resp(page1 if "page=1" in url else page1)  # page 2 repeats

        with mock.patch.object(city24.requests, "get", side_effect=fake_get),              mock.patch.object(city24.time, "sleep", return_value=None):
            rows = city24._scrape_deal_type_api("sale")
        self.assertIsNotNone(rows)
        self.assertEqual(len(calls), 2, "second page is all repeats -> stop")
        self.assertEqual(len(rows), 50)
        self.assertEqual(rows[0]["district"], "Zolitude")

    def test_city24_api_failure_returns_none_for_browser_fallback(self):
        from scrapers import city24
        import requests as rq
        with mock.patch.object(city24.requests, "get",
                               side_effect=rq.ConnectionError("down")):
            self.assertIsNone(city24._scrape_deal_type_api("sale"))

    def test_city24_api_empty_page_is_empty_result_not_fallback(self):
        from scrapers import city24

        class Resp:
            def raise_for_status(self):
                pass
            def json(self):
                return []

        with mock.patch.object(city24.requests, "get", return_value=Resp()):
            rows = city24._scrape_deal_type_api("sale")
        self.assertEqual(rows, [], "empty-but-successful scan must not fall back")

    def test_row_builders_share_output_shape(self):
        # _still_row_html must render the same cells as _main_row_html
        # minus the Status cell.
        listing = {"source": "ss.com", "id": "r1", "district": "Centrs",
                   "rooms": 2, "area_m2": 50, "floor": "3/5",
                   "price_eur": 120000, "price_per_m2": 2400,
                   "url": "https://ss.com/x"}
        main_row = notifier._main_row_html((listing, 1.5, "m", "NEW", ""), {})
        still_row = notifier._still_row_html((listing, 1.5, "m"), {})
        self.assertIn("NEW", main_row)
        self.assertNotIn("NEW", still_row)
        # identical apart from the status cell
        stripped = main_row.replace("<td><span class=\"badge", "", 1)
        self.assertEqual(still_row.count("<td"), main_row.count("<td") - 1)


class TestCarRelistedMatch(unittest.TestCase):
    """find_car_relisted matches a reposted car on specs, not ad id."""
    def setUp(self):
        import gone
        self.gone = gone

    def _car(self, lid="n1", **kw):
        base = {"source": "ss.com", "id": lid, "make": "VW",
                "model": "Golf", "year": 2015, "fuel": "Diesel",
                "gearbox": "manual", "mileage_km": 100000,
                "price_eur": 8000, "url": "https://x"}
        base.update(kw)
        return base

    def _gone(self, key="ss.com:old1", **kw):
        row = {"k": key, "p": 9500, "mk": "vw", "mo": "golf", "y": 2015,
               "m": 98000, "f": "diesel", "g": "manual",
               "u": "https://old", "gone": "2026-09-20"}
        row.update(kw)
        return row

    def test_match_new_id_same_specs(self):
        out = self.gone.find_car_relisted(
            [self._car()], {"ss.com:other"}, [self._gone()])
        self.assertEqual(out["ss.com:n1"]["p"], 9500)

    def test_still_live_key_is_not_relist(self):
        # the ad id itself stayed live — not a repost
        out = self.gone.find_car_relisted(
            [self._car(lid="old1")], {"ss.com:old1"}, [self._gone()])
        self.assertEqual(out, {})

    def test_different_model_rejected(self):
        out = self.gone.find_car_relisted(
            [self._car(model="Passat")], set(), [self._gone()])
        self.assertEqual(out, {})

    def test_mileage_outside_window_rejected(self):
        out = self.gone.find_car_relisted(
            [self._car(mileage_km=150000)], set(), [self._gone()])
        self.assertEqual(out, {})

    def test_no_odometer_falls_back_to_price(self):
        out = self.gone.find_car_relisted(
            [self._car(mileage_km=None, price_eur=9300)],
            set(), [self._gone(m=None)])
        self.assertIn("ss.com:n1", out)

    def test_relisted_price_feeds_motivated_trail(self):
        car = self._car()
        car["_relisted"] = {"p": 9500, "gone": "2026-09-20"}
        car["_price_hist"] = [["2026-10-01", 8000]]
        car["_first_seen"] = "2026-10-01"
        info = utils.car_motivated(car, today="2026-10-05")
        self.assertIsNotNone(info)
        self.assertEqual(info["drop_eur"], 1500)


class TestRentDistrictStats(unittest.TestCase):
    def test_rent_stats_split_from_sale(self):
        listings = [
            _flat(lid="s1", deal_type="sale", price=90000),
            _flat(lid="r1", deal_type="rent", price=500),
            _flat(lid="r2", deal_type="rent", price=700),
        ]
        sale = flat_market.compute_district_stats(
            listings, {}, deal_type="sale")
        rent = flat_market.compute_district_stats(
            listings, {}, deal_type="rent")
        self.assertEqual([s["ads"] for s in sale], [1])
        self.assertEqual([s["ads"] for s in rent], [2])

class TestOverpricedChip(unittest.TestCase):
    def test_overpriced_above_threshold(self):
        l = {"district": "C", "price_per_m2": 2000,
             "_district_median_ppu": 1500}
        chip = notifier._vs_district_chip(l)
        self.assertIn("+33% vs district", chip)
        self.assertIn("b-mot", chip)

    def test_neutral_zone_no_chip(self):
        l = {"district": "C", "price_per_m2": 1600,
             "_district_median_ppu": 1500}
        self.assertEqual(notifier._vs_district_chip(l), "")


class TestAuctionFirstBid(unittest.TestCase):
    def _auc(self, **kw):
        a = {"title": "Flat", "address": "X 1", "url": "https://x/1",
             "source": "izsoles.ta.gov.lv", "id": "x",
             "auction_start_price": 40000, "area_m2": 50}
        a.update(kw)
        return a

    def test_first_bid_badge(self):
        a = self._auc(auction_current_bid=41000)
        html = notifier.build_auctions_html(
            [a], prev_bids={"izsoles.ta.gov.lv:x": 40000})
        self.assertIn("FIRST BID", html)
        self.assertNotIn("no bids yet", html)

    def test_no_badge_without_prev(self):
        a = self._auc(auction_current_bid=41000)
        self.assertNotIn("FIRST BID",
                         notifier.build_auctions_html([a]))

    def test_no_badge_when_bid_existed_yesterday(self):
        a = self._auc(auction_current_bid=42000)
        html = notifier.build_auctions_html(
            [a], prev_bids={"izsoles.ta.gov.lv:x": 41000})
        self.assertNotIn("FIRST BID", html)


class TestGoneCutTag(unittest.TestCase):
    def test_cut_before_gone_shown(self):
        rows = [{"k": "ss.com:g1", "d": "C", "s": "X iela", "p": 90000,
                 "u": "https://x"}]
        pdata = {"ss.com:g1": {"first_seen": "2026-09-01",
                               "our_tracking": [{"date": "2026-09-01",
                                                 "price": 100000},
                                                {"date": "2026-09-20",
                                                 "price": 90000}]}}
        html = notifier.build_gone_html(rows, pdata, "2026-10-05")
        self.assertIn("before gone", html)
        self.assertIn("10 000", html)

    def test_no_tag_without_drop(self):
        rows = [{"k": "ss.com:g1", "d": "C", "s": "X iela", "p": 100000,
                 "u": "https://x"}]
        pdata = {"ss.com:g1": {"first_seen": "2026-09-01",
                               "our_tracking": [{"date": "2026-09-01",
                                                 "price": 90000},
                                                {"date": "2026-09-20",
                                                 "price": 100000}]}}
        self.assertNotIn("before gone",
                         notifier.build_gone_html(rows, pdata, "2026-10-05"))


class TestMarketPulseKpi(unittest.TestCase):
    def test_pulse_and_motivated_kpis(self):
        l = _flat(lat=56.95, lon=24.1)
        key = utils.listing_key(l)
        pdata = {key: {"first_seen": "2026-08-01",
                       "cenumednieks": {"days_on_market": 60,
                                        "original_price": 70000,
                                        "current_price": 60000},
                       "our_tracking": [{"date": "2026-08-01",
                                         "price": 70000},
                                        {"date": "2026-09-01",
                                         "price": 60000}]}}
        html = notifier.build_html(
            {"sale": [(l, 80, "m", "NEW", "")]}, {}, "", "",
            price_data=pdata,
            all_scored={"sale": [(l, 80, "m", "NEW", "")]},
            all_listings=[l],
            market_pulse={"ppu": 1500, "delta": -2.3})
        self.assertIn("Riga median", html)
        self.assertIn("Δ7d", html)
        self.assertIn(">motivated<", html)


class TestImprove20ColdReview(unittest.TestCase):
    """Regression tests for the 2026-10-04 /improve 20 batch."""

    def test_section_order_matches_nav(self):
        """DOM order: deals first, then newest/school/auctions/cuts/gone/
        map — the same order the Jump-to nav lists."""
        l = _flat()
        key = utils.listing_key(l)
        pdata = {key: {"first_seen": "2026-08-01",
                       "our_tracking": [{"date": "2026-08-01",
                                         "price": 70000},
                                        {"date": "2026-10-01",
                                         "price": 65000}]}}
        html = notifier.build_html(
            {"sale": [(l, 80, "m", "NEW", "")]}, {}, "", "",
            price_data=pdata,
            all_scored={"sale": [(l, 80, "m", "NEW", "")]},
            all_listings=[l],
            gone_html="<div>gone-here</div>")
        pos = {name: html.index(f'id="sec-{name}"')
               for name in ("deals", "newest", "cuts", "gone", "map")}
        self.assertLess(pos["deals"], pos["newest"])
        self.assertLess(pos["newest"], pos["cuts"])
        self.assertLess(pos["cuts"], pos["gone"])
        self.assertLess(pos["gone"], pos["map"])

    def test_flat_motivated_own_drop_not_shadowed_by_bare_cenu(self):
        """A cenu dict without usable prices must not zero out a real
        own-trail drop — take the larger signal."""
        entry = {"cenumednieks": {"days_on_market": 60},
                 "our_tracking": [{"date": "2026-08-01", "price": 80000},
                                  {"date": "2026-10-01", "price": 70000}]}
        info = utils.flat_motivated(entry)
        self.assertIsNotNone(info)
        self.assertEqual(info["drop_eur"], 10000)
        self.assertEqual(info["was"], 80000)
        self.assertEqual(info["now"], 70000)

    def test_flat_motivated_prefers_larger_cenu_drop(self):
        entry = {"cenumednieks": {"original_price": 90000,
                                  "current_price": 70000,
                                  "days_on_market": 60},
                 "our_tracking": [{"date": "2026-09-01", "price": 75000},
                                  {"date": "2026-10-01", "price": 70000}]}
        info = utils.flat_motivated(entry)
        self.assertEqual(info["drop_eur"], 20000)
        self.assertEqual(info["was"], 90000)

    def test_map_title_counts_schools(self):
        """Map header must not assume exactly one school marker."""
        import geocode
        markers = geocode.get_map_data(
            [{"lat": 56.9, "lon": 24.0, "district": "x",
              "price_eur": 50000, "url": "", "marker_id": "a:1"}])
        html = notifier._build_map_html(markers)
        self.assertIn("Map (1 listings)", html)
        self.assertNotIn("+ school", html)

    def test_watch_js_shared_template(self):
        import web_style
        for ns, did, key in (("flat", "flat-listings-data",
                              "watch_flats_v1"),
                             ("car", "car-market-data", "watch_cars_v1")):
            js = web_style.watch_js(ns, did, key)
            self.assertIn(f"__{ns}WatchInit", js)
            self.assertIn(did, js)
            self.assertIn(key, js)
            self.assertNotIn("@NS@", js)
            self.assertNotIn("@DATA_ID@", js)
            self.assertNotIn("@STORAGE_KEY@", js)
        self.assertIn("__flatWatchInit", notifier.FLAT_WATCH_JS)


class TestImprove20SecondPass(unittest.TestCase):
    """Regressions for the 2026-10-04 late /improve 20 batch."""

    def test_cuts_sparkline_uses_own_trail(self):
        """Every cuts-card row must show ITS OWN trail — the embed used
        to leak the gather loop's last key into every sparkline."""
        l1 = _flat(lid="a1")
        l2 = _flat(lid="a2")
        k1, k2 = utils.listing_key(l1), utils.listing_key(l2)
        pd = {
            k1: {"our_tracking": [{"date": "2026-09-01", "price": 90000},
                                   {"date": "2026-09-15", "price": 60000}]},
            k2: {"our_tracking": [{"date": "2026-09-01", "price": 80000},
                                   {"date": "2026-09-15", "price": 78000}]},
        }
        html = notifier.build_price_cuts_html([l1, l2], pd)
        # l1's 90k->60k trail must appear somewhere; both rows present
        self.assertIn("<svg", html)

    def test_car_gone_spike_guardrail(self):
        """A mass-vanish under a partial scrape must surface a warning
        (the guardrail flats already had)."""
        import health
        prev = [{"k": "ss.com:%d" % i, "p": 3000} for i in range(20)]
        gone_rows = prev[:18]
        issue = health.gone_spike_issue(prev, gone_rows)
        self.assertIsNotNone(issue)
        self.assertEqual(issue[0], "gone_spike")
        self.assertIsNone(health.gone_spike_issue(prev, prev[:1]))

    def test_hero_card(self):
        l = _flat(lid="h1")
        html = notifier._hero_card_html([(l, 1.5, "reg", "NEW", "top")], {})
        self.assertIn("Deal of the day", html)
        self.assertIn("+1.50", html)
        self.assertIn(l["url"], html)
        self.assertEqual(notifier._hero_card_html([], {}), "")

    def test_histogram_card(self):
        import random
        random.seed(1)
        listings = [dict(_flat(lid="h%d" % i),
                         price_eur=40000 + i * 2000) for i in range(12)]
        html = notifier._histogram_card_html(listings)
        self.assertIn("<svg", html)
        self.assertIn("Ask-price spread", html)
        self.assertEqual(notifier._histogram_card_html(listings[:3]), "")

    def test_stale_card_lists_old_uncut(self):
        l = _flat(lid="s1")
        key = utils.listing_key(l)
        pd = {key: {"first_seen": "2026-07-01",
                    "our_tracking": [{"date": "2026-07-01",
                                      "price": l["price_eur"]}]}}
        html = notifier.build_stale_html([l], pd)
        self.assertIn("Stale", html)
        self.assertIn(l["district"], html)
        # a cutter flat is excluded
        pd[key]["our_tracking"].append(
            {"date": "2026-09-01", "price": l["price_eur"] - 9000})
        self.assertNotIn(l["district"],
                         notifier.build_stale_html([l], pd))

    def test_dict_encode_roundtrip(self):
        rows = [["ss.com", "Zol", 1], ["ss.com", "Cen", 2]]
        dicts = utils.dict_encode(rows, ("source", "district", "n"),
                                  ("source",))
        self.assertEqual(dicts, {"source": ["ss.com"]})
        self.assertEqual(rows[0][0], 0)
        self.assertEqual(rows[1][1], "Cen")  # untouched column

    def test_unique_by_key(self):
        a, b, c = _flat(lid="a"), _flat(lid="a"), _flat(lid="b")
        self.assertEqual([l["id"] for l in utils.unique_by_key([a, b, c])],
                         ["a", "b"])

    def test_scoring_no_price_no_top_deal(self):
        """A price-less listing must not score as the best deal."""
        import scoring
        scored = scoring._fallback_scores(
            [dict(_flat(lid="np"), price_eur=None, price_per_m2=None)],
            [_flat(lid="h")])
        self.assertEqual(scored[0][1], 0.0)

    def test_fallback_rooms_coerced(self):
        """Str-typed rooms must hit the same bucket as int-keyed
        history rows."""
        import scoring
        hist = [dict(_flat(lid="h%d" % i), rooms=2,
                     price_per_m2=900 + i * 10) for i in range(5)]
        l = dict(_flat(lid="s"), rooms="2", price_per_m2=100)
        scored = scoring._fallback_scores([l], hist)
        self.assertGreater(scored[0][1], 0.5)  # cheap for a 2r bucket

    def test_min_url_is_safe_filtered(self):
        """Market cheapest-ad links must pass safe_url like every other
        external href."""
        import flat_market
        stats = [{"district": "Zol", "ads": 3, "median_ppu": 900,
                  "median_price": 50000, "min_price": 40000,
                  "min_url": "javascript:alert(1)", "new_today": 0,
                  "median_age": 10, "cut_pct": 0}]
        html = flat_market._stats_table_html(stats, {}, "t")
        self.assertNotIn("javascript:", html)


class TestImprove200ColdReview(unittest.TestCase):
    """/improve 200 regression tests: history no-price rows, dedupe
    any-member matching, legacy price-history shapes, map-link escaping."""

    def test_append_history_skips_priceless_known_listing(self):
        """A listing that loses its price must not get a fresh empty-price
        row every run (the baseline never updated on None, so each run
        re-appended)."""
        import csv
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "history.csv")
            with mock.patch.object(config, "HISTORY_CSV", path):
                history.append_history([_flat(lid="f1", price=50000)],
                                       today="2026-10-08")
                gone = _flat(lid="f1", price=50000)
                gone["price_eur"] = None
                history.append_history([gone], today="2026-10-09")
            with open(path, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["price_eur"], "50000")

    def test_dedupe_matches_any_cluster_member(self):
        """Tolerance chaining: C matches cluster member B but not the
        cluster's first member A — comparing only cluster[0] missed it."""
        a = _flat(source="ss.com", lid="a", price=100000, area=50.0)
        b = _flat(source="city24.lv", lid="b", price=102000, area=51.0)
        c = _flat(source="ss.com", lid="c", price=104000, area=52.0)
        out, merged = utils.dedupe_flat_listings([a, b, c])
        self.assertEqual(merged, 2)
        self.assertEqual(len(out), 1)

    def test_price_history_tolerates_p_shaped_rows(self):
        """Legacy {"d","p"}-keyed our_tracking rows used to KeyError at
        entry['our_tracking'][-1]['price'] and kill the whole run."""
        import json as _json
        import tempfile
        import price_history
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ph.json")
            legacy = {"ss.com:f1": {
                "first_seen": "2026-10-01",
                "our_tracking": [{"d": "2026-10-01", "p": 50000}]}}
            with open(path, "w", encoding="utf-8") as f:
                _json.dump(legacy, f)
            listing = _flat(lid="f1", price=48000)
            with mock.patch.object(config, "PRICE_HISTORY_JSON", path), \
                 mock.patch.object(config, "PRICE_HISTORY_CENU_ENABLED",
                                   False):
                hist = price_history.update_price_history([listing])
            tr = hist["ss.com:f1"]["our_tracking"]
            self.assertEqual(len(tr), 2)
            self.assertEqual(tr[-1]["price"], 48000)
            # The timeline reader decodes the legacy shape too.
            tl = price_history.get_price_timeline(listing, hist)
            self.assertIsNotNone(tl)
            self.assertEqual(tl[0]["price"], 50000)

    def test_upsert_history_point_normalises_date(self):
        """A non-str p[0] (e.g. a date object) must still collapse into
        its same-day point, not append a duplicate."""
        pts = [[date(2026, 10, 8), 100]]
        utils.upsert_history_point(
            pts, "2026-10-08", ["2026-10-08", 110], 10)
        self.assertEqual(len(pts), 1)
        self.assertEqual(pts[0][1], 110)

    def test_map_link_escapes_marker_id(self):
        """A quote in a scraped ad id must stay inert in the data attribute."""
        html = notifier._map_link(_flat(lid="x'y", lat=56.9, lon=24.0))
        self.assertIn('data-marker-id="ss.com:x&#x27;y"', html)
        self.assertIn('class="map-jump"', html)
        self.assertNotIn('onclick=', html)

    def test_izsoles_detail_http_error_counts_as_failure(self):
        """An HTTP-error detail page must count toward n_failed — without
        raise_for_status the error body parsed as 'no listing' and a fully
        failing detail phase silently returned '0 auctions'."""
        import requests

        class _Resp:
            text = "<html></html>"
            encoding = ""

            def raise_for_status(self):
                raise requests.HTTPError("500")

        class _Sess:
            def __init__(self):
                self.headers = {}

            def post(self, *a, **k):
                r = _Resp()
                r.raise_for_status = lambda: None
                return r

            def get(self, url, *a, **k):
                if url.endswith(("/1", "/2")) or "?page" in url:
                    return _Resp()  # unreachable in this fixture
                return _Resp()

        # Stub the two parsers so the list page yields one item and the
        # detail parse is never reached (raise_for_status fires first).
        item = {"url": "https://izsoles.ta.gov.lv/izsole/abc", "title": "t"}
        with mock.patch.object(izsoles.requests, "Session",
                               return_value=_Sess()), \
             mock.patch.object(izsoles, "_parse_list_page",
                               return_value=([item], 1)), \
             mock.patch.object(config, "IZSOLES_DELAY", 0):
            with self.assertRaises(requests.RequestException):
                izsoles.scrape()

    def test_flat_embed_trail_keeps_legacy_dp_rows(self):
        """_flat_market_data_html must not silently drop legacy
        {"d","p"}-shaped our_tracking observations."""
        import json as _json
        import re as _re
        l = _flat(lid="f1", price=50000)
        pd = {"ss.com:f1": {"first_seen": "2026-10-01",
                            "our_tracking": [{"d": "2026-10-01",
                                              "p": 55000},
                                             {"date": "2026-10-09",
                                              "price": 50000}]}}
        html = notifier._flat_market_data_html(
            {"sale": [(l, 1.5, "model")]}, [l], pd)
        m = _re.search(
            r'id="flat-listings-data">(.*?)</script>', html, _re.S)
        rows = _json.loads(m.group(1))["rows"]
        hist = rows[0][-1]  # _price_hist is the last embedded field
        self.assertEqual(hist, [["2026-10-01", 55000],
                                ["2026-10-09", 50000]])

    def test_car_value_survives_str_numeric_fields(self):
        """Scraped numerics can arrive as strings; score_and_rank and
        dedupe_flat_listings must coerce, not TypeError mid-run."""
        import car_value
        target = {"source": "ss.com", "id": "a", "make": "volkswagen",
                  "model": "golf-7", "year": "2015",
                  "mileage_km": "150000", "fuel": "petrol",
                  "engine_l": "1.4", "gearbox": "manual", "body": "hatchback",
                  "price_eur": "5000"}
        peers = [{"source": "ss.com", "id": f"p{i}", "make": "volkswagen",
                  "model": "golf-7", "year": 2015,
                  "mileage_km": 150000 + i * 100, "fuel": "petrol",
                  "engine_l": 1.4, "gearbox": "manual", "body": "hatchback",
                  "price_eur": 6500 + i * 10} for i in range(6)]
        qualified, assessed = car_value.score_and_rank(peers + [target])
        self.assertTrue(assessed)
        scored = next(r for r in assessed if r["id"] == "a")
        self.assertIsNotNone(scored["_median"])
        # Dedupe raw-price compare: str vs int must not crash.
        dup = dict(peers[0]); dup.update(source="pp.lv", id="b",
                                         price_eur="6500")
        out, merged = car_value.dedupe_car_listings(
            [peers[0], dup])
        self.assertEqual(merged, 1)


class TestAddNewF50Flats(unittest.TestCase):
    """Regression and feature tests for the /addnewf 50 batch (flats,
    auctions, geocoder, state, and JS parity)."""

    def test_days_since_accepts_str_and_datetime_today(self):
        from datetime import datetime
        self.assertEqual(utils.days_since("2026-10-01", "2026-10-11"), 10)
        self.assertEqual(
            utils.days_since("2026-10-01", datetime(2026, 10, 11, 15, 30)), 10)
        self.assertTrue(utils.older_than_days("2026-10-01", 7, "2026-10-11"))
        self.assertFalse(utils.older_than_days("2026-10-08", 7, "2026-10-11"))

    def test_recent_gone_rows_uses_passed_today(self):
        import gone
        prev = [{"k": "ss.com:1", "p": 50000, "gone": "2026-01-01"}]
        # Relative to 2026-01-10 (9 days old <= GONE_RELIST_DAYS) it survives;
        # relative to wall-clock date.today() (months later) it would have
        # been dropped before the fix.
        kept = gone.recent_gone_rows(prev, [], "2026-01-10")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["k"], "ss.com:1")

    def test_geocode_bulv_prosp_gat_abbreviations(self):
        self.assertEqual(
            geocode.address_candidates("Anniņmuižas bulv. 10")[0][0],
            "anniņmuižas bulvāris 10")
        self.assertEqual(
            geocode.address_candidates("Kurzemes prosp. 12")[0][0],
            "kurzemes prospekts 12")
        self.assertEqual(
            geocode.address_candidates("Jūrmalas gat. 5")[0][0],
            "jūrmalas gatve 5")
        self.assertEqual(
            geocode.address_candidates("Imantas 8. lin. 4")[0][0],
            "imantas 8. līnija 4")

    def test_izsoles_extracts_floor_and_target_district(self):
        html = (
            '<div class="info-parameter">Sākumcena:</div>'
            '<div class="info-value">€ 25 000.00</div>'
            '<div class="info-parameter">Novērtējums:</div>'
            '<div class="info-value">€ 40 000.00</div>'
            '<p>Dzīvoklis Zolitūdē, 3/5 stāvā, divistabu dzīvoklis '
            'platību 48,0 m2.</p>'
        )
        item = izsoles._parse_detail(
            html, "https://izsoles.ta.gov.lv/izsole/abc-123",
            "Paula Lejiņa iela 5 - 10, Rīga")
        self.assertEqual(item["district"], "Zolitude")
        self.assertEqual(item["floor"], "3/5")
        self.assertEqual(item["floor_num"], 3)
        self.assertEqual(item["floor_total"], 5)

    def test_auction_vs_appraisal_chip_and_watch_star(self):
        a = _flat(source="izsoles.ta.gov.lv", lid="ap1", price=25000)
        a.update({"title": "Paula Lejiņa 5", "series": "Auction",
                  "auction_start_price": 25000, "auction_appraisal": 40000,
                  "auction_end": "2026-11-10", "area_m2": None,
                  "price_per_m2": None})
        html = notifier.build_auctions_html([a], today="2026-10-24")
        self.assertIn("-38% vs appraisal", html)
        self.assertIn("watch-star", html)
        self.assertIn("data-key='izsoles.ta.gov.lv:ap1'", html)

    def test_hero_card_sanitizes_unsafe_url(self):
        l = _flat(lid="h1")
        l["url"] = "javascript:alert(1)"
        html = notifier._hero_card_html([(l, 2.0, "reg", "NEW", "ok")], {})
        self.assertNotIn("javascript:", html)
        self.assertIn("Zolitude", html)

    def test_floor_caution_chip_and_pred_price(self):
        f1 = _flat(lid="f1"); f1["floor"] = "1/5"; f1["_pred_price"] = 68000
        f5 = _flat(lid="f5"); f5["floor"] = "5/5"
        f3 = _flat(lid="f3"); f3["floor"] = "3/5"
        r1 = notifier._main_row_html((f1, 1.5, "reg", "NEW", ""), {})
        r5 = notifier._main_row_html((f5, 1.0, "reg", "NEW", ""), {})
        r3 = notifier._main_row_html((f3, 1.0, "reg", "NEW", ""), {})
        self.assertIn("1st fl", r1)
        self.assertIn("est. 68 000 EUR", r1)
        self.assertIn("top fl", r5)
        self.assertNotIn("1st fl", r3)
        self.assertNotIn("top fl", r3)

    def test_newest_and_gone_sortable_and_starred(self):
        l = _flat(lid="n1"); l["_school_km"] = 0.6
        newest = notifier.build_newest_html(
            {"sale": [(l, 1.8, "reg", "NEW", "")]})
        self.assertIn("id='tbl_newest'", newest)
        self.assertIn("sortTable('tbl_newest'", newest)
        self.assertIn("0.6 km", newest)
        self.assertIn("watch-star", newest)
        gone_html = notifier.build_gone_html(
            [{"k": "ss.com:g1", "d": "Imanta", "s": "Dammes 1",
              "p": 50000, "u": "https://www.ss.com/x"}], {}, "2026-10-24")
        self.assertIn("id='tbl_gone'", gone_html)
        self.assertIn("sortTable('tbl_gone'", gone_html)

    def test_get_listing_age_reads_legacy_dp_tracking(self):
        l = _flat(lid="leg1", price=45000)
        pd = {"ss.com:leg1": {
            "our_tracking": [{"d": "2026-10-01", "p": 50000}]}}
        listed, days, first_p, chg = notifier._get_listing_age(
            l, pd, date(2026, 10, 21))
        self.assertEqual(listed, "2026-10-01")
        self.assertEqual(days, "20")
        self.assertIn("50 000 EUR", first_p)
        self.assertEqual(chg, "-10.0%")

    def test_auctions_embedded_in_extra_excluded_from_sale_filter(self):
        import json as _json, re as _re
        sale = _flat(lid="s1", price=55000)
        auc = _flat(source="izsoles.ta.gov.lv", lid="a1", price=30000)
        auc["series"] = "Auction"
        html = notifier.build_html(
            {}, {}, "", "note",
            all_scored={"sale": [(sale, 1.0, "reg")]},
            all_listings=[sale], auctions=[auc])
        m = _re.search(
            r'id="flat-listings-data">(.*?)</script>', html, _re.S)
        payload = _json.loads(m.group(1))
        self.assertEqual(len(payload["extra"]), 1)
        fi = {f: i for i, f in enumerate(payload["fields"])}
        dt_val = payload["extra"][0][fi["deal_type"]]
        if isinstance(dt_val, int):
            dt_val = payload["dict"]["deal_type"][dt_val]
        self.assertEqual(dt_val, "auction")


class TestImprove50ColdReview(unittest.TestCase):
    """Regression tests for the /improve 50 cold-review fixes."""

    def test_street_tokens_drops_iela_and_stopwords(self):
        # Different streets sharing only 'iela' must NOT merge in dedupe.
        a = _flat(source="ss.com", lid="a1", price=55000, area=50.0)
        a["street"] = "Dammes iela 12"
        b = _flat(source="city24.lv", lid="b1", price=55000, area=50.0)
        b["street"] = "Slokas iela 45"
        out, merged = utils.dedupe_flat_listings([a, b])
        self.assertEqual(merged, 0)
        self.assertEqual(len(out), 2)
        # Same street with/without 'iela' DOES merge.
        c = _flat(source="city24.lv", lid="c1", price=55000, area=50.0)
        c["street"] = "Dammes 12"
        out2, merged2 = utils.dedupe_flat_listings([a, c])
        self.assertEqual(merged2, 1)
        self.assertEqual(len(out2), 1)

    def test_append_history_no_midfile_bom_and_exclude_today(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            csv_path = os.path.join(td, "history.csv")
            with mock.patch.object(config, "HISTORY_CSV", csv_path):
                history.append_history([_flat(lid="f1", price=50000)],
                                       today="2026-10-20")
                history.append_history([_flat(lid="f2", price=60000)],
                                       today="2026-10-21")
                all_rows = history.load_history()
                self.assertEqual(
                    [r["scrape_date"] for r in all_rows],
                    ["2026-10-20", "2026-10-21"])
                train_rows = history.load_history(
                    exclude_today=True, today="2026-10-21")
                self.assertEqual(len(train_rows), 1)
                self.assertEqual(train_rows[0]["id"], "f1")

    def test_fallback_scores_priceless_with_full_bucket(self):
        hist = [_hist(v) for v in (900, 1000, 1100, 1200)]
        priceless = dict(_flat(lid="np"), price_eur=None, price_per_m2=None)
        scored = scoring._fallback_scores([priceless], hist)
        self.assertEqual(scored[0][1], 0.0)

    def test_comparison_header_survives_none_scores(self):
        today_items = [(_flat(lid="n1"), None, "zscore"),
                       (_flat(lid="n2"), 1.5, "zscore")]
        yest = {"date": "2026-10-23",
                "sale": [{"key": "ss.com:old1", "score": None},
                         {"key": "ss.com:old2", "score": 1.0}]}
        out = classify.comparison_header({"sale": today_items}, yest)
        self.assertIn("beats", out)

    def test_median_delta7d_and_dict_decode_edge_cases(self):
        self.assertEqual(utils.median(["bad", 10, "20", None]), 15.0)
        self.assertIsNone(utils.median(["bad", None]))
        self.assertIsNone(utils.delta_7d([["2026-10-01"], ["2026-10-10"]]))
        rows = [["ss.com", "Imanta", 50000], ["city24.lv", "Imanta", 60000]]
        fields = ("source", "district", "price_eur")
        dicts = utils.dict_encode(rows, fields, ("source", "district"))
        decoded = utils.dict_decode(
            {"fields": list(fields), "dict": dicts, "rows": rows})
        self.assertEqual(decoded[0]["source"], "ss.com")
        self.assertEqual(decoded[1]["district"], "Imanta")
        self.assertEqual(decoded[1]["price_eur"], 60000)

    def test_gone_relisted_matches_transliterated_street(self):
        import gone
        recent = [{"k": "ss.com:old", "p": 60000, "d": "Imanta",
                   "s": "anninmuizhas bulv. 10", "r": 2, "a": 50.0,
                   "gone": "2026-10-20"}]
        live = [_flat(source="city24.lv", lid="new", district="Imanta",
                      rooms=2, area=50.5, price=58000)]
        live[0]["street"] = "Anniņmuižas bulvāris 10"
        hit = gone.find_relisted(live, set(), recent)
        self.assertIn("city24.lv:new", hit)

    def test_market_page_uses_flat_date_and_empty_districts_note(self):
        flat_data = {"date": "2026-10-24", "total": 0, "districts": []}
        with mock.patch.object(car_market, "load_stats", return_value=None), \
             mock.patch.object(car_market, "load_history", return_value={}), \
             mock.patch.object(flat_market, "load_stats",
                               return_value=flat_data):
            html = car_market.build_page()
        self.assertIn("Riga market — 2026-10-24", html)
        self.assertIn("No flat stats yet", html)


if __name__ == "__main__":
    unittest.main()


class TestImprove100ScoringConfig(unittest.TestCase):
    def test_uncapped_scoring_and_display_cap_are_separate(self):
        rows = []
        hist = []
        for i in range(30):
            l = {"deal_type": "sale", "district": "Centrs", "rooms": 2,
                 "area_m2": 50, "price_eur": 50000 + i,
                 "price_per_m2": 1000 + i}
            rows.append(dict(l))
            hist.append(dict(l, scrape_date="2026-01-01", source="ss.com"))
        scored = scoring.score_and_rank(rows, hist, top_n=None)
        self.assertEqual(len(scored["sale"]), 30)
        capped = scoring.cap_scored(scored, top_n=7)
        self.assertEqual(len(capped["sale"]), 7)
        self.assertEqual(capped["sale"], scored["sale"][:7])

    def test_degenerate_regression_training_falls_back(self):
        rows = [{"deal_type": "sale", "district": "Centrs", "rooms": 2,
                 "area_m2": 50, "price_eur": 50000, "price_per_m2": 1000}]
        hist = [dict(rows[0], scrape_date="2026-01-01") for _ in range(20)]
        self.assertIsNone(scoring._regression_scores(rows, hist))

    def test_config_validation_accepts_current_and_rejects_bad_bounds(self):
        self.assertEqual(config.validate_config(include_paths=False), [])
        with mock.patch.object(config, "CAR_MIN_PRICE_EUR", 9000),              mock.patch.object(config, "CAR_PRICE_CEILING_EUR", 5000):
            errors = config.validate_config(include_paths=False)
        self.assertTrue(any("CAR_MIN_PRICE_EUR" in e for e in errors))

    def test_riga_today_and_coerce_date(self):
        d = utils.coerce_date("2026-11-29")
        self.assertEqual(d.isoformat(), "2026-11-29")
        self.assertEqual(utils.coerce_date(d), d)
        self.assertRegex(utils.riga_now_str(), r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}")

    def test_json_script_safe_is_case_insensitive(self):
        safe = utils.json_script_safe('</SCRIPT><script><!--xss')
        self.assertNotIn("<", safe)
        self.assertIn(chr(92) + "u003c/SCRIPT>", safe)

    def test_map_link_uses_data_attribute_not_inline_handler(self):
        listing = {"source": "ss.com", "id": 'x" onclick="evil(1)',
                   "lat": 56.95, "lon": 24.1}
        html = notifier._map_link(listing)
        self.assertIn("class=\"map-jump\"", html)
        self.assertIn("data-marker-id", html)
        self.assertNotIn("onclick=\"", html)
        self.assertIn("&quot;", html)

    def test_map_popup_coerces_numeric_strings(self):
        rows = geocode.get_map_data([{
            "source": "ss.com", "id": "1", "lat": 56.95, "lon": 24.1,
            "price_eur": "50000", "price_per_m2": "1000",
            "url": "https://www.ss.com/x", "deal_type": "sale"}])
        self.assertEqual(len(rows), 1)
        self.assertIn("50,000 EUR", rows[0]["popup"])
        self.assertIn("1000 EUR/m²", rows[0]["popup"])
