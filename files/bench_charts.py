"""Charts and comparison widgets for the LLM bench page (used by bench_ui.py). Pure functions: data in, an HTML or SVG string out.

Everything is inline SVG or plain HTML with CSS variables, so the page stays one self-contained file and follows light and dark mode.
Text is centered (owner preference): axis labels, table cells, headers and legends."""
import html

CHART_CSS = """
:root{--c0:#0969da;--c1:#bc4c00;--c2:#8250df;--c3:#1a7f37;--c4:#cf222e;--c5:#57606a}
@media (prefers-color-scheme:dark){:root{--c0:#4493f8;--c1:#f0883e;--c2:#a371f7;--c3:#3fb950;--c4:#f85149;--c5:#9198a1}}
.ch{width:100%;height:auto;display:block}
.ch text{fill:var(--mut);font-size:11px;font-family:inherit}.ch .t-lbl{fill:var(--fg);font-size:12px;font-weight:600}
.ch .axis{stroke:var(--line);stroke-width:1}.ch .gl{stroke:var(--line);stroke-width:1;stroke-dasharray:2 4;opacity:.8}
.ch .front{fill:none;stroke:var(--mut);stroke-width:1.5;stroke-dasharray:5 4}.ch .ttl{fill:var(--fg);font-size:12px;font-weight:600}
.ch .mono{font-variant-numeric:tabular-nums}
.chartcard{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px;box-shadow:0 1px 2px rgba(31,35,40,.05);text-align:center}
.chartcard h3{margin:.1rem 0 .1rem;font-size:1rem}.chartcard .cap{color:var(--mut);font-size:.82rem;margin:0 0 .4rem}
.legend{display:flex;flex-wrap:wrap;justify-content:center;gap:.35rem .9rem;margin:.35rem 0 .1rem;font-size:.82rem;color:var(--fg)}
.legend span{display:inline-flex;align-items:center;gap:.35rem}.legend i{display:inline-block;width:.8rem;height:.8rem;border-radius:3px;background:currentColor}
.legend i.dash{background:none;border-top:2px dashed currentColor;height:0;border-radius:0}.legend i.hol{background:none;border:2px solid currentColor;border-radius:50%}
.note,.chartcard .note,.chartcard .cap{max-width:none;margin-left:auto;margin-right:auto}.note{color:var(--mut);font-size:.78rem;margin:.3rem 0 0}.pend{color:var(--warn)}
.twocol{display:grid;grid-template-columns:repeat(auto-fit,minmax(420px,1fr));gap:12px;margin:.6rem 0 1rem}
table.heat th,table.heat td{padding:.35rem .4rem;font-size:.8rem}table.heat th{font-size:.68rem;letter-spacing:.03em;white-space:normal}table.heat td.cell{min-width:2.6rem;font-weight:600;font-variant-numeric:tabular-nums}
table.heat th.grp{border-bottom:1px solid var(--line);color:var(--fg);letter-spacing:.04em}table.heat td.m{font-weight:650;white-space:normal;max-width:11rem;word-break:break-word;min-width:8rem}
.h4{background:color-mix(in srgb,var(--good) 30%,var(--card));color:var(--fg)}.h3{background:color-mix(in srgb,var(--good) 14%,var(--card))}
.h2{background:color-mix(in srgb,var(--warn) 22%,var(--card))}.h1{background:color-mix(in srgb,var(--bad) 18%,var(--card))}.h0{background:color-mix(in srgb,var(--bad) 34%,var(--card))}
.hx{color:var(--mut);font-weight:400}.hp{color:var(--warn);font-weight:500;font-size:.75rem}
table.diff td,table.diff th{padding:.45rem .8rem}table.diff tr.differs td{background:color-mix(in srgb,var(--warn) 12%,var(--card))}
table.diff td.f{font-weight:600;color:var(--fg)}table.diff td.v{white-space:normal;word-break:break-word;max-width:26rem}
table.diff td.src{color:var(--mut);font-size:.74rem}table.diff .tag{font-size:.7rem;font-weight:600;color:var(--warn)}
.pick{display:flex;flex-wrap:wrap;justify-content:center;gap:.6rem;align-items:center;margin:.4rem 0 .8rem}.pick select{padding:.35rem .6rem;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg);font:inherit;max-width:100%}
"""


def esc(v):
    return html.escape(str(v))


def nice_max(v):
    """A round axis maximum at or above v."""
    if v <= 0:
        return 1
    mag = 10 ** (len(str(int(v))) - 1) if v >= 1 else 1
    for step in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if v <= step * mag:
            return step * mag
    return 10 * mag


def pareto(points):
    """Points not beaten on both axes (higher x and higher y), left to right. points: dicts with x and y."""
    best = []
    for p in sorted(points, key=lambda p: (-p["x"], -p["y"])):
        if not best or p["y"] > best[-1]["y"]:
            best.append(p)
    return sorted(best, key=lambda p: p["x"])


def legend(items):
    """items: (label, color index, kind) with kind solid | dash | hollow."""
    return '<div class="legend">' + "".join(f'<span style="color:var(--c{ci % 6})"><i class="{ {"solid": "", "dash": "dash", "hollow": "hol"}.get(kind, "") }"></i>'
                                            f'<b style="color:var(--fg);font-weight:500">{esc(label)}</b></span>' for label, ci, kind in items) + "</div>"


def scatter_svg(points, xlabel, ylabel, ymax=100):
    """points: dicts label, x, y (None = no agent data: hollow marker on the bottom axis), color (index), note (tooltip)."""
    W, H, L, R, T, B = 760, 400, 64, 24, 20, 56
    pw, ph = W - L - R, H - T - B
    xs = [p["x"] for p in points if p["x"] is not None]
    xmax = nice_max(max(xs) * 1.12 if xs else 1)
    X = lambda v: L + v / xmax * pw
    Y = lambda v: T + ph - v / ymax * ph
    out = [f'<svg class="ch" viewBox="0 0 {W} {H}" role="img" aria-label="{esc(ylabel)} against {esc(xlabel)}">']
    for i in range(0, 6):
        yv = ymax * i / 5
        out.append(f'<line class="gl" x1="{L}" x2="{W - R}" y1="{Y(yv):.1f}" y2="{Y(yv):.1f}"/><text x="{L - 8}" y="{Y(yv) + 4:.1f}" text-anchor="end" class="mono">{yv:.0f}%</text>')
    for i in range(0, 6):
        xv = xmax * i / 5
        out.append(f'<line class="gl" x1="{X(xv):.1f}" x2="{X(xv):.1f}" y1="{T}" y2="{T + ph}"/><text x="{X(xv):.1f}" y="{T + ph + 16}" text-anchor="middle" class="mono">{xv:.0f}</text>')
    out.append(f'<line class="axis" x1="{L}" x2="{W - R}" y1="{T + ph}" y2="{T + ph}"/><line class="axis" x1="{L}" x2="{L}" y1="{T}" y2="{T + ph}"/>')
    out.append(f'<text x="{L + pw / 2:.0f}" y="{H - 10}" text-anchor="middle" class="t-lbl">{esc(xlabel)}</text>')
    out.append(f'<text transform="translate(16 {T + ph / 2:.0f}) rotate(-90)" text-anchor="middle" class="t-lbl">{esc(ylabel)}</text>')
    full = [p for p in points if p["x"] is not None and p["y"] is not None]
    front = pareto(full)
    if front:
        # staircase of the efficient frontier: nothing lies up and to the right of this line
        path, prev_y = [f"{L},{Y(front[0]['y']):.1f}"], front[0]["y"]
        for p in sorted(front, key=lambda p: p["x"]):
            path += [f"{X(p['x']):.1f},{Y(prev_y):.1f}", f"{X(p['x']):.1f},{Y(p['y']):.1f}"]
            prev_y = p["y"]
        path.append(f"{X(front[-1]['x']):.1f},{T + ph}")
        out.append('<polyline class="front" points="' + " ".join(path) + '"/>')
    placed = []   # label boxes (x centre, y, width) already used, so labels of close points do not print over each other

    def place(cx, y, label, up_only=False):
        w = 7.4 * len(label)
        for dy in ((0, -16, -32, -48, -64, -80) if up_only else (0, -16, 16, -32, 32, -48, 48, -64, 64)):
            if all(abs(cx - px) >= (w + pw_) / 2 + 4 or abs(y + dy - py) >= 15 for px, py, pw_ in placed):
                placed.append((cx, y + dy, w))
                return y + dy
        placed.append((cx, y, w))
        return y
    for k, p in enumerate(sorted((q for q in points if q["x"] is not None), key=lambda q: q["x"])):
        cx = X(p["x"])
        c = f'var(--c{p.get("color", k) % 6})'
        tip = f'<title>{esc(p.get("note") or p["label"])}</title>'
        if p["y"] is None:
            ly = place(cx, Y(0) - 28, p["label"], up_only=True)
            out.append(f'<g>{tip}<circle cx="{cx:.1f}" cy="{Y(0) - 12:.1f}" r="7" fill="none" stroke="var(--c5)" stroke-width="2"/>'
                       f'<text x="{cx:.1f}" y="{ly:.1f}" text-anchor="middle" class="t-lbl" style="fill:var(--fg);paint-order:stroke;stroke:var(--card);stroke-width:4px;stroke-linejoin:round">{esc(p["label"])}</text></g>')
            continue
        cy = Y(p["y"])
        ly = place(cx, cy - 14 if k % 2 == 0 else cy + 22, p["label"])
        out.append(f'<g>{tip}<circle cx="{cx:.1f}" cy="{cy:.1f}" r="8" fill="{c}" fill-opacity=".9" stroke="var(--card)" stroke-width="2"/>'
                   f'<text x="{cx:.1f}" y="{ly:.1f}" text-anchor="middle" class="t-lbl" style="fill:var(--fg);paint-order:stroke;stroke:var(--card);stroke-width:4px;stroke-linejoin:round">{esc(p["label"])}</text></g>')
    out.append("</svg>")
    return "".join(out)


def heat_class(v):
    return "h4" if v >= 90 else "h3" if v >= 70 else "h2" if v >= 50 else "h1" if v >= 25 else "h0"


def heatmap_html(groups, rows):
    """groups: [(group name, [column names])]. rows: [(model title, {(group, column): value})] where value is a pass percent,
    ('frac', ok, n), 'pending' or missing."""
    head1 = '<th rowspan="2">Model</th>' + "".join(f'<th class="grp" colspan="{len(cols)}">{esc(g)}</th>' for g, cols in groups)
    head2 = "".join(f'<th>{esc(c)}</th>' for g, cols in groups for c in cols)
    body = []
    for title, vals in rows:
        cells = []
        for g, cols in groups:
            for c in cols:
                v = vals.get((g, c))
                if v is None:
                    cells.append('<td class="cell hx" title="no run">·</td>')
                elif v == "pending":
                    cells.append('<td class="cell hp" title="queued or running">pending</td>')
                elif isinstance(v, tuple):
                    ok, n = v[1], v[2]
                    cells.append(f'<td class="cell {heat_class(100 * ok / n if n else 0)}" title="{ok} of {n} tasks passed">{ok}/{n}</td>')
                else:
                    cells.append(f'<td class="cell {heat_class(v)}">{v:.0f}%</td>')
        body.append(f'<tr><td class="m">{esc(title)}</td>{"".join(cells)}</tr>')
    return f'<div class="tbl"><table class="heat"><thead><tr>{head1}</tr><tr>{head2}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'


def lines_svg(series, xcats, xlabel, ylabel):
    """series: dicts name, color, values (one per xcats, None = missing), dashed (pending). Categorical x, equal spacing."""
    W, H, L, R, T, B = 560, 340, 60, 40, 20, 52
    pw, ph = W - L - R, H - T - B
    vals = [v for s in series for v in s["values"] if v is not None]
    ymax = nice_max(max(vals) * 1.08 if vals else 1)
    X = lambda i: L + (pw * i / (len(xcats) - 1) if len(xcats) > 1 else pw / 2)
    Y = lambda v: T + ph - v / ymax * ph
    out = [f'<svg class="ch" viewBox="0 0 {W} {H}" role="img" aria-label="{esc(ylabel)} by {esc(xlabel)}">']
    for i in range(0, 6):
        yv = ymax * i / 5
        out.append(f'<line class="gl" x1="{L}" x2="{W - R}" y1="{Y(yv):.1f}" y2="{Y(yv):.1f}"/><text x="{L - 8}" y="{Y(yv) + 4:.1f}" text-anchor="end" class="mono">{yv:.0f}</text>')
    for i, c in enumerate(xcats):
        out.append(f'<text x="{X(i):.1f}" y="{T + ph + 16}" text-anchor="middle" class="mono">{esc(c)}</text>')
    out.append(f'<line class="axis" x1="{L}" x2="{W - R}" y1="{T + ph}" y2="{T + ph}"/><line class="axis" x1="{L}" x2="{L}" y1="{T}" y2="{T + ph}"/>')
    out.append(f'<text x="{L + pw / 2:.0f}" y="{H - 8}" text-anchor="middle" class="t-lbl">{esc(xlabel)}</text>')
    out.append(f'<text transform="translate(14 {T + ph / 2:.0f}) rotate(-90)" text-anchor="middle" class="t-lbl">{esc(ylabel)}</text>')
    for s in series:
        c = f'var(--c{s["color"] % 6})'
        pts = [(X(i), Y(v), v) for i, v in enumerate(s["values"]) if v is not None]
        if len(pts) >= 2:
            dash = ' stroke-dasharray="6 5"' if s.get("dashed") else ""
            out.append(f'<polyline fill="none" stroke="{c}" stroke-width="2.5" stroke-linejoin="round"{dash} points="' + " ".join(f"{x:.1f},{y:.1f}" for x, y, _ in pts) + '"/>')
        for x, y, v in pts:
            out.append(f'<g><title>{esc(s["name"])}: {v:.0f}</title><circle cx="{x:.1f}" cy="{y:.1f}" r="4.5" fill="{c}" stroke="var(--card)" stroke-width="1.5"/></g>')
        if pts:
            x, y, v = pts[-1]
            out.append(f'<text x="{x + 8:.1f}" y="{y + 4:.1f}" text-anchor="start" style="fill:{c};font-weight:600" class="mono">{v:.0f}</text>')
    out.append("</svg>")
    return "".join(out)


def bars_svg(cats, series, ylabel, xlabel):
    """Grouped bars. cats: x category names; series: dicts name, color, values (one per category, None = missing), marks (optional dict category -> '*')."""
    W, H, L, R, T, B = 560, 340, 60, 20, 24, 52
    pw, ph = W - L - R, H - T - B
    vals = [v for s in series for v in s["values"] if v is not None]
    ymax = nice_max(max(vals) * 1.12 if vals else 1)
    Y = lambda v: T + ph - v / ymax * ph
    gw = pw / len(cats)
    bw = min(34, (gw - 14) / max(1, len(series)))
    out = [f'<svg class="ch" viewBox="0 0 {W} {H}" role="img" aria-label="{esc(ylabel)} by {esc(xlabel)}">']
    for i in range(0, 6):
        yv = ymax * i / 5
        out.append(f'<line class="gl" x1="{L}" x2="{W - R}" y1="{Y(yv):.1f}" y2="{Y(yv):.1f}"/><text x="{L - 8}" y="{Y(yv) + 4:.1f}" text-anchor="end" class="mono">{yv:.0f}</text>')
    out.append(f'<line class="axis" x1="{L}" x2="{W - R}" y1="{T + ph}" y2="{T + ph}"/><line class="axis" x1="{L}" x2="{L}" y1="{T}" y2="{T + ph}"/>')
    for ci, cat in enumerate(cats):
        gx = L + gw * ci + gw / 2
        out.append(f'<text x="{gx:.1f}" y="{T + ph + 16}" text-anchor="middle" class="mono">{esc(cat)}</text>')
        present = [s for s in series if s["values"][ci] is not None]
        n = len(present)
        for si, s in enumerate(present):
            v = s["values"][ci]
            x = gx - n * bw / 2 + si * bw
            c = f'var(--c{s["color"] % 6})'
            mark = (s.get("marks") or {}).get(cat, "")
            out.append(f'<g><title>{esc(s["name"])} at {esc(cat)}: {v:.1f}</title><rect x="{x + 2:.1f}" y="{Y(v):.1f}" width="{bw - 4:.1f}" height="{T + ph - Y(v):.1f}" rx="3" fill="{c}" fill-opacity=".92"/>'
                       f'<text x="{x + bw / 2:.1f}" y="{Y(v) - 5:.1f}" text-anchor="middle" class="mono" style="fill:var(--fg);font-size:10px">{v:.0f}{esc(mark)}</text></g>')
    out.append(f'<text x="{L + pw / 2:.0f}" y="{H - 8}" text-anchor="middle" class="t-lbl">{esc(xlabel)}</text>')
    out.append(f'<text transform="translate(14 {T + ph / 2:.0f}) rotate(-90)" text-anchor="middle" class="t-lbl">{esc(ylabel)}</text>')
    out.append("</svg>")
    return "".join(out)


def chart_card(title, caption, body, legend_html="", note=""):
    return (f'<div class="chartcard"><h3>{esc(title)}</h3><p class="cap">{esc(caption)}</p>{body}{legend_html}'
            + (f'<p class="note">{note}</p>' if note else "") + "</div>")


def diff_rows(a, b):
    """a, b: ordered lists of (field, value, source). Returns rows (field, a value, b value, differs, a source, b source) over the union of fields."""
    da = {f: (v, s) for f, v, s in a}
    db = {f: (v, s) for f, v, s in b}
    order = [f for f, _, _ in a] + [f for f, _, _ in b if f not in da]
    rows = []
    for f in order:
        va, sa = da.get(f, ("not recorded", ""))
        vb, sb = db.get(f, ("not recorded", ""))
        rows.append((f, va, vb, str(va) != str(vb), sa, sb))
    return rows


def diff_table(rows, title_a, title_b):
    body = []
    for f, va, vb, differs, sa, sb in rows:
        def cell(v, s):
            src = f'<div class="src">{esc(s)}</div>' if s else ""
            return f'<td class="v">{esc(v)}{src}</td>'
        body.append(f'<tr class="{"differs" if differs else ""}"><td class="f">{esc(f)}{" <span class=tag>differs</span>" if differs else ""}</td>{cell(va, sa)}{cell(vb, sb)}</tr>')
    return (f'<div class="tbl"><table class="diff"><thead><tr><th>Setting</th><th>{esc(title_a)}</th><th>{esc(title_b)}</th></tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')
