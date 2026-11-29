// Click-to-sort table headers. Timeline rows stay attached to their
// parent row (the flat digest interleaves them; tables without
// .timeline-row elements are unaffected).
var sortState = {};
function sortTable(tableId, colIdx) {
  var table = document.getElementById(tableId);
  if (!table) return;
  var ths = table.querySelectorAll('th.sort-th');
  ths.forEach(function(th) { th.classList.remove('sort-asc','sort-desc'); });
  var rows = Array.from(table.querySelectorAll('tr')).slice(1);
  var groups = [];
  for (var i = 0; i < rows.length; i++) {
    if (rows[i].classList.contains('timeline-row')) {
      if (groups.length) groups[groups.length-1].push(rows[i]);
    } else {
      groups.push([rows[i]]);
    }
  }
  var key = tableId + '_' + colIdx;
  sortState[key] = !sortState[key];
  var asc = sortState[key];
  var clickedTh = table.querySelectorAll('th')[colIdx];
  if (clickedTh) clickedTh.classList.add(asc ? 'sort-asc' : 'sort-desc');
  groups.sort(function(a, b) {
    var ca = a[0].children && a[0].children[colIdx];
    var cb = b[0].children && b[0].children[colIdx];
    if (!ca || !cb) return 0;
    var va = ca.getAttribute('data-sort');
    var vb = cb.getAttribute('data-sort');
    if (va === null) va = ca.textContent || '';
    if (vb === null) vb = cb.textContent || '';
    va = String(va).trim(); vb = String(vb).trim();
    var na = parseFloat(va), nb = parseFloat(vb);
    if (!isNaN(na) && !isNaN(nb) && /^-?\d+(\.\d+)?$/.test(va) && /^-?\d+(\.\d+)?$/.test(vb)) {
      return asc ? na - nb : nb - na;
    }
    return asc ? va.localeCompare(vb) : vb.localeCompare(va);
  });
  for (var g = 0; g < groups.length; g++) {
    for (var r = 0; r < groups[g].length; r++) {
      table.appendChild(groups[g][r]);
    }
  }
}

// Keyboard access: sortable headers become focusable buttons that react to
// Enter/Space. Progressive enhancement — mouse onclick keeps working either way.
document.addEventListener('DOMContentLoaded', function() {
  document.querySelectorAll('th.sort-th').forEach(function(th) {
    if (!th.hasAttribute('tabindex')) th.setAttribute('tabindex', '0');
    if (!th.hasAttribute('role')) th.setAttribute('role', 'button');
    th.addEventListener('keydown', function(ev) {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        th.click();
      }
    });
  });
});
