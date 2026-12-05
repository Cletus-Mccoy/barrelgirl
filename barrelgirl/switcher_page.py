#!/usr/bin/env python3
"""The model switcher page (card 15): a static page written next to the bench page on every rebuild (history.py), with the adopted
recipes of the store built in. It talks to the switcher API (switcher.py) on the engine host from the browser:

  API address   the page origin with bench. replaced by switcher. (https://bench.example -> https://switcher.example), or ?api=URL
  token         typed once, kept in this browser (localStorage); every call sends it as a bearer token
  recipes       the adopted recipes of the store at rebuild time; the switcher checks each one again against its site policy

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
<title>Model switcher</title><link rel="icon" href="favicon.svg">
<style>
:root{--bg:#f6f5f2;--panel:#fff;--ink:#1d1d1b;--mute:#6b6b66;--line:#e4e2dc;--accent:#0f7b6c;--good:#2e8b57;--warn:#b7791f;--bad:#c0392b}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#171716;--panel:#20201e;--ink:#ecebe6;--mute:#a09f98;--line:#33322f;--accent:#3fb6a2;--good:#58b37f;--warn:#d9a441;--bad:#e06c5f}}
:root[data-theme=dark]{--bg:#171716;--panel:#20201e;--ink:#ecebe6;--mute:#a09f98;--line:#33322f;--accent:#3fb6a2;--good:#58b37f;--warn:#d9a441;--bad:#e06c5f}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;text-align:center}
main{max-width:1100px;margin:0 auto;padding:28px 16px}h1{margin:0 0 4px;font-size:26px}.lead{color:var(--mute);margin:0 0 20px}
.row{display:grid;grid-template-columns:1fr 1fr;gap:18px;text-align:center}.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:18px}
h2{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--mute);margin:0 0 12px;font-weight:600}
.big{font-size:20px;font-weight:600}.mute{color:var(--mute)}.kv{display:grid;grid-template-columns:auto auto;gap:4px 14px;justify-content:center;margin-top:10px}
.kv b{font-weight:600;text-align:right}.kv span{text-align:left}
label{display:block;margin:10px auto 4px;color:var(--mute);font-size:13px}select,input[type=number],input[type=text],input[type=password]{font:inherit;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);width:100%;max-width:440px}
button{font:inherit;padding:8px 16px;border-radius:8px;border:1px solid var(--line);background:var(--panel);color:var(--ink);cursor:pointer;margin:6px 4px}
button.go{background:var(--accent);border-color:var(--accent);color:#fff}button.stop{border-color:var(--bad);color:var(--bad)}button:disabled{opacity:.45;cursor:default}
.chip{display:inline-block;padding:1px 9px;border-radius:999px;border:1px solid currentColor;font-size:12px;margin-left:6px}.good{color:var(--good)}.warn{color:var(--warn)}.bad{color:var(--bad)}
.banner{padding:10px 14px;border-radius:10px;margin:0 0 16px;border:1px solid var(--warn);color:var(--warn)}
pre{text-align:left;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:10px;max-height:320px;overflow:auto;font-size:12px;white-space:pre-wrap;margin:10px 0 0}
.checks{display:flex;gap:18px;justify-content:center;margin-top:10px}.checks label{display:inline;margin:0;color:var(--ink)}
.errs{color:var(--bad);font-size:13px;margin-top:8px}.small{font-size:12px}
</style></head><body><main>
<h1>Model switcher</h1><p class="lead">Serve a stored recipe for a fixed time; production comes back on its own when the time is up or on Revert.</p>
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
<div class="card" style="margin-top:18px"><h2>Progress</h2><div id="req" class="mute">No request from this page yet.</div><pre id="log" hidden></pre></div>
<div class="card" style="margin-top:18px"><h2>Access</h2>
 <div class="mute small">API <span id="api"></span>. The token stays in this browser.</div>
 <input id="token" type="password" placeholder="switcher token" style="max-width:340px;margin-top:8px"> <button id="save">Save token</button><button id="forget">Forget</button>
</div>
<p class="mute small" style="margin-top:18px">Recipes as of the last bench page rebuild, __BUILT__. <a href="./" style="color:inherit">Bench page</a></p>
</main>
<script id="recipes" type="application/json">__RECIPES__</script>
<script>
(function(){
var R=JSON.parse(document.getElementById('recipes').textContent),q=new URLSearchParams(location.search);
var API=q.get('api')||location.origin.replace('://bench.','://switcher.');
var $=function(id){return document.getElementById(id)},TK='switcher-token',rid=null,status=null;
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
  if(d.other_swap_running&&!(d.switch&&/active|activating/.test(d.switch.unit_state||'')))b.appendChild(el('div',{class:'banner'},'A bench hold or another swap is running on the engine host: new trials are refused until it ends.'));
  var en=$('engine');en.innerHTML='';en.className='';
  en.appendChild(el('div',{class:'big'},e.model||'no model answering'));
  var h=el('span',{class:'chip '+(e.healthy?'good':'bad')},e.healthy?'healthy':'not healthy');en.firstChild.appendChild(h);
  en.appendChild(kv([['Running',e.running==null?'–':String(e.running)],['Waiting',e.waiting==null?'–':String(e.waiting)],['KV cache',pct(e.kv_use)]]));
  var sw=$('switch');sw.innerHTML='';var s=d.switch;
  if(s){var live=/active|activating/.test(s.unit_state||'');
    sw.appendChild(el('div',{style:'margin-top:14px',class:'big'},(live?'Trial: ':'Last trial: ')+s.recipe+' v'+s.version));
    sw.appendChild(kv([['State',s.unit_state+(s.state&&s.state!=='running'?' · '+s.state:'')],['Started',s.started||'–'],['Time left',live?Math.ceil((s.seconds_left||0)/60)+' min':'–'],['Label',s.label]]));
    if(live){var rv=el('button',{class:'stop'},'Revert to production now');rv.onclick=revert;sw.appendChild(rv)}
    if(!rid)rid=s.rid;}
  var p=d.policy||{};$('mins').max=p.max_minutes||180;$('mins').min=p.min_minutes||5;
  if(!$('recipe').options.length||$('recipe').dataset.host!==(p.host||'')){$('recipe').dataset.host=p.host||'';fillRecipes(p.host)}
  $('start').disabled=d.other_swap_running||(s&&/active|activating/.test(s.unit_state||''));
}
function poll(){
  if(!tok()){$('engine').textContent='Save the switcher token below to connect.';$('engine').className='mute';fillRecipes('');return}
  call('/api/status').then(function(d){if(d._code===401){$('engine').textContent='The token was refused.';return}render(d);if(rid)progress()}).catch(function(){$('engine').textContent='The switcher API does not answer at '+API+'.';$('engine').className='bad'})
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
poll();setInterval(poll,5000);
})();
</script></body></html>"""


def page(recipes, built):
    data = json.dumps(recipes, separators=(",", ":")).replace("</", "<\\/")
    return PAGE.replace("__RECIPES__", data).replace("__BUILT__", html.escape(built))
