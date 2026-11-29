# -*- coding: utf-8 -*-
"""
Car digest orchestration — produces the HTML page for docs/cars.html.

run() -> status string:
  1. Scrape ss.com (/lv/ only) and pp.lv, catching each source separately so
     one outage does not kill the other.
  2. Keep only listings passing car_value.eligible (per-source raw/eligible
     counts and drop reasons are recorded for the digest). A source that
     raises OR yields zero eligible listings is marked failed for this run.
  3. Cross-source dedupe BEFORE scoring (car_value.dedupe_car_listings).
  4. Score all affordable candidates against comparable current asking
     prices (car_value.score_and_rank).
  5. Annotate NEW / PRICE DROP / STILL ACTIVE / REAPPEARED badges from
     data/car_seen.json, save data/digests/cars_YYYY-MM-DD.html, then update
     the seen state (only when at least one source produced eligible data).
"""
import os
import time
import traceback
from datetime import date, timedelta

import config
import car_value
import car_digest
import car_market
import gone
import health
import utils
from scrapers import car_ss, car_pp

SOURCES = (("ss.com", car_ss), ("pp.lv", car_pp))


def enrich_inspection(listings, today):
    """Attach 'inspection' ('YYYY-MM', '' = none stated, None = unknown)
    to ss.com listings — the tehniskā apskate month lives on ad detail
    pages only, so results are cached per ad id and fetches are capped
    per run. pp.lv ads can't be read without a browser; they stay
    unknown."""
    cache = utils.read_json(config.CAR_TA_CACHE_JSON, {})
    fresh_cutoff = (date.fromisoformat(str(today)[:10])
                    - timedelta(days=config.CAR_TA_CACHE_DAYS)).isoformat()
    fetched = 0
    for l in listings:
        if l.get("inspection") is not None:
            continue
        key = utils.listing_key(l)
        entry = cache.get(key)
        if entry and (entry.get("f") or "") >= fresh_cutoff:
            l["inspection"] = entry.get("ta")
            continue
        if (l.get("source") != "ss.com" or not l.get("url")
                or fetched >= config.CAR_TA_MAX_FETCHES):
            continue
        try:
            ta = car_ss.fetch_inspection(l.get("url"))
        except car_ss.SourceBlocked as e:
            print(f"[cars] inspection fetch blocked: {e}")
            break
        except Exception as e:
            print(f"[cars] inspection fetch skipped for {key}: {e}")
            continue
        fetched += 1
        l["inspection"] = ta
        cache[key] = {"ta": ta, "f": str(today)[:10]}
    stale = [k for k, v in cache.items()
             if (v.get("f") or "") < fresh_cutoff]
    for k in stale:
        del cache[k]
    # Skip the write when nothing changed — otherwise every run (and every
    # cars.run() test that didn't fetch at all) rewrites the cache file.
    if fetched or stale:
        utils.write_json(config.CAR_TA_CACHE_JSON, cache, indent=None)
    if fetched:
        print(f"[cars] fetched tehniskā apskate for {fetched} ad(s)")


# ---------------------------------------------------------------------------
# car_seen.json — v2 compact layout (short keys, dates as day-offsets from
# _SEEN_EPOCH). Both files are rewritten daily into git history; the v1
# key/value format duplicated its six long key names on every one of ~7k
# entries. _read_seen() migrates v1 transparently on load.
# ---------------------------------------------------------------------------
_SEEN_EPOCH = date(2026, 1, 1)


def _new_seen_entry(today):
    """Fresh car_seen entry — the shape _read_seen() reconstructs for v2
    rows. One home so the write path can't drift from the read path."""
    return {"first_seen": today, "last_seen": today, "last_price": None,
            "last_shown": None, "first_shown": None, "prices": []}


def _seen_day(iso):
    """ISO date -> int days since _SEEN_EPOCH (None/unparseable -> None)."""
    try:
        return (date.fromisoformat(str(iso)) - _SEEN_EPOCH).days if iso else None
    except (ValueError, TypeError):
        return None


def _seen_iso(n):
    """Day offset -> ISO date (None -> None)."""
    try:
        return (_SEEN_EPOCH + timedelta(days=int(n))).isoformat() \
            if n is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _read_seen(path=None):
    """Load car_seen.json as the familiar {key: {first_seen, last_seen,
    last_price, last_shown, first_shown, prices}} dict. Reads the compact
    v2 layout and the old verbose one transparently."""
    data = utils.read_json(path or config.CAR_SEEN_JSON, {})
    if data.get("v") != 2:
        return data
    seen = {}
    for key, e in (data.get("entries") or {}).items():
        seen[key] = {
            "first_seen": _seen_iso(e.get("fs")),
            "last_seen": _seen_iso(e.get("ls")),
            "last_price": e.get("lp"),
            "last_shown": _seen_iso(e.get("lw")),
            "first_shown": _seen_iso(e.get("fw")),
            "prices": [[_seen_iso(p[0]), p[1]]
                       for p in (e.get("pr") or []) if len(p) == 2],
        }
    return seen


def _write_seen(seen, path=None):
    """Persist seen state in the v2 layout."""
    entries = {}
    for key, e in seen.items():
        entries[key] = {
            "fs": _seen_day(e.get("first_seen")),
            "ls": _seen_day(e.get("last_seen")),
            "lp": e.get("last_price"),
            "lw": _seen_day(e.get("last_shown")),
            "fw": _seen_day(e.get("first_shown")),
            "pr": [[_seen_day(p[0]), p[1]]
                    for p in (e.get("prices") or [])
                    if isinstance(p, (list, tuple)) and len(p) == 2],
        }
    # Compact JSON (no indent): car_seen is ~1 MB pretty-printed and is
    # rewritten daily into git history.
    utils.write_json(path or config.CAR_SEEN_JSON,
                     {"v": 2, "entries": entries}, indent=None)


def load_snapshot(path=None):
    """Yesterday's market snapshot as {"date": ..., "listings": [...]}.
    Reads both the old {"listings": [dict, ...]} layout and the columnar
    v2 one ({v: 2, fields: [...], rows: [[...]]})."""
    data = utils.read_json(path or config.CAR_MARKET_SNAPSHOT_JSON, {})
    if data.get("v") == 2:
        fields = data.get("fields") or []
        return {"date": data.get("date"),
                "listings": [dict(zip(fields, row))
                             for row in data.get("rows") or []],
                # RELISTED detection needs this; dropping it silently
                # killed the feature every run after the first.
                "recent_gone": data.get("recent_gone")}
    return data


def _badge(entry, price, today=None):
    """Badge for a qualified listing based on its previous shown state."""
    today = utils.today_iso(today)
    yesterday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
    if not entry or not entry.get("last_shown"):
        return "NEW"
    prev = entry.get("last_price")
    try:
        prev_f = float(prev) if prev is not None else None
        price_f = float(price) if price is not None else None
    except (TypeError, ValueError):
        prev_f = price_f = None
    if prev_f and price_f is not None \
            and price_f <= prev_f * (1 - config.PRICE_DROP_MIN_PCT / 100.0):
        return "PRICE DROP"
    if entry["last_shown"] == today and (
            entry.get("first_shown") == today
            or ("first_shown" not in entry
                and entry.get("first_seen") == today)):
        return "NEW"
    if prev_f is not None and price_f == prev_f \
            and entry["last_shown"] in (today, yesterday):
        return "STILL ACTIVE"
    return "REAPPEARED"


def _save_digest(html_text, today):
    path = os.path.join(config.DIGEST_DIR, f"cars_{today}.html")
    utils.write_text(path, html_text)  # makedirs inside write_text
    return path


def _filter_eligible_cars(raw, source_errors, today):
    """Apply eligibility rules and aggregate per-source/drop statistics."""
    source_counts = {}
    drop_reasons = {}
    eligible_listings = []
    for name, items in raw.items():
        n_ok = 0
        for l in items:
            if car_value.eligible(l, today=today):
                eligible_listings.append(l)
                n_ok += 1
            else:
                reason = car_value.ineligible_reason(l, today=today)
                drop_reasons[reason] = drop_reasons.get(reason, 0) + 1
        source_counts[name] = {"raw": len(items), "eligible": n_ok}
        if n_ok == 0 and name not in source_errors:
            source_errors[name] =                 "no eligible car listings (source may be empty or parser changed)"
    source_counts["_drop_reasons"] = drop_reasons
    return eligible_listings, source_counts, source_errors


def _apply_car_outage_streaks(source_errors, today):
    """Annotate persistent source outages using the shared health state."""
    car_ok = {f"cars:{n}": n not in source_errors for n, _ in SOURCES}
    for key, days in health.update_streaks(car_ok, today).items():
        src = key.split(":", 1)[1]
        if src in source_errors:
            source_errors[src] += f" · down {days}d in a row"
        print(f"[health] ISSUE outage_streak:{key}: {days} days")
    return source_errors


def _car_gone_and_relisted(deduped, prev_snapshot, source_errors):
    """Diff snapshots, guard partial scrapes, and reattach relisted history."""
    ok_source_names = {n for n, _ in SOURCES if n not in source_errors}
    today_keys = {utils.listing_key(l) for l in deduped}
    prev_car_rows = gone.car_snapshot_rows(prev_snapshot.get("listings"))
    gone_car_rows = gone.gone_rows(
        prev_car_rows, today_keys, ok_source_names, config.CAR_GONE_MAX_ROWS)
    spike = health.gone_spike_issue(prev_car_rows, gone_car_rows)
    if spike:
        source_errors[spike[0]] = spike[1]
        print(f"[health] ISSUE gone_spike (cars): {spike[1]}")

    # RELISTED — a car that vanished recently and is back under a new ad id.
    # Reposting wipes the visible price trail, so reattach the prior ask
    # before scoring copies are made.
    prev_snapshot_keys = {r.get("k") for r in prev_car_rows}
    relisted = gone.find_car_relisted(
        deduped, prev_snapshot_keys, prev_snapshot.get("recent_gone"))
    for l in deduped:
        r = relisted.get(utils.listing_key(l))
        if r:
            l["_relisted"] = {"p": r.get("p"), "gone": r.get("gone")}
    return prev_car_rows, gone_car_rows


def _enrich_and_snapshot_cars(qualified, deduped, prev_snapshot,
                              gone_car_rows, today):
    """Fetch inspection data, propagate it, and persist today's snapshot."""
    # Fetching is capped, so only qualified rows are enriched; values are then
    # copied onto same-key market rows used by the browser custom view.
    enrich_inspection(qualified, today)
    insp = {utils.listing_key(l): l["inspection"] for l in qualified
            if l.get("inspection") is not None}
    for l in deduped:
        if l.get("inspection") is None:
            v = insp.get(utils.listing_key(l))
            if v is not None:
                l["inspection"] = v

    utils.write_json(config.CAR_MARKET_SNAPSHOT_JSON,
                     {"v": 2, "date": today,
                      "fields": list(config.CAR_SNAPSHOT_FIELDS),
                      "rows": [[l.get(f) for f in config.CAR_SNAPSHOT_FIELDS]
                               for l in deduped],
                      "recent_gone": gone.recent_gone_rows(
                          prev_snapshot.get("recent_gone"), gone_car_rows,
                          today,
                          live_rows=gone.car_snapshot_rows(deduped))},
                     indent=None)


def _update_car_seen_state(qualified, deduped, assessed, today):
    """Update seen state, compute badges, and expose price trails on rows."""
    seen = _read_seen()
    badges = {}
    for l in qualified:
        key = utils.listing_key(l)
        badges[key] = _badge(seen.get(key), l.get("price_eur"), today)

    for l in deduped:
        key = utils.listing_key(l)
        entry = seen.setdefault(key, _new_seen_entry(today))
        entry["last_seen"] = today
        entry["last_price"] = l.get("price_eur")
        # One [date, price] point per changed sighting; same-day reruns update
        # today's point instead of appending duplicates.
        try:
            price = float(l.get("price_eur"))
        except (TypeError, ValueError):
            price = None
        hist = entry.setdefault("prices", [])
        if price is not None:
            if hist and hist[-1][0] == today:
                hist[-1][1] = price
            elif not hist or hist[-1][1] != price:
                hist.append([today, price])
        del hist[:-config.CAR_PRICE_HISTORY_MAX_POINTS]
    for l in qualified:
        entry = seen[utils.listing_key(l)]
        entry["first_shown"] = (entry.get("first_shown")
                                or entry.get("last_shown") or today)
        entry["last_shown"] = today
    # score_and_rank returns copies, so annotate both market rows and scored
    # rows for the embedded browser data.
    for l in deduped + assessed:
        entry = seen.get(utils.listing_key(l))
        if entry:
            l["_first_seen"] = entry.get("first_seen")
            l["_price_hist"] = entry.get("prices") or []
    return seen, badges


def _save_car_market_stats(deduped, qualified, today):
    """Persist market model stats and return the digest pulse summary."""
    pool_median = utils.median(
        [utils.to_float(l.get("price_eur")) for l in deduped
         if l.get("price_eur")])
    car_market.save_stats(
        car_market.compute_market_stats(deduped, qualified, today),
        today, len(deduped), pool_median=pool_median)
    if not pool_median:
        return None
    all_hist = car_market.load_history().get("_all", [])
    ads_idx = 2
    ads_prev = (all_hist[-2][ads_idx]
                if len(all_hist) > 1 and len(all_hist[-2]) > ads_idx
                else None)
    return {"median": pool_median,
            "delta": utils.delta_7d(all_hist),
            "ads": len(deduped),
            "ads_delta": (len(deduped) - ads_prev
                          if ads_prev is not None else None)}


def _save_car_digest_and_seen(qualified, assessed, source_counts,
                              source_errors, badges, deduped, gone_car_rows,
                              seen, car_pulse, today):
    """Render/save the digest, prune stale seen entries, and persist state."""
    html_text = car_digest.build_html(
        qualified, assessed, source_counts, source_errors, badges, today,
        market=deduped, gone=gone_car_rows, seen=seen, market_pulse=car_pulse)
    path = _save_digest(html_text, today)
    cutoff = (date.fromisoformat(str(today)[:10])
              - timedelta(days=config.CAR_SEEN_TTL_DAYS)).isoformat()
    stale = [k for k, v in seen.items()
             if (v.get("last_seen") or v.get("first_seen") or "") < cutoff]
    for k in stale:
        del seen[k]
    _write_seen(seen)
    return path


def _scrape_car_sources(today=None):
    """Scrape all car sources with source-specific retry policy."""
    raw = {}
    source_errors = {}
    for name, scraper in SOURCES:
        # pp.lv is a Playwright browser session with no internal retry — one
        # second chance so a transient navigation failure doesn't cost a day.
        attempts = 2 if name == "pp.lv" else 1
        for attempt in range(attempts):
            try:
                try:
                    raw[name] = scraper.scrape(today=today)
                except TypeError:
                    raw[name] = scraper.scrape()
                break
            except Exception as e:
                if attempt + 1 < attempts:
                    print(f"[cars] {name} scrape failed ({e}); "
                          f"retrying in {config.CAR_PP_RETRY_DELAY_SECONDS} s")
                    time.sleep(config.CAR_PP_RETRY_DELAY_SECONDS)
                    continue
                raw[name] = []
                source_errors[name] = f"{type(e).__name__}: {e}"
                print(f"[cars] {name} scrape failed: {e}")
                traceback.print_exc()
    return raw, source_errors


def run(today=None):
    """Daily car scan. Returns a status string."""
    config.validate_config_or_raise()
    today = utils.today_iso(today)
    print(f"[cars] car scan {today}")

    raw, source_errors = _scrape_car_sources(today)

    eligible_listings, source_counts, source_errors = _filter_eligible_cars(
        raw, source_errors, today)
    source_errors = _apply_car_outage_streaks(source_errors, today)

    ok_sources = [n for n, _ in SOURCES if n not in source_errors]
    if not ok_sources:
        html_text = car_digest.build_html([], [], source_counts, source_errors,
                                          {}, today)
        path = _save_digest(html_text, today)
        msg = (f"cars: both sources failed "
               f"({'; '.join(f'{k}: {v}' for k, v in source_errors.items())}); "
               f"error page saved to {path}")
        print(f"[cars] {msg}")
        return msg

    prev_snapshot = load_snapshot()  # before we overwrite: yesterday's ids
                                   # feed the "gone since yesterday" section

    deduped, n_merged = car_value.dedupe_car_listings(eligible_listings)
    if n_merged:
        print(f"[cars] merged {n_merged} cross-source duplicate(s)")

    _prev_car_rows, gone_car_rows = _car_gone_and_relisted(
        deduped, prev_snapshot, source_errors)

    qualified, assessed = car_value.score_and_rank(deduped)

    _enrich_and_snapshot_cars(
        qualified, deduped, prev_snapshot, gone_car_rows, today)

    seen, badges = _update_car_seen_state(
        qualified, deduped, assessed, today)

    car_pulse = _save_car_market_stats(deduped, qualified, today)

    health.check_cars(source_counts, source_errors)
    path = _save_car_digest_and_seen(
        qualified, assessed, source_counts, source_errors, badges, deduped,
        gone_car_rows, seen, car_pulse, today)

    counts = ", ".join(f"{n} {source_counts[n]['raw']}->{source_counts[n]['eligible']}"
                       for n, _ in SOURCES)
    msg = (f"cars: {counts} eligible; {len(qualified)} qualifying deals, "
           f"{len(assessed)} assessed; digest saved to {path}")
    if source_errors:
        msg += "; outage: " + "; ".join(f"{k}: {v}" for k, v in source_errors.items())
    print(f"[cars] {msg}")
    return msg
