
// Runs after the DOM is ready: the budget input lives in the body
// element, below this script in the head, so it does not exist at parse
// time. (No literal '<body>' here — website._inject_nav searches for it.)
function __flatBudgetInit() {
  var dataEl = document.getElementById('flat-listings-data');
  var input = document.getElementById('flat-budget-input');
  var minInput = document.getElementById('flat-budget-min');
  var statusEl = document.getElementById('flat-budget-status');
  var customView = document.getElementById('flat-custom-view');
  if (!dataEl || !input || !customView) return;
  var payload = JSON.parse(dataEl.textContent);
  var cfg = payload.config, F = payload.fields, idx = {};
  F.forEach(function (f, i) { idx[f] = i; });
  // Dictionary-encoded string columns -> real strings, before any reads.
  if (payload.dict) {
    Object.keys(payload.dict).forEach(function (f) {
      var i = idx[f], dict = payload.dict[f];
      (payload.rows || []).concat(payload.extra || []).forEach(function (r) {
        if (r[i] != null) r[i] = dict[r[i]];
      });
    });
  }
  // Budget search covers the WHOLE embedded market: scored rows plus the
  // unscored extras (near-school/overflow listings) — every flat kept by
  // today's sanity floor, regardless of price.
  var rows = payload.rows.concat(payload.extra || []);
  var districtSel = document.getElementById('flat-filter-district');
  var roomsSel = document.getElementById('flat-filter-rooms');
  var areaInput = document.getElementById('flat-filter-area');
  var kmInput = document.getElementById('flat-filter-km');
  var midFloorChk = document.getElementById('flat-filter-midfloor');

  // Fill the district dropdown from today's data.
  if (districtSel) {
    var seen = {};
    rows.forEach(function (r) {
      if (r[idx.district] && (r[idx.deal_type] || 'sale') === 'sale')
        seen[r[idx.district]] = 1;
    });
    Object.keys(seen).sort().forEach(function (d) {
      var o = document.createElement('option');
      o.value = d; o.textContent = d;
      districtSel.appendChild(o);
    });
  }

  function readFilters() {
    return {
      district: districtSel && districtSel.value ? districtSel.value : '',
      rooms: roomsSel && roomsSel.value ? roomsSel.value : '',
      minArea: areaInput ? (parseFloat(areaInput.value) || 0) : 0,
      maxKm: kmInput ? (parseFloat(kmInput.value) || 0) : 0,
      midFloor: !!(midFloorChk && midFloorChk.checked)
    };
  }
  function anyFilterSet(f) {
    return !!(f.district || f.rooms || f.minArea || f.maxKm || f.midFloor);
  }
  function passesFilters(r, f) {
    if (f.district && r[idx.district] !== f.district) return false;
    if (f.rooms === '5') {
      if (!(r[idx.rooms] >= 5)) return false;   // '5+' means five or more
    } else if (f.rooms && String(r[idx.rooms]) !== f.rooms) return false;
    if (f.minArea && (r[idx.area_m2] == null || r[idx.area_m2] < f.minArea)) return false;
    if (f.maxKm && (r[idx.school_km] == null || r[idx.school_km] > f.maxKm)) return false;
    if (f.midFloor) {
      var fl = String(r[idx.floor] || '');
      var fm = fl.match(/^(\d+)\s*\/\s*(\d+)$/);
      if (!fm) return false;
      var fn = parseInt(fm[1], 10), ft = parseInt(fm[2], 10);
      if (fn <= 1 || (ft > 1 && fn >= ft)) return false;
    }
    // Rent/auction entries are excluded from the regular sale budget view.
    // A null field means the pipeline didn't tag it -> treat as sale.
    if ((r[idx.deal_type] || 'sale') !== 'sale') return false;
    return true;
  }

  function fmtEur(v) {
    return v == null ? '—' : '€' + Math.round(v).toLocaleString('en-US');
  }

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
  var refNowMs = Math.max(Date.now(),
    (cfg && cfg.runDate) ? (Date.parse(String(cfg.runDate) + 'T00:00:00Z') || 0) : 0);

  function cell(text, sortVal, alignRight) {
    var td = document.createElement('td');
    td.style.padding = '5px';
    if (alignRight) td.style.textAlign = 'right';
    if (sortVal !== undefined && sortVal !== null) {
      td.setAttribute('data-sort', sortVal);
    }
    td.textContent = text;
    return td;
  }

  function render(matches, maxPrice) {
    customView.innerHTML = '';
    var h3 = document.createElement('h3');
    h3.textContent = 'Within your €' + maxPrice.toLocaleString('en-US') +
                     ' budget — ' + matches.length + ' listing(s), ranked by deal score';
    customView.appendChild(h3);
    var note = document.createElement('p');
    note.className = 'note';
    note.textContent = 'All of today\'s scored listings within this budget ' +
      '(the daily sections below show the newest/top-N view). ' +
      'Click column headers to sort.';
    customView.appendChild(note);
    if (!matches.length) {
      var p = document.createElement('p');
      p.textContent = 'No listings within this budget today.';
      customView.appendChild(p);
      return;
    }
    var table = document.createElement('table');
    table.id = 'flat-custom';
    var headers = ['District', 'Street', 'Distance', 'Rooms', 'm²', 'Floor',
                   'Price', 'EUR/m²', 'Score', 'Source'];
    var hr = document.createElement('tr');
    headers.forEach(function (name, col) {
      var th = document.createElement('th');
      th.className = 'sort-th';
      if (col >= 2 && col <= 8) th.style.textAlign = 'right';
      th.textContent = name;
      th.onclick = (function (c) {
        return function () { sortTable('flat-custom', c); };
      })(col);
      hr.appendChild(th);
    });
    table.appendChild(hr);
    matches.forEach(function (r) {
      var tr = document.createElement('tr');
      var rKey = (r[idx.source] || '') + ':' + (r[idx.id] || '');
      if (rKey !== ':') tr.setAttribute('id', 'r-' + rKey);
      tr.appendChild(cell(r[idx.district] || '?', r[idx.district]));
      tr.appendChild(cell(r[idx.street] || '—', r[idx.street]));
      var km = r[idx.school_km];
      tr.appendChild(cell(km != null ? km.toFixed(1) + ' km' : '—',
        km != null ? km : 9999, true));
      tr.appendChild(cell(String(r[idx.rooms] == null ? '—' : r[idx.rooms]), r[idx.rooms], true));
      tr.appendChild(cell(String(r[idx.area_m2] == null ? '—' : r[idx.area_m2]), r[idx.area_m2], true));
      tr.appendChild(cell(String(r[idx.floor] == null ? '—' : r[idx.floor]), r[idx.floor], true));
      tr.appendChild(cell(fmtEur(r[idx.price_eur]), r[idx.price_eur], true));
      tr.appendChild(cell(r[idx.price_per_m2] != null
        ? Math.round(r[idx.price_per_m2]).toLocaleString('en-US') : '—',
        r[idx.price_per_m2], true));
      var score = r[idx.score];
      var scTd = cell(score != null ? (+score).toFixed(2) : '—', score, true);
      if (idx._pred_price != null && r[idx._pred_price]) {
        scTd.appendChild(document.createElement('br'));
        var est = document.createElement('span');
        est.style.cssText = 'font-size:10px;color:var(--muted);font-weight:normal';
        est.title = 'Regression model fair-value estimate';
        est.textContent = 'est. ' + fmtEur(r[idx._pred_price]);
        scTd.appendChild(est);
      }
      tr.appendChild(scTd);
      var srcTd = cell(r[idx.source] || '', r[idx.source]);
      var star = document.createElement('button');
      star.type = 'button';
      star.className = 'watch-star';
      star.setAttribute('data-key', rKey);
      star.setAttribute('data-label',
        ((r[idx.street] || r[idx.district] || '?') + ' · ' +
         (r[idx.rooms] || '?') + ' r · ' +
         (r[idx.area_m2] || '?') + ' m²'));
      star.setAttribute('data-price', r[idx.price_eur]);
      star.setAttribute('data-url', r[idx.url] || '');
      star.title = 'Watch this listing';
      star.textContent = '☆';
      srcTd.textContent = '';
      srcTd.appendChild(star);
      if (r[idx.url]) {
        var a = document.createElement('a');
        a.href = r[idx.url];
        a.textContent = r[idx.source] || 'link';
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        srcTd.appendChild(a);
      }
      if (idx.also_on != null && Array.isArray(r[idx.also_on])) {
        r[idx.also_on].forEach(function (ao) {
          var nm = (ao && ao.source) ? ao.source : String(ao || '');
          if (!nm) return;
          var el = (ao && ao.url) ? document.createElement('a') : document.createElement('span');
          el.className = 'badge b-src';
          if (ao && ao.url) { el.href = ao.url; el.target = '_blank'; el.rel = 'noopener noreferrer'; }
          el.textContent = 'also on ' + nm;
          srcTd.appendChild(document.createTextNode(' '));
          srcTd.appendChild(el);
        });
      }
      if (idx.also_cheaper != null && r[idx.also_cheaper] && r[idx.also_cheaper].price && r[idx.price_eur]) {
        var chDiff = r[idx.price_eur] - r[idx.also_cheaper].price;
        if (chDiff > 0) {
          var chEl = r[idx.also_cheaper].url ? document.createElement('a') : document.createElement('span');
          chEl.className = 'badge b-cheap';
          if (r[idx.also_cheaper].url) {
            chEl.href = r[idx.also_cheaper].url;
            chEl.target = '_blank';
            chEl.rel = 'noopener noreferrer';
          }
          chEl.textContent = '−' + fmtEur(chDiff) + ' on ' + (r[idx.also_cheaper].source || '?');
          srcTd.appendChild(document.createTextNode(' '));
          srcTd.appendChild(chEl);
        }
      }
      // Signal chips — same motivated/relisted/district badges the
      // daily tables show (fields appended at _FLAT_FIELDS tail).
      var chips = [
        [idx._drop_eur, 'b-cheap', function(v){return '−€'+Math.round(v).toLocaleString('en-US');}],
        [idx._mot, 'b-mot', function(){return 'MOTIVATED';}],
        [idx._at_low, 'b-low', function(){return 'LOWEST SEEN';}],
        [idx._relisted_price, 'b-relist', function(v){
          return 'RELISTED' + (v ? ' · was €'+Math.round(v).toLocaleString('en-US') : '');}],
        [idx._vs_district_pct, 'b-cheap', function(v){
          return v <= -10 ? v+'% vs district' : null;}],
        [idx._vs_district_pct, 'b-mot', function(v){
          return v >= 20 ? '+'+v+'% vs district' : null;}]
      ];
      chips.forEach(function(c){
        var i = c[0]; if (i == null) return;
        var v = r[i]; if (v == null || v === 0) return;
        var txt = c[2](v, r); if (!txt) return;
        var s = document.createElement('span');
        s.className = 'badge ' + c[1];
        s.textContent = txt;
        srcTd.appendChild(document.createTextNode(' '));
        srcTd.appendChild(s);
      });
      var flStr = String(r[idx.floor] || '');
      var flm = flStr.match(/^(\d+)\s*\/\s*(\d+)$/);
      if (flm) {
        var fln = parseInt(flm[1], 10), flt = parseInt(flm[2], 10);
        var flTag = (fln === 1 && flt > 1) ? '1st fl' : ((flt > 1 && fln === flt) ? 'top fl' : '');
        if (flTag) {
          var flBadge = document.createElement('span');
          flBadge.className = 'badge b-src';
          flBadge.textContent = flTag;
          srcTd.appendChild(document.createTextNode(' '));
          srcTd.appendChild(flBadge);
        }
      }
      if (r[idx.lat] != null && r[idx.lon] != null &&
          typeof showOnMap === 'function') {
        var ml = document.createElement('a');
        ml.href = '#';
        ml.textContent = 'map';
        ml.style.cssText = 'font-size:11px;color:var(--link)';
        ml.setAttribute('data-key', rKey);
        ml.onclick = function () {
          showOnMap(this.getAttribute('data-key'));
          return false;
        };
        srcTd.appendChild(document.createTextNode(' '));
        srcTd.appendChild(ml);
      }
      // 'seen N d' + own trail — the same line the car custom view prints.
      var hbits = [];
      var fs = r[idx._first_seen];
      if (fs) {
        var ft = Date.parse(String(fs) + 'T00:00:00Z');
        if (!isNaN(ft)) {
          var fdd = Math.max(0, Math.round((refNowMs - ft) / 86400000));
          hbits.push(fdd > 0 ? 'seen ' + fdd + ' d' : 'seen today');
        }
      }
      var hist = r[idx._price_hist] || [];
      if (hist.length >= 2) {
        var htail = hist.slice(-4).map(function (h) { return fmtEur(h[1]); });
        hbits.push((hist.length > 4 ? '… ' : '') + htail.join(' → '));
      }
      if (hbits.length) {
        srcTd.appendChild(document.createElement('br'));
        var hsp = document.createElement('span');
        hsp.style.color = 'var(--muted)';
        hsp.style.fontSize = '12px';
        hsp.textContent = hbits.join(' · ');
        srcTd.appendChild(hsp);
        var fSpark = sparkEl(hist);
        if (fSpark) srcTd.appendChild(fSpark);
      }
      tr.appendChild(srcTd);
      table.appendChild(tr);
    });
    customView.appendChild(table);
    if (typeof window !== 'undefined' && window.__flatWatchRefresh) {
      window.__flatWatchRefresh();
    }
  }

  function syncUrl(rawMax, minRaw, f) {
    if (typeof history === 'undefined' || !history.replaceState ||
        typeof location === 'undefined') return;
    try {
      var p = new URLSearchParams();
      if (minRaw) p.set('min', minRaw);
      if (rawMax) p.set('max', rawMax);
      if (f && f.district) p.set('district', f.district);
      if (f && f.rooms) p.set('rooms', f.rooms);
      if (f && f.minArea) p.set('area', String(f.minArea));
      if (f && f.maxKm) p.set('km', String(f.maxKm));
      if (f && f.midFloor) p.set('midfloor', '1');
      var q = p.toString();
      history.replaceState(null, '',
        (location.pathname || '') + (q ? '?' + q : '') + (location.hash || ''));
    } catch (e) {}
  }

  function hide() {
    customView.style.display = 'none';
    customView.innerHTML = '';
    if (statusEl) statusEl.textContent = '';
    syncUrl('', '', null);
  }

  var timer = null;
  function apply() {
    var raw = String(input.value || '').trim();
    var maxPrice = parseInt(raw, 10);
    var minRaw = minInput ? String(minInput.value || '').trim() : '';
    var floor = parseInt(minRaw, 10);
    var floorSet = !isNaN(floor) && floor > 0;
    var filters = readFilters();
    var filtered = anyFilterSet(filters);
    if ((!raw || isNaN(maxPrice)) && !floorSet && !filtered) {
      hide(); return;
    }
    syncUrl(!isNaN(maxPrice) ? String(maxPrice) : '',
            floorSet ? String(floor) : '', filters);
    if (isNaN(maxPrice)) maxPrice = cfg.maxPrice;  // filters alone
    maxPrice = Math.max(cfg.minPrice, Math.min(cfg.maxPrice, maxPrice));
    var matches = rows.filter(function (r) {
      return r[idx.price_eur] != null && r[idx.price_eur] <= maxPrice &&
             (!floorSet || r[idx.price_eur] >= floor) &&
             passesFilters(r, filters);
    });
    matches.sort(function (a, b) {
      var sa = a[idx.score], sb = b[idx.score];
      if (sa == null && sb == null) return 0;
      if (sa == null) return 1;
      if (sb == null) return -1;
      return sb - sa;
    });
    render(matches, maxPrice);
    customView.style.display = '';
    if (statusEl) {
      statusEl.textContent = matches.length + ' of ' + rows.length +
        ' listings within €' +
        (floorSet ? floor : cfg.minPrice).toLocaleString('en-US') + '–€' +
        maxPrice.toLocaleString('en-US');
    }
  }

  function scheduleApply() {
    if (timer) clearTimeout(timer);
    timer = setTimeout(apply, 150);
  }
  [input, minInput, areaInput, kmInput].forEach(function (el) {
    if (el) el.addEventListener('input', scheduleApply);
  });
  [districtSel, roomsSel, midFloorChk].forEach(function (el) {
    if (el) el.addEventListener('change', scheduleApply);
  });
  var resetBtn = document.getElementById('flat-budget-reset');
  if (resetBtn) resetBtn.addEventListener('click', function () {
    input.value = '';
    if (minInput) minInput.value = '';
    [districtSel, roomsSel, areaInput, kmInput].forEach(function (el) {
      if (el) el.value = '';
    });
    if (midFloorChk) midFloorChk.checked = false;
    hide();
  });
  var okBtn = document.getElementById('flat-budget-ok');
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
  var urlMin = params.get('min');
  if (urlMin && minInput && !isNaN(parseInt(urlMin, 10))) {
    minInput.value = urlMin;
  }
  var urlActive = !!(urlMax || urlMin);
  ['district', 'rooms', 'area', 'km'].forEach(function (name) {
    var el = document.getElementById('flat-filter-' + name);
    var v = params.get(name);
    if (v && el) { el.value = v; urlActive = true; }
  });
  if (params.get('midfloor') === '1' && midFloorChk) {
    midFloorChk.checked = true;
    urlActive = true;
  }
  if (urlActive) apply();
  if (typeof window !== 'undefined') {
    window.__flatBudget = { apply: apply, readFilters: readFilters,
                            passesFilters: passesFilters, idx: idx };
  }
}
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', __flatBudgetInit);
} else {
  __flatBudgetInit();
}
