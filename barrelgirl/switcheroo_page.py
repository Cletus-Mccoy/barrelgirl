#!/usr/bin/env python3
"""The switcheroo page (card 15): a static page written next to the bench page on every rebuild (history.py), with the adopted
recipes of the store built in. It talks to the switcheroo API (switcheroo.py) on the engine host from the browser:

  API address   the page origin with bench. replaced by switcheroo. (https://bench.example -> https://switcheroo.example), or ?api=URL
  token         typed once, kept in this browser (localStorage); every call sends it as a bearer token
  recipes       the adopted recipes of the store at rebuild time; the switcheroo checks each one again against its site policy

The page only shows and asks. The work and every check happen on the engine host."""
import html, json


def store_recipes(db):
    """Adopted recipes, current version, as the page needs them: id, title, model, host, version, hash, recipe."""
    import recipes as rs
    out = []
    for row in db.execute("SELECT id FROM recipes WHERE state = 'adopted' ORDER BY id"):
        g = rs.get(db, row["id"])
        r = g["recipe"]
        out.append({"id": r["id"], "title": r.get("title", ""), "model": r["model"]["name"], "host": r.get("host", ""),
                    "version": g["version"], "hash": g["hash"], "recipe": r})
    return out


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Switcheroo</title><link rel="icon" type="image/svg+xml" href="switcheroo.svg"><meta property="og:image" content="switcheroo-banner.webp">
<style>
:root{--bg:#e3e8ed;--panel:#f7f9fb;--ink:#1f2933;--mute:#52606d;--line:#c6cfd8;--band:#5b6b7a;--bandink:#d9e0e6;--good:#2f855a;--warn:#b7791f;--bad:#c53030;
--grad:linear-gradient(90deg,#8ec5ff,#f3b58a);--gradink:#1f2933}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#5b6b7a;--panel:#3f4b57;--ink:#eef2f5;--mute:#c3ccd5;--line:#6b7b8a;--band:#4c5a68;--bandink:#d9e0e6;--good:#7fd1a1;--warn:#f3c37a;--bad:#ff9b8f}}
:root[data-theme=dark]{--bg:#5b6b7a;--panel:#3f4b57;--ink:#eef2f5;--mute:#c3ccd5;--line:#6b7b8a;--band:#4c5a68;--bandink:#d9e0e6;--good:#7fd1a1;--warn:#f3c37a;--bad:#ff9b8f}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 Montserrat,Avenir,"Segoe UI",system-ui,sans-serif;text-align:center}
header{background:var(--band);padding:26px 16px 22px}header svg{width:64px;height:64px;display:block;margin:0 auto 6px}
.word{font-size:34px;font-weight:700;letter-spacing:.22em;margin:0;background:var(--grad);-webkit-background-clip:text;background-clip:text;color:transparent;padding-left:.22em}
.sub{margin:4px 0 0;font-size:12px;letter-spacing:.32em;color:var(--bandink);text-transform:uppercase;padding-left:.32em}
main{max-width:1100px;margin:0 auto;padding:22px 16px 28px}.lead{color:var(--mute);margin:0 0 20px}
.row{display:grid;grid-template-columns:1fr 1fr;gap:18px}.card{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:18px}
h2{font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:var(--mute);margin:0 0 12px;font-weight:600}
.big{font-size:20px;font-weight:600}.mute{color:var(--mute)}.kv{display:grid;grid-template-columns:auto auto;gap:4px 14px;justify-content:center;margin-top:10px}
.kv b{font-weight:600;text-align:right}.kv span{text-align:left}
label{display:block;margin:10px auto 4px;color:var(--mute);font-size:13px}select,input[type=number],input[type=text],input[type=password]{font:inherit;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);width:100%;max-width:440px}
button{font:inherit;padding:8px 16px;border-radius:999px;border:1px solid var(--line);background:var(--panel);color:var(--ink);cursor:pointer;margin:6px 4px}
button.go{background:var(--grad);border-color:transparent;color:var(--gradink);font-weight:600}button.stop{border-color:var(--bad);color:var(--bad)}button:disabled{opacity:.45;cursor:default}
.chip{display:inline-block;padding:1px 9px;border-radius:999px;border:1px solid currentColor;font-size:12px;margin-left:6px}.good{color:var(--good)}.warn{color:var(--warn)}.bad{color:var(--bad)}
.banner{padding:10px 14px;border-radius:10px;margin:0 0 16px;border:1px solid var(--warn);color:var(--warn)}
pre{text-align:left;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:10px;max-height:320px;overflow:auto;font-size:12px;white-space:pre-wrap;margin:10px 0 0}
.checks{display:flex;gap:18px;justify-content:center;margin-top:10px}.checks label{display:inline;margin:0;color:var(--ink)}
input::placeholder{color:var(--mute);opacity:.85}.errs{color:var(--bad);font-size:13px;margin-top:8px}.small{font-size:12px}a{color:inherit}
@media (max-width:900px){.row{grid-template-columns:minmax(0,1fr)}.card{padding:14px 12px;overflow-x:auto}.word{font-size:26px;letter-spacing:.14em}.kv{overflow-wrap:anywhere}.checks{flex-wrap:wrap}
button,select,input[type=number],input[type=text],input[type=password]{min-height:44px;font-size:16px}.checks label{padding:10px 0}}
</style></head><body>
<header>
<svg viewBox="0 0 64 64" fill="none" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><defs><linearGradient id="sg" x1="8" y1="0" x2="56" y2="0" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="#8ec5ff"/><stop offset="1" stop-color="#f3b58a"/></linearGradient></defs><g stroke="url(#sg)" stroke-width="3"><path d="M12 36 A14 14 0 0 1 26 20 H48"/><path d="M41 13 L48 20 L41 27"/><path d="M52 28 A14 14 0 0 1 38 44 H16"/><path d="M23 37 L16 44 L23 51"/></g></svg>
<h1 class="word">SWITCHEROO</h1><p class="sub">LLM model switcher</p>
</header>
<main>
<p class="lead">Serve a stored recipe for a fixed time; production comes back on its own when the time is up or on Revert.</p>
<div id="banner"></div>
<div class="row">
 <div class="card"><h2>Engine now</h2><div id="engine" class="mute">connecting...</div><div id="switch"></div></div>
 <div class="card"><h2>Start a trial</h2>
  <label for="recipe">Recipe (adopted in the store)</label><select id="recipe"></select>
  <div id="rinfo" class="mute small"></div>
  <label for="mins">Minutes</label><input id="mins" type="number" value="60" min="5" max="180" style="max-width:140px">
  <div class="checks"><label><input type="checkbox" id="bench"> speed rows first</label><label><input type="checkbox" id="force"> even if the engine is busy</label></div>
  <label for="note">Note</label><input id="note" type="text" maxlength="200" placeholder="why this trial">
  <div><button id="check">Check policy</button><button id="start" class="go">Start trial</button></div>
  <div id="formmsg"></div>
 </div>
</div>
<div class="card" style="margin-top:18px"><h2>Bench calendar</h2>
 <div class="mute small">Nights on the engine host. The planner books them after the owner approved the week; a swap that reaches into a booked night is refused.</div>
 <div id="cal" class="mute" style="margin-top:10px">connecting...</div></div>
<div class="card" style="margin-top:18px"><h2>Progress</h2><div id="req" class="mute">No request from this page yet.</div><pre id="log" hidden></pre></div>
<div class="card" style="margin-top:18px"><h2>Access</h2>
 <div class="mute small">API <span id="api"></span>. The token stays in this browser.</div>
 <input id="token" type="password" placeholder="switcheroo token" style="max-width:340px;margin-top:8px"> <button id="save">Save token</button><button id="forget">Forget</button>
</div>
<p class="mute small" style="margin-top:18px">Recipes as of the last bench page rebuild, __BUILT__. <a href="./" style="color:inherit">Bench page</a></p>
</main>
<script id="recipes" type="application/json">__RECIPES__</script>
<script>
(function(){
var R=JSON.parse(document.getElementById('recipes').textContent),q=new URLSearchParams(location.search);
var API=q.get('api')||location.origin.replace('://bench.','://switcheroo.');
var $=function(id){return document.getElementById(id)},TK='switcheroo-token',rid=null,status=null;
function tok(){try{return localStorage.getItem(TK)||''}catch(e){return ''}}
function el(t,a,txt){var e=document.createElement(t);for(var k in (a||{}))e.setAttribute(k,a[k]);if(txt!=null)e.textContent=txt;return e}
function call(path,body){return fetch(API+path,{method:body?'POST':'GET',headers:Object.assign({'Authorization':'Bearer '+tok()},body?{'Content-Type':'application/json'}:{}),body:body?JSON.stringify(body):undefined}).then(function(r){return r.json().then(function(d){d._code=r.status;return d})})}
$('api').textContent=API;
$('save').onclick=function(){try{localStorage.setItem(TK,$('token').value.trim())}catch(e){}$('token').value='';poll()};
$('forget').onclick=function(){try{localStorage.removeItem(TK)}catch(e){}poll()};
function fillRecipes(host){var s=$('recipe'),keep=s.value;s.innerHTML='';R.filter(function(r){return !host||r.host===host}).forEach(function(r){s.appendChild(el('option',{value:r.id},r.id+'  (v'+r.version+')'))});if(keep)s.value=keep;info()}
function cur(){var id=$('recipe').value;return R.filter(function(r){return r.id===id})[0]}
function info(){var r=cur();$('rinfo').textContent=r?(r.title+' · '+r.model):'No adopted recipe for this host.'}
$('recipe').onchange=info;
function kv(rows){var d=el('div',{class:'kv'});rows.forEach(function(x){d.appendChild(el('b',{},x[0]));d.appendChild(el('span',{},x[1]))});return d}
function pct(v){return v==null?'–':Math.round(v*100)+'%'}
function render(d){
  status=d;var e=d.engine,b=$('banner');b.innerHTML='';
  if(d.other_swap_running&&!(d.switch&&d.switch.live))b.appendChild(el('div',{class:'banner'},'A bench hold or another swap is running on the engine host: new trials are refused until it ends.'));
  var en=$('engine');en.innerHTML='';en.className='';
  en.appendChild(el('div',{class:'big'},e.model||'no model answering'));
  var h=el('span',{class:'chip '+(e.healthy?'good':'bad')},e.healthy?'healthy':'not healthy');en.firstChild.appendChild(h);
  en.appendChild(kv([['Running',e.running==null?'–':String(e.running)],['Waiting',e.waiting==null?'–':String(e.waiting)],['KV cache',pct(e.kv_use)]]));
  var sw=$('switch');sw.innerHTML='';var s=d.switch;
  if(s){var live=!!s.live;
    // unit_state inactive contains the word active: the old substring test showed an ended trial as running and kept Start disabled (card 36)
    sw.appendChild(el('div',{style:'margin-top:14px',class:'big'},(live?'Trial: ':'Last trial: ')+s.recipe+' v'+s.version));
    var kind=s.kind==='ollama'?'Ollama, next to production':s.kind?'vLLM, replaces production':'';
    sw.appendChild(kv([['State',live?'running':(s.state||'ended')],['Engine',kind||'–'],['Started',s.started||'–'],['Time left',live?Math.ceil((s.seconds_left||0)/60)+' min':'–'],['Label',s.label]]));
    if(live){var rv=el('button',{class:'stop'},'Revert to production now');rv.onclick=revert;sw.appendChild(rv)}
    if(!rid)rid=s.rid;}
  var p=d.policy||{};$('mins').max=p.max_minutes||180;$('mins').min=p.min_minutes||5;
  if(!$('recipe').options.length||$('recipe').dataset.host!==(p.host||'')){$('recipe').dataset.host=p.host||'';fillRecipes(p.host)}
  $('start').disabled=d.other_swap_running||(s&&s.live);
}
function poll(){
  if(!tok()){$('engine').textContent='Save the switcheroo token below to connect.';$('engine').className='mute';fillRecipes('');return}
  call('/api/status').then(function(d){if(d._code===401){$('engine').textContent='The token was refused.';return}render(d);if(rid)progress()}).catch(function(){$('engine').textContent='The switcheroo API does not answer at '+API+'.';$('engine').className='bad'})
}
function progress(){
  call('/api/requests/'+rid).then(function(d){var r=$('req');r.innerHTML='';r.className='';
    r.appendChild(el('div',{},'Request '+rid+': '));r.firstChild.appendChild(el('b',{},d.state||d.error||'?'));
    (d.errors||[]).forEach(function(x){r.appendChild(el('div',{class:'errs'},x))});
    if(d.state==='started'||(status&&status.switch&&status.switch.rid===rid))call('/api/log?rid='+rid+'&lines=60').then(function(l){var pre=$('log');if(l.lines){pre.hidden=false;pre.textContent=l.lines.join('\n');pre.scrollTop=pre.scrollHeight}})})
}
function req(){var r=cur();return {recipe:r.recipe,version:r.version,hash:r.hash,minutes:parseInt($('mins').value,10),bench:$('bench').checked,force:$('force').checked,note:$('note').value}}
function msg(d){var m=$('formmsg');m.innerHTML='';if(d.ok)m.appendChild(el('div',{class:'good small'},'The policy allows this recipe.'));(d.errors||[]).forEach(function(x){m.appendChild(el('div',{class:'errs'},x))});if(d.error&&!d.errors)m.appendChild(el('div',{class:'errs'},d.error))}
$('check').onclick=function(){var r=cur();if(r)call('/api/check',{recipe:r.recipe}).then(msg)};
$('start').onclick=function(){var r=cur();if(!r)return;if(!confirm('Swap the engine to '+r.id+' for '+$('mins').value+' minutes? Production is down while it loads.'))return;
  call('/api/swap',req()).then(function(d){msg(d);if(d.rid){rid=d.rid;$('log').textContent='';progress()}})};
function revert(){if(!confirm('Stop the trial and bring production back?'))return;call('/api/revert',{note:'revert from the page'}).then(function(d){msg(d);setTimeout(poll,1500)})}
function when(t){var d=new Date(t);return d.toLocaleDateString(undefined,{weekday:'short',day:'numeric',month:'short'})+' '+d.toLocaleTimeString(undefined,{hour:'2-digit',minute:'2-digit'})}
function calendar(){
  if(!tok())return;
  call('/api/calendar').then(function(d){var c=$('cal');c.innerHTML='';c.className='';
    if(!d.slots){c.textContent=d.error||'No calendar.';c.className='mute';return}
    var where=d.readonly?' Book in the window scheduler ('+d.rules.resource+').':'';
    if(!d.slots.length){c.textContent='Nothing booked or requested.'+(d.rules.window?' Window '+d.rules.window.join(' to ')+'.':'')+where;c.className='mute';return}
    var now=new Date(d.now),t=el('table',{style:'margin:0 auto;border-collapse:collapse'});
    d.slots.forEach(function(s){var tr=el('tr'),on=s.state==='booked'&&new Date(s.start)<=now&&now<new Date(s.end),past=new Date(s.end)<=now;
      [when(s.start)+' to '+when(s.end).split(' ').pop(),s.owner,s.purpose+(s.card?' ('+s.card+')':'')].forEach(function(x){tr.appendChild(el('td',{style:'padding:4px 10px;text-align:left'},x))});
      var st=el('td',{style:'padding:4px 10px'});st.appendChild(el('span',{class:'chip '+(on?'good':s.state==='booked'?'':'warn')},on?'now':past?'done':s.state));tr.appendChild(st);
      var act=el('td');if(!past&&!d.readonly){var b=el('button',{},'Cancel');b.onclick=function(){if(confirm('Cancel '+s.owner+' on '+when(s.start)+'?'))call('/api/calendar/cancel',{id:s.id}).then(calendar)};act.appendChild(b)}
      tr.appendChild(act);if(past)tr.style.opacity='.55';t.appendChild(tr)});
    c.appendChild(t);if(where)c.appendChild(el('p',{class:'mute'},where.trim()))})
}
poll();calendar();setInterval(poll,5000);setInterval(calendar,60000);
})();
</script></body></html>"""


def page(recipes, built):
    data = json.dumps(recipes, separators=(",", ":")).replace("</", "<\\/")
    return PAGE.replace("__RECIPES__", data).replace("__BUILT__", html.escape(built))
