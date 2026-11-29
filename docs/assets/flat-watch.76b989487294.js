
function __flatWatchInit() {
  var dataEl = document.getElementById('flat-listings-data');
  var box = document.getElementById('flat-watch-box');
  var listEl = document.getElementById('flat-watch-list');
  var countEl = document.getElementById('flat-watch-count');
  if (!dataEl || !box || !listEl) return;
  if (typeof localStorage === 'undefined') return;
  var payload = JSON.parse(dataEl.textContent);
  var F = payload.fields, idx = {};
  F.forEach(function (f, i) { idx[f] = i; });
  if (payload.dict) {
    Object.keys(payload.dict).forEach(function (f) {
      var i = idx[f], dict = payload.dict[f];
      (payload.rows || []).concat(payload.extra || []).forEach(function (r) {
        if (r[i] != null) r[i] = dict[r[i]];
      });
    });
  }
  var byKey = {};
  payload.rows.forEach(function (r) {
    if (r[idx.source] != null && r[idx.id] != null)
      byKey[r[idx.source] + ':' + r[idx.id]] = r;
  });
  (payload.extra || []).forEach(function (r) {
    if (r[idx.source] != null && r[idx.id] != null) {
      var k = r[idx.source] + ':' + r[idx.id];
      if (!byKey[k]) byKey[k] = r;
    }
  });
  var KEY = 'watch_flats_v1';
  function load() {
    try { return JSON.parse(localStorage.getItem(KEY)) || {}; }
    catch (e) { return {}; }
  }
  function save(w) {
    try { localStorage.setItem(KEY, JSON.stringify(w)); } catch (e) {}
  }
  function fmtEur(v) {
    return v == null ? '—' : '€' + Math.round(Number(v)).toLocaleString('en-US');
  }

  function refreshStars() {
    if (!document.querySelectorAll) return;
    var w = load();
    Array.prototype.forEach.call(
      document.querySelectorAll('.watch-star'), function (s) {
        s.textContent = w[s.getAttribute('data-key')] ? '★' : '☆';
      });
  }

  function toggle(btn) {
    var key = btn.getAttribute('data-key');
    if (!key) return;
    var w = load();
    if (w[key]) {
      delete w[key];
    } else {
      w[key] = {
        added: new Date().toISOString().slice(0, 10),
        label: btn.getAttribute('data-label') || key,
        price: parseFloat(btn.getAttribute('data-price')),
        url: btn.getAttribute('data-url') || ''
      };
    }
    save(w);
    refreshStars();
    renderBox();
  }

  function remove(key) {
    var w = load();
    delete w[key];
    save(w);
    refreshStars();
    renderBox();
  }

  function clearGone() {
    var w = load();
    Object.keys(w).forEach(function (k) {
      if (!byKey[k]) delete w[k];
    });
    save(w);
    refreshStars();
    renderBox();
  }

  function renderBox() {
    var w = load();
    var keys = Object.keys(w).sort(function (a, b) {
      return String(w[b].added || '').localeCompare(String(w[a].added || ''));
    });
    var nDropped = 0, nGone = 0;
    keys.forEach(function (k) {
      var cur = byKey[k];
      if (!cur) { nGone++; return; }
      var p0 = Number(w[k].price), p1 = Number(cur[idx.price_eur]);
      if (isFinite(p0) && isFinite(p1) && p1 < p0 - 0.5) nDropped++;
    });
    if (countEl) {
      countEl.textContent = '(' + keys.length + ')';
      var tips = [];
      if (nDropped) tips.push(nDropped + ' price drop(s) since starred');
      if (nGone) tips.push(nGone + ' no longer listed');
      countEl.title = tips.join(' · ');
    }
    listEl.innerHTML = '';
    if (!keys.length) {
      var p = document.createElement('p');
      p.className = 'note';
      p.textContent = 'Nothing starred yet — click ☆ on a listing to pin it here.';
      listEl.appendChild(p);
      return;
    }
    if (nDropped || nGone) {
      var bar = document.createElement('div');
      bar.className = 'note';
      bar.style.marginBottom = '6px';
      var sbits = [];
      if (nDropped) sbits.push(nDropped + ' dropped since starred');
      if (nGone) sbits.push(nGone + ' no longer listed');
      bar.textContent = sbits.join(' · ') + ' ';
      if (nGone) {
        var cg = document.createElement('button');
        cg.type = 'button';
        cg.className = 'ghost watch-clear-gone';
        cg.style.cssText = 'font-size:11px;padding:2px 8px;margin-left:6px';
        cg.textContent = 'Clear gone (' + nGone + ')';
        bar.appendChild(cg);
      }
      listEl.appendChild(bar);
    }
    var table = document.createElement('table');
    keys.forEach(function (key) {
      var w0 = w[key];
      var cur = byKey[key];
      var tr = document.createElement('tr');
      var td = document.createElement('td');
      td.style.padding = '6px';
      var rm = document.createElement('button');
      rm.type = 'button';
      rm.className = 'watch-remove';
      rm.setAttribute('data-key', key);
      rm.title = 'Stop watching';
      rm.textContent = '✕';
      rm.style.cssText = 'border:0;background:none;color:var(--bad);cursor:pointer;margin-right:6px';
      td.appendChild(rm);
      var label = w0.label || key;
      var url = (cur && cur[idx.url]) ? cur[idx.url] : (w0.url || '');
      if (url) {
        var a = document.createElement('a');
        a.href = url;
        a.textContent = label;
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        td.appendChild(a);
      } else {
        td.appendChild(document.createTextNode(label));
      }
      var meta = document.createElement('span');
      meta.style.fontSize = '12px';
      var delta = null;
      if (cur) {
        meta.style.color = 'var(--muted)';
        meta.textContent = ' — ' + fmtEur(cur[idx.price_eur]) +
          ' · still listed today';
        var p0 = Number(w0.price), p1 = Number(cur[idx.price_eur]);
        if (isFinite(p0) && isFinite(p1) && Math.abs(p1 - p0) >= 1) {
          delta = document.createElement('span');
          delta.style.color = p1 < p0 ? 'var(--good)' : 'var(--bad)';
          delta.style.fontWeight = 'bold';
          delta.style.fontSize = '12px';
          delta.textContent = ' ' + (p1 < p0 ? '▼' : '▲') + ' ' +
            fmtEur(Math.abs(p1 - p0)) + ' since starred';
        }
      } else {
        meta.style.color = 'var(--bad)';
        meta.textContent = ' — last seen ' + fmtEur(w0.price) +
          ' · NO LONGER LISTED (sold or expired)';
      }
      td.appendChild(meta);
      if (delta) td.appendChild(delta);
      var since = document.createElement('span');
      since.style.color = 'var(--faint)';
      since.style.fontSize = '11px';
      since.textContent = ' · watching since ' + (w0.added || '?');
      td.appendChild(since);
      tr.appendChild(td);
      table.appendChild(tr);
    });
    listEl.appendChild(table);
  }

  document.addEventListener('click', function (e) {
    var t = e.target;
    if (!t || !t.getAttribute || !t.classList) return;
    if (t.classList.contains('watch-star')) { toggle(t); }
    else if (t.classList.contains('watch-remove')) {
      remove(t.getAttribute('data-key'));
    } else if (t.classList.contains('watch-clear-gone')) {
      clearGone();
    }
  });
  refreshStars();
  renderBox();
  if (typeof window !== 'undefined') {
    window.__flatWatch = { toggle: toggle, renderBox: renderBox, load: load,
                           clearGone: clearGone };
    window.__flatWatchRefresh = refreshStars;
  }
}
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', __flatWatchInit);
} else {
  __flatWatchInit();
}
