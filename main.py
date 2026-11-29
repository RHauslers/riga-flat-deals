# -*- coding: utf-8 -*-
"""
Flat_Searcher - daily orchestrator.

Pipeline (runs ONCE a day via .github/workflows/daily.yml; output is the
static website in docs/):
  1. Scrape ss.com + city24.lv for sales; filter implausible prices,
      exclude new builds, dedupe the same flat across portals.
  2. Update price history (CenuMednieks + our own tracking), geocode,
      compute school distance; scrape izsoles.ta.gov.lv auctions.
  3. Flat-source health check -> digest outage banner + loud CI log lines.
  4. Run the car digest (cars.run) — independent, never aborts flats.
  5. Training baseline = history BEFORE today (no leakage), then append
      today's rows; load seen_deals + last_digest state.
  6. Score ALL current listings -> today's true top N per deal type.
  7. Classify into main_deals (NEW/PRICE_DROP/REAPPEARED) + still_active;
      build comparison header and all HTML sections (map, newest,
      near-school, auctions, market stats, gone-tracking).
  8. Save the flat HTML digest; build the hosted site (docs/).
  9. Update state: seen_deals (today's shown prices/scores) + last_digest.
 10. Copy a status prompt to the clipboard (local runs only; no-op in CI).

Run locally:  python -X utf8 -m main
Run in CI:    python -X utf8 -m main
"""
import json
import os
import sys
import time
import traceback
from datetime import date

import config
import history
import scoring
import notifier
import classify
import website
import health
import utils
import price_history
import geocode
import cars
import jobs
import flat_market
import gone
from scrapers import ss_com, city24, izsoles


def _acquire_run_lock():
    """data/.main.lock — stop two main.run() processes from interleaving
    writes to data/ and docs/ (observed to corrupt docs/cars.html).
    Returns True when this process owns the lock. A lock older than
    MAIN_LOCK_STALE_HOURS is treated as a crashed-run leftover and taken
    over; an unreadable lock never blocks the run."""
    try:
        parent = os.path.dirname(config.MAIN_LOCK_FILE)
        if parent:
            os.makedirs(parent, exist_ok=True)
        while True:
            try:
                # O_CREAT|O_EXCL is atomic — the old exists()->open()
                # sequence let two processes both pass the check and
                # interleave writes.
                fd = os.open(config.MAIN_LOCK_FILE,
                             os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                pass
            try:
                with open(config.MAIN_LOCK_FILE, encoding="utf-8") as f:
                    info = json.load(f)
                age_h = (time.time() - float(info.get("ts", 0))) / 3600
                if age_h < config.MAIN_LOCK_STALE_HOURS:
                    print(f"[main] another run in progress "
                          f"(pid {info.get('pid')}, {info.get('date', '?')})"
                          " — aborting")
                    return False
                print("[main] stale lock from a crashed run — taking over")
                os.remove(config.MAIN_LOCK_FILE)
            except (OSError, ValueError, TypeError):
                # An unreadable/corrupt lock must not block the run
                # either — drop it and retry the atomic create.
                try:
                    os.remove(config.MAIN_LOCK_FILE)
                except OSError:
                    return True
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "ts": time.time(),
                       "date": utils.today_iso()}, f)
        return True
    except (OSError, ValueError, TypeError):
        return True


def _release_run_lock():
    """Remove the lock only when we still own it."""
    try:
        with open(config.MAIN_LOCK_FILE, encoding="utf-8") as f:
            ours = json.load(f).get("pid") == os.getpid()
        if ours:
            os.remove(config.MAIN_LOCK_FILE)
    except (OSError, ValueError):
        pass


def _inject_chat(message):
    """Copy a status prompt to the clipboard, then paste it into the chat
    window when one is in the foreground (Windows only, best-effort;
    global rule 4 — never fatal)."""
    if not config.CHAT_INJECT_ENABLED:
        return
    try:
        import pyperclip
        pyperclip.copy(message)
    except Exception as e:
        print(f"[chat] clipboard inject skipped ({e})")
        return
    if os.environ.get("GITHUB_ACTIONS") or sys.platform != "win32":
        print("\n[chat] Status message copied to clipboard - paste into the chat:\n"
              f"    {message}\n")
        return
    try:
        import ctypes
        import re
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        title = buf.value or ""
        if re.search(config.CHAT_INJECT_WINDOW_RE, title, re.I):
            keyup = 0x0002  # KEYEVENTF_KEYUP
            vk_ctrl, vk_v, vk_ret = 0x11, 0x56, 0x0D
            user32.keybd_event(vk_ctrl, 0, 0, 0)
            user32.keybd_event(vk_v, 0, 0, 0)
            user32.keybd_event(vk_v, 0, keyup, 0)
            user32.keybd_event(vk_ctrl, 0, keyup, 0)
            if config.CHAT_INJECT_SUBMIT:
                user32.keybd_event(vk_ret, 0, 0, 0)
                user32.keybd_event(vk_ret, 0, keyup, 0)
            print(f"\n[chat] status pasted into '{title}' "
                  f"({'submitted' if config.CHAT_INJECT_SUBMIT else 'review + Enter to send'})\n")
        else:
            print("\n[chat] Status message copied to clipboard — no chat "
                  f"window in focus ('{title[:60]}'). Paste it yourself:\n"
                  f"    {message}\n")
    except Exception as e:
        print(f"[chat] paste skipped ({e}); message is on the clipboard:\n"
              f"    {message}\n")


def run():
    config.validate_config_or_raise()
    today = utils.today_iso()
    _t0 = time.monotonic()
    if not _acquire_run_lock():
        return "Skipped — another run is in progress."
    try:
        return _run_body(today, _t0)
    finally:
        # Release unconditionally — an exception mid-run must not strand
        # the lock for MAIN_LOCK_STALE_HOURS and block the next run.
        _release_run_lock()


def _scrape_flat_sources():
    """Scrape all configured flat sources, preserving per-source errors."""
    all_listings = []
    source_counts = {"ss.com": 0, "city24.lv": 0}
    source_errors = {}
    for dt in config.DEAL_TYPES:
        for src_name, scraper in (("ss.com", ss_com), ("city24.lv", city24)):
            try:
                items = scraper.scrape(dt)
                all_listings.extend(items)
                for it in items:
                    src = it.get("source")
                    if src in source_counts:
                        source_counts[src] += 1
            except Exception as e:
                source_errors[src_name] = f"{type(e).__name__}: {e}"
                print(f"[main] {src_name} {dt} failed: {e}")
                traceback.print_exc()
    print(f"[main] total scraped (target districts): {len(all_listings)} "
          f"per source: {source_counts}")
    return all_listings, source_counts, source_errors


def _prepare_flat_listings(all_listings, today):
    """Filter, dedupe, price-track, geocode and distance-annotate flats."""
    # Keep every plausible listing; the buyer's budget is applied in the
    # browser-side budget tool rather than as a hard scrape filter.
    min_price = {"sale": config.MIN_SALE_PRICE_EUR,
                 "rent": config.MIN_RENT_PRICE_EUR}
    before = len(all_listings)
    all_listings = [l for l in all_listings
                    if l.get("price_eur")
                    and l["price_eur"] >= min_price.get(l.get("deal_type"), 0)]
    dropped = before - len(all_listings)
    if dropped:
        print(f"[main] dropped {dropped} listing(s) with implausible prices")

    all_listings, n_new_builds = utils.filter_new_builds(all_listings)
    if n_new_builds:
        print(f"[main] excluded {n_new_builds} new-build listing(s)")

    # Merge portal duplicates before history/scoring so the training baseline
    # does not double-count one physical flat.
    all_listings, _n_merged = utils.dedupe_flat_listings(all_listings)
    price_data = price_history.update_price_history(all_listings, today=today)
    if config.GEOCODE_ENABLED:
        all_listings = geocode.enrich_coordinates(all_listings, today=today)
    geocode.annotate_school_km(all_listings)
    return all_listings, price_data


def _scrape_auctions(today):
    """Scrape/filter/geocode izsoles auctions without joining flat ranking."""
    auctions = []
    auctions_failed = False
    if not config.IZSOLES_ENABLED:
        return auctions, auctions_failed
    try:
        auctions = izsoles.scrape(today=today)
    except Exception as e:
        auctions_failed = True
        print(f"[main] izsoles auction scrape failed: {e}")
        traceback.print_exc()
    before_a = len(auctions)
    auctions = [a for a in auctions
                if a.get("price_eur")
                and a["price_eur"] >= config.MIN_SALE_PRICE_EUR]
    if before_a and len(auctions) != before_a:
        print(f"[main] auctions: dropped {before_a - len(auctions)} "
              f"below-minimum-price auction(s)")
    if auctions and config.GEOCODE_ENABLED:
        auctions = geocode.enrich_coordinates(auctions, today=today)
    geocode.annotate_school_km(auctions)
    if auctions:
        print(f"[main] auctions: {len(auctions)} active auction(s) after filters")
    return auctions, auctions_failed


def _flat_health_report(source_counts, all_listings, source_errors,
                        auctions_failed, today):
    """Evaluate flat source/geocoder health and return digest banner pairs."""
    geocoded = geocode.coverage(all_listings) if config.GEOCODE_ENABLED else None
    eval_issues = health.evaluate(source_counts, len(all_listings), geocoded=geocoded)
    digest_issues = list(eval_issues)
    for _src, _err in sorted(source_errors.items()):
        if not any(k == f"source_zero:{_src}" for k, _ in digest_issues):
            digest_issues.append((f"source_failed:{_src}", _err))

    # A zero-result day with no exception still counts as a failure for the
    # consecutive-outage streak; one blip is tolerated, two are surfaced.
    _flat_ok = {f"flat:{s}": source_counts.get(s, 0) > 0 and s not in source_errors
                for s in source_counts}
    if config.IZSOLES_ENABLED:
        _flat_ok["flat:izsoles"] = not auctions_failed
    for _key, _days in health.update_streaks(_flat_ok, today).items():
        _src = _key.split(":", 1)[1]
        digest_issues.append((
            f"outage_streak:{_key}",
            f"{_src} has failed {_days} days in a row — likely a dead "
            f"parser or a block, not a one-off blip."))
        print(f"[health] ISSUE outage_streak:{_key}: {_days} days")
    health.check(source_counts, len(all_listings), context="daily",
                 geocoded=geocoded, issues=eval_issues)
    return digest_issues


def _run_car_pipeline(today):
    """Run the self-contained car pipeline without letting it abort flats."""
    car_status = ""
    try:
        car_status = cars.run(today=today)
    except Exception as e:
        print(f"[main] cars.run failed: {e}")
        traceback.print_exc()
    return car_status


def _load_training_state(all_listings, today):
    """Append today's history, excluding today from the training baseline."""
    hist_rows_all = history.load_history()
    hist_rows = [r for r in hist_rows_all if r.get('scrape_date') != today]
    history.append_history(all_listings, today=today,
                           latest_price=history.latest_prices(hist_rows_all))
    seen_deals = history.load_seen_deals()
    last_digest = history.load_last_digest()
    print(f"[main] seen_deals: {len(seen_deals)} entries; "
          f"last_digest date: {(last_digest or {}).get('date', 'none')}")
    return hist_rows, seen_deals, last_digest


def _annotate_district_medians(all_listings, price_data, today):
    """Compute district stats and annotate each listing with its median."""
    flat_stats = flat_market.compute_district_stats(all_listings, price_data, today)
    district_ppu = {s["district"]: s.get("median_ppu")
                    for s in flat_stats if s.get("median_ppu")}
    for listing in all_listings:
        listing["_district_median_ppu"] = district_ppu.get(listing.get("district"))
    return flat_stats


def _build_map_and_relisted(all_listings, auctions, scored_all):
    """Attach scores/relisted flags and build the complete marker list."""
    map_markers = []
    if config.MAP_ENABLED:
        score_map = {}
        for _dt, items in scored_all.items():
            for listing, score, _method in items:
                score_map[utils.listing_key(listing)] = score
        for listing in all_listings:
            listing["_score"] = score_map.get(utils.listing_key(listing))
        map_markers = geocode.get_map_data(all_listings)
        map_markers.insert(0, geocode.get_school_marker())
        if auctions:
            map_markers.extend(geocode.get_map_data(auctions))
        print(f"[main] map: {len(map_markers)} markers with coordinates "
              f"(of {len(all_listings)} total listings + 1 school "
              f"+ {len(auctions)} auctions)")

    # Yesterday's snapshot is needed both for auction bid deltas and relisted
    # matching before it is overwritten near the end of the run.
    prev_active = utils.read_json(config.FLAT_ACTIVE_JSON, {})
    prev_bids = {r.get("k"): r.get("p") for r in prev_active.get("rows", [])
                 if (r.get("k") or "").startswith("izsoles.")}
    prev_keys = {r.get("k") for r in prev_active.get("rows") or []}
    relisted = gone.find_relisted(all_listings, prev_keys,
                                  prev_active.get("recent_gone"))
    for listing in all_listings:
        _g = relisted.get(utils.listing_key(listing))
        if _g:
            listing["_relisted"] = {"price": _g.get("p"), "gone": _g.get("gone")}
    if relisted:
        print(f"[main] {len(relisted)} relisted ad(s) detected "
              f"(withdrawn and reposted)")
    return map_markers, prev_active, prev_bids


def _build_flat_sections(all_listings, auctions, main_deals, price_data,
                         prev_bids, today):
    """Build newest, walking-distance and auction sections."""
    newest_html = notifier.build_newest_html(main_deals, price_data)
    print("[main] newest listings section built")
    near_school_html = notifier.build_near_school_html(all_listings + auctions)
    print("[main] near-school section built")
    city_median_ppu = utils.median(
        [utils.to_float(l.get("price_per_m2")) for l in all_listings
         if l.get("deal_type") == "sale" and l.get("price_per_m2")])
    auctions_html = notifier.build_auctions_html(
        auctions, failed=False, prev_bids=prev_bids,
        median_ppu=city_median_ppu, today=today)
    print("[main] auctions section built")
    return newest_html, near_school_html, auctions_html, city_median_ppu


def _save_market_stats(flat_stats, all_listings, today, city_median_ppu):
    """Persist district/city stats and compute the digest's market pulse."""
    city_median_ask = utils.median(
        [utils.to_float(l.get("price_eur")) for l in all_listings
         if l.get("deal_type") == "sale" and l.get("price_eur")])
    flat_market.save_stats(flat_stats, today, len(all_listings),
                           city_ppu=city_median_ppu, city_price=city_median_ask)
    if not city_median_ppu:
        return None
    riga_hist = flat_market.load_history().get("Riga", [])
    ads_idx = 3  # row layout: [date, median_ppu, median_price, ads]
    ads_prev = (riga_hist[-2][ads_idx]
                if len(riga_hist) > 1 and len(riga_hist[-2]) > ads_idx else None)
    return {"ppu": city_median_ppu,
            "delta": utils.delta_7d(riga_hist),
            "ads": len(all_listings),
            "ads_delta": (len(all_listings) - ads_prev
                          if ads_prev is not None else None)}


def _update_gone_state(all_listings, auctions, prev_active, source_counts,
                       auctions_failed, price_data, today, digest_issues):
    """Diff yesterday's live rows with today's, then write today's snapshot."""
    live_now = all_listings + auctions
    ok_sources = {s for s, n in source_counts.items() if n > 0}
    if config.IZSOLES_ENABLED and not auctions_failed:
        ok_sources.add("izsoles.ta.gov.lv")
    gone_rows = gone.gone_rows(prev_active.get("rows"),
                               {utils.listing_key(l) for l in live_now},
                               ok_sources, config.GONE_MAX_ROWS)
    spike = health.gone_spike_issue(prev_active.get("rows"), gone_rows)
    if spike:
        digest_issues.append(spike)
        print(f"[health] ISSUE gone_spike: {spike[1]}")
    gone_html = notifier.build_gone_html(gone_rows, price_data, today)
    if gone_rows:
        print(f"[main] {len(gone_rows)} flat ad(s) disappeared since yesterday")
    live_rows = gone.flat_active_rows(live_now)
    utils.write_json(config.FLAT_ACTIVE_JSON,
                     {"schema_version": 1, "date": today,
                      "rows": live_rows,
                      "recent_gone": gone.recent_gone_rows(
                          prev_active.get("recent_gone"), gone_rows, today,
                          live_rows=live_rows)},
                     indent=None)
    return gone_rows, gone_html


def _save_flat_digest(main_deals, still_active, comparison_html, status_note,
                      price_data, map_markers, newest_html, near_school_html,
                      auctions_html, scored_all, all_listings, gone_html,
                      source_counts, digest_issues, auctions, auctions_failed,
                      gone_rows, market_pulse, today):
    """Persist the flat digest and return notifier's human-readable info."""
    return notifier.save_digest(
        main_deals, still_active, comparison_html, status_note,
        price_data=price_data, map_markers=map_markers,
        newest_html=newest_html, near_school_html=near_school_html,
        auctions_html=auctions_html, all_scored=scored_all,
        all_listings=all_listings, gone_html=gone_html,
        source_counts=source_counts, health_pairs=digest_issues,
        n_auctions=(len(auctions) if config.IZSOLES_ENABLED else None),
        auctions_failed=auctions_failed, n_gone=len(gone_rows),
        market_pulse=market_pulse, today=today, auctions=auctions)


def _run_body(today, _t0):
    print(f"=== Flat_Searcher daily run {today} ===")
    all_listings, source_counts, source_errors = _scrape_flat_sources()
    all_listings, price_data = _prepare_flat_listings(all_listings, today)
    auctions, auctions_failed = _scrape_auctions(today)
    digest_issues = _flat_health_report(
        source_counts, all_listings, source_errors, auctions_failed, today)

    _t_scrape = time.monotonic()
    print(f"[main] flat scrape+enrich took {_t_scrape-_t0:.0f}s")
    car_status = _run_car_pipeline(today)
    print(f"[main] cars.run took {time.monotonic()-_t_scrape:.0f}s")

    job_status = ""
    if config.JOBS_ENABLED:
        try:
            job_status = jobs.run(today=today, build_site=False)
        except Exception as e:
            print(f"[main] jobs.run failed: {e}")
            traceback.print_exc()

    if not all_listings:
        try:
            website.build(today=today)
        except Exception as e:
            print(f"[main] website.build failed: {e}")
            traceback.print_exc()
        msg = ("Flat_Searcher finished with 0 listings today. "
               "Flat digest not updated. Check scrapers / site availability. Next steps?")
        _inject_chat(msg)
        return msg

    hist_rows, seen_deals, last_digest = _load_training_state(all_listings, today)
    status_note = scoring.model_status(hist_rows)
    print(f"[main] {status_note}")
    scored_all = scoring.score_and_rank(all_listings, hist_rows, top_n=None)
    display_scored = scoring.cap_scored(scored_all)
    flat_stats = _annotate_district_medians(all_listings, price_data, today)

    main_deals, still_active = classify.classify(
        display_scored, seen_deals, last_digest, today=today)
    comparison_html = classify.comparison_header(display_scored, last_digest)
    n_main = sum(len(v) for v in main_deals.values())
    n_still = sum(len(v) for v in still_active.values())
    print(f"[main] classified: {n_main} main (new/changed/reappeared), "
          f"{n_still} still active from yesterday")

    map_markers, prev_active, prev_bids = _build_map_and_relisted(
        all_listings, auctions, scored_all)
    newest_html, near_school_html, auctions_html, city_median_ppu = (
        _build_flat_sections(all_listings, auctions, main_deals,
                             price_data, prev_bids, today))
    market_pulse = _save_market_stats(
        flat_stats, all_listings, today, city_median_ppu)
    gone_rows, gone_html = _update_gone_state(
        all_listings, auctions, prev_active, source_counts, auctions_failed,
        price_data, today, digest_issues)

    _path, info = _save_flat_digest(
        main_deals, still_active, comparison_html, status_note, price_data,
        map_markers, newest_html, near_school_html, auctions_html, scored_all,
        all_listings, gone_html, source_counts, digest_issues, auctions,
        auctions_failed, gone_rows, market_pulse, today)

    website.build(today=today)
    history.update_seen_deals(display_scored, seen_deals, today=today)
    history.save_last_digest(display_scored, today)

    _elapsed = time.monotonic() - _t0
    print(f"[main] total run time {_elapsed:.0f}s")
    msg = (f"Flat_Searcher run {today} complete ({_elapsed:.0f}s): "
           f"scraped {len(all_listings)}, surfaced {n_main} new/changed + "
           f"{n_still} still-active deals. {info}. Scoring: {status_note}."
           f"{(' ' + car_status) if car_status else ''}"
           f"{(' ' + job_status) if job_status else ''} Feedback or next steps?")
    _inject_chat(msg)
    return msg

if __name__ == "__main__":
    out = run()
    sys.exit(0)
