"""Model-centric single-page UI for the LLM bench history (rendered by history.py).

Views, all inside one page and routed by the URL hash, so every click stays in the same tab:
  #/            dashboard of models: latest and best result per model
  #/m/<slug>    one model: its paths (gateway, direct), speed over time, agent setups, runs
  #/r/<dir>     one run: everything it measured, episodes, settings, files
  #/runs        every run     #/settings  what changed     #/help  how to read and run
  #/t/<path>    an agent transcript, fetched and shown in the page
  #/f/<path>    a run file (summary.md, ...), fetched and shown in the page

A model is identified per run, never by the alias alone: a gateway alias such as "chat" can point at a
different model next week, so each run resolves it through that run's own alias map (meta.json), then the
served model of the engine, and only then falls back to the newest alias map (marked as inferred).
"""
import html
import json
import re
from collections import OrderedDict

import bench_charts as charts
import bench_ladder as lad

esc = html.escape

CSS_EXTRA = """
header.top .brand{display:flex;align-items:baseline;gap:.8rem;flex-wrap:wrap}
header.top .brand a{color:inherit;text-decoration:none}
nav.crumbs{margin:0 0 1rem;color:var(--mut);font-size:.9rem;display:flex;flex-wrap:wrap;gap:.35rem;align-items:center}
nav.crumbs a{color:var(--acc);text-decoration:none}nav.crumbs a:hover{text-decoration:underline}
nav.crumbs .sep{opacity:.6}
.view{display:none}.view.on{display:block}
.lb td,.lb th{padding:.6rem .6rem}.lb th{white-space:normal}.lb td.l{min-width:13rem}
.lb td.l,.lb th.l{text-align:center}.lb thead th{position:static}
.lb thead tr.grp th{text-align:center;color:var(--fg);font-size:.78rem;border-bottom:1px solid var(--line);padding-bottom:.3rem}
.lb .gs{border-left:1px solid var(--line)}.lb td.mut{font-size:.85rem}
.lb td.l a.mname{font-weight:650;font-size:1rem;color:var(--fg);text-decoration:none}.lb td.l a.mname:hover{color:var(--acc)}
.lb td.l .org{color:var(--mut);font-size:.8rem}.lb td.l .meta{color:var(--mut);font-size:.8rem}
.lb .big{font-weight:650}.lb .sm{display:block;font-size:.75rem;color:var(--mut)}
.lb .ag{white-space:nowrap;margin:2px 0;font-size:.82rem;display:flex;justify-content:center;align-items:center;gap:.3rem}.lb .ag .agname{min-width:5.8rem;text-align:right;font-weight:600;color:var(--fg)}.lb .ag.scripted{opacity:.75}.lb .ag.scripted .agname{font-weight:500;font-style:italic;color:var(--mut)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px;margin:0 0 1.1rem}
.kpi{text-align:center;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:.8rem 1rem;box-shadow:0 1px 2px rgba(31,35,40,.05)}
.kpi .k{font-size:.74rem;color:var(--mut);text-transform:uppercase;letter-spacing:.06em;font-weight:600}
.kpi .v{font-size:1.7rem;font-weight:700;line-height:1.2;margin:.15rem 0;letter-spacing:-.01em}.kpi .v small{font-size:.8rem;color:var(--mut);font-weight:500}
.kpi .s{font-size:.85rem;color:var(--mut)}
.lb td{vertical-align:middle}.lb td.num{text-align:center;min-width:6.5rem}.lb td.num b{font-size:1.02rem;font-weight:650}
.lb td.num .sm{display:block;font-size:.74rem;color:var(--mut);font-weight:400}.lb td.num .warnsm{color:var(--warn)}
.lb td.nospeed{text-align:center;font-size:.85rem}.lb td.l{min-width:15rem}
.lb .mhead{display:flex;align-items:baseline;justify-content:center;gap:.5rem;flex-wrap:wrap}.lb .org{color:var(--mut);font-size:.78rem}
.lb .meta{color:var(--mut);font-size:.78rem;margin:.1rem 0 .3rem}.lb .paths{display:flex;justify-content:center;gap:.25rem;flex-wrap:wrap;margin:0}
.lb .paths .chip{font-size:.7rem;padding:0 .45rem;font-weight:500}.lb td:last-child{text-align:center;min-width:15rem}
.lb tbody tr.link{cursor:pointer}
.strip{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:1rem 0}
.strip .card h3{font-size:.78rem;color:var(--mut);text-transform:uppercase;letter-spacing:.05em;font-weight:500;margin:0 0 .5rem}
.nums{display:flex;gap:1.6rem;flex-wrap:wrap}.nums div{min-width:5.5rem}.nums b{display:block;font-size:1.5rem;line-height:1.2}
.nums>div>span{display:block;font-size:.78rem;color:var(--mut)}.nums .src{margin-top:.15rem;white-space:nowrap}.nums div{text-align:center}
.paths{display:flex;gap:.3rem;flex-wrap:wrap;margin:.35rem 0}
.agentline{margin-top:.7rem;padding-top:.6rem;border-top:1px solid var(--line);font-size:.85rem;display:flex;gap:.4rem;flex-wrap:wrap;align-items:center}
.note{font-size:.85rem;color:var(--mut);max-width:80ch}
tr.link{cursor:pointer}
.msg{border:1px solid var(--line);border-radius:10px;margin:.5rem 0;background:var(--card)}
.msg>.r{padding:.25rem .75rem;font-size:.75rem;text-transform:uppercase;letter-spacing:.05em;color:var(--mut);border-bottom:1px solid var(--line)}
.msg pre{border:0;margin:0;white-space:pre-wrap;word-break:break-word;background:transparent}
.msg.assistant{border-left:3px solid var(--acc)}.msg.tool{border-left:3px solid var(--warn)}.msg.system{opacity:.85}
.tbl th,.tbl td{text-align:center}.tbl th:first-child,.tbl td:first-child{text-align:center}
.tbl td.wrapcell{text-align:left}
details>summary{list-style:none}details>summary::-webkit-details-marker{display:none}
details>summary::after{content:"Show";float:right;color:var(--mut);font-weight:400;font-size:.85rem}
details[open]>summary::after{content:"Hide"}
.kv{display:flex;flex-wrap:wrap;gap:.4rem;margin:.5rem 0 1rem}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:10px;overflow:hidden;background:var(--card);margin:.2rem 0 .8rem}
.seg button{border:0;background:transparent;color:var(--mut);padding:.45rem 1.1rem;font:inherit;cursor:pointer}
.seg button[aria-pressed=true]{background:var(--accbg);color:var(--acc);font-weight:600}
.ovbar{display:flex;flex-wrap:wrap;gap:.8rem;align-items:center;justify-content:space-between;margin:.2rem 0 .4rem}
.ovbar input[type=search]{min-width:16rem}
.cmpx-pick{display:flex;flex-wrap:wrap;gap:.4rem;justify-content:center;margin:.4rem 0 .8rem}
.cmpx-pick label{border:1px solid var(--line);border-radius:999px;padding:.2rem .75rem;background:var(--card);cursor:pointer;font-size:.88rem;user-select:none}
.cmpx-pick label.on{background:var(--accbg);border-color:var(--acc);color:var(--acc);font-weight:600}
.cmpx-pick input{position:absolute;opacity:0;pointer-events:none}
table.cmpx td.best{background:var(--goodbg);color:var(--good);font-weight:650}
table.cmpx tr.grp td{background:var(--neubg);color:var(--fg);font-weight:650;font-size:.78rem;text-transform:uppercase;letter-spacing:.05em;text-align:left}
table.cmpx td.rl{text-align:left;white-space:normal;min-width:13rem}
table.cmpx td.na{color:var(--mut)}table.cmpx th{white-space:normal;vertical-align:bottom}
table.cmpx td .sm{display:block;font-size:.72rem;color:var(--mut);font-weight:400}
.mtabs{display:flex;gap:.2rem;border-bottom:1px solid var(--line);margin:1rem 0;flex-wrap:wrap}
.mtabs button{border:0;background:transparent;padding:.5rem 1rem;color:var(--mut);cursor:pointer;font:inherit;border-bottom:3px solid transparent}
.mtabs button[aria-pressed=true]{color:var(--fg);border-bottom-color:var(--acc);font-weight:600}
.mpane,.ovpane{display:none}.mpane.on,.ovpane.on{display:block}
.pickcol{width:2rem}.lb input.sel{width:1rem;height:1rem;cursor:pointer}
.cmpgo{margin:.2rem 0 .8rem;display:flex;gap:.6rem;align-items:center;justify-content:center;flex-wrap:wrap}
.cmpgo button{border:1px solid var(--acc);background:var(--accbg);color:var(--acc);border-radius:8px;padding:.35rem .9rem;font:inherit;cursor:pointer}
.cmpgo button[disabled]{opacity:.5;cursor:default}
@media (max-width:640px){.strip{grid-template-columns:1fr}}
"""

JS = """<script>
(function () {
  var root = document.documentElement; root.className += ' js';
  var views = {};
  [].forEach.call(document.querySelectorAll('.view'), function (v) { views[v.id] = v; });
  var navs = [].slice.call(document.querySelectorAll('nav.tabs a'));
  var dyn = document.getElementById('v-dyn');

  function setView(id, nav) {
    Object.keys(views).forEach(function (k) { views[k].classList.toggle('on', k === id); });
    navs.forEach(function (a) { if (a.getAttribute('data-nav') === nav) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current'); });
    window.scrollTo(0, 0);
  }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function crumbs(parts) {
    var n = el('nav', 'crumbs'); n.setAttribute('aria-label', 'Breadcrumb');
    parts.forEach(function (p, i) {
      if (i) n.appendChild(el('span', 'sep', '\\u203a'));
      if (p[1]) { var a = el('a', null, p[0]); a.href = p[1]; n.appendChild(a); } else n.appendChild(el('span', null, p[0]));
    });
    return n;
  }
  function safePath(p) { return /^[A-Za-z0-9._\\/-]+$/.test(p) && p.indexOf('..') === -1; }
  function runOf(p) { return p.split('/')[0]; }

  function showFile(path, kind) {
    dyn.textContent = '';
    var run = runOf(path);
    dyn.appendChild(crumbs([['Runs', '#/runs'], [run, '#/r/' + run], [kind === 't' ? 'Transcript' : path.split('/').pop(), null]]));
    var st = el('p', 'mut', 'Loading\\u2026'); dyn.appendChild(st);
    setView('v-dyn', 'runs');
    fetch(path, { cache: 'no-store' }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return kind === 't' ? r.json() : r.text();
    }).then(function (data) {
      st.remove();
      if (kind === 'f') { dyn.appendChild(el('h2', null, path.split('/').pop())); dyn.appendChild(el('pre', null, data)); return; }
      var res = data.result || {};
      dyn.appendChild(el('h2', null, (res.episode || 'episode') + ' \\u00b7 ' + (res.protocol || '') + ' #' + (res.repeat || '')));
      var kv = el('div', 'kv');
      [['outcome', res.outcome], ['steps', res.steps], ['max same call', res.max_same_call], ['stuck streak', res.stuck_streak],
       ['format errors', res.format_errors], ['out tokens', res.completion_tokens], ['seconds', res.seconds], ['final from', res.final_source], ['trace', res.no_trace ? 'none (steps not measured)' : undefined]].forEach(function (p) {
        if (p[1] !== undefined && p[1] !== null && p[1] !== '') kv.appendChild(el('span', 'chip neu', p[0] + ': ' + p[1]));
      });
      dyn.appendChild(kv);
      (data.messages || []).forEach(function (m) {
        var box = el('div', 'msg ' + (m.role || ''));
        box.appendChild(el('div', 'r', m.role || '?'));
        var body = typeof m.content === 'string' ? m.content : JSON.stringify(m.content, null, 1);
        var extra = {}; Object.keys(m).forEach(function (k) { if (k !== 'role' && k !== 'content') extra[k] = m[k]; });
        if (Object.keys(extra).length) body += (body ? '\\n\\n' : '') + JSON.stringify(extra, null, 1);
        box.appendChild(el('pre', null, body.replace(/^\\s+/, '')));
        dyn.appendChild(box);
      });
      if (data.final) { dyn.appendChild(el('h2', null, 'Final')); dyn.appendChild(el('pre', null, JSON.stringify(data.final, null, 1))); }
    }).catch(function (e) {
      st.textContent = 'Could not load ' + path + ' (' + e.message + ').';
    });
  }

  function route() {
    var h = location.hash.replace(/^#\\/?/, '').split('?')[0];
    var seg = h.split('/'), kind = seg[0], rest = seg.slice(1).join('/');
    var id = null, nav = 'models';
    if (kind === '' ) id = 'v-home';
    else if (kind === 'm') { id = 'v-m-' + rest; nav = 'models'; }
    else if (kind === 'r') { id = 'v-r-' + rest; nav = 'runs'; }
    else if (kind === 'compare') { id = 'v-compare'; nav = 'compare'; }
    else if (kind === 'ladder') { id = 'v-ladder'; nav = 'ladder'; }
    else if (kind === 'coverage') { id = 'v-coverage'; nav = 'coverage'; }
    else if (kind === 'runs') { id = 'v-runs'; nav = 'runs'; }
    else if (kind === 'settings') { history.replaceState(null, '', '#/runs'); id = 'v-runs'; nav = 'runs'; }
    else if (kind === 'help') { id = 'v-help'; nav = 'help'; }
    else if (kind === 't' || kind === 'f') {
      if (safePath(rest)) { showFile(rest, kind); return; }
    }
    if (!id || !views[id]) { id = 'v-home'; nav = 'models'; if (kind) { history.replaceState(null, '', '#/'); } }
    setView(id, nav);
  }
  window.addEventListener('hashchange', function () { route(); initCompare(); });
  route();

  function groupToggle(attr, paneCls, root) {
    [].forEach.call((root || document).querySelectorAll('[' + attr + ']'), function (bar) {
      var btns = [].slice.call(bar.querySelectorAll('button'));
      var scope = bar.parentNode;
      btns.forEach(function (b) {
        b.addEventListener('click', function () {
          btns.forEach(function (x) { x.setAttribute('aria-pressed', x === b ? 'true' : 'false'); });
          [].forEach.call(scope.querySelectorAll('.' + paneCls), function (p) { p.classList.toggle('on', p.getAttribute('data-pane') === b.getAttribute('data-pane')); });
        });
      });
    });
  }
  groupToggle('data-seg', 'ovpane'); groupToggle('data-mtabs', 'mpane');

  var CX = null;
  function initCompare() {
    var node = document.getElementById('cmpx-data'); if (!node) return;
    CX = CX || JSON.parse(node.textContent);
    var q = (location.hash.split('?')[1] || '').match(/(?:^|&)m=([^&]*)/);
    var want = q ? decodeURIComponent(q[1]).split(',').filter(function (k) { return CX.models.some(function (m) { return m.key === k; }); }) : null;
    var pick = document.getElementById('cmpx-pick');
    if (!pick.children.length) {
      CX.models.forEach(function (m) {
        var lab = el('label'), inp = el('input'); inp.type = 'checkbox'; inp.value = m.key;
        lab.appendChild(inp); lab.appendChild(document.createTextNode(m.title)); pick.appendChild(lab);
        inp.addEventListener('change', function () { drawCompare(true); });
      });
    }
    var chosen = want && want.length ? want : (CX.chosen || CX.models.slice(0, 4).map(function (m) { return m.key; }));
    [].forEach.call(pick.querySelectorAll('input'), function (i) { i.checked = chosen.indexOf(i.value) !== -1; });
    drawCompare(false);
  }
  function drawCompare(writeHash) {
    var pick = document.getElementById('cmpx-pick'), out = document.getElementById('cmpx-out');
    var keys = [].filter.call(pick.querySelectorAll('input'), function (i) { return i.checked; }).map(function (i) { return i.value; });
    [].forEach.call(pick.querySelectorAll('label'), function (l) { l.classList.toggle('on', l.firstChild.checked); });
    if (writeHash) history.replaceState(null, '', '#/compare' + (keys.length ? '?m=' + encodeURIComponent(keys.join(',')) : ''));
    out.textContent = '';
    if (keys.length < 1) { out.appendChild(el('div', 'empty', 'Pick at least one model above.')); return; }
    var models = keys.map(function (k) { return CX.models.filter(function (m) { return m.key === k; })[0]; });
    var wrap = el('div', 'tbl'), tbl = el('table', 'cmpx'), thead = el('thead'), hr = el('tr');
    hr.appendChild(el('th', null, 'Measure')); models.forEach(function (m) { hr.appendChild(el('th', null, m.title)); });
    thead.appendChild(hr); tbl.appendChild(thead);
    var tb = el('tbody'), lastG = null;
    CX.rows.forEach(function (r) {
      var cells = models.map(function (m) { return r.c[m.key] || null; });
      if (!cells.some(function (c) { return c; })) return;
      if (r.g !== lastG) { var g = el('tr', 'grp'), gt = el('td', null, r.g); gt.colSpan = models.length + 1; g.appendChild(gt); tb.appendChild(g); lastG = r.g; }
      var best = null;
      if (r.b && models.length > 1) {
        var vals = cells.filter(function (c) { return c && typeof c[0] === 'number'; }).map(function (c) { return c[0]; });
        if (vals.length > 1) best = r.b === 'high' ? Math.max.apply(null, vals) : Math.min.apply(null, vals);
      }
      var tr = el('tr'), lab = el('td', 'rl', r.l); if (r.h) lab.title = r.h; tr.appendChild(lab);
      cells.forEach(function (c) {
        var td = el('td', c ? '' : 'na', c ? c[1] : 'not measured');
        if (c && best !== null && c[0] === best) td.className = 'best';
        if (c && c[2]) td.appendChild(el('span', 'sm', c[2]));
        tr.appendChild(td);
      });
      tb.appendChild(tr);
    });
    tbl.appendChild(tb); wrap.appendChild(tbl); out.appendChild(wrap);
  }
  initCompare();

  var go = document.getElementById('cmpgo');
  var sel = function () { return [].filter.call(document.querySelectorAll('#v-home input.sel'), function (i) { return i.checked; }).map(function (i) { return i.value; }); };
  if (go) {
    document.addEventListener('change', function (e) {
      if (e.target.classList && e.target.classList.contains('sel')) {
        var n = sel().length; go.disabled = n < 2; go.textContent = n < 2 ? 'Select two or more models to compare' : 'Compare ' + n + ' models';
      }
    });
    go.addEventListener('click', function () { if (sel().length >= 2) location.hash = '#/compare?m=' + encodeURIComponent(sel().join(',')); });
  }

  var cd = document.getElementById('cmp-data');
  if (cd) {
    var D = JSON.parse(cd.textContent), sa = document.getElementById('cmp-a'), sb = document.getElementById('cmp-b'), out = document.getElementById('cmp-out');
    var build = function () {
      var A = D[sa.value], B = D[sb.value]; if (!A || !B) return;
      var fields = [], seen = {};
      A.facts.concat(B.facts).forEach(function (f) { if (!seen[f[0]]) { seen[f[0]] = 1; fields.push(f[0]); } });
      var pick = function (X, k) { var r = X.facts.filter(function (f) { return f[0] === k; })[0]; return r || [k, 'not recorded', '']; };
      var wrap = el('div', 'tbl'), tbl = el('table', 'diff'), head = el('tr'), th;
      ['Setting', A.title, B.title].forEach(function (t) { th = el('th', null, t); head.appendChild(th); });
      var thead = el('thead'); thead.appendChild(head); tbl.appendChild(thead);
      var tb = el('tbody');
      fields.forEach(function (k) {
        var a = pick(A, k), b = pick(B, k), diff = a[1] !== b[1], tr = el('tr', diff ? 'differs' : '');
        var f = el('td', 'f', k); if (diff) { f.appendChild(document.createTextNode(' ')); f.appendChild(el('span', 'tag', 'differs')); } tr.appendChild(f);
        [a, b].forEach(function (x) { var td = el('td', 'v', x[1]); if (x[2]) td.appendChild(el('div', 'src', x[2])); tr.appendChild(td); });
        tb.appendChild(tr);
      });
      tbl.appendChild(tb); wrap.appendChild(tbl); out.textContent = ''; out.appendChild(wrap);
    };
    sa.addEventListener('change', build); sb.addEventListener('change', build);
  }

  var box = document.getElementById('filter');
  if (box) box.addEventListener('input', function () {
    var q = box.value.trim().toLowerCase();
    [].forEach.call(document.querySelectorAll('#v-home .filterable'), function (e) {
      e.style.display = !q || e.textContent.toLowerCase().indexOf(q) !== -1 ? '' : 'none';
    });
  });
  document.addEventListener('click', function (e) {
    var tr = e.target.closest && e.target.closest('tr.link');
    if (tr && !e.target.closest('a')) { location.hash = tr.getAttribute('data-href'); }
  });
})();
</script>"""


# ---- model identity -----------------------------------------------------------------------------

def clean_name(name):
    """Drop the engine suffix of an alias map entry: 'Inferact/Qwen (vllm)' -> 'Inferact/Qwen'."""
    return re.sub(r"\s*\([^)]*\)\s*$", "", str(name or "")).strip()


def slug(name):
    return re.sub(r"[^a-z0-9.]+", "-", str(name).lower().replace("/", "_")).strip("-") or "unknown"


def concrete(name):
    name = clean_name(name)
    return "" if name in ("", "auto") else name


def nearest_alias(runs, run, alias):
    """Concrete model an alias pointed at in the run closest in time that has an alias map (for runs without one)."""
    best = None
    for other in runs:
        name = concrete((other["meta"].get("model_names") or {}).get(alias, ""))
        if name and (best is None or abs(other["epoch"] - run["epoch"]) < abs(best[0] - run["epoch"])):
            best = (other["epoch"], name)
    return best[1] if best else ""


def resolve_model(run, runs, alias, engine_model=""):
    """(real model name, inferred) for one model id of one run.

    Order: the model the engine reported at run time, the run's own alias map (an 'auto' entry then means
    the engine's served model), and for a run without a map the nearest-in-time map, marked inferred.
    A model id that is no alias is a real model id (a run straight at an engine).
    """
    if engine_model:
        return engine_model, False
    names = run["meta"].get("model_names") or {}
    if alias in names:
        real = concrete(names[alias])
        if real:
            return real, False
        served = run["meta"].get("settings", {}).get("engine", {}).get("served_model", "")
        return (served or f"{alias} (gateway alias)"), not served
    if names:
        return clean_name(alias), False
    near = nearest_alias(runs, run, alias)
    return (near, True) if near else (clean_name(alias), False)


def engine_served(run, runs):
    """(model the engine had loaded, inferred) for an agent run that only knows the agent's own name (A2A runs).

    The run's own settings capture first; for a run without one, the nearest-in-time run that has one (marked inferred)."""
    def served(r):
        eng = (r["meta"].get("settings") or {}).get("engine") or {}
        return eng.get("served_model") or eng.get("served_name") or ""
    own = served(run)
    if own:
        return own, False
    best = None
    for other in runs:
        name = served(other)
        if name and (best is None or abs(other["epoch"] - run["epoch"]) < abs(best[0] - run["epoch"])):
            best = (other["epoch"], name)
    return (best[1], True) if best else ("", False)


def is_a2a(rep):
    return (rep.get("params") or {}).get("protocol") == "a2a" or "a2a" in str(rep.get("target", ""))


AGENT_LABEL = {"agent-zero": "Agent Zero", "hermes": "Hermes", "openclaw": "OpenClaw"}
SCRIPTED_LABEL = "Scripted test"   # the bench's own scripted episodes against the model alone, no agent product in between


class Model:
    def __init__(self, key):
        self.key = key
        self.display = None
        self.points = []   # one per (run, target): speed summary
        self.setups = []   # agent setups
        self.vbench = []   # speed-suite runs (vbench*.json in a run directory): decode speed by prompt size
        self.ladders = []  # context-ladder runs (ladder-*.json): tool choice and argument validity by context size
        self.runs = OrderedDict()

    def note_name(self, name):
        if "/" not in name and re.match(r"^[A-Za-z0-9.-]+_[^_]", name):  # a directory-safe id: org_model
            name = name.replace("_", "/", 1)
        if self.display is None or ("/" in name and "/" not in self.display):
            self.display = name

    @property
    def title(self):
        return self.display.rsplit("/", 1)[-1] if self.display else self.key

    @property
    def org(self):
        return self.display.rsplit("/", 1)[0] if self.display and "/" in self.display else ""

    @property
    def targets(self):
        return sorted({p["target"] for p in self.points} | {s["target"] for s in self.setups})


def build_models(runs, h):
    models = {}

    def get(real):
        m = models.setdefault(slug(real), Model(slug(real)))
        m.note_name(real)
        return m

    for run in runs:
        groups = {}
        for r in run["rows"]:
            groups.setdefault((r["target"], r["model"]), []).append(r)
        for (target, alias), rows in groups.items():
            real, inferred = resolve_model(run, runs, alias)
            rows = sorted(rows, key=lambda r: h.num(r["streams"]) or 0)
            low = rows[0]
            peak = max(rows, key=lambda r: h.num(r["total_out_tok_s"]) or 0)
            m = get(real)
            m.points.append({
                "run": run, "dir": run["dir"], "when": run["when"], "epoch": run["epoch"], "label": run["label"],
                "target": target, "alias": alias, "inferred": inferred, "rows": rows,
                "version": next((t.get("version") for t in run["meta"].get("targets", []) if t.get("name") == target), "") or "",
                "peak": h.num(peak["total_out_tok_s"]), "peak_streams": peak["streams"],
                "single": h.num(low["stream_tok_s"]), "ttft": h.num(low["ttft_p95_ms"]), "low_streams": low["streams"],
                "errors": sum(int(h.num(r["err"]) or 0) for r in rows)})
            m.runs[run["dir"]] = run
    for st in h.agent_setups(runs, {}):
        run = st["run"]
        engine_model = (st["rep"].get("engine_before") or {}).get("model_id", "")
        engine_inferred = False
        if not engine_model and is_a2a(st["rep"]):
            # an A2A run names the agent (agent-zero, hermes, openclaw), not the model: the model is whatever the engine served
            engine_model, engine_inferred = engine_served(run, runs)
        real, inferred = resolve_model(run, runs, st["rep"].get("model", ""), engine_model)
        m = get(real)
        st["target"] = st["rep"].get("target", "")
        st["agent"] = st["rep"].get("model", "") if is_a2a(st["rep"]) else "chat"
        st["inferred"] = inferred or engine_inferred
        st["avg_pass"] = sum(v["pass"] for v in st["styles"].values()) / len(st["styles"]) if st["styles"] else None
        st["avg_loop"] = sum(v["loop"] for v in st["styles"].values()) / len(st["styles"]) if st["styles"] else None
        m.setups.append(st)
        m.runs[run["dir"]] = run
    for run in runs:
        side = (run.get("sidecars") or [{}])[0]
        for vb in run.get("vbench", []):
            name = side.get("model") or vb.get("model") or ""
            if not name:
                name, _ = engine_served(run, runs)
            if not name:
                continue
            real, _ = resolve_model(run, runs, name, name)
            m = get(real)
            m.vbench.append({"run": run, "dir": run["dir"], "when": run["when"], "epoch": run["epoch"], "label": run["label"],
                             "rows": {r["name"]: r for r in vb.get("results", []) if "name" in r}, "thinking": vb.get("thinking_requested", ""),
                             "sidecar": side})
            m.runs[run["dir"]] = run
    for run in runs:
        for ld in run.get("ladder", []):
            name = ld.get("model") or engine_served(run, runs)[0]
            if not name:
                continue
            real, _ = resolve_model(run, runs, name, name)
            m = get(real)
            m.ladders.append({"run": run, "dir": run["dir"], "when": run["when"], "epoch": run["epoch"], "label": run["label"], "data": ld})
            m.runs[run["dir"]] = run
    for m in models.values():
        m.ladders.sort(key=lambda v: v["epoch"])
        m.points.sort(key=lambda p: p["epoch"])
        m.setups.sort(key=lambda s: s["epoch"])
        m.vbench.sort(key=lambda v: v["epoch"])
    return models


# ---- aggregation --------------------------------------------------------------------------------

def latest_point(m):
    if not m.points:
        return None
    newest = max(p["epoch"] for p in m.points)
    return max((p for p in m.points if p["epoch"] == newest), key=lambda p: p["peak"] or 0)


def best_of(m, key, low=False):
    pts = [p for p in m.points if p[key] is not None]
    if not pts:
        return None
    return (min if low else max)(pts, key=lambda p: p[key])


def best_setup(m):
    ok = [s for s in m.setups if s["avg_pass"] is not None]
    return max(ok, key=lambda s: (s["avg_pass"], -s["avg_loop"], s["epoch"])) if ok else None


def latest_setup(m):
    ok = [s for s in m.setups if s["avg_pass"] is not None]
    return ok[-1] if ok else None


# ---- fragments ----------------------------------------------------------------------------------

def fmt(v, digits=1):
    if v is None:
        return "n/a"
    s = f"{v:.{digits}f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def run_link(h, p_or_run, text=None):
    d = p_or_run["dir"]
    label = text if text is not None else (p_or_run.get("label") or d)
    return f'<a href="#/r/{esc(d)}">{esc(label)}</a>'


def vs_best(cur, best, higher_is_better=True):
    """A chip saying whether the latest value is the best one, or how far below it."""
    if cur is None or best is None or best == 0:
        return ""
    ratio = cur / best if higher_is_better else best / cur
    if ratio >= 0.97:
        return '<span class="chip good" title="The latest run is also the best">best</span>'
    return f'<span class="chip warn" title="Latest compared with the best ever measured">{(ratio - 1) * 100:.0f}%</span>'


def paths_chips(h, m):
    return '<div class="paths">' + "".join(h.chip(t, "neu", "Where it was measured: through the gateway or straight at an engine")
                                           for t in m.targets) + "</div>"


def latest_by_agent(m):
    """The newest setup of each agent for a model (setups are sorted oldest first, so the last one wins)."""
    by = {}
    for s in m.setups:
        if s["avg_pass"] is not None:
            by[s.get("agent") or "chat"] = s
    return by


def best_by_agent(m):
    """The best setup of each agent for a model: highest pass rate, then lowest loop rate, then the newest."""
    by = {}
    for s in m.setups:
        if s["avg_pass"] is None:
            continue
        a = s.get("agent") or "chat"
        if a not in by or (s["avg_pass"], -s["avg_loop"], s["epoch"]) > (by[a]["avg_pass"], -by[a]["avg_loop"], by[a]["epoch"]):
            by[a] = s
    return by


def agent_cells(h, m, best=False, cls=""):
    """The agent column of the leaderboard: Agent Zero, Hermes and OpenClaw each on their own line (pass rates of different agents are not comparable averaged).
    The date of the run is the tooltip of the line."""
    by = (best_by_agent if best else latest_by_agent)(m)
    if not by:
        return f'<td class="{cls} mut">no agent runs</td>'.replace('class=" ', 'class="')
    lines = "".join(f'<div class="ag{"" if a in AGENT_LABEL else " scripted"}" title="{esc(st["when"][:10])} · {esc(st["label"])}{"" if a in AGENT_LABEL else " · scripted episodes against the model alone, no agent"}"><span class="agname">{esc(AGENT_LABEL.get(a, SCRIPTED_LABEL))}</span> '
                    f'{h.pass_chip(st["avg_pass"])} {h.loop_chip(st["avg_loop"])} {lad.empty_note(h, st)}</div>' for a, st in sorted(by.items()))
    return f'<td class="{cls}">{lines}</td>'


def agent_cell(h, st, cls=""):
    if not st:
        return f'<td class="{cls} mut">no agent runs</td>'.replace('class=" ', 'class="')
    return (f'<td class="{cls}">{h.pass_chip(st["avg_pass"])} {h.loop_chip(st["avg_loop"])}'
            f'<span class="sm">{esc(st["when"][:10])}</span></td>')


def fmt_ms(v):
    """Milliseconds as ms below a second, seconds above (31702 ms reads as 31.7 s)."""
    if v is None:
        return "n/a"
    return f"{v / 1000:.1f} s" if v >= 1000 else f"{v:.0f} ms"


def metric_cell(cur, best, when, same_run, digits=0, low=False, text=None):
    """One leaderboard number: the latest value, and under it the date, or the value of the best run when that is another run.
    The best numbers all come from one run (the one with the best peak), never a mix of each metric's best."""
    if cur is None:
        return '<td class="mut">n/a</td>'
    shown = text(cur) if text else fmt(cur, digits)
    if same_run or best is None:
        return f'<td class="num"><b>{shown}</b><span class="sm">{esc(when[:10])}</span></td>'
    worse = cur > best if low else cur < best
    return (f'<td class="num"><b>{shown}</b><span class="sm{" warnsm" if worse else ""}" title="Value of the best run, which is an older run">'
            f'best run {esc(text(best) if text else fmt(best, digits))}</span></td>')


def pick_cell(m):
    return f'<td class="pickcol"><input class="sel" type="checkbox" value="{esc(m.key)}" aria-label="Select {esc(m.title)} for comparison"></td>'


def model_cell(h, m):
    link = f'<a class="mname" href="#/m/{esc(m.key)}">{esc(m.title)}</a>'
    org = f'<span class="org">{esc(m.org)}</span>' if m.org else ""
    return f'<td class="l"><div class="mhead">{link}{org}</div><div class="meta">{len(m.runs)} run{"s" if len(m.runs) != 1 else ""}</div></td>'


def speed_table(h, models):
    rows = []
    for m in models:
        lp = latest_point(m)
        cells = [pick_cell(m), model_cell(h, m)]
        if lp:
            bp = best_of(m, "peak") or lp
            same = (bp["dir"], bp["target"]) == (lp["dir"], lp["target"])
            cells += [metric_cell(lp["single"], bp["single"], lp["when"], same, 1), metric_cell(lp["peak"], bp["peak"], lp["when"], same),
                      metric_cell(lp["ttft"], bp["ttft"], lp["when"], same, low=True, text=fmt_ms)]
        else:
            cells += ['<td class="mut" colspan="3">no GuideLLM sweep</td>']
        vb = m.vbench[-1] if m.vbench else None
        for size in ("16k", "120k"):
            v = vbench_decode(vb, size) if vb else None
            cells.append(f'<td class="num"><b>{fmt(v)}</b><span class="sm">{esc(vb["when"][:10])}</span></td>' if v is not None else '<td class="mut">n/a</td>')
        rows.append(f'<tr class="link filterable" data-href="#/m/{esc(m.key)}">{"".join(cells)}</tr>')
    return ('<div class="tbl lb"><table><thead><tr class="grp"><th></th><th class="l"></th><th colspan="3">GuideLLM sweep</th><th colspan="2" class="gs">Speed suite, decode tok/s</th></tr>'
            '<tr><th class="pickcol"></th><th class="l">Model</th><th title="Output tokens per second for one request at a time">1 stream tok/s</th>'
            '<th title="Highest total output tokens per second at any concurrency">Peak tok/s</th><th title="Time to first token, 95th percentile, one request at a time">First token</th>'
            '<th class="gs" title="One request, 16k prompt, warm prefix">16k prompt</th><th title="One request, 120k prompt, warm prefix">120k prompt</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def agents_table(h, models):
    cols = [(k, v) for k, v in HEAT_AGENTS] + [("chat", SCRIPTED_LABEL)]
    rows = []
    for m in models:
        by = latest_by_agent(m)
        cells = [pick_cell(m), model_cell(h, m)]
        for key, _label in cols:
            st = by.get(key)
            cells.append(agent_cell(h, st) if st else '<td class="mut">n/a</td>')
        disc = discovery_fraction(m)
        cells.append(f'<td class="num"><b>{disc[1]} of {disc[2]}</b></td>' if disc else '<td class="mut">n/a</td>')
        rows.append(f'<tr class="link filterable" data-href="#/m/{esc(m.key)}">{"".join(cells)}</tr>')
    heads = "".join(f'<th title="Newest pass and loop rate{"" if k != "chat" else "; scripted episodes against the model alone, no agent in between"}">{esc(v)}</th>' for k, v in cols)
    return ('<div class="tbl lb"><table><thead><tr><th class="pickcol"></th><th class="l">Model</th>' + heads +
            '<th title="Tool discovery tasks passed, newest run">Discovery</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>'
            '<p class="note">Each cell is pass and loop rate of that agent from its newest run. A gap means the agent was not run on that model.</p>')


def leaderboard(h, models):
    rows = []
    for m in models:
        lp = latest_point(m)
        link = f'<a class="mname" href="#/m/{esc(m.key)}">{esc(m.title)}</a>'
        org = f'<span class="org">{esc(m.org)}</span>' if m.org else ""
        targets = "".join(h.chip(t, "neu", "Where it was measured") for t in m.targets)
        meta = f'<div class="meta">{len(m.runs)} run{"s" if len(m.runs) != 1 else ""}</div>'
        cells = [f'<td class="l"><div class="mhead">{link}{org}</div>{meta}<div class="paths">{targets}</div></td>']
        if lp:
            bp = best_of(m, "peak") or lp
            same = (bp["dir"], bp["target"]) == (lp["dir"], lp["target"])
            cells += [metric_cell(lp["peak"], bp["peak"], lp["when"], same),
                      metric_cell(lp["single"], bp["single"], lp["when"], same, 1),
                      metric_cell(lp["ttft"], bp["ttft"], lp["when"], same, low=True, text=fmt_ms)]
        else:
            cells += ['<td class="mut nospeed" colspan="3">no speed results</td>']
        cells.append(agent_cells(h, m))
        rows.append(f'<tr class="link filterable" data-href="#/m/{esc(m.key)}">{"".join(cells)}</tr>')
    return ('<div class="tbl lb"><table><thead><tr><th class="l">Model</th><th title="Highest total output tokens per second at any concurrency, newest run">Peak tok/s</th>'
            '<th title="Output tokens per second for one request at a time">1 stream tok/s</th><th title="Time to first token, 95th percentile, one request at a time">TTFT</th>'
            '<th class="l" title="Newest pass and loop rate of each agent; hover a line for its run and the best one">Agents · pass / loop</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def kpi_strip(h, models):
    """Three headline cards over all models: fastest peak, fastest single stream, best agent pass rate."""
    pts = [(m, latest_point(m)) for m in models if latest_point(m)]
    cards = []
    if pts:
        m, p = max(pts, key=lambda t: t[1]["peak"] or 0)
        cards.append(("Highest throughput", f'{fmt(p["peak"], 0)} <small>tok/s</small>', f'{esc(m.title)} · {esc(p["when"][:10])}'))
        m, p = max(pts, key=lambda t: t[1]["single"] or 0)
        cards.append(("Fastest single stream", f'{fmt(p["single"])} <small>tok/s</small>', f'{esc(m.title)} · {esc(p["when"][:10])}'))
    bests = [(m, a, st) for m in models for a, st in latest_by_agent(m).items() if a != "chat"]
    if bests:
        m, a, st = max(bests, key=lambda t: (t[2]["avg_pass"], -t[2]["avg_loop"]))
        cards.append(("Best agent pass rate", f'{st["avg_pass"]:.0f}% <small>pass</small>', f'{esc(AGENT_LABEL.get(a, a))} on {esc(m.title)} · {esc(st["when"][:10])}'))
    return '<div class="kpis">' + "".join(f'<div class="kpi"><div class="k">{esc(k)}</div><div class="v">{v}</div><div class="s">{sub}</div></div>' for k, v, sub in cards) + "</div>"


# ---- comparison helpers (Compare tab, scaling charts, setup diff) ------------------------------------

CTX_SIZES = ["1k", "16k", "80k", "120k"]
EPISODES = [("control_ok", "control"), ("empty_search", "empty search"), ("blocked", "blocked")]
HEAT_AGENTS = [("agent-zero", "Agent Zero"), ("hermes", "Hermes"), ("openclaw", "OpenClaw")]


def vbench_decode(vb, size, conc=False):
    """Decode tok/s of one speed-suite run at a prompt size: the mean of the warm rows, else the cold row (None if not measured).
    conc=True gives the aggregate tok/s of the 8-request rows."""
    prefix = ("conc8-" if conc else "single-") + size
    rows = [r for n, r in vb["rows"].items() if n.startswith(prefix + "-warm")] or [r for n, r in vb["rows"].items() if n == prefix + "-cold"]
    key = "agg_decode_tps" if conc else "mean_decode_tps"
    vals = [r[key] for r in rows if r.get(key) is not None]
    return sum(vals) / len(vals) if vals else None


def model_speed(m):
    """(single-stream tok/s, where it comes from) for the newest measurement: a GuideLLM run, else the speed suite at 16k (1k if that is missing)."""
    lp = latest_point(m)
    gl = (lp["single"], "GuideLLM " + lp["when"][:10], lp["epoch"]) if lp and lp["single"] is not None else None
    sp = None
    if m.vbench:
        vb = m.vbench[-1]
        v = vbench_decode(vb, "16k") or vbench_decode(vb, "1k")
        if v is not None:
            sp = (v, "speed suite " + vb["when"][:10], vb["epoch"])
    best = max((x for x in (gl, sp) if x), key=lambda x: x[2], default=None)
    return (best[0], best[1]) if best else (None, "")


def entity_speed(e):
    """Single-stream speed of a model recipe variant: its own speed runs, else the model's (the effort default does not change decode speed)."""
    x, src = model_speed(lad.sub_model(e["model"], e["variant"], e["tags"]))
    if x is None and e["variant"]:
        x, src = model_speed(e["model"])
        src += ", of the standard recipe"
    return x, src


def agent_mean(m):
    """(mean pass rate over the newest setup of each agent, label of what it covers); A2A agents first, the scripted test if there are none."""
    by = latest_by_agent(m)
    a2a = [st["avg_pass"] for a, st in by.items() if a != "chat"]
    if a2a:
        return sum(a2a) / len(a2a), f'{len(a2a)} agent{"s" if len(a2a) != 1 else ""}'
    if "chat" in by:
        return by["chat"]["avg_pass"], SCRIPTED_LABEL.lower()
    return None, ""


def episode_rates(st):
    """Pass percent per episode of one agent setup (A2A style), {display name: percent}."""
    out = {}
    for key, name in EPISODES:
        rs = [r for r in st["rep"].get("runs", []) if r.get("episode") == key and r.get("protocol") == "a2a" and not r.get("api_error")]
        if rs:
            out[name] = 100 * sum(1 for r in rs if r.get("passed")) / len(rs)
    return out


def discovery_fraction(m):
    """('frac', passed, tasks) of the newest discovery run of a model, or None."""
    best = None
    for run in m.runs.values():
        for d in run.get("discovery", []):
            tasks = d.get("tasks") or []
            if tasks and (best is None or run["epoch"] > best[0]):
                best = (run["epoch"], ("frac", sum(1 for t in tasks if t.get("ok")), len(tasks)))
    return best[1] if best else None


def compare_points(models):
    pts = []
    for i, m in enumerate(models):
        x, src = model_speed(m)
        if x is None:
            continue
        y, covers = agent_mean(m)
        pts.append({"label": m.title, "x": x, "y": y, "color": i,
                    "note": f"{m.title}: {x:.1f} tok/s ({src})" + (f"; agent pass {y:.0f}% ({covers})" if y is not None else "; no agent runs")})
    return pts


def heat_rows(models):
    groups = [(label, [e for _, e in EPISODES]) for _, label in HEAT_AGENTS] + [("Discovery", ["tasks"])]
    rows = []
    for m in models:
        vals = {}
        by = latest_by_agent(m)
        for key, label in HEAT_AGENTS:
            if key in by:
                for c, v in episode_rates(by[key]).items():
                    vals[(label, c)] = v
        frac = discovery_fraction(m)
        if frac:
            vals[("Discovery", "tasks")] = frac
        if vals:
            rows.append((m.title, vals))
    return groups, rows


def vbench_ttft(vb, size):
    """Cold time to first token (seconds) of the single-stream row of one prompt size, or None."""
    r = vb["rows"].get("single-%s-cold" % size)
    return r.get("mean_ttft") if r else None


def compare_matrix(models):
    """Everything the Compare table can show, one row per measure and one cell per model: {"models": [...], "rows": [{g, l, b, h, c: {key: [number, text, note]}}]}.
    b is 'high' or 'low' (which direction is better, used to mark the best cell) or None for plain facts."""
    rows = []

    def add(group, label, better, getter, hint=""):
        cells = {}
        for m in models:
            got = getter(m)
            if got is not None and got[0] is not None:
                cells[m.key] = list(got)
        if cells:
            rows.append({"g": group, "l": label, "b": better, "h": hint, "c": cells})

    def gl(field, text, low=False):
        def get(m):
            lp = latest_point(m)
            return (lp[field], text(lp[field]), lp["when"][:10]) if lp and lp[field] is not None else None
        return get

    add("GuideLLM sweep (synthetic load, newest run)", "1 stream, tok/s per request", "high", gl("single", fmt), "Decode speed of one request at a time")
    add("GuideLLM sweep (synthetic load, newest run)", "Peak total tok/s", "high", gl("peak", lambda v: fmt(v, 0)), "Highest total output tokens per second at any concurrency")
    add("GuideLLM sweep (synthetic load, newest run)", "Time to first token p95", "low", gl("ttft", fmt_ms), "One request at a time")

    def vb_decode(size, conc=False):
        def get(m):
            if not m.vbench:
                return None
            vb = m.vbench[-1]
            v = vbench_decode(vb, size, conc)
            return (v, fmt(v), vb["when"][:10]) if v is not None else None
        return get

    def vb_ttft(size):
        def get(m):
            if not m.vbench:
                return None
            vb = m.vbench[-1]
            v = vbench_ttft(vb, size)
            return (v, f"{v:.1f} s", vb["when"][:10]) if v is not None else None
        return get
    for size in CTX_SIZES:
        add("Speed suite (real prompts of one size, newest run)", f"Decode tok/s, {size} prompt", "high", vb_decode(size), "One request, warm prefix")
    add("Speed suite (real prompts of one size, newest run)", "8 requests at once, total tok/s, 16k prompt", "high", vb_decode("16k", True))
    for size in CTX_SIZES:
        add("Speed suite (real prompts of one size, newest run)", f"First token, cold, {size} prompt", "low", vb_ttft(size), "Nothing cached: the prompt is processed in full")

    for key, label in HEAT_AGENTS + [("chat", SCRIPTED_LABEL)]:
        def agent(field, key=key):
            def get(m):
                st = latest_by_agent(m).get(key)
                if not st or st[field] is None:
                    return None
                return (st[field], f"{st[field]:.0f}%", st["when"][:10])
            return get
        add("Agents (newest run of each)", f"{label}: pass rate", "high", agent("avg_pass"))
        add("Agents (newest run of each)", f"{label}: loop rate", "low", agent("avg_loop"))

    def disc(m):
        frac = discovery_fraction(m)
        return (100 * frac[1] / frac[2], f"{frac[1]} of {frac[2]}", "") if frac else None
    add("Tool discovery", "Tasks passed", "high", disc)
    return {"models": [{"key": m.key, "title": m.title} for m in models], "rows": rows}


def parse_flags(flags):
    """The engine command line of a sidecar ('flags' as a JSON list or a list) -> {flag: value}."""
    if isinstance(flags, str):
        try:
            flags = json.loads(flags)
        except ValueError:
            return {}
    out, i = {}, 0
    flags = [str(f) for f in (flags or [])]
    while i < len(flags):
        if flags[i].startswith("--"):
            vals, i = [], i + 1
            while i < len(flags) and not flags[i].startswith("--"):
                vals.append(flags[i]); i += 1
            out[flags[i - len(vals) - 1]] = " ".join(vals)
        else:
            i += 1
    return out


def run_facts(run):
    """What a run was set up with, as (field, value, source) rows: the run's metadata and its optional sidecar file (*.meta.json)."""
    meta = run["meta"]
    eng = (meta.get("settings") or {}).get("engine") or {}
    side = (run.get("sidecars") or [{}])[0]
    flags = parse_flags(side.get("flags"))
    facts = []

    def add(field, value, source):
        if value not in (None, "", [], {}):
            facts.append((field, str(value), source))
    add("Model", side.get("model") or eng.get("served_name") or eng.get("served_model"), "sidecar" if side.get("model") else "settings capture")
    sha = side.get("weights_sha256_main")
    add("Weights sha256", f"{sha[:12]}…{sha[-4:]}" if sha else None, "sidecar")
    add("Image", side.get("image") or meta.get("image"), "sidecar" if side.get("image") else "run metadata")
    add("vLLM", side.get("vllm") or eng.get("version"), "sidecar" if side.get("vllm") else "settings capture")
    add("Tool parser", flags.get("--tool-call-parser"), "flags")
    add("Reasoning parser", flags.get("--reasoning-parser"), "flags")
    spec = flags.get("--speculative-config")
    if spec:
        try:
            sc = json.loads(spec)
            spec = f'{sc.get("method", "?")}, {sc.get("num_speculative_tokens", "?")} tokens'
        except ValueError:
            pass
        add("Speculative decoding", spec, "flags")
    elif "speculative_decoding" in eng:
        add("Speculative decoding", "on" if eng["speculative_decoding"] else "off", "settings capture")
    thinking = side.get("reasoning") or next((str(rep.get("params", {}).get("thinking")) for rep in run.get("agents", []) if rep.get("params", {}).get("thinking")), "")
    add("Thinking", thinking, "sidecar" if side.get("reasoning") else "agent run")
    kv = side.get("kv_cache_tokens")
    add("KV cache", f"{kv:,} tokens" if isinstance(kv, int) else None, "sidecar")
    add("GPU memory share", side.get("gpu_memory_utilization") or flags.get("--gpu-memory-utilization"), "sidecar" if side.get("gpu_memory_utilization") else "flags")
    add("Max context", eng.get("max_model_len") or flags.get("--max-model-len"), "settings capture" if eng.get("max_model_len") else "flags")
    add("Max sequences", flags.get("--max-num-seqs"), "flags")
    add("Served names", flags.get("--served-model-name"), "flags")
    add("Bench tool", side.get("bench_tool"), "sidecar")
    return facts


def run_model_title(run):
    """The model a run was made with, as the run itself recorded it (sidecar, else the engine settings); '' if it did not."""
    name = next((v for f, v, _ in run_facts(run) if f == "Model"), "")
    return name.rsplit("/", 1)[-1]


def comparable_runs(runs, models):
    """Runs that have enough recorded setup to diff, newest first: [(run, model title)]."""
    out = [(r, run_model_title(r)) for r in runs if len(run_facts(r)) >= 3]
    return sorted(out, key=lambda t: t[0]["epoch"], reverse=True)


def relevant_first(models, focus):
    """The other models, those that also have agent results first (they are the ones worth comparing with), then by name."""
    return sorted((x for x in models if x is not focus), key=lambda x: (agent_mean(x)[0] is None, x.title.lower()))


def concurrency_series(models, focus):
    """Line series for the concurrency chart: the focus model first, then up to three others with data. GuideLLM rows give every concurrency;
    a speed-suite run only the single stream and the 8-request aggregate, drawn dashed."""
    series, cats = [], set()
    for m in [focus] + relevant_first(models, focus):
        if len(series) >= 4:
            break
        lp = latest_point(m)
        if lp:
            vals = {}
            for r in lp["rows"]:
                s, t = h_num(r["streams"]), h_num(r["total_out_tok_s"])
                if s is not None and t is not None:
                    vals[int(s)] = t
            if vals:
                series.append({"name": m.title + " (GuideLLM)", "values_by": vals, "dashed": False})
                cats |= set(vals)
                continue
        if m.vbench:
            vb = m.vbench[-1]
            one, eight = vbench_decode(vb, "16k"), vbench_decode(vb, "16k", conc=True)
            if one is not None and eight is not None:
                series.append({"name": m.title + " (speed suite, 1 and 8 only)", "values_by": {1: one, 8: eight}, "dashed": True})
                cats |= {1, 8}
    xs = sorted(cats)
    for i, sr in enumerate(series):
        sr["color"] = i
        sr["values"] = [sr["values_by"].get(c) for c in xs]
    return series, [str(c) for c in xs]


def context_series(models, focus):
    """Bar series for the context chart: decode tok/s by prompt size from the newest speed-suite run of each model, the focus model first."""
    series = []
    for m in [focus] + relevant_first(models, focus):
        if len(series) >= 4:
            break
        if m.vbench:
            vb = m.vbench[-1]
            vals = [vbench_decode(vb, c) for c in CTX_SIZES]
            if any(v is not None for v in vals):
                series.append({"name": m.title, "values": vals, "color": len(series)})
    cats = [c for i, c in enumerate(CTX_SIZES) if any(sr["values"][i] is not None for sr in series)]
    for sr in series:
        sr["values"] = [sr["values"][CTX_SIZES.index(c)] for c in cats]
    return series, cats


def h_num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def scaling_section(models, m):
    cards = []
    sc, xc = concurrency_series(models, m)
    if sc and sc[0]["name"].startswith(m.title):
        cards.append(charts.chart_card("Throughput by concurrency", "Total output tokens per second at several simultaneous requests.",
                                       charts.lines_svg(sc, xc, "Concurrent requests", "Total tok/s"),
                                       charts.legend([(s["name"], s["color"], "dash" if s["dashed"] else "solid") for s in sc]),
                                       note="Dashed lines have only the points the speed suite measured."))
    sx, cx = context_series(models, m)
    if sx and sx[0]["name"] == m.title:
        cards.append(charts.chart_card("Decode speed by context length", "One request, tokens per second after the first token, warm prefix.",
                                       charts.bars_svg(cx, sx, "Decode tok/s", "Prompt length"), charts.legend([(s["name"], s["color"], "solid") for s in sx])))
    if not cards:
        return ""
    return '<h2>Scaling</h2><div class="twocol">' + "".join(cards) + "</div>"


def diff_widget(runs, models):
    """Two pickers and the setup diff of the chosen runs. The default pair is the newest run against the newest run of another model;
    the facts of every comparable run are embedded so the page can diff any two without a server."""
    comp = comparable_runs(runs, models)
    if len(comp) < 2:
        return ""
    a_run, a_model = comp[0]
    # the default partner: the best documented run of another model (most recorded settings, then the newest)
    others = [(r, t) for r, t in comp[1:] if t and t != a_model] or comp[1:]
    b_run, b_model = max(others, key=lambda rt: (len(run_facts(rt[0])), rt[0]["epoch"]))
    label = lambda r, t: f'{r["when"][:10]} · {r["label"] or r["dir"]}' + (f" ({t})" if t else "")
    data = {r["dir"]: {"title": f'{t or r["label"] or r["dir"]} · {r["when"][:10]}', "facts": [list(f) for f in run_facts(r)]} for r, t in comp}
    opts = lambda sel: "".join(f'<option value="{esc(r["dir"])}"{" selected" if r["dir"] == sel else ""}>{esc(label(r, t))}</option>' for r, t in comp)
    rows = charts.diff_rows(run_facts(a_run), run_facts(b_run))
    blob = json.dumps(data).replace("</", "<\\/")
    return ('<h2>Compare two runs</h2><p class="lead" style="text-align:center;margin-left:auto;margin-right:auto">What differed between two runs: the model, the engine, the flags '
            'and the thinking mode. Rows that differ are highlighted.</p>'
            f'<div class="pick"><select id="cmp-a" aria-label="Run A">{opts(a_run["dir"])}</select><span class="mut">against</span>'
            f'<select id="cmp-b" aria-label="Run B">{opts(b_run["dir"])}</select></div>'
            f'<div id="cmp-out">{charts.diff_table(rows, data[a_run["dir"]]["title"], data[b_run["dir"]]["title"])}</div>'
            f'<script type="application/json" id="cmp-data">{blob}</script>')


def view_compare(h, models, runs):
    pts = compare_points(models)
    matrix = compare_matrix(models)
    count = {m["key"]: sum(1 for r in matrix["rows"] if m["key"] in r["c"]) for m in matrix["models"]}
    matrix["chosen"] = sorted((k for k in count if count[k]), key=lambda k: -count[k])[:4]   # the best documented models are the ones worth comparing first
    blob = json.dumps(matrix).replace("</", "<\\/")
    out = ['<section class="view" id="v-compare">', "<h2>Compare models</h2>",
           '<p class="lead">Pick the models to put side by side. Every measure we have is one row; the best value in a row is green. '
           'A blank means that model was not measured that way, which is different from a bad result.</p>',
           '<div class="cmpx-pick" id="cmpx-pick" aria-label="Models to compare"></div><div id="cmpx-out"></div>',
           f'<script type="application/json" id="cmpx-data">{blob}</script>', '<div style="height:18px"></div>', "<h2>Overview charts</h2>"]
    if pts:
        out.append(lad.compare_chart_block(h, lad.entities(models), entity_speed))
    groups, rows = heat_rows(models)
    if rows:
        out.append('<div style="height:12px"></div>' + charts.chart_card("Where each model passes and fails", "Pass rate per agent and episode (newest run of each); "
                   "discovery shows tasks passed of all.", charts.heatmap_html(groups, rows)))
    if not pts and not rows:
        out.append('<div class="empty">Nothing to compare yet: no speed or agent results.</div>')
    out.append(diff_widget(runs, models))
    out.append("</section>")
    return "".join(out)


def point_rows(h, pts, with_model=False):
    rows = []
    for p in reversed(pts):
        rows.append([run_link(h, p, p["when"]), esc(p["label"]), esc(p["target"]) + (f' <span class="mut">{esc(p["alias"])}</span>' if p["target"] == "gateway" else "") + (' <span class="mut" title="Model resolved from the newest alias map; this run has no alias map">inferred</span>' if p["inferred"] else ""),
                     fmt(p["peak"], 0), fmt(p["single"]), fmt(p["ttft"], 0), esc(str(p["peak_streams"])), p["errors"] or ""])
    return rows


SPEED_HEAD = ["Run", "Label", "Path", "Peak tok/s", "1 stream tok/s", "TTFT p95 ms", "Streams at peak", "Errors"]


def scaling_rows(h, p):
    return [[r["streams"], r["ok"], r["err"], r["ttft_p50_ms"], r["ttft_p95_ms"], r["itl_p50_ms"], r["latency_p50_s"],
             r["stream_tok_s"], r["total_out_tok_s"]] for r in p["rows"]]


SCALING_HEAD = ["Streams", "OK", "Err", "TTFT p50 ms", "TTFT p95 ms", "ITL p50 ms", "Latency p50 s", "tok/s per stream", "tok/s total"]


def setup_rows(h, setups):
    rows = []
    for s in reversed(setups):
        n, j, a = s["styles"].get("native"), s["styles"].get("json"), s["styles"].get("a2a")
        warn = h.chip(f'{s["api_errors"]} API errors', "warn", "Failed runs are left out of the rates") if s["api_errors"] else ""
        rows.append([f'{run_link(h, s["run"], s["label"])} {warn}<div class="mut">{esc(s["when"])}</div>',
                     f'{h.chip("thinking " + str(s["thinking"]), "neu")} {h.chip("guard " + str(s["guard"]), "neu")} '
                     f'{h.chip(AGENT_LABEL.get(s.get("agent"), SCRIPTED_LABEL), "neu", "Which agent ran the episodes; Scripted test = the bench's own episodes against the model alone")} <span class="mut">{esc(s["target"])}</span>',
                     h.pass_chip(n and n["pass"]), h.loop_chip(n and n["loop"]),
                     h.pass_chip(j and j["pass"]), h.loop_chip(j and j["loop"]),
                     h.pass_chip(a and a["pass"]), h.loop_chip(a and a["loop"]), f'{s["minutes"]:.0f}'])
    return rows


SETUP_HEAD = ["Setup", "Settings", "Native pass", "Native loop", "JSON pass", "JSON loop", "A2A pass", "A2A loop", "Min"]


def episode_details(h, st):
    by = {}
    for r in st["rep"].get("runs", []):
        by.setdefault((r["episode"], r["protocol"]), []).append(r)
    body = []
    for (episode, proto), rs in sorted(by.items()):
        valid = [r for r in rs if not r.get("api_error")]
        n = len(valid) or 1
        chips = "".join(h.chip(f'#{r["repeat"]}', "warn" if lad.is_empty_run(st["run"], st["stem"], r) else h.OUTCOME_KIND.get(r["outcome"], "neu"),
                               ("no reply text (agent completed empty), " if lad.is_empty_run(st["run"], st["stem"], r) else "") + f'{r["outcome"]}, ' + ("no trace" if r.get("no_trace") else f'{r["steps"]} steps') + f', {r["completion_tokens"]} out tokens',
                               f'#/t/{st["run"]["dir"]}/transcripts/{st["stem"]}/{proto}-{episode}-{r["repeat"]}.json')
                        for r in sorted(rs, key=lambda r: r["repeat"]))
        body.append([esc(episode), esc(proto),
                     h.pass_chip(100 * sum(1 for r in valid if r["passed"]) / n if valid else None),
                     h.loop_chip(100 * sum(1 for r in valid if r["looped"]) / n if valid else None),
                     ("no trace" if valid and all(r.get("no_trace") for r in valid) else f'{sum(r["steps"] for r in valid if not r.get("no_trace")) / (sum(1 for r in valid if not r.get("no_trace")) or 1):.1f}') if valid else "",
                     f'{sum(r["completion_tokens"] for r in valid) / n:.0f}' if valid else "",
                     "n/a" if lad.bad_args_mean(valid) is None else f'{lad.bad_args_mean(valid):.1f}',
                     f'<span class="reps">{chips}</span>'])
    return (f'<details><summary>{esc(str(st["model"]))} <span class="mut">· {esc(st["target"])} · thinking {esc(str(st["thinking"]))}'
            f' · guard {esc(str(st["guard"]))}</span></summary>'
            + h.tbl(["Episode", "Style", "Pass", "Loop", "Steps", "Out tok/run", "Bad args/run", "Repeats (open a transcript)"], body, left=(0, 1, 7))
            + "</details>")


def crumbs(*parts):
    out = []
    for text, href in parts:
        out.append(f'<a href="{esc(href)}">{esc(text)}</a>' if href else f"<span>{esc(text)}</span>")
    return '<nav class="crumbs" aria-label="Breadcrumb">' + '<span class="sep">›</span>'.join(out) + "</nav>"


# ---- views --------------------------------------------------------------------------------------

def view_home(h, models, runs):
    ordered = sorted(models, key=lambda m: max([p["epoch"] for p in m.points] + [s["epoch"] for s in m.setups] + [0]), reverse=True)
    return ('<section class="view" id="v-home"><p class="lead">Every model that was benchmarked, newest result of each. Tick two or more to compare them, '
            'or open a model for its runs and details. How the numbers are worked out is under <a href="#/help">How to read this</a>.</p>'
            + kpi_strip(h, ordered) +
            '<div class="ovbar"><div class="seg" data-seg role="group" aria-label="What to show">'
            '<button type="button" aria-pressed="true" data-pane="speed">Speed</button><button type="button" aria-pressed="false" data-pane="agents">Agents</button></div>'
            '<input id="filter" type="search" placeholder="Filter models" aria-label="Filter models"></div>'
            '<div class="cmpgo"><button type="button" id="cmpgo" disabled>Select two or more models to compare</button></div>'
            '<div class="ovpane on" data-pane="speed">' + speed_table(h, ordered) + '</div>'
            '<div class="ovpane" data-pane="agents">' + agents_table(h, ordered) + "</div></section>")


def stat_block(h, title, items):
    """items: (value, label, point, extra) per number; each number links to the run it came from."""
    cells = "".join(f'<div><b>{v}</b><span>{esc(label)} {extra}</span>'
                    f'<span class="src">{run_link(h, p, p["when"][:10])} · {esc(p["target"])}</span></div>'
                    for v, label, p, extra in items)
    return f'<div class="card"><h3>{esc(title)}</h3><div class="nums">{cells}</div></div>'


VB_HEAD = ["Run", "Thinking", "1k", "16k", "80k", "120k", "8 streams · 16k"]


def vbench_rows(h, m):
    cell = lambda v: fmt(v) if v is not None else "n/a"
    return [[f'{run_link(h, v["run"], v["label"] or v["dir"])}<div class="mut">{esc(v["when"])}</div>', esc(v["thinking"] or "n/a")]
            + [cell(vbench_decode(v, c)) for c in CTX_SIZES] + [cell(vbench_decode(v, "16k", conc=True))] for v in reversed(m.vbench)]


def view_model(h, m, models=()):
    lp, bp = latest_point(m), best_of(m, "peak")
    out = [f'<section class="view" id="v-m-{esc(m.key)}">', crumbs(("Models", "#/"), (m.title, None)),
           f"<h2>{esc(m.title)}</h2>", f'<p class="mut">{esc(m.org)}</p>' if m.org else "", paths_chips(h, m), f'<p>{lad.model_stack_chip(h, m)}</p>',
           f'<p><a class="chip acc" href="#/compare?m={esc(m.key)}">Compare with other models</a></p>']
    panes = ["speed"]
    if m.vbench or scaling_section(list(models) or [m], m):
        panes.append("scaling")
    if m.setups:
        panes.append("agents")
    panes.append("runs")
    names = {"speed": "Speed", "scaling": "Scaling and speed suite", "agents": "Agents", "runs": "Runs"}
    first = "speed" if lp else next((p for p in ("scaling", "agents") if p in panes), "runs")     # open on the first tab that has something in it
    on = lambda p: "on" if p == first else ""
    out.append('<div class="mtabs" data-mtabs role="group" aria-label="Sections of this model">'
               + "".join(f'<button type="button" data-pane="{p}" aria-pressed="{"true" if p == first else "false"}">{names[p]}</button>' for p in panes) + "</div>")
    out.append(f'<div class="mpane {on("speed")}" data-pane="speed">')
    if lp:
        out.append('<div class="strip">'
                   + stat_block(h, "Latest", [(fmt(lp["peak"], 0), "peak tok/s", lp, vs_best(lp["peak"], bp["peak"])),
                                              (fmt(lp["single"]), "1 stream tok/s", lp, vs_best(lp["single"], bp["single"])),
                                              (fmt(lp["ttft"], 0), "TTFT p95 ms", lp, vs_best(lp["ttft"], bp["ttft"], False))])
                   + stat_block(h, "Best run", [(fmt(bp["peak"], 0), "peak tok/s", bp, ""),
                                                 (fmt(bp["single"]), "1 stream tok/s", bp, ""),
                                                 (fmt(bp["ttft"], 0), "TTFT p95 ms", bp, "")]) + "</div>")
        out.append("<h2>Latest result per path</h2>")
        latest_by_target = {}
        for p in m.points:
            latest_by_target[p["target"]] = p
        for i, (target, p) in enumerate(sorted(latest_by_target.items())):
            out.append(f'<details{" open" if i == 0 else ""}><summary>{esc(target)} <span class="mut">· {run_link(h, p, p["when"])} · '
                       f'{esc(p["label"])}</span></summary>' + h.tbl(SCALING_HEAD, scaling_rows(h, p), left=()) + "</details>")
        out.append("<h2>Speed history</h2>")
        out.append(h.tbl(SPEED_HEAD, point_rows(h, m.points), left=(0, 1, 2)))
    else:
        out.append('<div class="empty">No GuideLLM sweep for this model yet.</div>')
    out.append("</div>")
    if "scaling" in panes:
        out.append(f'<div class="mpane {on("scaling")}" data-pane="scaling">' + scaling_section(list(models) or [m], m))
        if m.vbench:
            out.append("<h2>Speed suite</h2><p class=\"mut\">Decode tok/s of one request by prompt size (warm prefix), and the aggregate of 8 requests.</p>")
            out.append(h.tbl(VB_HEAD, vbench_rows(h, m), left=()))
        out.append("</div>")
    if "agents" in panes:
        out.append(f'<div class="mpane {on("agents")}" data-pane="agents"><h2>Agent setups</h2>' + h.tbl(SETUP_HEAD, setup_rows(h, m.setups), left=(0, 1)) + "</div>")
    run_rows = [[esc(r["when"]), run_link(h, r)] for r in sorted(m.runs.values(), key=lambda r: r["epoch"], reverse=True)]
    out.append(f'<div class="mpane {on("runs")}" data-pane="runs"><h2>Runs that measured this model</h2>' + h.tbl(["When", "Run"], run_rows, left=(0, 1)) + "</div>")
    out.append("</section>")
    return "".join(out)


def view_run(h, run, models_of_run, setups_of_run, points_of_run):
    d = run["dir"]
    out = [f'<section class="view" id="v-r-{esc(d)}">', crumbs(("Runs", "#/runs"), (run["label"] or d, None)),
           f'<h2>{esc(run["label"] or d)} <span class="mut">· {esc(run["when"])}</span></h2>']
    kinds = (h.chip("speed", "acc") if run["rows"] else "") + " " + (h.chip("agents", "good") if run.get("agents") else "") + " " + (h.chip("ladder", "acc", "Context ladder", "#/ladder") if run.get("ladder") else "") + " " + lad.stack_chip(h, run)
    chips = " ".join(h.chip(m.title, "neu", "Open the model", f"#/m/{m.key}") for m in models_of_run)
    out.append(f'<div class="kv">{kinds} {chips}</div>')
    facts = run_facts(run)
    if len(facts) >= 3:
        out.append(f'<details><summary>Setup of this run ({len(facts)} recorded)</summary>'
                   + h.tbl(["Setting", "Value", "Source"], [[esc(f), f'<span class="wrapcell">{esc(v)}</span>', esc(src)] for f, v, src in facts], left=()) + "</details>")
    if points_of_run:
        out.append("<h2>Speed</h2>")
        for m, p in points_of_run:
            out.append(f'<details open><summary>{esc(m.title)} <span class="mut">· {esc(p["target"])} · '
                       f'peak {fmt(p["peak"], 0)} tok/s · 1 stream {fmt(p["single"])} tok/s · TTFT p95 {fmt(p["ttft"], 0)} ms</span></summary>'
                       + h.tbl(SCALING_HEAD, scaling_rows(h, p), left=()) + "</details>")
        out.append(f'<p><a class="chip acc" href="#/f/{esc(d)}/summary.md">summary.md</a></p>')
    if setups_of_run:
        out.append("<h2>Agent episodes</h2>")
        out.append(h.tbl(SETUP_HEAD, setup_rows(h, setups_of_run), left=(0, 1)))
        out.append('<p class="note">Each chip is one repeat; open it to read the transcript here. Green solved or reported the blocker, '
                   "red looped, amber ran out of steps or gave up.</p>")
        out.extend(episode_details(h, s) for s in setups_of_run)
    settings = run["meta"].get("settings")
    if settings:
        flat = h.flatten(settings)
        out.append(f'<details><summary>Settings captured with this run ({len(flat)})</summary>'
                   + h.tbl(["Setting", "Value"], [[esc(k), f'<span class="wrapcell">{esc(v)}</span>'] for k, v in sorted(flat.items())],
                           left=(0, 1)) + "</details>")
    out.append("</section>")
    return "".join(out)


def view_runs(h, runs, models):
    kind_models = {}
    for m in models:
        for dname in m.runs:
            kind_models.setdefault(dname, []).append(m)
    rows = []
    for r in reversed(runs):
        ms = " ".join(h.chip(m.title, "neu", "", f"#/m/{m.key}") for m in kind_models.get(r["dir"], []))
        rows.append([run_link(h, r, r["when"]), esc(r["label"]),
                     (h.chip("speed", "acc") if r["rows"] else "") + " " + (h.chip("agents", "good") if r.get("agents") else "") + " " + (h.chip("ladder", "acc") if r.get("ladder") else ""),
                     ms, h.chip("settings", "neu") if r["meta"].get("settings") else "", lad.stack_chip(h, r)])
    return ('<section class="view" id="v-runs">' + crumbs(("Models", "#/"), ("Runs", None)) + "<h2>All runs</h2>"
            + h.tbl(["When", "Label", "Kind", "Models", "Settings", "Stack"], rows, left=(0, 1, 2, 3)) + settings_block(h, runs) + "</section>")


def settings_block(h, runs):
    """What changed between the two newest runs, and every captured setting of the newest one (folded into the Runs view)."""
    have = [r for r in runs if r["meta"].get("settings")]
    out = ["<h2>What changed between the two newest runs</h2>"]
    if not have:
        out.append('<div class="empty">No settings captured yet.</div>')
        return "".join(out)
    changes, old, new = h.settings_changes(runs)
    if old is not None:
        out.append(f'<p class="mut">Between {run_link(h, old, old["when"])} and {run_link(h, new, new["when"])}.</p>')
        if changes:
            out.append(h.tbl(["Setting", "Before", "After"], [[esc(k), esc(a), esc(b)] for k, a, b in changes], left=(0, 1, 2)))
        else:
            out.append('<div class="empty">No setting changed between the two newest runs (counters and rates are left out).</div>')
    flat = h.flatten(have[-1]["meta"]["settings"])
    out.append(f'<details><summary>All settings captured for {esc(have[-1]["when"])} ({len(flat)})</summary>'
               + h.tbl(["Setting", "Value"], [[esc(k), f'<span class="wrapcell">{esc(v)}</span>'] for k, v in sorted(flat.items())],
                       left=(0, 1)) + "</details>")
    return "".join(out)


def view_help():
    return ('<section class="view" id="v-help">' + crumbs(("Models", "#/"), ("How to read this", None)) + """
<h2>How the numbers are aggregated</h2>
<div class="grid">
<div class="card"><h3>Model</h3><div class="s">The real model, found per run: the run's alias map first (what <code>chat</code> pointed at that day),
then the model the engine reported, then the newest alias map (marked inferred). One model can have several paths: through the gateway
and straight at an engine.</div></div>
<div class="card"><h3>Latest</h3><div class="s">The newest run that measured the model. If that run measured several paths, the one with the
highest peak throughput.</div></div>
<div class="card"><h3>Best</h3><div class="s">The single best run of the model, the one with the highest peak throughput. All three numbers
come from that one run, so they belong together; its date links to it.</div></div>
<div class="card"><h3>Peak tok/s</h3><div class="s">Highest total output tokens per second over the concurrency levels of one run.</div></div>
<div class="card"><h3>1 stream</h3><div class="s">Decode speed per request at the lowest concurrency, so one request alone.</div></div>
<div class="card"><h3>TTFT p95</h3><div class="s">95th percentile time to first token at the lowest concurrency.</div></div>
<div class="card"><h3>Agent pass and loop</h3><div class="s">Per setup, the average of the native tool-calling and JSON styles. The best setup has the highest pass,
then the lowest loop. Runs that failed on the API are left out.</div></div>
<div class="card"><h3>Overview</h3><div class="s">Speed or Agents, one row per model with its newest result. Tick two or more models and press Compare to open them side by side.</div></div>
<div class="card"><h3>Compare table</h3><div class="s">Pick any models; every measure we have is one row (GuideLLM sweep, speed suite by prompt size, agents, discovery) and the best value of a row is green.
"Not measured" means that model has no result of that kind, not a bad one. The date under a number is the run it came from. Suites are never mixed in one row, because GuideLLM and the speed suite do not measure the same thing.</div></div>
<div class="card"><h3>Compare tab charts</h3><div class="s">Speed against agent quality, one dot per model, with the efficient frontier (nothing is both faster and better than a model on it).
A hollow marker means no agent runs yet. The heatmap shows pass rates per agent and episode; discovery is tasks passed of all. Below, pick any two runs to see which settings differ.</div></div>
<div class="card"><h3>Scaling charts</h3><div class="s">On a model page: throughput by concurrency (GuideLLM rows; a speed-suite run only has the single stream and the 8-request aggregate, drawn dashed)
and decode speed by prompt length (<code>vbench*.json</code> in a run directory).</div></div>
""" + lad.ladder_help() + """<div class="card"><h3>best / -12%</h3><div class="s">Compares the latest number with the best one. Runs differ in context size, engine settings and
prompt shape, so open the run to see what it measured.</div></div>
</div>
<h2>Run it</h2><div class="grid"><div class="card"><h3>Speed sweep</h3><div class="s">Synthetic load through the gateway: tokens per second, time to first token.</div>
<pre>./run-bench.sh [label]</pre></div><div class="card"><h3>Agent episodes</h3><div class="s">Do the models loop? Run with the engine idle; 5 or more repeats for a comparison.</div>
<pre>REPEATS=5 THINKING=off GUARD=escalating \\
  ./run-agents.sh my-label</pre></div></div></section>""")


# ---- page ---------------------------------------------------------------------------------------

def render(runs, h):
    head = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='6' fill='%230969da'/%3E%3Cpath d='M7 24V15m6 9V9m6 15v-7m6 7V12' stroke='white' stroke-width='3.5' stroke-linecap='round' fill='none'/%3E%3C/svg%3E"><title>LLM benchmarks</title>
<style>{h.PAGE_CSS}{CSS_EXTRA}{charts.CHART_CSS}{lad.LADDER_CSS}</style></head><body>"""
    if not runs:
        return head + '<main class="wrap"><h1>LLM benchmarks</h1><div class="empty">No benchmark runs yet.</div></main></body></html>'
    lad.configure(runs)
    models = sorted(build_models(runs, h).values(), key=lambda m: m.title.lower())
    ents = lad.entities(models)
    bench = [r for r in runs if r["rows"]]
    n_agent = sum(1 for r in runs if r.get("agents"))
    n_ladder = sum(1 for r in runs if r.get("ladder"))
    top = (f'<header class="top"><div class="wrap"><div class="brand"><h1><a href="#/">LLM benchmarks</a></h1></div><div class="sub">'
           f'<span>{len(models)} models</span><span>{len(runs)} runs ({len(bench)} speed, {n_agent} agent, {n_ladder} ladder)</span>'
           f'<span>latest {esc(runs[-1]["when"])}{" · " + esc(runs[-1]["label"]) if runs[-1]["label"] else ""}</span></div>'
           '<nav class="tabs" aria-label="Sections"><a href="#/" data-nav="models">Models</a><a href="#/compare" data-nav="compare">Compare</a><a href="#/ladder" data-nav="ladder">Ladder</a><a href="#/coverage" data-nav="coverage">Coverage</a><a href="#/runs" data-nav="runs">Runs</a>'
           '<a href="#/help" data-nav="help">How to read this</a></nav></div></header>')
    views = [view_home(h, models, runs)]
    views.append(view_compare(h, models, runs))
    views.append(lad.view_ladder(h, ents))
    views.append(lad.view_coverage(h, ents))
    views.extend(view_model(h, m, models) for m in models)
    for run in reversed(runs):
        ms = [m for m in models if run["dir"] in m.runs]
        setups = [s for m in ms for s in m.setups if s["run"]["dir"] == run["dir"]]
        points = [(m, p) for m in ms for p in m.points if p["dir"] == run["dir"]]
        views.append(view_run(h, run, ms, setups, points))
    views.extend([view_runs(h, runs, models), view_help(), '<section class="view" id="v-dyn"></section>'])
    return head + top + '<main class="wrap">' + "".join(views) + "</main>" + JS + "</body></html>"
