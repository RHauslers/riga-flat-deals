
// Runs after the DOM is ready: the budget input lives in the body
// element, below this script in the head, so it does not exist at parse
// time. (No literal '<body>' here — website._inject_nav searches for it.)
function __carBudgetInit() {
  var dataEl = document.getElementById('car-market-data');
  var input = document.getElementById('car-budget-input');
  var statusEl = document.getElementById('car-budget-status');
  var defaultView = document.getElementById('car-default-view');
  var customView = document.getElementById('car-custom-view');
  if (!dataEl || !input || !defaultView || !customView) return;
  var payload = JSON.parse(dataEl.textContent);
  var cfg = payload.config, F = payload.fields, idx = {};
  F.forEach(function (f, i) { idx[f] = i; });
  // Dictionary-encoded string columns -> real strings, before any reads.
  if (payload.dict) {
    Object.keys(payload.dict).forEach(function (f) {
      var i = idx[f], dict = payload.dict[f];
      payload.rows.forEach(function (r) {
        if (r[i] != null) r[i] = dict[r[i]];
      });
    });
  }
  var thisYear = cfg.runYear || new Date().getFullYear();
  var thisMonth = cfg.runMonth || (new Date().getMonth() + 1);
  var makeSel = document.getElementById('car-filter-make');
  var fuelSel = document.getElementById('car-filter-fuel');
  var gbSel = document.getElementById('car-filter-gearbox');
  var bodySel = document.getElementById('car-filter-body');
  var yearInput = document.getElementById('car-filter-year');
  var kmInput = document.getElementById('car-filter-km');
  var modelInput = document.getElementById('car-filter-model');
  var minInput = document.getElementById('car-filter-min');
  var taChk = document.getElementById('car-filter-ta');

  // 'Passat B7' / 'passat-b7' / 'passat b7' must all match: compare on
  // alphanumeric-only lowercase forms.
  function norm(s) {
    return String(s == null ? '' : s).toLowerCase().replace(/[^a-z0-9]/g, '');
  }

  function median(arr) {
    var s = arr.slice().sort(function (a, b) { return a - b; });
    var n = s.length;
    if (!n) return 0;
    return n % 2 ? s[(n - 1) / 2] : (s[n / 2 - 1] + s[n / 2]) / 2;
  }

  function taMonthsLeft(ta) {
    var m = String(ta || '').match(/^(\d{4})-(\d{2})$/);
    if (!m) return null;
    return (parseInt(m[1], 10) - thisYear) * 12 + (parseInt(m[2], 10) - thisMonth);
  }

  // eligible(): the market band [minPrice, compMax] with usable specs
  function eligible(r) {
    var p = r[idx.price_eur], y = r[idx.year], m = r[idx.mileage_km];
    var maxY = cfg.maxYear || (thisYear + 1);
    if (p == null || p < cfg.minPrice || p > cfg.compMax) return false;
    if (y == null || y < cfg.minYear || y > maxY) return false;
    if (m == null || m < 0 || m > cfg.maxMileage) return false;
    if (!r[idx.make] || !r[idx.model]) return false;
    if (cfg.fuels.indexOf(r[idx.fuel]) < 0) return false;
    if (r[idx.fuel] !== 'electric' && !(r[idx.engine_l] > 0)) return false;
    return true;
  }

  var market = payload.rows.filter(eligible);
  var groups = {};
  market.forEach(function (r) {
    var k = r[idx.make] + '|' + r[idx.model] + '|' + r[idx.fuel];
    (groups[k] = groups[k] || []).push(r);
  });

  // Fill the make dropdown from today's data.
  if (makeSel) {
    var seen = {};
    market.forEach(function (r) { if (r[idx.make]) seen[r[idx.make]] = 1; });
    Object.keys(seen).sort().forEach(function (m) {
      var o = document.createElement('option');
      o.value = m;
      o.textContent = m.charAt(0).toUpperCase() + m.slice(1);
      makeSel.appendChild(o);
    });
  }

  // Filters narrow which listings may become candidates; the comparable
  // pools still cover the whole market (same rule as the budget itself).
  function readFilters() {
    return {
      make: makeSel && makeSel.value ? makeSel.value : '',
      model: modelInput && modelInput.value ? modelInput.value : '',
      fuel: fuelSel && fuelSel.value ? fuelSel.value : '',
      gearbox: gbSel && gbSel.value ? gbSel.value : '',
      body: bodySel && bodySel.value ? bodySel.value : '',
      minYear: yearInput ? (parseInt(yearInput.value, 10) || 0) : 0,
      maxKm: kmInput ? (parseInt(kmInput.value, 10) || 0) : 0,
      minPrice: minInput ? (parseInt(minInput.value, 10) || 0) : 0,
      validTa: !!(taChk && taChk.checked)
    };
  }

  function anyFilterSet(f) {
    return !!(f.make || f.model || f.fuel || f.gearbox || f.body ||
              f.minYear || f.maxKm || f.minPrice || f.validTa);
  }

  function passesFilters(r, f) {
    if (f.make && r[idx.make] !== f.make) return false;
    if (f.model && norm(r[idx.model]).indexOf(norm(f.model)) < 0)
      return false;
    if (f.minPrice && (r[idx.price_eur] == null ||
                       r[idx.price_eur] < f.minPrice)) return false;
    if (f.fuel && r[idx.fuel] !== f.fuel) return false;
    if (f.gearbox && r[idx.gearbox] !== f.gearbox) return false;
    if (f.body && r[idx.body] !== f.body) return false;
    if (f.minYear && (r[idx.year] == null || r[idx.year] < f.minYear)) return false;
    if (f.maxKm && (r[idx.mileage_km] == null || r[idx.mileage_km] > f.maxKm)) return false;
    if (f.validTa) {
      var ml = taMonthsLeft(r[idx.inspection]);
      if (ml === null || ml < 0) return false;
    }
    return true;
  }

  function comparable(a, b) {
    if (a[idx.source] === b[idx.source] && a[idx.id] === b[idx.id]) return false;
    if (Math.abs(a[idx.year] - b[idx.year]) > cfg.yearTol) return false;
    if (Math.abs(a[idx.mileage_km] - b[idx.mileage_km]) > cfg.mileageTol) return false;
    if (a[idx.gearbox] && b[idx.gearbox] && a[idx.gearbox] !== b[idx.gearbox]) return false;
    if (a[idx.body] && b[idx.body] && a[idx.body] !== b[idx.body]) return false;
    var ea = a[idx.engine_l], eb = b[idx.engine_l];
    if (ea == null || eb == null) {
      return a[idx.fuel] === 'electric' && b[idx.fuel] === 'electric';
    }
    return Math.abs(ea - eb) <= cfg.engineTol;
  }

  function compute(maxPrice, filters) {
    filters = filters || {};
    var out = [];
    market.forEach(function (r) {
      var price = r[idx.price_eur];
      if (price > maxPrice) return;  // candidate gate (custom budget)
      if (!passesFilters(r, filters)) return;  // make/fuel/gearbox/year/km
      var group = groups[r[idx.make] + '|' + r[idx.model] + '|' + r[idx.fuel]] || [];
      var peers = group.filter(function (p) { return comparable(r, p); });
      var item = { r: r, comps: peers.length, score: null, good: false };
      if (peers.length >= cfg.minComps) {
        var med = median(peers.map(function (p) { return p[idx.price_eur]; }));
        var savings = med - price;
        var discount = 100 * savings / med;
        var medY = median(peers.map(function (p) { return p[idx.year]; }));
        var medM = median(peers.map(function (p) { return p[idx.mileage_km]; }));
        var mAdj = Math.max(-cfg.mileagePoints, Math.min(cfg.mileagePoints,
          cfg.mileagePoints * (medM - r[idx.mileage_km]) / cfg.mileageTol));
        var yAdj = Math.max(-cfg.yearPoints * cfg.yearTol, Math.min(cfg.yearPoints * cfg.yearTol,
          cfg.yearPoints * (r[idx.year] - medY)));
        item.median = med;
        item.savings = savings;
        item.discount = discount;
        item.score = Math.max(0, Math.min(cfg.scoreMax,
          Math.round(cfg.scoreCenter + cfg.discountMult * discount + mAdj + yAdj)));
        item.poolYear = Math.round(medY);
        item.poolMileage = Math.round(medM);
        item.good = discount >= cfg.goodDiscount && savings >= cfg.goodSavings;
      }
      out.push(item);
    });
    // All matching candidates are returned (not only qualifying ones) —
    // a filtered view that shows "0 qualifying" without the rest of the
    // market is misleading: e.g. every Passat at market price.
    return out.sort(function (a, b) {
      return ((b.score == null ? -1 : b.score) - (a.score == null ? -1 : a.score)) ||
             ((b.savings || 0) - (a.savings || 0)) ||
             (a.r[idx.price_eur] - b.r[idx.price_eur]);
    });
  }

  function fmtEur(v) {
    return v == null ? '—' : '€' + Math.round(v).toLocaleString('en-US');
  }

  var refNowMs = Math.max(Date.now(),
    (cfg && cfg.runDate) ? (Date.parse(String(cfg.runDate) + 'T00:00:00Z') || 0) : 0);

  // Tiny price-trail sparkline (shared with FLAT_BUDGET_JS).
  function sparkEl(hist) {
    if (typeof document.createElementNS === 'undefined') return null;
    var pts = [];
    (hist || []).forEach(function (h) {
      var v = Number(h[1]);
      if (!isNaN(v)) pts.push(v);
    });
    if (pts.length < 2) return null;
    var w = 64, h = 16;
    var lo = Math.min.apply(null, pts), hi = Math.max.apply(null, pts);
    var span = hi - lo;
    var coords = pts.map(function (v, i) {
      var y = span === 0 ? (h / 2) : (h - 3 - (v - lo) / span * (h - 6));
      return (i * (w - 4) / (pts.length - 1) + 2).toFixed(1) + ',' + y.toFixed(1);
    }).join(' ');
    var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('width', w); svg.setAttribute('height', h);
    svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h);
    svg.style.verticalAlign = '-3px'; svg.style.marginLeft = '4px';
    var pl = document.createElementNS('http://www.w3.org/2000/svg', 'polyline');
    pl.setAttribute('points', coords); pl.setAttribute('fill', 'none');
    pl.setAttribute('stroke', pts[pts.length - 1] < pts[0] ? 'var(--bad)'
      : (pts[pts.length - 1] > pts[0] ? 'var(--good)' : 'var(--muted)'));
    pl.setAttribute('stroke-width', '1.5');
    svg.appendChild(pl);
    return svg;
  }

  // 'seen N d' + '€5,500 → €4,900' line (matches _history_html in Python).
  function appendHistory(td, r) {
    var bits = [];
    var first = r[idx._first_seen];
    if (first) {
      var t = Date.parse(String(first) + 'T00:00:00Z');
      if (!isNaN(t)) {
        var days = Math.max(0, Math.round((refNowMs - t) / 86400000));
        bits.push(days > 0 ? 'seen ' + days + ' d' : 'seen today');
      }
    }
    var hist = r[idx._price_hist] || [];
    if (hist.length >= 2) {
      var tail = hist.slice(-4).map(function (h) { return fmtEur(h[1]); });
      bits.push((hist.length > 4 ? '… ' : '') + tail.join(' → '));
    }
    if (!bits.length) return;
    td.appendChild(document.createElement('br'));
    var s = document.createElement('span');
    s.style.color = 'var(--muted)'; s.style.fontSize = '12px';
    s.textContent = bits.join(' · ');
    td.appendChild(s);
    var spark = sparkEl(hist);
    if (spark) td.appendChild(spark);
  }

  // Port of utils.car_motivated + is_motivated — same rules, same data
  // (_price_hist/_first_seen are embedded fields).
  function motivatedInfo(r) {
    var pts = [];
    // a reposted ad's wiped trail is re-attached as the first point —
    // mirrors utils.car_motivated's _relisted handling.
    var rel = r[idx._relisted];
    if (rel && rel.p != null && !isNaN(Number(rel.p))) {
      pts.push(Number(rel.p));
    }
    (r[idx._price_hist] || []).forEach(function (h) {
      var v = Number(h[1]);
      if (!isNaN(v)) pts.push(v);
    });
    var nDrops = 0;
    for (var i = 1; i < pts.length; i++) {
      if (pts[i] < pts[i - 1]) nDrops++;
    }
    var drop = (pts.length >= 2 && pts[pts.length - 1] < pts[0])
      ? pts[0] - pts[pts.length - 1] : 0;
    var days = 0;
    var first = r[idx._first_seen];
    if (first) {
      var t = Date.parse(String(first) + 'T00:00:00Z');
      if (!isNaN(t)) days = Math.max(0, Math.round((refNowMs - t) / 86400000));
    }
    if (!drop && !nDrops) return null;
    var seen = {}, distinct = 0;
    pts.forEach(function (v) { if (!seen[v]) { seen[v] = 1; distinct++; } });
    var why = [];
    if (days >= cfg.motStaleDays) why.push('seen ' + days + ' days');
    if (nDrops >= cfg.motMinTrailDrops) why.push(nDrops + ' cuts');
    return {
      drop: drop,
      motivated: drop >= cfg.motMinDropEur && why.length > 0,
      why: why,
      atLow: pts.length > 0 && distinct > 1 &&
             pts[pts.length - 1] <= Math.min.apply(null, pts)
    };
  }

  function appendBadge(td, cls, text, tip) {
    var s = document.createElement('span');
    s.className = 'badge ' + cls;
    if (tip) s.title = tip;
    s.textContent = text;
    td.appendChild(document.createTextNode(' '));
    td.appendChild(s);
  }

  function cell(text, sortVal, alignRight) {
    var td = document.createElement('td');
    td.style.padding = '6px';
    if (alignRight) td.style.textAlign = 'right';
    if (sortVal !== undefined && sortVal !== null) {
      td.setAttribute('data-sort', sortVal);
    }
    td.textContent = text;
    return td;
  }

  function describeFilters(f) {
    var parts = [];
    if (f.make) parts.push('make=' + f.make);
    if (f.model) parts.push('model ~' + f.model);
    if (f.fuel) parts.push('fuel=' + f.fuel);
    if (f.gearbox) parts.push('gearbox=' + f.gearbox);
    if (f.body) parts.push('body=' + f.body);
    if (f.minYear) parts.push('year ≥' + f.minYear);
    if (f.maxKm) parts.push('km ≤' + f.maxKm.toLocaleString('en-US'));
    if (f.minPrice) parts.push('min €' + f.minPrice.toLocaleString('en-US'));
    if (f.validTa) parts.push('valid TA');
    return parts.join(', ');
  }

  function taCell(ta) {
    var td = document.createElement('td');
    td.style.padding = '6px';
    td.style.textAlign = 'center';
    if (ta == null) {
      td.setAttribute('data-sort', '-1');
      td.textContent = '—';
      return td;
    }
    if (ta === '') {
      td.setAttribute('data-sort', '0');
      td.style.color = 'var(--bad)';
      td.title = 'Ad states no valid tehniskā apskate';
      td.textContent = 'none';
      return td;
    }
    var m = String(ta).match(/^(\d{4})-(\d{2})$/);
    if (!m) {
      td.setAttribute('data-sort', '-1');
      td.textContent = '—';
      return td;
    }
    var sort = parseInt(m[1], 10) * 100 + parseInt(m[2], 10);
    var disp = m[2] + '.' + m[1];
    var ml = taMonthsLeft(ta);
    td.setAttribute('data-sort', String(sort));
    td.textContent = disp;
    if (ml < 0) {
      td.style.color = 'var(--bad)';
      td.title = 'Tehniskā apskate has expired ' + disp;
    } else if (ml <= 2) {
      td.style.color = 'var(--warn)';
      td.title = 'Tehniskā apskate lapses soon ' + disp;
    } else if (ml >= (cfg.longTaMonths || 10)) {
      td.style.color = 'var(--good)';
      td.style.fontWeight = '600';
      td.title = 'Fresh tehniskā apskate valid to ' + disp;
    } else {
      td.title = 'Tehniskā apskate valid to ' + disp;
    }
    return td;
  }

  function render(items, qualified, maxPrice, defaultCeiling, filters) {
    customView.innerHTML = '';
    var fdesc = filters ? describeFilters(filters) : '';
    var h2 = document.createElement('h2');
    h2.textContent = (defaultCeiling
      ? 'Within the default €' + maxPrice.toLocaleString('en-US') + ' ceiling'
      : 'Within your €' + maxPrice.toLocaleString('en-US') + ' budget') +
      (fdesc ? ' · ' + fdesc : '') +
      ' — ' + qualified.length + ' qualifying deal(s)' +
      (items.length > qualified.length
        ? ' of ' + items.length + ' matching' : '');
    customView.appendChild(h2);
    var note = document.createElement('p');
    note.className = 'note';
    note.textContent = 'Every matching listing from the market snapshot (' +
      market.length + ' eligible), scored against its comparable pool — ' +
      'green score = qualifying deal, “—” = too few comps to appraise. ' +
      'Motivated-seller chips, cross-source links and TA months carry over.';
    customView.appendChild(note);
    if (!items.length) {
      var p = document.createElement('p');
      p.textContent = 'No matching listing within this budget today.';
      customView.appendChild(p);
      return;
    }
    var table = document.createElement('table');
    table.id = 'car-custom-table';
    var headers = ['Listing', 'Asking', 'Median ask', 'Comps', 'Discount €', 'Discount %', 'Score', 'TA'];
    var hr = document.createElement('tr');
    hr.style.background = 'var(--line)';
    headers.forEach(function (name, col) {
      var th = document.createElement('th');
      th.className = 'sort-th';
      th.style.padding = '6px';
      if (col === 0) th.style.textAlign = 'left';
      th.textContent = name;
      th.onclick = (function (c) {
        return function () { sortTable('car-custom-table', c); };
      })(col);
      hr.appendChild(th);
    });
    table.appendChild(hr);
    items.forEach(function (item) {
      var r = item.r;
      var tr = document.createElement('tr');
      var rKey = (r[idx.source] || '') + ':' + (r[idx.id] || '');
      if (rKey !== ':') tr.setAttribute('id', 'r-' + rKey);
      var td = document.createElement('td');
      td.style.padding = '6px';
      td.setAttribute('data-sort', r[idx.make] + ' ' + r[idx.model]);
      var star = document.createElement('button');
      star.type = 'button';
      star.className = 'watch-star';
      star.setAttribute('data-key', rKey);
      star.setAttribute('data-label',
        (String(r[idx.make] || '') + ' ' + String(r[idx.model] || ''))
          .replace(/-/g, ' ').trim() || 'car');
      star.setAttribute('data-price', r[idx.price_eur]);
      star.setAttribute('data-url', r[idx.url] || '');
      star.title = 'Watch this listing';
      star.textContent = '☆';
      td.appendChild(star);
      td.appendChild(document.createTextNode(' '));
      td.appendChild(document.createTextNode(r[idx.make] + ' ' + r[idx.model]));
      td.appendChild(document.createElement('br'));
      var spec = document.createElement('span');
      spec.style.color = 'var(--muted)';
      spec.style.fontSize = '12px';
      var parts = [r[idx.year], r[idx.fuel],
        r[idx.engine_l] != null ? r[idx.engine_l] + 'L' : '?L',
        r[idx.mileage_km] != null ? Math.round(r[idx.mileage_km] / 1000) + 'k km' : '? km'];
      if (r[idx.gearbox]) parts.push(r[idx.gearbox]);
      if (r[idx.body]) parts.push(r[idx.body]);
      if (r[idx.inspection]) parts.push('TA ' + String(r[idx.inspection]).split('-').reverse().join('.'));
      spec.textContent = parts.join(' · ');
      // Circled M/A/? gearbox marker — same rule as _gearbox_badge().
      var gbx = String(r[idx.gearbox] || '').toLowerCase();
      var gbIsM = gbx.indexOf('man') === 0, gbIsA = gbx.indexOf('aut') === 0;
      var gbEl = document.createElement('span');
      gbEl.className = 'gbadge' + (gbIsA ? ' gb-a' : (gbIsM ? '' : ' gb-unknown'));
      gbEl.title = gbIsM ? 'Manual gearbox'
        : gbIsA ? 'Automatic gearbox' : 'Gearbox not stated in the ad';
      gbEl.textContent = gbIsM ? 'M' : gbIsA ? 'A' : '?';
      td.appendChild(gbEl);
      td.appendChild(spec);
      td.appendChild(document.createElement('br'));
      if (r[idx.url]) {
        var a = document.createElement('a');
        a.href = r[idx.url];
        a.textContent = r[idx.source] || 'ad';
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        td.appendChild(a);
      } else {
        td.appendChild(document.createTextNode(r[idx.source] || ''));
      }
      if (idx.also_on != null && Array.isArray(r[idx.also_on])) {
        r[idx.also_on].forEach(function (ao) {
          if (!ao || !ao.source) return;
          td.appendChild(document.createTextNode(' + '));
          if (ao.url) {
            var aa = document.createElement('a');
            aa.href = ao.url;
            aa.textContent = ao.source;
            aa.target = '_blank';
            aa.rel = 'noopener noreferrer';
            td.appendChild(aa);
          } else {
            td.appendChild(document.createTextNode(ao.source));
          }
        });
      }
      var mot = motivatedInfo(r);
      // _motivated_chip renders nothing when the trail has no net drop —
      // the same gate applies here (an up-then-flat trail hides at_low too).
      if (mot && mot.drop > 0) {
        appendBadge(td, 'b-cheap', '−' + fmtEur(mot.drop),
          'Asking price cut since first seen');
        if (mot.motivated) appendBadge(td, 'b-mot', 'MOTIVATED',
          'Seller may be negotiable: ' + mot.why.join('; '));
        if (mot.atLow) appendBadge(td, 'b-low', 'LOWEST SEEN',
          'Cheapest ask we have ever observed for this car — ' +
          'best moment to offer');
      }
      var rel = r[idx._relisted];
      if (rel && rel.p != null) {
        appendBadge(td, 'b-relist', 'RELISTED · was ' + fmtEur(rel.p),
          'This car was listed before (ad removed ' + (rel.gone || '') +
          '), then reposted');
      }
      if (r[idx.mileage_km] != null && item.poolMileage != null &&
          item.comps >= cfg.minComps &&
          r[idx.mileage_km] <= item.poolMileage * 0.75) {
        appendBadge(td, 'b-cheap', 'LOW KM',
          Math.round(r[idx.mileage_km]).toLocaleString('en-US') +
          ' km vs pool median ~' +
          Math.round(item.poolMileage / 1000) + 'k km');
      }
      var cautions = [];
      if (r[idx.mileage_km] != null && r[idx.mileage_km] >= cfg.highMileageWarn) {
        cautions.push('High mileage — budget for repairs');
      }
      if (r[idx.year] != null && r[idx.year] <= thisYear - cfg.ageWarnYears) {
        cautions.push('Older car — inspect carefully');
      }
      if (cautions.length) {
        td.appendChild(document.createElement('br'));
        var c = document.createElement('span');
        c.style.color = 'var(--bad)';
        c.style.fontSize = '12px';
        c.textContent = cautions.join('; ');
        td.appendChild(c);
      }
      appendHistory(td, r);
      tr.appendChild(td);
      tr.appendChild(cell(fmtEur(r[idx.price_eur]), r[idx.price_eur], true));
      var medTd = cell(fmtEur(item.median), item.median, true);
      if (item.poolYear != null) {
        medTd.appendChild(document.createElement('br'));
        var pn = document.createElement('span');
        pn.style.color = 'var(--muted)';
        pn.style.fontSize = '11px';
        pn.textContent = 'pool ~' + item.poolYear + ' · ~' +
          Math.round(item.poolMileage / 1000) + 'k km';
        medTd.appendChild(pn);
      }
      tr.appendChild(medTd);
      var compsTd = cell(String(item.comps), item.comps, false);
      if (item.comps < cfg.thinPool) {
        compsTd.title = 'Only ' + item.comps + ' comparable ads — ' +
          'the median is less reliable';
        compsTd.style.color = 'var(--warn)';
        compsTd.appendChild(document.createTextNode('~'));
      }
      tr.appendChild(compsTd);
      tr.appendChild(cell(fmtEur(item.savings), item.savings, true));
      tr.appendChild(cell(item.discount != null
        ? item.discount.toFixed(1) + '%' : '—', item.discount, true));
      var scTd = cell(item.score != null ? String(item.score) : '—',
        item.score, false);
      scTd.style.fontWeight = 'bold';
      if (item.good) scTd.style.color = 'var(--good)';
      tr.appendChild(scTd);
      tr.appendChild(taCell(idx.inspection != null ? r[idx.inspection] : null));
      var taVal = idx.inspection != null ? r[idx.inspection] : null;
      var taBad = (taVal === '' || (taVal != null && (taMonthsLeft(taVal) !== null && taMonthsLeft(taVal) < 0)));
      if (item.good && !cautions.length && !taBad) {
        tr.setAttribute('data-heaven', '1');
      }
      table.appendChild(tr);
    });
    customView.appendChild(table);
    if (typeof window !== 'undefined' && window.__carWatchRefresh) {
      window.__carWatchRefresh();
    }
    if (typeof window !== 'undefined' && window.__carHeavenApply) {
      window.__carHeavenApply();
    }
  }

  function syncUrl(rawMax, f) {
    if (typeof history === 'undefined' || !history.replaceState ||
        typeof location === 'undefined') return;
    try {
      var p = new URLSearchParams();
      if (rawMax) p.set('max', rawMax);
      if (f) {
        if (f.make) p.set('make', f.make);
        if (f.model) p.set('model', f.model);
        if (f.minPrice) p.set('min', String(f.minPrice));
        if (f.fuel) p.set('fuel', f.fuel);
        if (f.gearbox) p.set('gearbox', f.gearbox);
        if (f.body) p.set('body', f.body);
        if (f.minYear) p.set('year', String(f.minYear));
        if (f.maxKm) p.set('km', String(f.maxKm));
        if (f.validTa) p.set('ta', '1');
      }
      var q = p.toString();
      history.replaceState(null, '',
        (location.pathname || '') + (q ? '?' + q : '') + (location.hash || ''));
    } catch (e) {}
  }

  function showDefault() {
    customView.style.display = 'none';
    customView.innerHTML = '';
    defaultView.style.display = '';
    if (statusEl) statusEl.textContent = '';
    syncUrl('', null);
  }

  var timer = null;
  function apply() {
    var raw = String(input.value || '').trim();
    var maxPrice = parseInt(raw, 10);
    var filters = readFilters();
    var filtered = anyFilterSet(filters);
    if ((!raw || isNaN(maxPrice)) && !filtered) { showDefault(); return; }
    var defaultCeiling = isNaN(maxPrice);  // filters set, no budget typed
    if (defaultCeiling) maxPrice = cfg.defaultMax;
    maxPrice = Math.max(cfg.minPrice, Math.min(cfg.compMax, maxPrice));
    syncUrl(!defaultCeiling ? String(maxPrice) : '', filters);
    var t0 = (typeof performance !== 'undefined') ? performance.now() : Date.now();
    var items = compute(maxPrice, filters);
    var qualified = items.filter(function (x) { return x.good; });
    var ms = Math.round(((typeof performance !== 'undefined' ? performance.now() : Date.now()) - t0));
    render(items, qualified, maxPrice, defaultCeiling, filters);
    defaultView.style.display = 'none';
    customView.style.display = '';
    if (statusEl) {
      var fdesc = describeFilters(filters);
      statusEl.textContent = qualified.length + ' deal(s) of ' +
        items.length + ' matching' + (fdesc ? ' · ' + fdesc : '') +
        ' · recomputed in ' + ms + ' ms';
    }
  }

  input.addEventListener('input', function () {
    if (timer) clearTimeout(timer);
    timer = setTimeout(apply, 150);
  });
  function scheduleApply() {
    if (timer) clearTimeout(timer);
    timer = setTimeout(apply, 150);
  }
  [makeSel, fuelSel, gbSel, bodySel, taChk].forEach(function (el) {
    if (el) el.addEventListener('change', scheduleApply);
  });
  [yearInput, kmInput, modelInput, minInput].forEach(function (el) {
    if (el) el.addEventListener('input', scheduleApply);
  });
  var resetBtn = document.getElementById('car-budget-reset');
  if (resetBtn) resetBtn.addEventListener('click', function () {
    input.value = '';
    [makeSel, fuelSel, gbSel, bodySel, yearInput, kmInput, modelInput, minInput]
      .forEach(function (el) {
        if (el) el.value = '';
      });
    if (taChk) taChk.checked = false;
    showDefault();
  });
  var okBtn = document.getElementById('car-budget-ok');
  if (okBtn) okBtn.addEventListener('click', function () {
    if (timer) clearTimeout(timer);
    apply();
  });
  input.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') {
      if (timer) clearTimeout(timer);
      apply();
    }
  });
  var qs = (typeof location !== 'undefined' && location.search)
    ? location.search : '';
  var params = new URLSearchParams(qs);
  var urlMax = params.get('max');
  if (urlMax && !isNaN(parseInt(urlMax, 10))) input.value = urlMax;
  function urlSet(name, el) {
    var v = params.get(name);
    if (v && el) { el.value = v; return true; }
    return false;
  }
  var urlActive = !!urlMax;
  urlActive = urlSet('make', makeSel) || urlActive;
  urlActive = urlSet('model', modelInput) || urlActive;
  urlActive = urlSet('min', minInput) || urlActive;
  urlActive = urlSet('fuel', fuelSel) || urlActive;
  urlActive = urlSet('gearbox', gbSel) || urlActive;
  urlActive = urlSet('body', bodySel) || urlActive;
  urlActive = urlSet('year', yearInput) || urlActive;
  urlActive = urlSet('km', kmInput) || urlActive;
  if (params.get('ta') === '1' && taChk) {
    taChk.checked = true;
    urlActive = true;
  }
  if (urlActive) apply();
  if (typeof window !== 'undefined') {
    window.__carBudget = { compute: compute, apply: apply, market: market,
                           idx: idx, cfg: cfg, readFilters: readFilters,
                           passesFilters: passesFilters };
  }
}
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', __carBudgetInit);
} else {
  __carBudgetInit();
}
