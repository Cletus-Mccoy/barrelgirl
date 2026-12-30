"""barrelgirl page shell: CSS, the pure helper functions (also run by the tests under node) and the client script.

The page is one self-contained file, no external assets, light and dark. It is drawn for 1080p and up;
at 900px and narrower (phones, tablets: card 28) the PHONE block of the CSS and phone() in the script take over, wider screens never see them.
Everything the script draws comes from the JSON that bench_atlas.build produces; text from result files is only ever set with textContent."""
import html

CSS = """
:root{--bg:#f3f4f1;--panel:#fff;--panel2:#eceee9;--ink:#15191c;--mute:#5f6a70;--line:#d9ddd6;--accent:#0b7a75;--accent-ink:#fff;
--good:#1f8a4c;--warn:#b7791f;--bad:#c2402f;--c0:#0b7a75;--c1:#c2602f;--c2:#6b5bd6;--c3:#b0861f;--c4:#b1387a;--c5:#7a8590;--c6:#2f6fd6;--c7:#5a7d1f;
--sans:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",sans-serif;--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;color-scheme:light}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#0f1417;--panel:#161d21;--panel2:#1d262b;--ink:#e8edee;--mute:#8d9aa0;--line:#2a353b;
--accent:#3cc4bb;--accent-ink:#06201e;--good:#4cc47f;--warn:#e0a94a;--bad:#f06a59;--c0:#3cc4bb;--c1:#f08a55;--c2:#9a8cff;--c3:#e0be55;--c4:#ff7ab8;--c5:#9aa6ae;--c6:#6ea8ff;--c7:#a8cf5a;color-scheme:dark}}
:root[data-theme="dark"]{--c6:#6ea8ff;--c7:#a8cf5a;--bg:#0f1417;--panel:#161d21;--panel2:#1d262b;--ink:#e8edee;--mute:#8d9aa0;--line:#2a353b;
--accent:#3cc4bb;--accent-ink:#06201e;--good:#4cc47f;--warn:#e0a94a;--bad:#f06a59;--c0:#3cc4bb;--c1:#f08a55;--c2:#9a8cff;--c3:#e0be55;--c4:#ff7ab8;--c5:#9aa6ae;color-scheme:dark}
*{box-sizing:border-box}
body{background:var(--bg);color:var(--ink);font:14px/1.45 var(--sans);margin:0}
.app{display:grid;grid-template-columns:230px minmax(0,1fr);min-height:100vh}
.rail{background:var(--panel);border-right:1px solid var(--line);padding:22px 14px;display:flex;flex-direction:column;gap:3px;position:sticky;top:0;height:100vh;overflow:auto}
.brand{display:flex;align-items:center;gap:10px;padding:0 6px 14px}.brand .mark{width:40px;height:40px;border-radius:10px;flex:none}.brand b{display:block;font-weight:700;font-size:18px;line-height:1.1;letter-spacing:-.2px}
.brand small{display:block;font-weight:500;color:var(--mute);font-size:11px;letter-spacing:.2px;margin-top:3px}.foot .sub{font-family:var(--mono);font-size:10.5px}
.rail a{display:flex;align-items:center;gap:9px;padding:7px 10px;border-radius:7px;color:var(--ink);text-decoration:none;font-weight:500}
.rail a:hover{background:var(--panel2)}
.rail a[aria-current="page"]{background:var(--accent);color:var(--accent-ink)}
.rail h6{margin:16px 10px 4px;font-size:10.5px;letter-spacing:.9px;text-transform:uppercase;color:var(--mute);font-weight:600}
.dot{width:9px;height:9px;border-radius:50%;display:inline-block;flex:none}
.rail .foot{margin-top:auto;padding:10px;font-size:11.5px;color:var(--mute)}
main{padding:26px 34px 60px;min-width:0}
h1{font-size:24px;margin:0 0 4px;font-weight:700;text-align:center}
h2{font-size:18px;margin:0 0 8px;text-align:center}
.lead{color:var(--mute);margin:0 auto 20px;text-align:center;max-width:80ch}
.banner{background:var(--panel2);border:1px dashed var(--line);border-radius:8px;padding:8px 14px;color:var(--mute);font-size:12.5px;text-align:center;margin:0 auto 18px;max-width:130ch}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:18px;min-width:0}
.row{display:grid;gap:18px}.top{grid-template-columns:minmax(0,1.15fr) minmax(0,1fr)}
.cardtitle{font-size:11.5px;letter-spacing:.8px;text-transform:uppercase;color:var(--mute);font-weight:600;text-align:center;margin:0 0 10px}
table{border-collapse:collapse;width:100%}
th,td{text-align:center;padding:9px 8px;border-bottom:1px solid var(--line)}
th{font-size:11px;letter-spacing:.7px;text-transform:uppercase;color:var(--mute);font-weight:600}
td.name{text-align:left;font-weight:600;white-space:nowrap}
tr:last-child td{border-bottom:0}
.cell{display:inline-flex;flex-direction:column;align-items:center;gap:2px;padding:5px 10px;border-radius:8px;cursor:pointer;border:1px solid transparent;min-width:96px;background:none;color:inherit;font:inherit}
.cell:hover{border-color:var(--accent);background:var(--panel2)}
.cell .v{font:500 17px var(--mono);font-variant-numeric:tabular-nums}
.cell .s{font-size:11px;color:var(--mute);max-width:150px}
.cell.gap{opacity:.6}.cell.gap .v{font-size:13px;color:var(--mute)}
.gapbg{background:repeating-linear-gradient(135deg,transparent 0 6px,var(--panel2) 6px 7px)}
.chip{display:inline-block;font-size:10.5px;border-radius:999px;padding:1px 7px;border:1px solid var(--line);color:var(--mute);white-space:nowrap}
.chip.good{color:var(--good);border-color:var(--good)}.chip.warn{color:var(--warn);border-color:var(--warn)}.chip.bad{color:var(--bad);border-color:var(--bad)}
.cover{display:flex;flex-wrap:wrap;gap:8px;justify-content:center}
.gapitem{background:var(--panel2);border-radius:999px;padding:4px 12px;font-size:12px}
.bar{height:6px;border-radius:3px;background:var(--panel2);overflow:hidden;width:100%;margin-top:3px}.bar i{display:block;height:100%;background:var(--accent)}
.toolbar{display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin:0 0 16px;align-items:center}
.pill{border:1px solid var(--line);background:var(--panel);color:var(--ink);padding:6px 13px;border-radius:999px;cursor:pointer;font:500 13px var(--sans);display:inline-flex;gap:7px;align-items:center}
.pill[aria-pressed="true"]{background:var(--ink);color:var(--bg);border-color:var(--ink)}
.pill:focus-visible,.cell:focus-visible,.rail a:focus-visible,.tab:focus-visible,.hc:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.tabs{display:flex;gap:4px;justify-content:center;margin:0 auto 16px;background:var(--panel2);padding:4px;border-radius:10px;width:max-content}
.tab{border:0;background:none;color:var(--mute);padding:7px 18px;border-radius:7px;font:600 13px var(--sans);cursor:pointer}
.tab[aria-selected="true"]{background:var(--panel);color:var(--ink);box-shadow:0 1px 2px #0003}
.five{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px;margin-bottom:18px}
.five .card{padding:14px;text-align:center}
.tile{display:flex;flex-direction:column;align-items:center;gap:2px;cursor:pointer;color:inherit;font:inherit;width:100%}
.tile:hover{border-color:var(--accent)}
.tile .k{font-size:11px;letter-spacing:.7px;text-transform:uppercase;color:var(--mute);font-weight:600}
.tile .big{font:500 28px var(--mono);margin:4px 0 2px}.tile .s{font-size:11px;color:var(--mute)}
.drawer{position:fixed;top:0;right:0;height:100vh;width:460px;background:var(--panel);border-left:1px solid var(--line);box-shadow:-12px 0 40px #0004;padding:22px 22px 30px;overflow:auto;transform:translateX(105%);transition:transform .22s ease;z-index:30}
.drawer.open{transform:none}
.drawer h3{margin:0 0 2px;font-size:17px;padding-right:36px}
.drawer .x{position:absolute;top:14px;right:14px;border:0;background:var(--panel2);color:var(--ink);border-radius:7px;width:30px;height:30px;cursor:pointer;font-size:16px}
.kv{display:grid;grid-template-columns:132px 1fr;gap:7px 12px;font-size:12.5px;margin:12px 0;align-items:baseline}
.kv dt{color:var(--mute)}.kv dd{margin:0;word-break:break-word}
.kv dd.num{font-family:var(--mono);font-size:12px;font-variant-numeric:tabular-nums}
.kv dd.mono{font-family:var(--mono);font-size:11.5px;color:var(--mute)}
.kv .grp{grid-column:1/-1;font-size:10.5px;letter-spacing:.8px;text-transform:uppercase;color:var(--mute);font-weight:600;margin-top:8px;padding-top:9px;border-top:1px solid var(--line)}
.kv .grp:first-child{margin-top:0;padding-top:0;border-top:0}
.kv .mbar{display:inline-flex;align-items:center;gap:8px}.kv .mbar i{display:inline-block;height:6px;width:90px;border-radius:3px;background:var(--panel2);overflow:hidden;vertical-align:middle}.kv .mbar i b{display:block;height:100%;background:var(--accent)}
.links{display:flex;flex-direction:column;gap:9px;margin-top:14px;padding-top:10px;border-top:1px solid var(--line)}
.links .lk{display:flex;flex-direction:column;gap:1px}.links .sub{font:11px var(--mono);color:var(--mute)}
.links .lkh{font-size:10.5px;letter-spacing:.8px;text-transform:uppercase;color:var(--mute);font-weight:600}
.links a,.links button{color:var(--accent);background:none;border:0;padding:0;font:inherit;cursor:pointer;text-align:left;text-decoration:underline}
.msg{border:1px solid var(--line);border-radius:10px;margin:.5rem 0;background:var(--panel2)}
.msg .r{padding:.2rem .7rem;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--mute);border-bottom:1px solid var(--line)}
.msg pre{margin:0;padding:.5rem .7rem;white-space:pre-wrap;word-break:break-word;font:12px var(--mono);max-height:320px;overflow:auto}
.view{display:none}.view.on{display:block}
.legend{display:flex;gap:14px;justify-content:center;flex-wrap:wrap;font-size:12px;color:var(--mute);margin-top:8px}
.legend2{display:flex;flex-wrap:wrap;justify-content:center;align-items:center;gap:4px 12px;font-size:12px;color:var(--mute);margin-top:10px}
.legend2 b{font-weight:600;color:var(--ink);margin-left:8px}
.legend2 span{display:inline-flex;gap:3px;align-items:center;cursor:help}
.legend2 svg{flex:none}
.legend2 .lggrp{display:inline-flex;align-items:center;gap:4px 10px;white-space:nowrap}
.legend span{display:inline-flex;gap:6px;align-items:center}
svg text{font-family:var(--sans);fill:var(--mute);font-size:11px}
svg.verdict text{font-size:13px}
svg.verdict g.lb text{font-size:11.5px}
svg.verdict{display:block;max-height:calc(100vh - 310px);min-height:340px;margin:0 auto}
.says{display:grid;gap:12px;max-height:calc(100vh - 250px);min-height:400px;overflow-y:auto;padding-right:6px;align-content:start}
svg.verdict g.pt,svg.verdict g.lb{transition:opacity .12s}
svg.verdict.on g.pt:not(.hl),svg.verdict.on g.lb:not(.hl){opacity:.18}
svg.verdict g.lb.hl rect{stroke-width:2.5}
.kinds{display:inline-flex;gap:6px}
.row.two{grid-template-columns:repeat(2,minmax(0,1fr));max-width:1500px;margin:0 auto}
.corner{width:260px}.five.prod{grid-template-columns:repeat(4,minmax(0,1fr))}
.heat{display:grid;grid-template-columns:130px repeat(var(--eps),minmax(0,1fr));gap:8px;align-items:stretch}
.heat .h{font-size:11px;letter-spacing:.6px;text-transform:uppercase;color:var(--mute);text-align:center;align-self:end;font-weight:600}
.heat .r{align-self:center;font-weight:600}
.hc{border-radius:9px;padding:12px 6px;text-align:center;border:2px solid var(--line);cursor:pointer;background:var(--panel2);color:var(--ink);font:inherit}
.hc b{display:block;font:500 20px var(--mono)}.hc span{font-size:11px;color:var(--mute)}.hc.none{opacity:.5;cursor:default;border-style:dashed}
.note{font-size:12px;color:var(--mute);text-align:center;margin-top:10px}
tr.grp td{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--mute);text-align:center;padding-top:14px;font-weight:600}
.navgrp{font-size:11px;letter-spacing:.08em;text-transform:uppercase;color:var(--mute);margin:12px 0 4px 10px}
.say{text-align:center}.say b{font-weight:700}.say div{color:var(--mute);max-width:60ch;margin:2px auto 0}
.method{max-width:84ch;margin:0 auto}.method h3{margin:20px 0 4px}.method p{margin:0 0 8px;color:var(--mute)}
input[type=search]{padding:8px 14px;border-radius:999px;border:1px solid var(--line);background:var(--panel);color:var(--ink);width:320px;font:inherit}
@media (prefers-reduced-motion:reduce){.drawer{transition:none}}
/* PHONE (card 28): the menu goes on top, wide tables scroll inside their own box, the drawer fills the screen. The width is the one phone() uses. */
@media (max-width:1200px){.tbl{overflow-x:auto;overscroll-behavior-x:contain}}
@media (max-width:900px){
body{-webkit-text-size-adjust:100%;text-size-adjust:100%}
.app{display:block;min-height:0}
.rail{position:static;height:auto;flex-flow:row wrap;justify-content:center;gap:6px;padding:12px;border-right:0;border-bottom:1px solid var(--line);overflow:visible}
.rail .brand{flex:1 0 100%;justify-content:center;padding:0 0 4px}
.rail h6,.rail .foot{display:none}
.rail a{min-height:44px;padding:7px 12px;white-space:nowrap}
#modelnav{order:1;flex:1 0 100%;min-width:0;display:flex;align-items:center;gap:6px;overflow-x:auto;overscroll-behavior-x:contain;border-top:1px solid var(--line);padding-top:6px}
#modelnav a{border:1px solid var(--line);flex:none}.navgrp{margin:0 4px;white-space:nowrap;flex:none}
main{padding:18px 12px 40px}
h1{font-size:21px;overflow-wrap:anywhere}
.card{padding:14px 12px}
.row,.row.top,.row.two{grid-template-columns:minmax(0,1fr)}
.tbl td.name{position:sticky;left:0;z-index:1;background:var(--panel);white-space:normal;overflow-wrap:anywhere;min-width:112px;max-width:150px}
.tbl .corner,.tbl .first{width:auto;position:sticky;left:0;z-index:1;background:var(--panel)}
.tbl .stick{position:sticky;left:12px;right:12px;display:inline-block}
.pill,.tab,.cell,.links button,.key a{min-height:44px}
.pill{padding:6px 14px}.tab{padding:7px 14px}
.tabs{width:auto;max-width:max-content;flex-wrap:wrap}
.lane{position:relative}.lane::after{content:"";position:absolute;inset:-13px -8px}
.tbl td.name a{padding:12px 0}.tbl td.run{min-width:170px}
.key{display:flex;flex-wrap:wrap;justify-content:center;gap:0 14px;margin-top:6px}
.key a{display:inline-flex;align-items:center;gap:6px;color:inherit;text-decoration:none;font-size:13px}
.key b{border:1.5px solid;border-radius:4px;min-width:22px;padding:0 4px;text-align:center;font-size:11.5px}
.kinds{flex-wrap:wrap;justify-content:center}
.five,.five.prod{grid-template-columns:repeat(auto-fit,minmax(120px,1fr))}
.five .card{padding:12px 6px}
.heat{grid-template-columns:86px repeat(var(--eps),minmax(92px,1fr));min-width:max-content}
.heat .hc{max-width:180px}
.heat .r{position:sticky;left:0;z-index:1;background:var(--panel);align-self:stretch;display:flex;align-items:center}
.gapitem{border-radius:12px}
.legend2 .lggrp{flex-wrap:wrap;justify-content:center;white-space:normal}
svg.verdict{max-height:none;min-height:0}
.says{max-height:none;min-height:0;overflow:visible;padding-right:0}
input[type=search]{width:100%;max-width:420px;min-height:44px;font-size:16px}
.drawer{width:min(460px,100vw);height:100dvh;padding:18px 16px 30px;overscroll-behavior:contain;visibility:hidden;transition:transform .22s ease,visibility .22s}
.drawer.open{visibility:visible}
.drawer h3{padding-right:52px;overflow-wrap:anywhere}
.drawer .x{width:44px;height:44px;top:10px;right:10px}
.kv{grid-template-columns:112px minmax(0,1fr)}
.links .sub{overflow-wrap:anywhere}
}
@media (max-width:407px){.five:not(.prod) .card:last-child{grid-column:1/-1}}
"""

# Pure helpers, kept free of the DOM so the tests run them under node (scripts/checks/test_bench_ui.py).
JS_PURE = """
function differs(vals){
  var n=vals.filter(function(v){return v!=null});
  if(!n.length)return false;
  if(n.length<vals.length)return true;
  var hi=Math.max.apply(null,n),lo=Math.min.apply(null,n);
  return (hi-lo)>Math.max(0.5,0.02*Math.abs(hi));
}
function bestIndexes(vals,hi){
  var n=vals.filter(function(v){return v!=null});
  if(n.length<2)return [];
  var b=hi?Math.max.apply(null,n):Math.min.apply(null,n);
  if(Math.max.apply(null,n)===Math.min.apply(null,n))return [];
  var out=[];vals.forEach(function(v,i){if(v===b)out.push(i)});return out;
}
function niceMax(v){var m=Math.pow(10,Math.floor(Math.log10(Math.max(v,1))));var s=[1,1.5,2,2.5,3,4,5,6,8,10];for(var i=0;i<s.length;i++)if(v<=s[i]*m)return s[i]*m;return 10*m}
function spread(ys,gap,lo,hi){   // label heights: at least gap apart, inside lo..hi, in the order of ys
  var o=ys.map(function(y,i){return i}).sort(function(a,b){return ys[a]-ys[b]}),out=ys.slice(),i;
  for(i=0;i<o.length;i++)out[o[i]]=Math.max(out[o[i]],i?out[o[i-1]]+gap:lo);
  for(i=o.length-1;i>=0;i--)out[o[i]]=Math.min(out[o[i]],i<o.length-1?out[o[i+1]]-gap:hi);
  return out;
}
"""

JS = r"""
(function(){
'use strict';
var D=JSON.parse(document.getElementById('atlas-data').textContent);
var NC=false,DIFF=true,SEL=null,PANE='speed',LANE='chat',NS='http://www.w3.org/2000/svg';
function $(s,r){return (r||document).querySelector(s)}
function add(e,c){if(c==null||c===false)return;if(Array.isArray(c))c.forEach(function(x){add(e,x)});else e.appendChild(typeof c==='object'?c:document.createTextNode(String(c)))}
function E(tag,p){var e=document.createElement(tag);p=p||{};for(var k in p){var v=p[k];if(v==null||v===false)continue;
  if(k==='class')e.className=v;else if(k==='text')e.textContent=v;else if(k.slice(0,2)==='on')e.addEventListener(k.slice(2),v);else if(k==='style')e.style.cssText=v;else e.setAttribute(k,v===true?'':v)}
  for(var i=2;i<arguments.length;i++)add(e,arguments[i]);return e}
function S(tag,p){var e=document.createElementNS(NS,tag);p=p||{};for(var k in p){if(p[k]==null)continue;if(k==='text')e.textContent=p[k];else e.setAttribute(k,p[k])}
  for(var i=2;i<arguments.length;i++)add(e,arguments[i]);return e}
function wide(el){return E('div',{class:'tbl'},el)}   // on a phone a wide table scrolls in this box, never the page
function phone(){return window.matchMedia('(max-width:900px)').matches}
function plotW(){return Math.max(280,document.documentElement.clientWidth-50)}   // the inside of a card on a phone: charts are drawn at this width, so their text keeps its size
function f1(v){return v==null?'–':String(Math.round(v*10)/10)}
function f0(v){return v==null?'–':String(Math.round(v))}
var KON=(function(){try{return JSON.parse(localStorage.getItem('bg-kinds'))||{}}catch(e){return {}}})();   // engine groups switched off by the viewer
function kindOn(k){return KON[k||'vllm']!==false}
function M(){var m=D.modes[NC?'all':'std'];return Object.assign({},m,{ents:m.ents.filter(function(r){return kindOn(r.kind)})})}
function kindPills(){
  var present=allKinds().filter(function(k){return D.modes[NC?'all':'std'].ents.some(function(r){return (r.kind||'vllm')===k[0]})});
  if(present.length<2)return null;
  return E('span',{class:'kinds'},present.map(function(k){return E('button',{class:'pill','aria-pressed':kindOn(k[0])?'true':'false',title:'Show or hide the '+k[1]+' models in every chart, table and list',
    onclick:function(){KON[k[0]]=!kindOn(k[0]);try{localStorage.setItem('bg-kinds',JSON.stringify(KON))}catch(e){}SEL=null;renderAll()}},k[1])}))}
// lanes (card 42): the Verdict judges chat models (larger, strong agentic) and utility models (small, lower max context) apart.
// #verdict opens the chat lane, #utility the utility lane, so a link can open either.
var LANES=[['chat','Chat','Larger models, judged on agent readiness with the context ladder to 130k'],['utility','Utility','Small models (16B parameters or less), judged on utility readiness with the context ladder to 64k']];
function laneOf(r){return r.lane||'chat'}
function lanePills(){
  var all=M().ents;
  return E('div',{class:'tabs',role:'tablist','aria-label':'Lane'},LANES.map(function(l){var n=all.filter(function(r){return laneOf(r)===l[0]}).length;
    return E('button',{class:'tab',role:'tab','aria-selected':LANE===l[0]?'true':'false',title:l[2],onclick:function(){location.hash=l[0]==='chat'?'verdict':'utility'}},l[1]+' ('+n+')')}));
}
function byId(id){var a=M().ents.filter(function(r){return r.id===id});return a[0]||D.modes.all.ents.filter(function(r){return r.id===id})[0]}
function col(r){return 'var(--c'+r.color+')'}
function nm(r){return r.short||r.title}
// engine groups (card 14): the local vLLM models, the local Ollama builds and the hosted references each get their own section
var KINDS=[['vllm','Local · vLLM'],['tensorfold','Local · TensorFold'],['ollama','Local · Ollama'],['api','Hosted reference (API)']];
// an engine kind the page does not know is its own group under its own name, after the known ones (never shown as vLLM)
function allKinds(){var ks=KINDS.slice();((D.modes.all||D.modes.std||{}).ents||[]).forEach(function(r){var k=r.kind||'vllm';if(!ks.some(function(x){return x[0]===k}))ks.push([k,'Local · '+k])});return ks}
function kindOrder(r){var ks=allKinds();for(var i=0;i<ks.length;i++)if(ks[i][0]===(r.kind||'vllm'))return i;return 0}
function kindLabel(r){return allKinds()[kindOrder(r)][1]}
function grouped(list){return list.length>1&&list.some(function(r){return (r.kind||'vllm')!==(list[0].kind||'vllm')})}   // short display name (bench_atlas.short_name); the full title stays in tooltips and on the model page
function gapCell(what,r){return E('button',{class:'cell gap gapbg',title:'Not run yet: '+what,onclick:function(){evidence((r?r.title+': ':'')+'not run yet',[['Status','No result for '+what],['Next step','Scheduled in the next bench pass']])}},E('span',{class:'v',text:'not run'}),E('span',{class:'s',text:what}))}
__PURE__

/* ---------- evidence drawer ---------- */
var drawer=$('#drawer'),dbody=$('#dbody');
function openDrawer(){drawer.classList.add('open')}
function closeDrawer(){drawer.classList.remove('open')}
$('#dx').addEventListener('click',closeDrawer);
document.addEventListener('keydown',function(e){if(e.key==='Escape')closeDrawer()});
function linkEl(l){
  if(l.k==='t'||l.k==='f'){return E('button',{type:'button',text:l.l,onclick:function(){showFile(l)}})}
  if(l.k==='r'){return E('button',{type:'button',text:l.l,onclick:function(){runEvidence(l.p)}})}
  return E('span',{text:l.l});
}
function kvRow(r){
  if(r[0]==='#')return [E('div',{class:'grp',text:r[1]})];
  var v=r[1],kind=r[2];
  if(kind==='bar'){var pct=Math.max(0,Math.min(100,+v||0));return [E('dt',{text:r[0]}),E('dd',{class:'mbar'},E('i',{},E('b',{style:'width:'+pct+'%'})),E('span',{class:'num',text:f0(pct)+'%'}))]}
  if(kind==='chip')return [E('dt',{text:r[0]}),E('dd',{},E('span',{class:'chip '+(r[3]||''),text:v}),r[4]?E('span',{class:'mono',style:'margin-left:8px',text:r[4]}):null)];
  if(kind==='mono')return [E('dt',{text:r[0]}),E('dd',{class:'mono',text:v})];
  var num=/^[\d.,%+\-–\s×·a-z/()]*\d[\d.,%+\-–\s×·a-z/()]*$/i.test(String(v))&&String(v).length<=28;
  return [E('dt',{text:r[0]}),E('dd',{class:num?'num':'',text:v})];
}
function evidence(title,rows,links,sub){
  dbody.textContent='';
  var real=(links||[]).filter(function(l){return l.k!=='x'}),notes=(links||[]).filter(function(l){return l.k==='x'});
  add(dbody,[E('h3',{text:title}),E('div',{class:'note',style:'text-align:left;margin:2px 0 8px',text:sub||'Evidence for this number'}),
    E('dl',{class:'kv'},rows.map(kvRow)),
    real.length?E('div',{class:'links'},[E('div',{class:'lkh',text:real.length>1?'Runs behind this number':'Run behind this number'})].concat(real.map(function(l){return E('div',{class:'lk'},linkEl(l),l.s?E('span',{class:'sub',text:l.s}):null)}))):null,
    notes.length?E('div',{class:'note',style:'text-align:left;margin-top:10px'},notes.map(function(l){return E('div',{text:l.l})})):null]);
  openDrawer();
}
function showFile(l){
  dbody.textContent='';add(dbody,[E('h3',{text:l.l}),E('div',{class:'note',style:'text-align:left',text:l.p})]);
  var st=E('p',{class:'note',text:'Loading…'});dbody.appendChild(st);openDrawer();
  fetch(l.p,{cache:'no-store'}).then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return l.k==='t'?r.json():r.text()}).then(function(data){
    st.remove();
    if(l.k==='f'){dbody.appendChild(E('pre',{style:'white-space:pre-wrap;font:12px var(--mono)',text:data}));return}
    var res=data.result||{},kv=[];
    [['outcome',res.outcome],['steps',res.steps],['max same call',res.max_same_call],['stuck streak',res.stuck_streak],['format errors',res.format_errors],['out tokens',res.completion_tokens],['seconds',res.seconds],['final from',res.final_source],['trace',res.no_trace?'none (steps not measured)':undefined]].forEach(function(p){if(p[1]!==undefined&&p[1]!==null&&p[1]!=='')kv.push([p[0],String(p[1])])});
    dbody.appendChild(E('dl',{class:'kv'},kv.map(function(r){return [E('dt',{text:r[0]}),E('dd',{text:r[1]})]})));
    (data.messages||[]).forEach(function(m){
      var body=typeof m.content==='string'?m.content:JSON.stringify(m.content,null,1),extra={};
      Object.keys(m).forEach(function(k){if(k!=='role'&&k!=='content')extra[k]=m[k]});
      if(Object.keys(extra).length)body+=(body?'\n\n':'')+JSON.stringify(extra,null,1);
      dbody.appendChild(E('div',{class:'msg'},E('div',{class:'r',text:m.role||'?'}),E('pre',{text:(body||'').replace(/^\s+/,'')})));
    });
    if(data.final){dbody.appendChild(E('h3',{text:'Final'}));dbody.appendChild(E('pre',{style:'white-space:pre-wrap;font:12px var(--mono)',text:JSON.stringify(data.final,null,1)}))}
  }).catch(function(e){st.textContent='Could not load '+l.p+' ('+e.message+').'});
}
function runEvidence(dir){
  var r=D.runs.filter(function(x){return x.dir===dir})[0];
  if(!r){evidence('Run '+dir,[['Folder',dir]]);return}
  var links=[];if(r.summary)links.push({k:'f',p:r.dir+'/summary.md',l:'Open summary.md'});
  evidence(r.label||r.dir,[['Folder',r.dir],['When',r.when],['Suites',r.suites.join(', ')||'–'],['Models',r.models.join(', ')||'–'],['Stack',r.stack+(r.hash?' ('+r.hash.slice(0,8)+')':'')]],links,'Run');
}
function stackRows(r){
  var s=r.stack,out=[['#','Stack of the newest run']];
  if(!s.known)return out.concat([['Stack','unknown (older run without stack.json)']]);
  out.push(['Comparable',s.comparable?'yes, the standard stack':'no, differs from the standard','chip',s.comparable?'good':'warn',(s.hash||'').slice(0,12)]);
  if(!s.comparable)out.push(['Standard hash',(D.std?D.std.slice(0,12):'none known')+(D.std_src?' · '+D.std_src:''),'mono']);
  String(s.summary||'').split(' | ').forEach(function(part){var i=part.indexOf(':');if(i<0)return;var k=part.slice(0,i).trim(),v=part.slice(i+1).trim().replace(/, /g,' · ');out.push([k.charAt(0).toUpperCase()+k.slice(1),v])});
  return out;
}
function fmtWhen(v){v=String(v||'');var m=v.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);return m?m[1]+' '+m[2]:v}
function runLink(dir,label){
  var run=D.runs.filter(function(x){return x.dir===dir})[0];
  var what=run?((run.suites||[]).join(', ')||'run'):'run',when=run?fmtWhen(run.when):'';
  var l=label||(what.charAt(0).toUpperCase()+what.slice(1)+(when?' · '+when:''));
  return {k:'r',p:dir,l:l,s:dir};
}

/* ---------- number cells ---------- */
function speedCell(r){
  var s=r.speed;if(!s)return gapCell('speed',r);
  var sub=s.differs?('latest '+f1(s.latest_x)+(s.latest_hash_differs?' · stack differs':' · other run')):('tok/s at '+s.at);
  return E('button',{class:'cell',title:'Decode speed of one request at '+s.at+' context, best run'+(s.differs?'; the latest run measured '+f1(s.latest_x):''),onclick:function(){openEv(r,'speed')}},E('span',{class:'v',text:f1(s.x)}),E('span',{class:'s',text:sub}));
}
function agentsCell(r){
  var a=r.agents;if(!a)return gapCell('agents',r);
  var d=a.latest-a.best,parts=[];
  if(a.partial||!a.complete)parts.push(a.partial?'partial run':a.n+' of '+a.N+' cells');
  if(Math.abs(d)>=1)parts.push('latest '+f0(a.latest)+'% ('+(d>0?'+':'')+f0(d)+')');
  var tip='Mean pass rate (loops counted against) over '+a.n+' agent cells. '+Object.keys(a.by_agent).map(function(k){return k+' '+f0(a.by_agent[k])+'%'}).join(', ');
  return E('button',{class:'cell',title:tip,onclick:function(){openEv(r,'agents')}},E('span',{class:'v',text:f0(a.best)+'%'}),E('span',{class:'s',text:parts.join(' · ')||'all agents and episodes'}),E('span',{class:'bar'},E('i',{style:'width:'+a.best+'%'})));
}
function ladderCell(r){
  var l=r.ladder;if(!l)return gapCell('context ladder',r);
  var d=l.latest-l.best;
  return E('button',{class:'cell',title:'Tool-correct rate over '+l.n+' context rungs',onclick:function(){openEv(r,'ladder')}},E('span',{class:'v',text:f0(l.best)+'%'}),E('span',{class:'s',text:'to '+(l.max_tokens/1000)+'k'+(l.v2?' · ladder v2':'')+(Math.abs(d)>=1?' · latest '+f0(l.latest)+'%':'')}),E('span',{class:'bar'},E('i',{style:'width:'+l.best+'%'})));
}
function prodCell(r){
  var p=r.prod;if(!p)return E('button',{class:'cell gap gapbg',title:'No production data: reliability.json has no entry for this model',onclick:function(){openEv(r,'prod')}},E('span',{class:'v',text:'no data'}),E('span',{class:'s',text:D.reliability?'not served in production':'usage export not running'}));
  return E('button',{class:'cell',title:'Failed (5xx) share of production requests',onclick:function(){openEv(r,'prod')}},E('span',{class:'v',text:f1(p.failed_pct)+'%'}),E('span',{class:'s'},'failed · ',E('span',{class:'chip '+((p.runaway_pct||0)<=2?'good':'warn'),text:f1(p.runaway_pct)+'% runaway'})));
}
function stackCell(r){
  var s=r.stack,cls=!s.known?'':s.comparable?'good':'warn',txt=!s.known?'unknown':s.comparable?'comparable':'not comparable';
  return E('button',{class:'cell',title:'Stack snapshot of the newest run',onclick:function(){openEv(r,'stack')}},E('span',{class:'chip '+cls,text:txt}),E('span',{class:'s',text:s.hash?s.hash.slice(0,8):''}));
}
function openEv(r,kind){
  if(kind==='speed'){var s=r.speed,b=s.best,lt=s.latest,rows=[['Model',r.title],['Speed at '+s.at,f1(s.x)+' tok/s (best run, '+b.src+')']];
    Object.keys(b.dec).forEach(function(k){if(b.dec[k]!=null)rows.push(['Decode '+k,f1(b.dec[k])+' tok/s'+(b.ttft[k]!=null?' · first token '+f1(b.ttft[k])+' s':'')])});
    if(b.conc8!=null)rows.push(['8 requests at once',f1(b.conc8)+' tok/s total']);
    if(b.thinking)rows.push(['Thinking',b.thinking]);
    if(s.differs)rows.push(['Latest run',f1(s.latest_x)+' tok/s on '+fmtWhen(lt.when)+(s.latest_hash_differs?' (different stack)':'')]);
    rows.splice(2,0,['#','Decode by context, best run']);
    var lk=[runLink(b.dir)];lk[0].l='Best run · '+lk[0].l;if(s.differs){var l2=runLink(lt.dir);l2.l='Latest run · '+l2.l;lk.push(l2)}
    return evidence(r.title+': speed',rows.concat(stackRows(r)),lk);
  }
  if(kind==='agents'){var a=r.agents,rows2=[['Score (best)',f1(a.best)+'%'],['Score (latest)',f1(a.latest)+'%'],['Cells',a.n+' of '+a.N+(a.partial?' · includes a partial run':'')+(a.nodata?' · '+a.nodata+' without reply text, not scored':'')+(a.unreached?' · '+a.unreached+' not runnable, not scored':'')]];
    rows2.push(['#','Pass rate by agent']);Object.keys(a.by_agent).forEach(function(k){rows2.push([k,a.by_agent[k],'bar'])});
    if(a.empty)rows2.push(['No reply text',a.empty+' runs completed without answer text (counted as not passed)']);
    var dirs={};a.grid.forEach(function(g){dirs[g.dir]=1});
    return evidence(r.title+': agents',rows2.concat(stackRows(r)),Object.keys(dirs).map(function(d){return runLink(d)}).concat([{k:'x',l:'Per episode cells with transcripts are in the Agents pane of the model page.'}]));
  }
  if(kind==='ladder'){var l=r.ladder,rows3=[['Score (best)',f1(l.best)+'%'],['Score (latest)',f1(l.latest)+'%'],['Rungs',l.n+' of '+l.N]];
    rows3.push(['#','Tool correct by context size']);l.rungs.forEach(function(g){rows3.push([g.label,g.best,'bar'])});
    var ba=l.rungs.filter(function(g){return g.bad_args});if(ba.length)rows3.push(['Bad arguments',ba.map(function(g){return g.label+' '+f0(g.bad_args)+'%'}).join(' · ')]);
    rows3.push(['Repetitions per rung',String(l.rungs[0]?l.rungs[0].n:'–')]);
    if(l.ttft_top!=null)rows3.push(['First token at the top rung',f1(l.ttft_top)+' s']);
    var d3={};l.rungs.forEach(function(g){d3[g.dir]=1});
    return evidence(r.title+': context ladder',rows3.concat(stackRows(r)),Object.keys(d3).map(function(d){return runLink(d)}));
  }
  if(kind==='prod'){var p=r.prod;if(!p)return evidence(r.title+': production',[['Status',D.reliability?'No entry for this model in reliability.json':'reliability.json is not present: the usage export (card 1115) has not run'],['Window','–']]);
    var rows4=[['#','Headline'],['Window',p.recent_days?'last '+p.recent_days+' days this model served, since '+fmtWhen(p.since):fmtWhen(p.since)||'–'],['Requests',String(p.requests)],['Failed (5xx)',f1(p.failed_pct)+'%'],['Runaway (32,000+ tokens)',f1(p.runaway_pct)+'%'],['p95 latency',p.p95_s==null?'–':f0(p.p95_s)+' s']];
    if(p.outage&&p.outage.requests)rows4.push(['Engine down',p.outage.minutes+' min, '+p.outage.requests+' requests not scored (swaps, restarts, deploys)']);
    rows4.push(['#','Runaway by prompt size']);(p.buckets||[]).forEach(function(b){rows4.push([b.label,b.ok?(100*b.runaway/b.ok):0,'bar']);rows4.push(['',b.runaway+' runaway of '+b.ok+' ok calls','mono'])});
    if(p.all_time)rows4.push(['#','All time, outage days included'],['Since',fmtWhen(p.all_time.since)||'?'],['Requests',String(p.all_time.requests)],['Failed (5xx)',f1(p.all_time.failed_pct)+'%'],['Runaway',f1(p.all_time.runaway_pct)+'%']);
    rows4.push(['#','Source'],['Export','LiteLLM usage DB, '+(fmtWhen(D.reliability_generated)||'?')],['Counts','5xx only count as failed; tool-call failures and loops are not recorded by the gateway']);
    (D.windows||[]).forEach(function(w){if(w.model&&r.title.toLowerCase().indexOf(String(w.model).toLowerCase().split('/').pop())>=0)rows4.push(['Served',fmtWhen(w.from)+' to '+(w.to?fmtWhen(w.to):'now')+(w.note?' · '+w.note:'')])});
    return evidence(r.title+': production',rows4);
  }
  evidence(r.title+': stack',stackRows(r));
}

function openRead(r){
  evidence(r.title+': what the data says',r.read.facts.length?r.read.facts:[['Status','Nothing measured yet']],[],'The numbers the sentence is built from, by fixed rules');
}

/* ---------- charts ---------- */
function dotR(r){var g=r.weights&&r.weights.gb;return g?Math.max(5,Math.min(16,3.5+2.2*Math.log2(1+g/2.5))):6}   // area grows with the weight in GB (log scale); unknown: small neutral dot
function evPct(r){return r.evidence?Math.max(0,Math.min(100,r.evidence.pct)):0}
function evTip(r){var e=r.evidence;if(!e)return '';return '. Evidence behind the score: '+e.pct+'% of the full bench'+(e.thin&&e.thin.length?' (thin: '+e.thin.join(', ')+')':'')}
function scatter(ents,lane){
  // Y is agent readiness (agent score x weakest context rung); a model without a context ladder sits at its raw agent score, hollow.
  // The utility lane (card 42): Y is utility readiness (weighted utility score x weakest rung up to 64k), raw utility score when no ladder.
  // Dot size: model weights in GB (weights.json), so a small but capable model stands out. Labels: 8 directions at two distances, the spot that overlaps least.
  var U=lane==='utility';
  function rd_(r){return U?r.uready:r.ready}
  function raw(r){return U?r.utility.all:r.agents.best}
  function yv(r){return rd_(r)?rd_(r).score:raw(r)}
  var pts=ents.filter(function(r){return r.speed&&(U?r.utility:r.agents)}),sm=phone(),W=sm?plotW():1000,H=sm?500:580,L=56,B=46,T=30,Rr=20;
  var svg=S('svg',{viewBox:'0 0 '+W+' '+H,width:'100%',role:'img',class:'verdict','aria-label':U?'Decode speed against utility readiness, dot size by model weights in GB':'Decode speed against agent readiness, dot size by model weights in GB'});
  if(!pts.length){svg.appendChild(S('text',{x:W/2,y:H/2,'text-anchor':'middle',text:U?'No utility-lane model has both a speed and a utility result yet':'No model has both a speed and an agent result yet'}));return svg}
  var xmax=niceMax(Math.max.apply(null,pts.map(function(r){return r.speed.x}))*1.12),ys=pts.map(function(r){return yv(r)}),ymin=Math.max(0,10*Math.floor((Math.min.apply(null,ys)-10)/10)),ymax=100;
  // the lowest gridline sits a dot's height above the axis (card 26): a model at the bottom of the scale keeps its dot and ring clear of the tick values
  var PAD=Math.max.apply(null,pts.map(function(r){return dotR(r)}))+8;
  function X(v){return L+(W-L-Rr)*v/xmax}function Y(v){return T+(H-T-B-PAD)*(1-(v-ymin)/(ymax-ymin))}
  for(var v=ymin;v<=ymax;v+=10){svg.appendChild(S('line',{x1:L,x2:W-Rr,y1:Y(v),y2:Y(v),stroke:'var(--line)'}));svg.appendChild(S('text',{x:L-8,y:Y(v)+4,'text-anchor':'end',text:v+'%'}))}
  for(var i=0;i<=5;i++){var xv=xmax*i/5;svg.appendChild(S('line',{y1:T,y2:H-B,x1:X(xv),x2:X(xv),stroke:'var(--line)','stroke-dasharray':'2 4'}));svg.appendChild(S('text',{x:X(xv),y:H-B+18,'text-anchor':'middle',text:f0(xv)}))}
  svg.appendChild(S('text',{x:(L+W-Rr)/2,y:H-6,'text-anchor':'middle',text:'Decode tok/s, one request, higher is faster'}));
  svg.appendChild(S('text',{transform:'translate(14 '+((T+H-B)/2)+') rotate(-90)','text-anchor':'middle',text:sm?(U?'Utility readiness':'Agent readiness'):U?'Utility readiness: weighted utility score x weakest context rung to 64k':'Agent readiness: agent score x weakest context rung'}));
  var discs=pts.map(function(r){return {x:X(r.speed.x),y:Y(yv(r)),r:dotR(r)+5}});   // dot plus its production ring
  // draw the big dots first so small ones stay on top
  var order=pts.map(function(r,i){return i}).sort(function(a,b){return dotR(pts[b])-dotR(pts[a])});
  var layer=S('g'),labels=S('g');svg.appendChild(layer);svg.appendChild(labels);
  // a dot and its label belong together: hovering either lights both and fades the rest
  // a phone has no room for names in the plot: the dots carry a number, best readiness first, and the names stand under the chart
  var num=null;if(W<600){num={};pts.map(function(r,i){return i}).sort(function(a,b){return yv(pts[b])-yv(pts[a])}).forEach(function(i,k){num[i]=String(k+1)})}
  var dotG=[],labG=[];
  function link(el,i){el.addEventListener('mouseenter',function(){svg.classList.add('on');[dotG[i],labG[i]].forEach(function(e){e&&e.classList.add('hl')})});
    el.addEventListener('mouseleave',function(){svg.classList.remove('on');[dotG[i],labG[i]].forEach(function(e){e&&e.classList.remove('hl')})})}
  order.forEach(function(i){
    var r=pts[i],cx=discs[i].x,cy=discs[i].y,rd=dotR(r),ring=r.prod?(r.prod.tone==='good'?'var(--good)':'var(--warn)'):'var(--mute)',rq=rd_(r);
    var size=(r.weights?'weights '+f1(r.weights.gb)+' GB':'weights unknown')+(r.params?', '+r.params.total+'B parameters'+(r.params.active?' ('+r.params.active+'B active)':''):'');
    var why=U?(rq?'utility readiness '+f0(rq.score)+' (utility '+f0(rq.utility)+'% x weakest context rung to 64k '+f0(rq.ctx_min)+'% at '+rq.ctx_at+(rq.provisional?', provisional: ladder only to '+Math.round((rq.depth||0)/1000)+'k':'')+')':'utility '+f0(r.utility.all)+'%, context not run')+(r.utility.secs!=null?', '+f0(r.utility.secs)+' s per run':''):null;
    var g=S('g',{style:'cursor:pointer'},S('title',{text:r.title+': '+f1(r.speed.x)+' tok/s, '+(U?why:r.ready?'readiness '+f0(r.ready.score)+' (agents '+f0(r.agents.best)+'% x weakest context rung '+f0(r.ready.ctx_min)+'%'+(r.ready.provisional?', provisional: ladder only to '+Math.round((r.ready.depth||0)/1000)+'k':'')+(r.ready.cells_short?', provisional: only '+r.ready.cells_short:'')+')':'agents '+f0(r.agents.best)+'%, context not run')+', '+size+(r.prod?', production failed '+f1(r.prod.failed_pct)+'%':', no production data')}),
      // the ring (card 27): a faint full track, and an arc as long as the evidence behind the score, coloured by production reliability
      S('circle',{cx:cx,cy:cy,r:rd+4,fill:'none',stroke:'var(--line)','stroke-width':2}),
      S('circle',{cx:cx,cy:cy,r:rd+4,fill:'none',stroke:ring,'stroke-width':2,pathLength:100,'stroke-dasharray':evPct(r)+' 100',transform:'rotate(-90 '+cx+' '+cy+')'}),
      rq?S('circle',{cx:cx,cy:cy,r:rd,fill:col(r),'fill-opacity':rq.partial?.45:.92,stroke:rq.provisional||rq.cells_short?'var(--ink)':'none','stroke-width':rq.provisional||rq.cells_short?1.5:0,'stroke-dasharray':rq.provisional||rq.cells_short?'2 2':null}):S('circle',{cx:cx,cy:cy,r:rd-1.5,fill:'var(--panel)',stroke:col(r),'stroke-width':3}));
    g.firstChild.textContent+=evTip(r);
    var yl=rq?rq.latest:(U?null:r.agents.latest);if(yl!=null&&Math.abs(yl-yv(r))>=1){g.appendChild(S('line',{x1:cx,x2:cx,y1:cy,y2:Y(yl),stroke:'var(--mute)','stroke-dasharray':'3 3'}));g.appendChild(S('circle',{cx:cx,cy:Y(yl),r:3,fill:'var(--panel)',stroke:col(r),'stroke-width':1.5}))}
    g.setAttribute('class','pt');g.addEventListener('click',function(){location.hash='m-'+r.id});link(g,i);layer.appendChild(g);dotG[i]=g;
  });
  // labels: crowded points first, each takes the free spot that overlaps the least with dots, labels and the plot edge
  var placed=[],crowd=function(i){return discs.filter(function(d){return Math.hypot(d.x-discs[i].x,d.y-discs[i].y)<120}).length};
  pts.map(function(r,i){return i}).sort(function(a,b){return crowd(b)-crowd(a)}).forEach(function(i){
    var r=pts[i],c=discs[i],lab=num?num[i]:nm(r),lw=lab.length*6.3+12,lh=17,best=null;
    // candidates: beside the dot (right, left) sliding up or down a little, then above or below sliding sideways;
    // cost grows with every pixel away from the dot, so a label only moves off when it must
    var cands=[];
    [3,14,28,48].forEach(function(gap){
      [0,-10,10,-20,20,-32,32].forEach(function(dy){
        var y0=c.y-lh/2+dy;cands.push([c.x+c.r+gap,y0,gap*2+Math.abs(dy)*1.2]);cands.push([c.x-c.r-gap-lw,y0,gap*2+Math.abs(dy)*1.2+3]);
      });
      [0,-lw/3,lw/3,-lw/2,lw/2].forEach(function(dx){
        var x0=c.x-lw/2+dx;cands.push([x0,c.y-c.r-gap-lh,gap*2+Math.abs(dx)*.5+10]);cands.push([x0,c.y+c.r+gap,gap*2+Math.abs(dx)*.5+12]);
      });
    });
    function segHits(o,x1,y1,x2,y2){var dx=x2-x1,dy=y2-y1,t=Math.max(0,Math.min(1,((o.x-x1)*dx+(o.y-y1)*dy)/((dx*dx+dy*dy)||1)));return Math.hypot(x1+t*dx-o.x,y1+t*dy-o.y)<o.r-2}
    cands.forEach(function(cd){
      var bx=[cd[0],cd[1],cd[0]+lw,cd[1]+lh],cost=cd[2];
      if(bx[0]<L||bx[2]>W-2||bx[1]<2||bx[3]>H-B)cost+=10000;
      var nx=Math.max(bx[0],Math.min(c.x,bx[2])),ny=Math.max(bx[1],Math.min(c.y,bx[3]));
      discs.forEach(function(o,j){var px=Math.max(bx[0],Math.min(o.x,bx[2])),py=Math.max(bx[1],Math.min(o.y,bx[3]));var dd=Math.hypot(px-o.x,py-o.y);if(dd<o.r)cost+=(o.r-dd)*30;
        if(j!==i&&segHits(o,c.x,c.y,nx,ny))cost+=400});   // the connector must not run through another dot
      placed.forEach(function(q){var ox=Math.max(0,Math.min(bx[2],q[2])-Math.max(bx[0],q[0])),oy=Math.max(0,Math.min(bx[3],q[3])-Math.max(bx[1],q[1]));cost+=ox*oy*4});
      if(!best||cost<best.cost)best={cost:cost,bx:bx};
    });
    placed.push(best.bx);var bx=best.bx,lg=S('g',{class:'lb',style:'cursor:pointer'});
    // connector in the model's colour from the edge of its ring to the nearest point of the label
    var nx=Math.max(bx[0],Math.min(c.x,bx[2])),ny=Math.max(bx[1],Math.min(c.y,bx[3])),dd=Math.hypot(nx-c.x,ny-c.y),rr=c.r-1;
    if(dd>rr+3)lg.appendChild(S('line',{x1:c.x+(nx-c.x)*rr/dd,y1:c.y+(ny-c.y)*rr/dd,x2:nx,y2:ny,stroke:col(r),'stroke-width':1.5}));
    lg.appendChild(S('rect',{x:bx[0],y:bx[1],width:bx[2]-bx[0],height:lh,rx:4,fill:'var(--panel)',stroke:col(r),'stroke-width':1.5}));
    lg.appendChild(S('text',{x:(bx[0]+bx[2])/2,y:bx[1]+lh-5,'text-anchor':'middle',style:'fill:var(--ink);font-weight:600',text:lab}));
    lg.addEventListener('click',function(){location.hash='m-'+r.id});link(lg,i);labels.appendChild(lg);labG[i]=lg;
  });
  if(num)return E('div',{},svg,E('div',{class:'key'},Object.keys(num).sort(function(a,b){return num[a]-num[b]}).map(function(i){
    return E('a',{href:'#m-'+pts[i].id},E('b',{style:'border-color:'+col(pts[i]),text:num[i]}),nm(pts[i]))})));
  return svg;
}
function glyph(draw,w){var svg=S('svg',{viewBox:'0 0 '+(w||26)+' 26',width:w||26,height:26,'aria-hidden':'true'});draw(svg);return svg}
function chartLegend(lane){
  var U=lane==='utility';
  // one line of marks with one or two words each; the explanation is the tooltip of every item
  var C=function(a){return S('circle',a)},it=function(g,txt,tip){return E('span',{title:tip},g,txt)},sep=function(h){return E('b',{text:h})};
  var ring=function(stroke,pct){return glyph(function(s){s.appendChild(C({cx:13,cy:13,r:8,fill:'none',stroke:'var(--line)','stroke-width':2.5}));s.appendChild(C({cx:13,cy:13,r:8,fill:'none',stroke:stroke,'stroke-width':2.5,pathLength:100,'stroke-dasharray':(pct==null?100:pct)+' 100',transform:'rotate(-90 13 13)'}))})};
  var size=function(gb){var rd=dotR({weights:{gb:gb}}),w=2*rd+2,g=S('svg',{viewBox:'0 0 '+w+' '+w,width:w,height:w,'aria-hidden':'true'});g.appendChild(C({cx:rd+1,cy:rd+1,r:rd,fill:'var(--mute)','fill-opacity':.4}));return g};
  var grp=function(){return E('span',{class:'lggrp'},Array.prototype.slice.call(arguments))};
  return E('div',{class:'legend2'},
    grp(sep('Ring'),it(ring('var(--mute)',35),'length: evidence','How well the score is backed: the share of the full bench behind it. Harder evidence weighs more (deeper context rungs, ladder v2, hard agent tasks) and every cell counts by its repetitions out of the standard repetitions (5; agent tasks 3). No-data and not runnable cells add nothing. Hover a dot for what is thin.'),it(ring('var(--good)',100),'healthy','Ring colour, production healthy: under 2 percent failed requests and under 2 percent runaway generations'),it(ring('var(--warn)',100),'watch','Ring colour, production needs a look: failed requests or runaway generations at 2 percent or more'),it(ring('var(--mute)',100),'no prod data','Ring colour grey: no production data for this model')),
    grp(sep('Dot'),it(glyph(function(s){s.appendChild(C({cx:13,cy:13,r:7,fill:'var(--mute)',stroke:'var(--ink)','stroke-width':1.5,'stroke-dasharray':'2 2'}))}),U?'<60k':'<130k',U?'Provisional readiness: the context ladder stops short of its 60k rung (the utility lane judges rungs up to 64k)':'Provisional readiness: the context ladder stops short of 130k'),
      it(glyph(function(s){s.appendChild(C({cx:13,cy:13,r:6,fill:'var(--panel)',stroke:'var(--mute)','stroke-width':2.5}))}),'no ladder',U?'No context ladder yet: placed at its raw utility score':'No context ladder yet: placed at its raw agent score'),
      it(glyph(function(s){s.appendChild(S('line',{x1:13,x2:13,y1:2,y2:17,stroke:'var(--mute)','stroke-dasharray':'3 3'}));s.appendChild(C({cx:13,cy:20,r:4,fill:'var(--panel)',stroke:'var(--mute)','stroke-width':2}))}),'latest','Latest run, when it differs from the best')),
    grp(sep('GB'),it(size(5),'5','Dot size: model weights, 5 GB'),it(size(20),'20','20 GB'),it(size(80),'80','80 GB')));
}
function lineChart(vals,labels,color,max,unit){
  var W=phone()?Math.min(760,plotW()):760,H=W<500?260:322,L=52,B=38,T=40,Rr=28,n=vals.length;
  var svg=S('svg',{viewBox:'0 0 '+W+' '+H,width:'100%',style:'display:block;max-width:900px;margin:0 auto'});
  function X(i){return n>1?L+(W-L-Rr)*i/(n-1):(L+W-Rr)/2}function Y(v){return T+(H-T-B)*(1-v/max)}
  for(var k=0;k<=4;k++){var v=max*k/4;svg.appendChild(S('line',{x1:L,x2:W-Rr,y1:Y(v),y2:Y(v),stroke:'var(--line)'}));svg.appendChild(S('text',{x:L-8,y:Y(v)+4,'text-anchor':'end',text:f0(v)}))}
  var d='',pen=false;vals.forEach(function(v,i){if(v==null){pen=false;return}d+=(pen?'L':'M')+X(i)+' '+Y(v)+' ';pen=true});
  svg.appendChild(S('path',{d:d,fill:'none',stroke:color,'stroke-width':2.5}));
  vals.forEach(function(v,i){svg.appendChild(S('text',{x:X(i),y:H-12,'text-anchor':'middle',text:labels[i]}));if(v==null)return;svg.appendChild(S('circle',{cx:X(i),cy:Y(v),r:4.5,fill:color}));svg.appendChild(S('text',{x:X(i),y:Y(v)-11,'text-anchor':'middle',style:'fill:var(--ink);font-weight:600',text:f1(v)}))});
  svg.appendChild(S('text',{x:4,y:12,text:unit}));return svg;
}

/* ---------- Verdict ---------- */
function renderVerdict(){
  var v=$('#v-verdict');v.textContent='';var U=LANE==='utility',ents=M().ents.filter(function(r){return laneOf(r)===LANE});
  add(v,[E('h1',{text:U?'Which small model should do the utility jobs?':'Which model should serve production?'}),
    E('p',{class:'lead',text:U?'Small models only (16B parameters or less): speed against utility readiness (the weighted utility score times the weakest context rung up to 64k). The ring is the evidence behind the score in this lane: speed, the context ladders to 64k, the utility tests and the agent tasks. Open any number for the runs behind it.':'Speed against agent readiness (agent score times the weakest context rung), with production reliability as the ring around each dot. Open any number for the runs behind it.'}),
    lanePills(),ncBar()]);
  var sc=E('div'),says=E('div',{class:'says'});
  sc.appendChild(scatter(ents,LANE));
  sc.appendChild(chartLegend(LANE));
  var base=M().production;
  says.appendChild(E('div',{class:'note',style:'margin:0',text:base?'Compared with '+base+' (production: '+M().production_how+'). Click a sentence for its numbers.':'No production model known (needs reliability.json), so nothing is compared. Click a sentence for its numbers.'}));
  var judged=ents.filter(function(r){return U?(r.utility||r.ladder):(r.agents||r.ladder||r.prod)}),speedOnly=ents.filter(function(r){return judged.indexOf(r)<0});
  judged.forEach(function(r){var t=r.read.tone;says.appendChild(E('div',{class:'say'},E('b',{},nm(r)+' ',r.production?E('span',{class:'chip good',text:'production'}):null,' ',t?E('span',{class:'chip '+(t==='steady'?'good':'warn'),text:t}):null),E('button',{class:'cell',style:'display:block;margin:0 auto;min-width:0;max-width:62ch;color:var(--mute);white-space:pre-line',onclick:function(){openRead(r)},text:r.read.text})))});
  if(speedOnly.length)says.appendChild(E('div',{class:'note',text:'Speed only, nothing to judge yet: '+speedOnly.map(function(r){return nm(r)}).join(', ')+'.'}));
  if(!ents.length)says.appendChild(E('p',{class:'note',text:U?'No utility-lane model has results yet.':'No benchmark results yet.'}));
  add(v,E('div',{class:'row top'},E('div',{class:'card'},E('h2',{class:'cardtitle',text:U?'Speed against utility readiness':'Speed against agent readiness'}),sc),E('div',{class:'card'},E('h2',{class:'cardtitle',text:'What the data says'}),says)));
  if(U)utilityTable(v,ents);else chatTable(v,ents);
  var gaps=ents.filter(function(r){return r.gaps.length});
  add(v,E('div',{class:'card',style:'margin-top:18px'},E('h2',{class:'cardtitle',text:'Still to run'}),E('div',{class:'cover'},gaps.length?gaps.map(function(r){return E('div',{class:'gapitem'},E('b',{text:nm(r)}),': '+r.gaps.join(', '))}):E('span',{class:'note',text:'Every model has every number.'}))));
}
function chatTable(v,ents){
  var score=function(r){return r.ready?r.ready.score:(r.agents?r.agents.best:-1)};
  // a score over part of the agent cells never ranks above a complete one (card 20)
  var short=function(r){return r.agents&&r.agents.n<r.agents.N?1:0};
  var rows=ents.slice().sort(function(a,b){return kindOrder(a)-kindOrder(b)||short(a)-short(b)||score(b)-score(a)});
  var tb=E('tbody'),gk=null,grp=grouped(rows);rows.forEach(function(r){if(grp&&(r.kind||'vllm')!==gk){gk=r.kind||'vllm';tb.appendChild(E('tr',{class:'grp'},E('td',{colspan:'6'},E('span',{class:'stick',text:kindLabel(r)}))))}tb.appendChild(E('tr',{},nameTd(r),E('td',{},speedCell(r)),E('td',{},agentsCell(r)),E('td',{},ladderCell(r)),E('td',{},prodCell(r)),E('td',{},stackCell(r))))});
  add(v,E('div',{class:'card',style:'margin-top:18px'},E('h2',{class:'cardtitle',text:'The five numbers per model'}),wide(E('table',{},E('thead',{},E('tr',{},E('th',{class:'first',style:'text-align:left',text:'Model'}),E('th',{title:'Decode tok/s of one request',text:'Speed'}),E('th',{title:'Mean over agents and episodes of pass rate, loops counted against',text:'Agents'}),E('th',{title:'Right tool call with valid arguments over growing context',text:'Context ladder'}),E('th',{title:'Failed share of production requests, runaway generations',text:'Production'}),E('th',{text:'Stack'}))),tb))));
}
function nameTd(r){return E('td',{class:'name'},E('i',{class:'dot',style:'background:'+col(r)+';margin-right:8px'}),E('a',{href:'#m-'+r.id,style:'color:inherit;text-decoration:none',title:r.title+' · lane: '+(r.lane_why||'chat'),text:nm(r)}))}
var UTASKS=['graphify','compress','memorize','dream'];
function utilityCell(r){
  var u=r.utility;if(!u)return gapCell('utility tests',r);
  var g=r.uready,sub=g?('readiness '+f0(g.score)+(g.provisional?' · provisional':'')):'no ladder to 64k';
  if(!u.complete)sub+=' · '+(u.n<u.N?u.n+' of '+u.N+' tasks':'reps short');
  return E('button',{class:'cell',title:'Utility score weighted '+UTASKS.map(function(t){return t+' '+u.weights[t]}).join(', ')+' over the tasks that ran',onclick:function(){openUtility(r)}},E('span',{class:'v',text:f0(u.all)+'%'}),E('span',{class:'s',text:sub}),E('span',{class:'bar'},E('i',{style:'width:'+u.all+'%'})));
}
function ttftOf(r){var b=r.speed&&r.speed.best;if(!b)return null;var k=['16k','1k'].filter(function(s){return b.ttft[s]!=null})[0];return k?{v:b.ttft[k],at:k}:null}
function depthCell(r){
  var g=r.uready,l=r.ladder;if(!l)return gapCell('context ladder',r);
  var txt=g?('to '+Math.round(g.depth/1000)+'k'):('to '+Math.round((l.max_tokens||0)/1000)+'k');
  return E('button',{class:'cell',title:'Deepest ladder rung in the utility lane (rungs up to 64k) and its weakest rung',onclick:function(){openEv(r,'ladder')}},E('span',{class:'v',text:txt}),E('span',{class:'s',text:g?'weakest '+f0(g.ctx_min)+'% at '+g.ctx_at+(g.v2?' · ladder v2':''):'no rung up to 64k'}));
}
function utilityTable(v,ents){
  var score=function(r){return r.uready?r.uready.score:(r.utility?r.utility.all:-1)};
  var rows=ents.slice().sort(function(a,b){return kindOrder(a)-kindOrder(b)||score(b)-score(a)}),cols=6+UTASKS.length;
  var tb=E('tbody'),gk=null,grp=grouped(rows);
  rows.forEach(function(r){
    if(grp&&(r.kind||'vllm')!==gk){gk=r.kind||'vllm';tb.appendChild(E('tr',{class:'grp'},E('td',{colspan:String(cols)},E('span',{class:'stick',text:kindLabel(r)}))))}
    var u=r.utility,t=ttftOf(r),tr=E('tr',{},nameTd(r),E('td',{},speedCell(r)),E('td',{},utilityCell(r)));
    UTASKS.forEach(function(k){var x=u&&u.by_task[k];tr.appendChild(x==null?E('td',{class:'gapbg',style:'color:var(--mute)',text:'not run'}):E('td',{title:k+': '+(u.reps[k]||0)+' repetitions, pass rate '+f0(u.pass[k])+'%'+(u.wall[k]!=null?', '+f0(u.wall[k])+' s per run':'')},E('div',{style:'font:500 15px var(--mono)',text:f0(x)+'%'}),E('div',{class:'note',style:'margin:0',text:(u.reps[k]||0)+' reps'})))});
    tr.appendChild(E('td',{title:'Seconds for one run of every utility task that ran (sum of the mean wall time per task); not part of the score',style:'font:500 15px var(--mono)',text:u&&u.secs!=null?f0(u.secs)+' s':'–'}));
    tr.appendChild(E('td',{title:t?'First token at '+t.at+' context, speed suite best run':'No speed run',style:'font:500 15px var(--mono)'},t?f1(t.v)+' s':'–',t?E('div',{class:'note',style:'margin:0',text:'at '+t.at}):null));
    tr.appendChild(E('td',{},depthCell(r)));
    tb.appendChild(tr);
  });
  var th=E('tr',{},E('th',{class:'first',style:'text-align:left',text:'Model'}),E('th',{title:'Decode tok/s of one request',text:'Speed'}),E('th',{title:'Weighted utility score; readiness = score x weakest context rung up to 64k',text:'Utility'}));
  UTASKS.forEach(function(k){th.appendChild(E('th',{title:'Task score of '+k,text:k}))});
  th.appendChild(E('th',{title:'Seconds per run of every task, kept out of the score',text:'Seconds per run'}));th.appendChild(E('th',{text:'First token'}));th.appendChild(E('th',{text:'Context depth'}));
  add(v,E('div',{class:'card',style:'margin-top:18px'},E('h2',{class:'cardtitle',text:'Utility numbers per model'}),rows.length?wide(E('table',{},E('thead',{},th),tb)):E('p',{class:'note',text:'No utility-lane models in this selection.'})));
}
function openUtility(r){
  var u=r.utility,g=r.uready,rows=[['Lane',r.lane_why||'utility'],['#','Utility score'],['Score',f1(u.all)+'% weighted over '+u.n+' of '+u.N+' tasks'+(u.complete?'':' (not complete)')]];
  UTASKS.forEach(function(k){if(u.by_task[k]!=null)rows.push([k+' (weight '+u.weights[k]+')',u.by_task[k],'bar']);else rows.push([k+' (weight '+u.weights[k]+')','not run'])});
  rows.push(['#','Repetitions and time']);UTASKS.forEach(function(k){if(u.by_task[k]!=null)rows.push([k,(u.reps[k]||0)+' reps · pass '+f0(u.pass[k])+'%'+(u.wall[k]!=null?' · '+f1(u.wall[k])+' s per run':'')])});
  if(u.secs!=null)rows.push(['One run, every task',f1(u.secs)+' s']);
  rows.push(['#','Utility readiness']);
  if(g)rows.push(['Readiness',f1(g.score)+' = '+f0(g.utility)+'% x '+f0(g.ctx_min)+'% (weakest rung to 64k, at '+g.ctx_at+')'],['Ladder depth','to '+Math.round(g.depth/1000)+'k'+(g.v2?' (ladder v2)':'')+(g.provisional?', provisional':'')]);
  else rows.push(['Readiness','no context ladder rung up to 64k yet']);
  evidence(r.title+': utility',rows.concat(stackRows(r)),(u.dirs||[]).map(function(d){return runLink(d)}));
}
function ncBar(){
  var n=D.nc_runs;
  return E('div',{class:'toolbar'},E('button',{class:'pill',id:'nc','aria-pressed':NC?'true':'false',title:'Results whose stack differs from the standard stack (sampling, effort default, guard) are left out unless you switch this on',onclick:function(){NC=!NC;SEL=null;renderAll()}},'Show not-comparable runs'+(n?' ('+n+')':'')),
    kindPills(),
    E('span',{class:'note',style:'margin:0',text:D.std?'Standard stack '+D.std.slice(0,8)+' · '+D.std_src:'No standard stack known yet'}));
}

/* ---------- Compare ---------- */
function renderCompare(){
  var v=$('#v-compare');v.textContent='';var ents=M().ents;
  if(!SEL){var pr=ents.filter(function(r){return r.production}),rest=ents.filter(function(r){return !r.production&&r.agents}).sort(function(a,b){return b.agents.best-a.agents.best});SEL=pr.concat(rest,ents.filter(function(r){return !r.production&&!r.agents})).slice(0,pr.length?3:2).map(function(r){return r.id})}
  SEL=SEL.filter(function(id){return ents.some(function(r){return r.id===id})});
  add(v,[E('h1',{text:'Compare'}),E('p',{class:'lead',text:'Pick two to four models. Rows where everything is equal are hidden.'}),ncBar()]);
  var pick=E('div',{class:'toolbar'});
  ents.forEach(function(r){pick.appendChild(E('button',{class:'pill','aria-pressed':SEL.indexOf(r.id)>=0?'true':'false',onclick:function(){var i=SEL.indexOf(r.id);if(i>=0){if(SEL.length>2)SEL.splice(i,1)}else if(SEL.length<4)SEL.push(r.id);renderCompare()}},E('i',{class:'dot',style:'background:'+col(r)}),nm(r)))});
  add(v,[pick,E('div',{class:'toolbar'},E('button',{class:'pill','aria-pressed':DIFF?'true':'false',onclick:function(){DIFF=!DIFF;renderCompare()}},'Differences only'))]);
  var ms=SEL.map(function(id){return ents.filter(function(r){return r.id===id})[0]}),tb=E('tbody'),last=null;
  M().rows.forEach(function(row){
    var vals=ms.map(function(m){var x=row.v[m.id];return x==null?null:x});
    if(vals.every(function(x){return x==null}))return;
    if(DIFF&&!differs(vals))return;
    if(row.g!==last){tb.appendChild(E('tr',{},E('td',{colspan:ms.length+1,style:'text-align:left;font-size:11px;letter-spacing:.8px;text-transform:uppercase;color:var(--mute);font-weight:700;background:var(--panel2)'},E('span',{class:'stick',text:row.g}))));last=row.g}
    var best=bestIndexes(vals,row.hi),mx=Math.max.apply(null,vals.filter(function(x){return x!=null}).concat([1]));
    var tr=E('tr',{},E('td',{class:'name',style:'font-weight:500',text:row.l}));
    vals.forEach(function(x,i){
      if(x==null){tr.appendChild(E('td',{class:'gapbg',style:'color:var(--mute)',text:'not run'}));return}
      var isb=best.indexOf(i)>=0;
      tr.appendChild(E('td',{},E('div',{style:'font:'+(isb?600:400)+' 16px var(--mono)'},f1(x),isb?[' ',E('span',{class:'chip good',text:'best'})]:null),E('div',{class:'bar',style:'max-width:150px;margin-inline:auto'},E('i',{style:'width:'+Math.max(2,100*x/mx)+'%;background:'+col(ms[i])}))));
    });
    tb.appendChild(tr);
  });
  var th=E('tr',{},E('th',{class:'corner'}));ms.forEach(function(m){th.appendChild(E('th',{},E('i',{class:'dot',style:'background:'+col(m)+';margin-right:6px'}),nm(m)))});
  add(v,E('div',{class:'card'},tb.children.length?wide(E('table',{},E('thead',{},th),tb)):E('p',{class:'note',text:DIFF?'These models do not differ on any measure both have. Switch Differences only off to see every row.':'No numbers for these models yet.'})));
}

/* ---------- Model ---------- */
function tile(k,r,cellFn,sub){return E('div',{class:'card'},E('div',{class:'k tile',style:'font-size:11px;letter-spacing:.7px;text-transform:uppercase;color:var(--mute);font-weight:600',text:k}),cellFn(r))}
function renderModel(id){
  var v=$('#v-model');v.textContent='';var r=byId(id);if(!r){location.hash='verdict';return}
  add(v,[E('h1',{},E('i',{class:'dot',style:'background:'+col(r)+';margin-right:10px'}),r.title,' ',E('a',{class:'chip lane',href:laneOf(r)==='utility'?'#utility':'#verdict',title:'Lane: '+(r.lane_why||''),style:'vertical-align:middle;text-decoration:none',text:laneOf(r)==='utility'?'utility lane':'chat lane'})),E('p',{class:'lead',style:'white-space:pre-line',text:r.read.text}),ncBar()]);
  add(v,E('div',{class:'five'},tile('Speed',r,speedCell),tile('Agents',r,agentsCell),tile('Context',r,ladderCell),tile('Production',r,prodCell),tile('Stack',r,stackCell)));
  var tabs=E('div',{class:'tabs',role:'tablist'});['speed','agents','context','production'].forEach(function(p){tabs.appendChild(E('button',{class:'tab',role:'tab','aria-selected':p===PANE?'true':'false',text:p[0].toUpperCase()+p.slice(1),onclick:function(){PANE=p;renderModel(id)}}))});
  var pane=E('div',{class:'card'});add(v,[tabs,pane]);
  ({speed:speedPane,agents:agentsPane,context:ladderPane,production:prodPane})[PANE](r,pane);
}
function speedPane(r,el){
  add(el,E('h2',{class:'cardtitle',text:'Decode speed against context length'}));
  if(!r.speed){add(el,E('p',{class:'note',text:'No speed run for '+r.title+' yet.'}));return}
  var b=r.speed.best,sizes=['1k','16k','80k','120k'].filter(function(s){return b.dec[s]!=null});
  var vals=sizes.map(function(s){return b.dec[s]}),max=niceMax(Math.max.apply(null,vals)*1.1);
  add(el,[lineChart(vals,sizes,col(r),max,'tok/s'),E('div',{class:'note',text:'Best run '+b.dir+' ('+b.src+'). First token: '+sizes.map(function(s){return b.ttft[s]!=null?s+' '+f1(b.ttft[s])+' s':null}).filter(Boolean).join(', ')+'.'}),
    E('div',{class:'toolbar',style:'margin-top:10px'},E('button',{class:'pill',onclick:function(){openEv(r,'speed')}},'Open the evidence'))]);
  concurrencyPart(r,el);
}
var LINES={'1k':['var(--c0)','o'],'16k':['var(--c1)','s'],'80k':['var(--c3)','x'],'120k':['var(--c6)','x'],guidellm:['var(--c2)','t']};   // colour and mark belong to the prompts, never to their order
function mark(shape,x,y,color){
  var p={fill:color,stroke:'var(--panel)','stroke-width':2};
  if(shape==='s')return S('rect',Object.assign(p,{x:x-5,y:y-5,width:10,height:10}));
  if(shape==='t')return S('path',Object.assign(p,{d:'M'+x+' '+(y-7)+'l7 12h-14z'}));
  if(shape==='x')return S('path',Object.assign(p,{d:'M'+x+' '+(y-7)+'l7 7l-7 7l-7-7z'}));
  return S('circle',Object.assign(p,{cx:x,cy:y,r:5.5}));
}
function concChart(lines,field,title){
  var W=phone()?Math.min(760,plotW()):760,sm=W<500,H=sm?260:322,L=52,B=48,T=24,Rr=sm?52:150,N=8,all=[];lines.forEach(function(l){l.points.forEach(function(p){all.push(p[field])})});
  var max=niceMax(Math.max.apply(null,all)*1.1),svg=S('svg',{viewBox:'0 0 '+W+' '+H,width:'100%',role:'img','aria-label':title+' against requests at once, 1 to 8',style:'display:block'});
  function X(n){return L+(W-L-Rr)*(n-1)/(N-1)}function Y(v){return T+(H-T-B)*(1-v/max)}
  for(var k=0;k<=4;k++){var v=max*k/4;svg.appendChild(S('line',{x1:L,x2:W-Rr,y1:Y(v),y2:Y(v),stroke:'var(--line)'}));svg.appendChild(S('text',{x:L-8,y:Y(v)+4,'text-anchor':'end',text:max<10?f1(v):f0(v)}))}
  for(var n=1;n<=N;n++)svg.appendChild(S('text',{x:X(n),y:H-B+18,'text-anchor':'middle',text:n}));
  svg.appendChild(S('text',{x:(L+W-Rr)/2,y:H-8,'text-anchor':'middle',text:'Requests at once'}));svg.appendChild(S('text',{x:4,y:12,text:'tok/s'}));
  var ends=lines.map(function(l){var p=l.points[l.points.length-1];return {l:l,x:X(p.n),y:Y(p[field]),v:p[field]}});
  var ly=spread(ends.map(function(e){return e.y}),15,T,H-B);
  lines.forEach(function(l){var c=LINES[l.key];l.points.forEach(function(p,i){if(!i)return;var q=l.points[i-1];
    svg.appendChild(S('line',{x1:X(q.n),y1:Y(q[field]),x2:X(p.n),y2:Y(p[field]),stroke:c[0],'stroke-width':2,'stroke-dasharray':p.n-q.n>1?'5 5':null}))})});
  lines.forEach(function(l){var c=LINES[l.key];l.points.forEach(function(p){
    svg.appendChild(S('g',{},S('title',{text:l.label+', '+p.n+' at once: '+f1(p.each)+' tok/s each, '+f1(p.total)+' tok/s together'}),S('circle',{cx:X(p.n),cy:Y(p[field]),r:13,fill:'transparent'}),mark(c[1],X(p.n),Y(p[field]),c[0])))})});
  ends.forEach(function(e,i){svg.appendChild(S('text',{x:e.x+14,y:ly[i]+4,style:'fill:var(--ink);font-weight:600',text:f1(e.v)+(sm?'':' '+e.l.label)}))});
  return E('div',{},E('h2',{class:'cardtitle',text:title}),svg);
}
function concurrencyPart(r,el){
  add(el,E('h2',{class:'cardtitle',style:'margin-top:30px',text:'Decode speed against requests at once'}));
  var ls=r.concurrency&&r.concurrency.lines;
  if(!ls){add(el,E('p',{class:'note',text:'No saved run of '+r.title+' has clean numbers for several requests at once.'}));return}
  var levels=[1,2,3,4,5,6,7,8].filter(function(n){return ls.some(function(l){return l.points.some(function(p){return p.n===n})})});
  add(el,[E('div',{class:'legend',style:'margin:0 0 12px'},ls.map(function(l){var c=LINES[l.key];return E('span',{},S('svg',{viewBox:'0 0 18 18',width:18,height:18,'aria-hidden':'true'},mark(c[1],9,9,c[0])),l.label)})),
    E('div',{class:'row two'},concChart(ls,'each','Each request'),concChart(ls,'total','All requests together')),
    E('div',{class:'note',text:'Dashed: the levels in between were not measured.'}),
    wide(E('table',{style:'max-width:1100px;margin:14px auto 0'},E('thead',{},E('tr',{},E('th',{text:'tok/s, each / together'}),levels.map(function(n){return E('th',{text:n+' at once'})}),E('th',{text:'Run'}))),
      E('tbody',{},ls.map(function(l){return E('tr',{},E('td',{text:l.label}),levels.map(function(n){var p=l.points.filter(function(p){return p.n===n})[0];return E('td',{style:'font-family:var(--mono)',text:p?f1(p.each)+' / '+f1(p.total):'–'})}),
        E('td',{},E('button',{type:'button',class:'cell',style:'min-width:0;padding:2px 8px;font-size:12px',onclick:function(){runEvidence(l.dir)},text:l.dir})))}))))]);
}
function agentsPane(r,el){
  add(el,E('h2',{class:'cardtitle',text:'Pass rate per agent and episode (best run)'}));
  if(!r.agents){add(el,E('p',{class:'note',text:'No agent runs for '+r.title+' yet.'}));return}
  var agents=[],eps=[];r.agents.grid.forEach(function(g){if(agents.indexOf(g.agent)<0)agents.push(g.agent);if(eps.indexOf(g.ep)<0)eps.push(g.ep)});
  var heat=E('div',{class:'heat',style:'--eps:'+eps.length},E('div'));eps.forEach(function(e){heat.appendChild(E('div',{class:'h',text:e}))});
  agents.forEach(function(a){heat.appendChild(E('div',{class:'r',title:a in r.agents.by_agent?'Mean '+f0(r.agents.by_agent[a])+'% over its cells':'No scored cells',text:a}));
    eps.forEach(function(e){var g=r.agents.grid.filter(function(x){return x.agent===a&&x.ep===e})[0];
      if(!g){heat.appendChild(E('div',{class:'hc none'},E('b',{text:'–'}),E('span',{text:'not run'})));return}
      if(g.nodata&&g.why){heat.appendChild(E('button',{class:'hc none',title:g.why+' · the runs say nothing about the model; not scored',onclick:function(){
        evidence(r.title+': '+a+' '+e,[['Not runnable',g.why+' (not scored)'],['Runs',g.n],['Run',g.dir],['When',g.when]].concat(stackRows(r)),g.links.concat([runLink(g.dir)]))
      }},E('b',{text:'not runnable'}),E('span',{text:g.why})));return}
      if(g.nodata){heat.appendChild(E('button',{class:'hc none',title:g.mode+' · every run came back without reply text: the channel failed, not the model; not scored',onclick:function(){
        evidence(r.title+': '+a+' '+e,[['No data',g.n+' runs completed without answer text (not scored)'],['Outcomes',g.mode],['Run',g.dir],['When',g.when]].concat(stackRows(r)),g.links.concat([runLink(g.dir)]))
      }},E('b',{text:'no data'}),E('span',{text:g.n+' runs, no reply text'})));return}
      var rate=g.passed/g.n,c=rate>=.8?'var(--good)':rate>=.5?'var(--warn)':'var(--bad)';
      heat.appendChild(E('button',{class:'hc',style:'border-color:'+c,title:g.mode+(g.partial?' · partial run':'')+(g.latest?' · latest '+g.latest.passed+'/'+g.latest.n:''),onclick:function(){
        evidence(r.title+': '+a+' '+e,[['Passed',g.passed+' of '+g.n+(g.partial?' (partial run, cut early)':'')],['Outcomes',g.mode],['Loop rate',g.loop+'%'],['Run',g.dir],['When',g.when]].concat(g.latest?[['Latest run',g.latest.passed+' of '+g.latest.n+' on '+g.latest.when]]:[]).concat(g.empty?[['No reply text',g.empty+' runs completed without answer text']]:[]).concat(stackRows(r)),g.links.concat([runLink(g.dir)]))}},E('b',{text:g.passed+'/'+g.n}),E('span',{text:(g.mode||'–')+(g.empty?' · no reply text (agent completed empty) ×'+g.empty:'')+(g.no_trace?' · no trace':'')})));
    });});
  add(el,[wide(heat),E('div',{class:'note',text:'Click a cell for its transcripts. Border: green 80 percent and up, amber 50 to 79, red below. Agent score = mean of pass rate with loops counted against, over these cells.'})]);
}
function ladderPane(r,el){
  add(el,E('h2',{class:'cardtitle',text:'Right tool call with valid arguments by context size'}));
  if(!r.ladder){add(el,E('p',{class:'note',text:'The context ladder has not been run for '+r.title+'.'}));return}
  if(r.ladder.v2){add(el,E('p',{class:'note',text:'The single-call context ladder (v1, to 130k) has not been run for '+r.title+'; the Context number comes from the ladder v2 sessions below.'}));ladder2Pane(r,el);return}
  var g=r.ladder.rungs;
  add(el,[lineChart(g.map(function(x){return x.best}),g.map(function(x){return x.label}),col(r),100,'percent'),E('div',{class:'note',text:'n per rung '+g.map(function(x){return x.n}).join(', ')+(r.ladder.ttft_top!=null?'. First token at the top rung '+f1(r.ladder.ttft_top)+' s.':'')+' The ladder tests one tool call after a schema lookup; multi-step long sessions are ladder v2 below.'})]);
  ladder2Pane(r,el);
}
function ladder2Pane(r,el){
  add(el,E('h2',{class:'cardtitle',style:'margin-top:22px',text:'Ladder v2: multi-step session, correct steps by prompt size'}));
  var l=r.ladder2;
  if(!l){add(el,E('p',{class:'note',text:'Ladder v2 (a 20 to 40 turn tool session with injected errors) has not been run for '+r.title+'.'}));return}
  var g=l.rungs;
  add(el,[lineChart(g.map(function(x){return x.best}),g.map(function(x){return x.label}),col(r),100,'percent'),
    E('div',{class:'note',text:'Session success '+(l.session_success!=null?f0(l.session_success)+'%':'n/a')+' over '+l.sessions+' sessions'+(l.recovery!=null?', recovery after injected errors '+f0(l.recovery)+'%':'')+(l.turns_mean!=null?', '+f1(l.turns_mean)+' turns per session':'')+(l.runaway_turns?', '+l.runaway_turns+' runaway turns':'')+(l.agent_prompt?', agent-shaped system prompt':'')+(l.fixture_only?'. FIXTURE ONLY: a canned player, not a model.':'.')+' Turns per bucket '+g.map(function(x){return x.n}).join(', ')+'.'})]);
}
function prodPane(r,el){
  add(el,E('h2',{class:'cardtitle',text:'What production saw'}));
  var p=r.prod;if(!p){add(el,E('p',{class:'note',text:D.reliability?r.title+' has no production traffic in the usage export.':'The usage export (card 1115) has not produced reliability.json yet.'}));return}
  var t=function(k,v){return E('div',{class:'card',style:'text-align:center'},E('div',{style:'font-size:11px;text-transform:uppercase;color:var(--mute)',text:k}),E('div',{style:'font:500 28px var(--mono)',text:v}))};
  add(el,[E('div',{class:'five prod'},t('Requests',String(p.requests)),t('Failed (5xx)',f1(p.failed_pct)+'%'),t('Runaway',f1(p.runaway_pct)+'%'),t('p95 latency',p.p95_s==null?'–':f0(p.p95_s)+' s')),
    E('div',{class:'note',text:(p.recent_days?'Last '+p.recent_days+' days this model served, since ':'Since ')+(p.since||'?')+(p.all_time?'; all time since '+(p.all_time.since||'?')+': '+f1(p.all_time.failed_pct)+'% failed of '+String(p.all_time.requests)+', outage days included':'')+'. Runaway = a successful call that generated 32,000 tokens or more. '+(p.buckets||[]).map(function(b){return b.label+': '+b.runaway+' of '+b.ok}).join(' · ')+'. Tool-call failures and loops are not recorded by the gateway.'})]);
}

/* ---------- Run log and method ---------- */
function renderLog(){
  var v=$('#v-log');v.textContent='';
  var q=E('input',{type:'search',placeholder:'Filter runs',id:'q','aria-label':'Filter runs'}),out=E('div',{class:'card'});
  add(v,[E('h1',{text:'Run log'}),E('p',{class:'lead',text:'Every run behind the numbers. Search by model, suite, label or date.'}),E('div',{class:'toolbar'},q),out]);
  function draw(){var s=q.value.toLowerCase(),tb=E('tbody');D.runs.filter(function(r){return !s||(r.dir+' '+r.label+' '+r.suites.join(' ')+' '+r.models.join(' ')+' '+r.stack).toLowerCase().indexOf(s)>=0}).forEach(function(r){
    tb.appendChild(E('tr',{},E('td',{style:'font-family:var(--mono)',text:r.when}),E('td',{class:'name run'},E('button',{type:'button',class:'cell',style:'min-width:0;padding:2px 8px',onclick:function(){runEvidence(r.dir)},text:r.label||r.dir})),E('td',{text:r.models.join(', ')||'–'}),E('td',{text:r.suites.join(', ')}),E('td',{},E('span',{class:'chip '+(r.stack==='comparable'?'good':r.stack==='not comparable'?'warn':''),text:r.stack}))))});
    out.textContent='';out.appendChild(wide(E('table',{},E('thead',{},E('tr',{},E('th',{text:'When'}),E('th',{text:'Run'}),E('th',{text:'Models'}),E('th',{text:'Suites'}),E('th',{text:'Stack'}))),tb)))}
  q.addEventListener('input',draw);draw();
}
function renderMethod(){
  var v=$('#v-method');v.textContent='';
  var s=function(h,p){return [E('h3',{text:h}),E('p',{text:p})]};
  add(v,E('div',{class:'method'},E('h1',{text:'How to read this'}),
    s('Model','One row per real model and recipe variant. A gateway alias such as chat is resolved per run, never taken at face value, so a model that later sits behind the same alias is not mixed in.'),
    s('Speed','Decode tokens per second of one request at 1k context, from the speed suite (GuideLLM single stream if there is no suite run). The best run is shown; when the latest run is different its number and the reason are shown under it.'),
    s('Requests at once','The Speed tab of a model also shows decode speed against the number of requests running at once, per request and for all together. The speed suite measures 1 and 8 at once with 1k and 16k prompts; GuideLLM sweeps add their own levels with short prompts. Only measured levels have a dot. A row in which a request failed is left out.'),
    s('Evidence ring','The ring around each dot is as long as the evidence behind its score: the share of the full bench that feeds it. Weights favour harder evidence: an A2A cell 1, context ladder rungs 1 (8k, 20k), 2 (40k, 60k), 3 (80k, 100k) and 4 (130k), ladder v2 up to 12 by the depth its sessions reached (full at 40k), agent tasks 2 (medium) or 3 (hard) on each of the small, realistic and eager profiles. Every cell counts by its repetitions out of the standard repetitions (5; agent tasks 3). The full suite is the bench standard: every model is held to all of it. No-data and not runnable cells, runs that never reached the model, non-comparable stacks and agent tasks on an older tool catalogue add nothing. The colour is production reliability.'),
    s('Lanes','The Verdict has two lanes. Chat: the larger models, judged on agent readiness with the context ladder to 130k and every part of the standard as evidence. Utility: small models only, 16B total parameters or less (17 GB of weights or less when the parameter count is unknown), judged on utility readiness = the weighted utility score (graphify 3, compress 2, memorize 2, dream 3) times the weakest ladder rung up to 64k; rungs above 64k are ignored. Its evidence ring counts speed, the context ladders to 64k, the utility tests and the agent tasks; A2A agent cells and the agent load row are not required. Seconds per run are shown beside the score, never in it. The lanes are one block in standard.py.'),
    s('Agents','Per agent and episode the cell value is pass rate times one minus the loop rate. The agent score is the mean over the cells a model has, best result per cell. A partial run is flagged and a model with fewer cells than the others says so. A missing cell is missing, never zero. A cell where the agent never reached the model is shown as not runnable and is not scored. A model that misses cells has a provisional readiness (dashed outline) and ranks below the models that ran them all.'),
    s('Context ladder','Does the model still call the right tool with valid arguments when the history grows from 8k to 130k tokens? It is a single call after a schema lookup, so a clean ladder does not prove a model survives a long multi-step session.'),
    s('Production','Failed (5xx) share of gateway requests and the share of successful calls that ran to 32,000 tokens or more, from the LiteLLM usage database export. Windows that attribute the shared alias to an engine are listed in the evidence. The gateway does not record tool-call failures or loops.'),
    s('What the data says','Built by fixed rules, no model writes it. Every model is compared with the production model (known from reliability.json): speed ratio at the same context size, agent score difference, lowest ladder rung, failed and runaway share. Under 3 repetitions or 100 calls is marked small sample; a missing number is not mentioned. Watch: agents 5 points or more below production, a ladder rung more than 5 points lower, more than 3 points more failed requests, or 5 percent or more runaway at 80k and over.'),
    s('Stack and comparable','Every run records the gateway sampling, the engine defaults and the agent guard as a stack hash. Results whose hash differs from the standard are not comparable and stay out of the numbers until Show not-comparable runs is switched on. The standard protocol on Ollama counts as comparable on its own engine; the engine pills above the chart show or hide each engine group. Older runs without a snapshot count as comparable and say stack unknown.'),
    s('Where files are','Every number opens its run folder, its stack and, for agent cells, the transcripts. The Run log lists all runs.')));
}

/* ---------- rail and routing ---------- */
function renderRail(){
  var n=$('#modelnav');n.textContent='';
  var list=M().ents.slice().sort(function(a,b){return kindOrder(a)-kindOrder(b)}),gk=null,grp=grouped(list);
  list.forEach(function(r){if(grp&&(r.kind||'vllm')!==gk){gk=r.kind||'vllm';n.appendChild(E('div',{class:'navgrp',text:kindLabel(r)}))}n.appendChild(E('a',{href:'#m-'+r.id},E('i',{class:'dot',style:'background:'+col(r)}),nm(r)))});
}
function nav(){
  var h=(location.hash||'#verdict').slice(1),key=h.indexOf('m-')===0?'model':h;
  if(key==='utility'){key='verdict';if(LANE!=='utility'){LANE='utility';renderVerdict()}h='verdict'}
  else if(key==='verdict'&&LANE!=='chat'){LANE='chat';renderVerdict()}
  if(['verdict','compare','model','log','method'].indexOf(key)<0){key='verdict';h='verdict'}
  [].forEach.call(document.querySelectorAll('.view'),function(x){x.classList.remove('on')});$('#v-'+key).classList.add('on');
  [].forEach.call(document.querySelectorAll('.rail a'),function(a){a.removeAttribute('aria-current')});
  var act=document.querySelector('.rail a[href="#'+h+'"]');if(act){act.setAttribute('aria-current','page');var mn=$('#modelnav');if(mn.contains(act)&&mn.scrollWidth>mn.clientWidth)mn.scrollLeft+=act.getBoundingClientRect().left-mn.getBoundingClientRect().left-(mn.clientWidth-act.offsetWidth)/2}
  if(key==='model')renderModel(h.slice(2));
  closeDrawer();window.scrollTo(0,0);
}
function renderAll(){LANE=(location.hash==='#utility')?'utility':'chat';renderRail();renderVerdict();renderCompare();renderLog();renderMethod();nav()}
window.addEventListener('hashchange',nav);
// phone charts are drawn for the width of the screen: turn the phone and they are drawn again
var drawnW=window.innerWidth,wasPhone=phone(),redraw=null;
window.addEventListener('resize',function(){clearTimeout(redraw);redraw=setTimeout(function(){
  var p=phone();if(window.innerWidth===drawnW||!(p||wasPhone))return;
  drawnW=window.innerWidth;wasPhone=p;renderVerdict();
  var h=location.hash.slice(1);if(h.indexOf('m-')===0)renderModel(h.slice(2));
},150)});
renderAll();
})();
"""

SHELL = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" type="image/svg+xml" href="favicon.svg"><link rel="apple-touch-icon" href="mark.png">
<title>barrelgirl</title><style>__CSS__</style></head><body>
<div class="app"><nav class="rail" aria-label="Sections"><div class="brand"><img class="mark" src="mark.png" alt="" width="40" height="40"><div><b>barrelgirl</b><small>fastest clean run wins</small></div></div>
<a href="#verdict">Verdict</a><a href="#compare">Compare</a><h6>Models</h6><div id="modelnav"></div><h6>Evidence</h6><a href="#log">Run log</a><a href="#method">How to read this</a>__SWITCHEROO__
<div class="foot">Every number opens its evidence on the right.<br><span class="sub">__SUB__</span></div></nav>
<main><section class="view" id="v-verdict"></section><section class="view" id="v-compare"></section><section class="view" id="v-model"></section><section class="view" id="v-log"></section><section class="view" id="v-method"></section></main></div>
<aside class="drawer" id="drawer" aria-label="Evidence"><button class="x" id="dx" aria-label="Close">×</button><div id="dbody"></div></aside>
<script type="application/json" id="atlas-data">__DATA__</script>
<script>__JS__</script></body></html>"""


SWITCHEROO_LINK = '<h6>Try a model</h6><a href="switcheroo.html">Start a trial</a>'


def page(data_json, sub, switcheroo=False):
    """switcheroo: switcheroo.html is served next to this page, so the menu links to it (card 23)."""
    js = JS.replace("__PURE__", JS_PURE)
    return SHELL.replace("__CSS__", CSS).replace("__SWITCHEROO__", SWITCHEROO_LINK if switcheroo else "").replace("__SUB__", html.escape(sub)).replace("__DATA__", data_json).replace("__JS__", js)
