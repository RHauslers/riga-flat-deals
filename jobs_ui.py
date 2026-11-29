# -*- coding: utf-8 -*-
"""Interactive HTML rendering for the IT-jobs digest.

Kept separate from jobs.py so the pipeline orchestration stays small and the
browser UI can be fixture-tested without scraping.
"""
import html
import json
from collections import Counter

import config
import utils
import web_style

E = html.escape
TABLE_ID = "jobs-table"
EMPTY_FILTER_VALUE = ""

JOB_FILTER_JS = r"""
<script id="job-filter-js">
(function(){
"use strict";
var q=document.getElementById('job-q'),
    rows=[].slice.call(document.querySelectorAll('.job-row')),
    count=document.getElementById('job-count'),
    empty=document.getElementById('job-empty'),
    reset=document.getElementById('job-reset'),
    exportBtn=document.getElementById('job-export'),
    copyBtn=document.getElementById('job-copy'),
    active=document.getElementById('job-active-filters');
if(!q||!rows.length){return;}
var storeKey='flatSearcherJobsFilters:v1', favKey='flatSearcherJobsFavorites:v1';
var originals=rows.map(function(r){var t=r.querySelector('.job-title');return t?t.innerHTML:'';});
var favs={};
try{favs=JSON.parse(localStorage.getItem(favKey)||'{}')||{};}catch(e){favs={};}

function val(id){var el=document.getElementById(id);return el?el.value:'';}
function checked(id){var el=document.getElementById(id);return !!(el&&el.checked);}
function tokens(s){return (s||'').toLowerCase().split(/\s+/).filter(function(x){return x.length>0;});}
function escapeRe(s){return s.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');}
function selectedSources(){
 return [].slice.call(document.querySelectorAll('.job-src:checked')).map(function(x){return x.value;});
}
function stateFromControls(){
 var sources={};selectedSources().forEach(function(s){sources[s]=1;});
 return {q:q.value||'',sources:sources,mode:val('job-mode'),seniority:val('job-seniority'),
  tech:val('job-tech'),location:val('job-location'),minSalary:val('job-min-salary'),
  maxSalary:val('job-max-salary'),newOnly:checked('job-new-only'),
  favOnly:checked('job-fav-only'),hideSeen:checked('job-hide-seen'),hideReposts:checked('job-hide-reposts')};
}
function saveState(st){
 try{localStorage.setItem(storeKey,JSON.stringify(st));}catch(e){}
 try{
  var params=new URLSearchParams();
  if(st.q)params.set('q',st.q);
  var src=Object.keys(st.sources||{});if(src.length)params.set('sources',src.join(','));
  ['mode','seniority','tech','location','minSalary','maxSalary'].forEach(function(k){if(st[k])params.set(k,st[k]);});
  ['newOnly','favOnly','hideSeen','hideReposts'].forEach(function(k){if(st[k])params.set(k,'1');});
  var url=location.pathname+(params.toString()?'?'+params.toString():'');
  history.replaceState(null,'',url);
 }catch(e){}
}
function numeric(v){var n=parseFloat(v);return isNaN(n)?null:n;}
function rowVisible(r,st){
 var hay=(r.textContent||'').toLowerCase(),ts=tokens(st.q),i;
 for(i=0;i<ts.length;i++){if(hay.indexOf(ts[i])<0)return false;}
 var src=Object.keys(st.sources||{});
 if(src.length&&src.indexOf(r.getAttribute('data-source'))<0)return false;
 if(st.mode&&(r.getAttribute('data-mode')||'')!==st.mode)return false;
 if(st.seniority&&(r.getAttribute('data-seniority')||'')!==st.seniority)return false;
 if(st.tech&&(r.getAttribute('data-tech')||'').split('|').indexOf(st.tech)<0)return false;
 if(st.location&&(r.getAttribute('data-location')||'')!==st.location)return false;
 var lo=numeric(r.getAttribute('data-salary-min')),hi=numeric(r.getAttribute('data-salary-max'));
 var min=numeric(st.minSalary),max=numeric(st.maxSalary);
 if(min!==null&&(hi===null||hi<min))return false;
 if(max!==null&&(lo===null||lo>max))return false;
 if(st.newOnly&&r.getAttribute('data-new')!=='1')return false;
 if(st.hideSeen&&r.getAttribute('data-seen-before')==='1')return false;
 if(st.hideReposts&&r.getAttribute('data-reposted')==='1')return false;
 if(st.favOnly&&!favs[r.getAttribute('data-key')])return false;
 return true;
}
function highlightTextNode(node,ts){
 var text=node.nodeValue,lower=text.toLowerCase(),pos=0,frag=document.createDocumentFragment(),found=false;
 while(pos<text.length){
  var best=-1,bestLen=0,i;
  for(i=0;i<ts.length;i++){
   if(ts[i].length<2)continue;
   var at=lower.indexOf(ts[i],pos);
   if(at>=0&&(best<0||at<best)){best=at;bestLen=ts[i].length;}
  }
  if(best<0)break;
  found=true;
  frag.appendChild(document.createTextNode(text.slice(pos,best)));
  var mark=document.createElement('mark');
  mark.appendChild(document.createTextNode(text.slice(best,best+bestLen)));
  frag.appendChild(mark);
  pos=best+bestLen;
 }
 if(!found)return;
 frag.appendChild(document.createTextNode(text.slice(pos)));
 node.parentNode.replaceChild(frag,node);
}
function highlight(r,idx,ts){
 var cell=r.querySelector('.job-title');if(!cell)return;
 cell.innerHTML=originals[idx];
 var walker=document.createTreeWalker(cell,NodeFilter.SHOW_TEXT),nodes=[],n;
 while((n=walker.nextNode()))nodes.push(n);
 nodes.forEach(function(node){highlightTextNode(node,ts);});
}
function activeText(st){
 var bits=[],src=Object.keys(st.sources||{});
 if(st.q)bits.push('search “'+st.q+'”');
 if(src.length)bits.push('sources '+src.join(', '));
 ['mode','seniority','tech','location','minSalary','maxSalary'].forEach(function(k){if(st[k])bits.push(k+': '+st[k]);});
 if(st.newOnly)bits.push('new only');if(st.hideSeen)bits.push('hide seen');if(st.hideReposts)bits.push('hide reposts');if(st.favOnly)bits.push('favorites');
 return bits.length?bits.join(' · '):'no active filters';
}
function visibleRows(){return rows.filter(function(r){return r.style.display!=='none';});}
function apply(){
 var st=stateFromControls(),shown=0,ts=tokens(st.q);
 rows.forEach(function(r,i){var ok=rowVisible(r,st);r.style.display=ok?'':'none';if(ok){shown++;highlight(r,i,ts);}else{highlight(r,i,[]);}});
 count.textContent=shown+' shown · '+activeText(st);
 if(empty)empty.style.display=shown?'none':'block';
 saveState(st);
}
function restore(){
 var st={};
 try{st=JSON.parse(localStorage.getItem(storeKey)||'{}')||{};}catch(e){st={};}
 try{
  var params=new URLSearchParams(location.search);
  if(params.get('q')!==null&&params.get('q')!=='')st.q=params.get('q');
  if(params.get('sources'))st.sources={};(params.get('sources')||'').split(',').filter(Boolean).forEach(function(s){if(st.sources)st.sources[s]=1;});
  ['mode','seniority','tech','location','minSalary','maxSalary'].forEach(function(k){if(params.get(k))st[k]=params.get(k);});
  ['newOnly','favOnly','hideSeen','hideReposts'].forEach(function(k){if(params.get(k)==='1')st[k]=true;});
 }catch(e){}
 q.value=st.q||'';
 [].slice.call(document.querySelectorAll('.job-src')).forEach(function(x){x.checked=!!(st.sources&&st.sources[x.value]);});
 [['job-mode','mode'],['job-seniority','seniority'],['job-tech','tech'],['job-location','location'],['job-min-salary','minSalary'],['job-max-salary','maxSalary']].forEach(function(pair){var el=document.getElementById(pair[0]);if(el)el.value=st[pair[1]]||'';});
 [['job-new-only','newOnly'],['job-fav-only','favOnly'],['job-hide-seen','hideSeen'],['job-hide-reposts','hideReposts']].forEach(function(pair){var el=document.getElementById(pair[0]);if(el)el.checked=!!st[pair[1]];});
}
function updateStars(){
 rows.forEach(function(r){var key=r.getAttribute('data-key'),b=r.querySelector('.job-fav');if(b){var on=!!favs[key];b.textContent=on?'★':'☆';b.setAttribute('aria-pressed',on?'true':'false');b.classList.toggle('watch-on',on);}});
}
function csvCell(s){return '"'+String(s||'').replace(/"/g,'""')+'"';}
rows.forEach(function(r){var b=r.querySelector('.job-fav');if(b)b.addEventListener('click',function(){var key=r.getAttribute('data-key');if(favs[key])delete favs[key];else favs[key]=1;try{localStorage.setItem(favKey,JSON.stringify(favs));}catch(e){}updateStars();apply();});});
[].slice.call(document.querySelectorAll('#job-filter-panel input,#job-filter-panel select')).forEach(function(el){el.addEventListener('input',apply);el.addEventListener('change',apply);});
[].slice.call(document.querySelectorAll('.job-company-filter')).forEach(function(b){b.addEventListener('click',function(){q.value=b.getAttribute('data-company')||'';apply();});});
if(reset)reset.addEventListener('click',function(){try{localStorage.removeItem(storeKey);}catch(e){}q.value='';[].slice.call(document.querySelectorAll('.job-src')).forEach(function(x){x.checked=false;});[].slice.call(document.querySelectorAll('#job-filter-panel select,#job-filter-panel input[type=number]')).forEach(function(x){x.value='';});[].slice.call(document.querySelectorAll('#job-filter-panel input[type=checkbox]')).forEach(function(x){x.checked=false;});apply();});
if(exportBtn)exportBtn.addEventListener('click',function(){
 var lines=[['Title','Company','Location','Mode','Salary','Published','Deadline','Source','URL'].map(csvCell).join(',')];
 visibleRows().forEach(function(r){var cells=[].slice.call(r.querySelectorAll('td')).map(function(td){return td.innerText.replace(/\s+/g,' ').trim();});var a=r.querySelector('.job-title a');cells.push(a?a.href:'');lines.push(cells.map(csvCell).join(','));});
 var blob=new Blob([lines.join('\n')],{type:'text/csv;charset=utf-8'}),a=document.createElement('a');
 a.href=URL.createObjectURL(blob);a.download='it-jobs-filtered.csv';document.body.appendChild(a);a.click();setTimeout(function(){URL.revokeObjectURL(a.href);a.remove();},0);
});
if(copyBtn)copyBtn.addEventListener('click',function(){
 var links=visibleRows().map(function(r){var a=r.querySelector('.job-title a');return a?a.href:'';}).filter(Boolean).join('\n');
 if(navigator.clipboard)navigator.clipboard.writeText(links);
 copyBtn.textContent='Copied';setTimeout(function(){copyBtn.textContent='Copy links';},1200);
});
restore();updateStars();apply();
})();
</script>
"""


def job_filter_js_body():
    """Pure JavaScript payload for node --check/shared assets (no script tags)."""
    text = JOB_FILTER_JS.strip()
    start = text.find(">") + 1
    end = text.rfind("</script>")
    return text[start:end] if start > 0 and end > start else text


def _salary(job):
    if job.get("salary_text"):
        text = E(job["salary_text"])
        if job.get("salary_period") not in (None, "month") and job.get("salary_month_min") is not None:
            lo, hi = int(job["salary_month_min"]), int(job.get("salary_month_max") or job["salary_month_min"])
            monthly = f"€{lo}" if lo == hi else f"€{lo}–{hi}"
            return f"{text} <span class='note'>(≈{monthly}/mo)</span>"
        return text
    if job.get("salary_min") is not None:
        lo = int(job["salary_min"]) if job["salary_min"] == int(job["salary_min"]) else job["salary_min"]
        hi = int(job["salary_max"]) if job["salary_max"] == int(job["salary_max"]) else job["salary_max"]
        return f"€{lo}" if lo == hi else f"€{lo}–{hi}"
    return "—"


def _row(job, idx, today):
    u = utils.safe_url(job.get("url"), allowed_hosts=config.JOB_ALLOWED_HOSTS)
    title = E(job.get("title", ""))
    link = (f"<a href='{E(u)}' target='_blank' rel='noopener noreferrer'>{title}</a>"
            if u else title)
    badge = (f" <span class='badge badge-new'>{E(job.get('badge'))}</span>"
             if job.get("badge") else "")
    days = job.get("deadline_days")
    urgency = ""
    if days is not None and days <= 3:
        urgency = " <span class='badge b-auction' title='Application deadline is very close'>CLOSING</span>"
    elif days is not None and days <= 7:
        urgency = " <span class='badge b-ended' title='Application deadline within a week'>1w left</span>"
    others = job.get("other_sources") or []
    other = ""
    if others:
        bits = []
        for o in others:
            ou = utils.safe_url(o.get("url"), allowed_hosts=config.JOB_ALLOWED_HOSTS)
            label = E(o.get("source", "source"))
            bits.append(f"<a href='{E(ou)}' target='_blank' rel='noopener noreferrer'>{label}</a>" if ou else label)
        other = "<br><span class='note'>also: " + ", ".join(bits) + "</span>"
    tech = job.get("tech") or []
    detail_bits = []
    if tech:
        detail_bits.append("Tech: " + ", ".join(E(x) for x in tech))
    if job.get("employment_type"):
        detail_bits.append("Type: " + E(job["employment_type"]))
    if job.get("language"):
        detail_bits.append("Language: " + E(job["language"]))
    if job.get("snippet"):
        detail_bits.append("Snippet: " + E(job["snippet"][:240]))
    details = ""
    if detail_bits:
        details = ("<details class='job-details'><summary>details</summary><span class='note'>"
                   + " · ".join(detail_bits) + "</span></details>")
    key = E(job.get("canonical_key") or f"{job.get('source')}:{job.get('id')}", quote=True)
    first_seen = str(job.get("first_seen") or today)
    seen_before = "1" if job.get("badge") not in ("NEW", "CHANGED") else "0"
    attrs = {
        "source": job.get("source", ""), "mode": job.get("work_mode_norm", ""),
        "seniority": job.get("seniority", ""), "tech": "|".join(tech),
        "location": job.get("location_norm", ""),
        "salary-min": job.get("salary_month_min"), "salary-max": job.get("salary_month_max"),
        "new": "1" if job.get("badge") == "NEW" else "0", "seen-before": seen_before,
        "deadline-days": job.get("deadline_days"), "reposted": "1" if others else "0",
        "key": job.get("canonical_key") or key,
    }
    attr_html = " ".join(
        f"data-{k}='{E(str(v), quote=True)}'" for k, v in attrs.items() if v not in (None, ""))
    published_sort = job.get("published_sort", -99999)
    deadline_sort = job.get("deadline_sort", 99999)
    return (f"<tr class='job-row' {attr_html}>"
            f"<td><button type='button' class='watch-star job-fav' title='Save this job' "
            f"aria-label='Save {title}'>☆</button> <span class='job-title'>{link}</span>"
            f"{badge}{urgency}{other}{details}</td>"
            f"<td>{E(job.get('company','') or '—')}</td>"
            f"<td>{E(job.get('location_norm') or job.get('location','') or '—')}</td>"
            f"<td>{E(job.get('work_mode_norm') or '—')}</td>"
            f"<td data-sort='{job.get('salary_month_max') or -1}' class='num'>{_salary(job)}</td>"
            f"<td data-sort='{published_sort}'>{E(job.get('published','') or '—')}</td>"
            f"<td data-sort='{deadline_sort}'>{E(job.get('deadline','') or '—')}</td>"
            f"<td>{E(job.get('source',''))}</td></tr>")


def _options(values):
    return "".join(f"<option value='{E(v, quote=True)}'>{E(v)}</option>" for v in values if v)


def _filter_panel_html(jobs):
    sources = Counter(j.get("source") or "unknown" for j in jobs)
    source_boxes = "".join(
        f"<label style='margin-right:10px'><input type='checkbox' class='job-src' "
        f"value='{E(src, quote=True)}'> {E(src)} <span class='note'>({n})</span></label>"
        for src, n in sorted(sources.items()))
    modes = sorted({j.get("work_mode_norm") for j in jobs if j.get("work_mode_norm")})
    seniority = sorted({j.get("seniority") for j in jobs if j.get("seniority")})
    tech = sorted({x for j in jobs for x in (j.get("tech") or [])})
    locations = sorted({j.get("location_norm") for j in jobs if j.get("location_norm")})
    return f"""
<div class='card' id='job-filter-panel'>
<b>Filter jobs</b>
<div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(155px,1fr));gap:8px;margin-top:8px'>
<label>Search<br><input id='job-q' type='search' aria-label='Search jobs'
 placeholder='python java remote riga…' style='width:100%'></label>
<label>Mode<br><select id='job-mode' aria-label='Work mode'><option value=''>Any</option>{_options(modes)}</select></label>
<label>Seniority<br><select id='job-seniority' aria-label='Seniority'><option value=''>Any</option>{_options(seniority)}</select></label>
<label>Tech<br><select id='job-tech' aria-label='Technology'><option value=''>Any</option>{_options(tech)}</select></label>
<label>Location<br><select id='job-location' aria-label='Location'><option value=''>Any</option>{_options(locations)}</select></label>
<label>Min monthly salary<br><input id='job-min-salary' type='number' min='0' step='100' aria-label='Minimum monthly salary'></label>
<label>Max monthly salary<br><input id='job-max-salary' type='number' min='0' step='100' aria-label='Maximum monthly salary'></label>
</div>
<div style='margin-top:8px'><b>Sources:</b> {source_boxes}</div>
<div style='margin-top:8px'>
<label><input type='checkbox' id='job-new-only'> new only</label>
<label><input type='checkbox' id='job-hide-seen'> hide previously seen</label>
<label><input type='checkbox' id='job-hide-reposts'> hide cross-source reposts</label>
<label><input type='checkbox' id='job-fav-only'> favorites only</label>
<button type='button' id='job-reset'>Reset</button>
<button type='button' id='job-export'>Export CSV</button>
<button type='button' id='job-copy'>Copy links</button>
</div>
<div class='note' id='job-count' aria-live='polite'></div>
<div class='note' id='job-active-filters'></div>
</div>
"""


def _link_list(rows, limit=8):
    bits = []
    for job in rows[:limit]:
        u = utils.safe_url(job.get("url"), allowed_hosts=config.JOB_ALLOWED_HOSTS)
        label = f"{job.get('title', '')} — {job.get('company', '')}".strip(" —")
        bits.append(f"<li><a href='{E(u)}' target='_blank' rel='noopener noreferrer'>{E(label)}</a></li>" if u else f"<li>{E(label)}</li>")
    more = len(rows) - len(bits)
    if more > 0:
        bits.append(f"<li class='note'>+{more} more in the table below</li>")
    return "".join(bits)


def _summary_sections_html(jobs):
    new_rows = [j for j in jobs if j.get("badge") == "NEW"]
    closing = sorted((j for j in jobs if j.get("deadline_days") is not None and j.get("deadline_days") >= 0),
                     key=lambda j: j.get("deadline_days", 99999))
    # Group punctuation/legal-form variants of the same employer together
    # ('Ubiquiti (Latvia) SIA' vs 'Ubiquiti (Latvia), SIA'); display the most
    # frequent raw variant, filter by it minus trailing legal tokens so the
    # substring search hits every variant.
    import jobs as _jobs_mod
    grouped = {}
    for j in jobs:
        raw = (j.get("company") or "").strip()
        if not raw:
            continue
        key = _jobs_mod.normalize_company_key(raw)
        slot = grouped.setdefault(key, {"count": 0, "forms": Counter()})
        slot["count"] += 1
        slot["forms"][raw] += 1
    employers = Counter()
    display = {}
    for key, slot in grouped.items():
        form = slot["forms"].most_common(1)[0][0]
        employers[form] = slot["count"]
        display[form] = form
    sources = Counter(j.get("source") or "unknown" for j in jobs)

    def _search_form(name):
        words = name.split()
        while words and words[-1].strip(",.").lower() in _jobs_mod.LEGAL_SUFFIXES:
            words.pop()
        return (" ".join(words) or name).strip(",. ") or name

    employer_bits = "".join(
        f"<button type='button' class='job-company-filter' data-company='{E(_search_form(name), quote=True)}' "
        f"title='Filter to this employer'>{E(name)} ({n})</button> "
        for name, n in employers.most_common(10))
    source_bits = " · ".join(f"{E(src)} {n}" for src, n in sorted(sources.items()))
    new_section = f"<div class='card'><h3>New today</h3><ul>{_link_list(new_rows)}</ul></div>" if new_rows else ""
    closing_section = f"<div class='card'><h3>Closing soon</h3><ul>{_link_list(closing)}</ul></div>" if closing else ""
    return f"""
<div class='kpis'>
{web_style.kpi('Open ads', len(jobs))}{web_style.kpi('New today', len(new_rows))}
{web_style.kpi('Employers', len(employers))}{web_style.kpi('With salary', sum(1 for j in jobs if j.get('salary_min') is not None))}
{web_style.kpi('Closing ≤7d', sum(1 for j in jobs if j.get('deadline_days') is not None and 0 <= j.get('deadline_days') <= 7))}
</div>
{new_section}{closing_section}
<div class='card'><h3>Top employers</h3>{employer_bits}<p class='note'>Click an employer to filter the table.</p></div>
<div class='card'><h3>Source coverage</h3><p>{source_bits}</p></div>
"""


def build_html(jobs, today, errors=None, merged=0):
    rows = "\n".join(_row(j, i, today) for i, j in enumerate(jobs))
    errors = errors or {}
    banner = ""
    if errors:
        banner = ("<div class='error-banner'><b>Some job sources failed:</b> "
                  + E("; ".join(f"{k}: {v}" for k, v in sorted(errors.items()))) + "</div>")
    body = f"""
<h1>IT jobs — {E(today)}</h1>
{banner}
{_summary_sections_html(jobs)}
{_filter_panel_html(jobs)}
<div class='card'><div class='scroll-x'><table id='{TABLE_ID}' data-sortable='1'><tr>
<th class='sort-th' onclick="sortTable('{TABLE_ID}',0)">Title</th>
<th class='sort-th' onclick="sortTable('{TABLE_ID}',1)">Company</th>
<th class='sort-th' onclick="sortTable('{TABLE_ID}',2)">Location</th>
<th class='sort-th' onclick="sortTable('{TABLE_ID}',3)">Mode</th>
<th class='sort-th' onclick="sortTable('{TABLE_ID}',4)">Salary</th>
<th class='sort-th' onclick="sortTable('{TABLE_ID}',5)">Published</th>
<th class='sort-th' onclick="sortTable('{TABLE_ID}',6)">Deadline</th>
<th class='sort-th' onclick="sortTable('{TABLE_ID}',7)">Source</th>
</tr>{rows}</table></div>
<div id='job-empty' class='note' style='display:none;padding:12px'>No jobs match the active filters. Try Reset or broadening the search.</div></div>
<p class='note'>Sources: cv.lv, CV Market, VisiDarbi.lv (an aggregator across Latvian job boards) and ss.com programmer vacancies. Search uses AND matching across multiple keywords. Filters persist locally and can be shared through the URL query string. Click a column header to sort; click again to reverse.</p>
{JOB_FILTER_JS}
"""
    new_count = sum(1 for j in jobs if j.get("badge") == "NEW")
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
