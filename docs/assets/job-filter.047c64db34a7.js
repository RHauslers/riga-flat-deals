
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
