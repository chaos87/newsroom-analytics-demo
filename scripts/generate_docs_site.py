#!/usr/bin/env python3
"""Generate the Meridian Data Docs static site.

Reads:
  dbt/target/manifest.json       -> models, sources, tests, compiled SQL
  cube/model/*.yml               -> cubes (measures, dimensions, SQL)
  dashboard/src/app/(dashboard)  -> dashboard pages + exact Cube JSON queries
  METRICS.md                     -> metric definitions (linked)

Writes: docs-site/*.html  (self-contained static site, no framework)
"""
import json, os, re, glob, html, html as H
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs-site"
OUT.mkdir(exist_ok=True)

def esc(s): return H.escape(str(s or ""))

def code_block(s, lang=""):
    return f'<pre class="code">{esc(s.strip())}</pre>'

# ---------- load dbt manifest ----------
man = json.load(open(ROOT / "dbt/target/manifest.json"))
nodes = {k: v for k, v in man["nodes"].items() if v["resource_type"] == "model"}
sources = man.get("sources", {})

def node_cols(uid):
    n = nodes[uid]
    cols = []
    for c in n.get("columns", {}).values():
        tests = []
        for t in c.get("tests", []) or []:
            tests.append(t if isinstance(t, str) else list(t.keys())[0])
        cols.append({"name": c["name"], "desc": c.get("description", ""), "tests": tests})
    return cols

def node_tests(uid):
    n = nodes[uid]
    out = []
    for t in n.get("tests", []) or []:
        if isinstance(t, str): out.append(t)
        else:
            k = list(t.keys())[0]; v = t[k]
            out.append(f"{k}: {json.dumps(v.get('combination_of_columns', v))}" if isinstance(v, dict) else k)
    return out

# ---------- lineage ----------
def upstream(uid, acc=None):
    acc = set() if acc is None else acc
    for d in nodes[uid].get("depends_on", {}).get("nodes", []):
        if d in acc: continue
        acc.add(d)
        if d in nodes: upstream(d, acc)
    return acc

def downstream(uid):
    acc = set()
    for k, n in nodes.items():
        if uid in upstream(k): acc.add(k)
    return acc

# ---------- cube yaml ----------
import yaml
cubes = []
for f in sorted(glob.glob(str(ROOT / "cube/model/*.yml"))):
    y = yaml.safe_load(open(f))
    for c in y.get("cubes", []):
        c["_file"] = os.path.basename(f)
        cubes.append(c)

# ---------- dashboard queries ----------
DASH = ROOT / "dashboard/src/app/(dashboard)"
DASH_PAGES = ["overview", "audience", "content", "paywall", "subscriptions"]

QUERY_RE = re.compile(r"useCubeQuery\(\{(.{0,2500}?)\}\);", re.S)

def extract_queries(page):
    import json5 as _j5
    src = open(DASH / page / "page.tsx").read()
    qs = []
    for m in QUERY_RE.finditer(src):
        body = "{" + m.group(1) + "}"
        js = _js_to_json(body)
        js = js.replace("dateRange: range", "dateRange: ['{{from}}','{{to}}']").replace("granularity: grain", "granularity: '{{grain}}'")
        try:
            obj = json.loads(json.dumps(_j5.loads(js)))
        except Exception:
            obj = {"_raw": body}
        # variable name = `const x = useCubeQuery(`
        pre = src[:m.start()]
        name = re.findall(r"const (\w+) = useCubeQuery", pre)
        qs.append({"var": name[-1] if name else "query", "query": obj})
    return qs

def _js_to_json(s):
    s = re.sub(r"//.*?\n", "\n", s)
    s = re.sub(r'/\*.*?\*/', '', s, flags=re.S)
    return s

def demjson_str(body):
    import ast
    s = _js_to_json(body)
    s = re.sub(r"\brange\b", '["{{from}}","{{to}}"]', s)
    s = re.sub(r"\bgrain\b", '"{{grain}}"', s)
    s = re.sub(r"([{,]\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*:)", lambda m: m.group(1) + '"' + m.group(2) + '"' + m.group(3), s)
    s = re.sub(r"(?<![\w'\"])" + r"([A-Za-z_][A-Za-z0-9_]*)(?!\s*[\'\":\\[\\]{},)])", lambda m: '"' + m.group(1) + '"', s)
    return json.dumps(ast.literal_eval(s))

dashboard = {}
for p in DASH_PAGES:
    dashboard[p] = extract_queries(p)

# map cube -> dashboard queries
def cube_refs(q):
    s = json.dumps(q) if not isinstance(q, dict) else json.dumps(q)
    found = set()
    for c in cubes:
        if f'"{c["name"]}.' in s: found.add(c["name"])
    return found

cube_to_queries = {c["name"]: [] for c in cubes}
for p, qs in dashboard.items():
    for q in qs:
        for cn in cube_refs(q["query"]):
            cube_to_queries[cn].append({"page": p, **q})

# cube -> mart mapping (from cube sql FROM clause)
import yaml as _y
cube_marts = {}
for c in cubes:
    sqltxt = c.get("sql", {}) if isinstance(c.get("sql"), dict) else c.get("sql", "")
    txt = str(c.get("sql", ""))
    mts = set(re.findall(r"ga4_marts\.(\w+)", txt))
    cube_marts[c["name"]] = sorted(mts)

def find_model_by_table(tbl):
    for uid, n in nodes.items():
        if n["alias"] == tbl or n["name"].endswith(tbl): return uid
    return None

# ---------- page ----------
NAV = """<div id="sidebar"><div class="brand"><a href="index.html">📊 Meridian Docs</a></div>
<div class="navsec"><div class="navhead">Pipeline</div>
<a href="index.html">Overview & lineage</a>
<a href="source-cms.html">Sources — CMS (articles, users)</a>
<a href="source-ga4.html">Sources — GA4 events</a>
</div>
<div class="navsec"><div class="navhead">dbt — staging</div>{stg}</div>
<div class="navsec"><div class="navhead">dbt — marts</div>{marts}</div>
<div class="navsec"><div class="navhead">Cube cubes</div>{cubes}</div>
<div class="navsec"><div class="navhead">Dashboard</div>{dash}</div>
<div class="navsec"><div class="navhead">Reference</div>
<a href="metrics.html">Metrics catalog (METRICS.md)</a></div></div>"""

CSS = """<style>
:root{--bg:#0d1117;--panel:#161b22;--box:#1c2330;--fg:#e6edf3;--dim:#8b949e;--acc:#58a6ff;--grn:#3fb950;--yel:#d29922;--pur:#bc8cff;--red:#f85149;--line:#30363d}
*{box-sizing:border-box}body{margin:0;font:14px/1.55 -apple-system,'Segoe UI',Roboto,sans-serif;background:var(--bg);color:var(--fg)}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
#sidebar{position:fixed;top:0;left:0;bottom:0;width:250px;overflow-y:auto;padding:18px 14px;border-right:1px solid var(--line);background:var(--panel)}
.brand{font-size:15px;font-weight:700;margin-bottom:14px}
.navsec{margin-bottom:14px}.navhead{font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:var(--dim);margin-bottom:4px}
.navsec a{display:block;padding:2px 6px;border-radius:6px;color:var(--fg);font-size:13px}.navsec a:hover{background:var(--box);text-decoration:none}
#search{width:100%;padding:7px 10px;background:var(--box);border:1px solid var(--line);border-radius:8px;color:var(--fg);margin-bottom:12px;font-size:13px}
main{margin-left:250px;padding:28px;max-width:1000px}
h1{font-size:24px;margin:0 0 6px}h2{font-size:18px;border-bottom:1px solid var(--line);padding-bottom:5px;margin-top:34px}h3{font-size:15px;margin-top:22px}
.lead{color:var(--dim);margin-top:0}
pre.code{background:var(--box);border:1px solid var(--line);border-radius:10px;padding:14px;overflow-x:auto;font:12px/1.5 ui-monospace,'SF Mono',Menlo,monospace;white-space:pre-wrap}
details{background:var(--box);border:1px solid var(--line);border-radius:10px;padding:8px 14px;margin:10px 0}
summary{cursor:pointer;font-weight:600}
table{border-collapse:collapse;width:100%;margin:10px 0;font-size:13px}
th,td{border:1px solid var(--line);padding:6px 10px;text-align:left;vertical-align:top}
th{background:var(--panel);color:var(--dim);font-weight:600}
.tag{display:inline-block;padding:1px 8px;border-radius:99px;font-size:11px;font-weight:600;margin-right:4px}
.t-stg{background:#12325a;color:#79b8ff}.t-mart{background:#133d24;color:#3fb950}.t-cube{background:#3b2464;color:#bc8cff}.t-src{background:#4a3305;color:#d29922}.t-dash{background:#4a1020;color:#ff7b9c}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin:10px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px}
.grid li,.card li{break-inside:avoid;word-break:break-all}
ul.linklist{columns:2;list-style:none;padding-left:0}
ul.linklist li{break-inside:avoid;margin:3px 0;word-break:break-all}
.small{font-size:12px;color:var(--dim)}
svg #wrap text{font:11px sans-serif}
.legend span{margin-right:14px;font-size:12px}
.layerbox{stroke:var(--line);fill:none;rx:8}
#main-wrap{position:relative}
mark{background:#634d1a;color:var(--fg)}
</style>"""

def page(title, body, active=""):
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{esc(title)} · Meridian Docs</title>
{CSS}</head><body>
{nav_html}
<main><input id="search" placeholder="🔍 Search this page…" oninput="filterPage(this.value)">
{body}
<footer class="small" style="margin-top:40px">Generated {GEN_DATE} · regenerate with <code>python3 scripts/generate_docs_site.py</code> · <a href="https://github.com/chaos87/newsroom-analytics-demo">repo</a></footer>
</main>
<script>
function filterPage(q){{q=q.toLowerCase();document.querySelectorAll('[data-search]').forEach(el=>{{
  const t=(el.dataset.search||el.textContent).toLowerCase();
  el.style.display=!q||t.includes(q)?'':'none';}});}}
</script></body></html>"""

GEN_DATE = __import__("datetime").date.today().isoformat()
stg_links, mart_links, cube_links, dash_links = [], [], [], []
for uid, n in sorted(nodes.items()):
    pkg = n["package_name"]
    href = "model-" + uid.replace(".", "-") + ".html"
    if pkg == "ga4" and ".stg_" in uid or ".base_" in uid: stg_links.append(f'<a href="{href}">{esc(n["alias"])}</a>')
    elif pkg=="ga4": stg_links.append(f'<a href="{href}">{esc(n["alias"])}</a>')
    else: mart_links.append(f'<a href="{href}">{esc(n["name"].split("__")[-1])}</a>')
for c in cubes:
    cube_links.append(f'<a href="cube-{esc(c["name"])}.html">{esc(c["name"])}</a>')
for p in DASH_PAGES:
    dash_links.append(f'<a href="dash-{p}.html">{esc(p)}</a>')
nav_html = NAV.format(stg="".join(sorted(stg_links)), marts="".join(mart_links), cubes="".join(cube_links), dash="".join(dash_links))

def tag(cls, txt): return f'<span class="tag {cls}">{esc(txt)}</span>'

def lineage_svg(focus_uid, up, title):
    """Simple layered SVG: sources -> stg -> marts(focus) -> cubes -> dash."""
    layers = [
        ("SOURCES", [k.split(".")[-1] for k in sorted(set(up) & set(sources)) ] if False else [n.get("source_name","")+"."+n.get("name") for u in [up] for k,v in [(0,0)]], "src"),
    ]
    # build layer sets explicitly
    srcs = sorted(k for k in up if k.startswith("source."))
    stgs = sorted(u for u in up if u in nodes and nodes[u]["package_name"] == "ga4")
    marts = sorted(u for u in up if u in nodes and nodes[u]["package_name"] == "newsroom_analytics")
    if focus_uid in nodes and nodes[focus_uid]["package_name"] == "newsroom_analytics" and focus_uid not in marts:
        marts.append(focus_uid)
    if focus_uid in nodes and nodes[focus_uid]["package_name"] == "ga4" and focus_uid not in stgs:
        stgs.append(focus_uid)
    cns = sorted(cube_to_queries.keys()) # all cubes? no – only downstream
    down_marts = {find_model_by_table(t).split(".")[-1] if find_model_by_table(t) else t for t in cube_marts.get(focus_uid.split(".")[-1] if focus_uid in cubes else "", [])}
    rows = []
    def row(label, items, cls, hrefs=None):
        if not items: return []
        out = [('ROW', label, items, cls, hrefs)]
        return out
    return None  # replaced below

def node_label(uid):
    if uid.startswith("source."): return uid.split(".")[-2] + "." + uid.split(".")[-1]
    n = nodes.get(uid)
    return n["alias"] if n else uid

def lineage_graph(focus_uid, up_ids, down_cubes, dash_pages):
    """Layered top-down SVG: sources, staging, marts, cubes, dashboard."""
    W = 940
    cols = [
        ("Sources", sorted(s for s in up_ids if s.startswith("source.")), "t-src", lambda u: "source-cms.html" if ".cms." in u else "source-ga4.html"),
        ("Staging (ga4 project)", sorted(u for u in up_ids if u in nodes and nodes[u]["package_name"] == "ga4" and (".stg_" in u or ".base_" in u or ".dim_" in u or ".fct_" in u)), "t-stg", lambda u: "model-" + u.replace(".", "-") + ".html"),
        ("Marts (newsroom project)", sorted(u for u in up_ids if u in nodes and nodes[u]["package_name"] == "newsroom_analytics"), "t-mart", lambda u: "model-" + u.replace(".", "-") + ".html"),
        ("Cube cubes", sorted(down_cubes), "t-cube", lambda u: "cube-" + esc(u) + ".html"),
        ("Dashboard", sorted(dash_pages), "t-dash", lambda u: "dash-" + u + ".html"),
    ]
    # vertical layout: each layer a column? horizontal flow: columns left->right
    BH, GAPX, PAD = 30, 46, 16
    colx, x = [], PAD
    widths = []
    for name, items, cls, href in cols:
        w = max(120, 22 * max((len(node_label(i)) for i in items), default=6) + 30)
        widths.append(w); colx.append(x); x += w + GAPX
    W = x - GAPX + PAD
    maxitems = max(len(i[1]) for i in cols)
    Hs = 60 + maxitems * (BH + 12) + 40
    parts = [f'<div class="card"><b>Lineage</b><div class="legend" style="margin:6px 0">' +
             "".join(f'<span class="tag {c}">{esc(n)}</span>' for n, i, c, _ in [(a[0], a[1], a[2], a[3]) for a in cols]) +
             "</div>"]
    parts.append(f'<svg viewBox="0 0 {W} {Hs}" style="width:100%;max-width:{W}px">')
    # edges drawn first
    positions = {}
    for (name, items, cls, href), cx, w in zip(cols, colx, widths):
        for idx, u in enumerate(items):
            y = 60 + idx * (BH + 12)
            positions[u] = (cx, y, w)
    for i in range(len(cols) - 1):
        _, items_from, _, _ = cols[i]
        _, items_to, _, _ = cols[i + 1]
        if i == 0: pairs = [(s, t) for s in items_from for t in items_to]
        elif i == 1: pairs = [(s, t) for s in items_from for t in items_to]
        elif i == 2: pairs = [(s, t) for s in items_from for t in items_to]
        else: pairs = [(s, t) for s in items_from for t in items_to]
        for s, t in pairs:
            ps, pt = positions.get(s), positions.get(t)
            if not ps or not pt: continue
            x1, y1 = ps[0] + ps[2], ps[1] + BH // 2
            x2, y2 = pt[0], pt[1] + BH // 2
            parts.append(f'<path d="M{x1},{y1} C{x1+20},{y1} {x2-20},{y2} {x2},{y2}" stroke="#3a4350" fill="none" stroke-width="1" opacity="0.7"/>')
    # nodes
    for (name, items, cls, href), cx, w in zip(cols, colx, widths):
        parts.append(f'<text x="{cx}" y="34" fill="#8b949e" font-size="11">{esc(name)}</text>')
        for idx, u in enumerate(items):
            x, y = cx, 60 + idx * (BH + 12)
            hl = ' stroke="#58a6ff" stroke-width="2"' if (focus_uid == u) else ''
            parts.append(f'<a href="{href(u) if u not in (None,) else "#"}" data-search="lineage {esc(node_label(u))}"><rect x="{x}" y="{y}" width="{w}" height="{BH}" rx="8" fill="#1c2330" stroke="#30363d"{hl}/><text x="{x+w//2}" y="{y+19}" fill="#e6edf3" text-anchor="middle" font-size="12">{esc(node_label(u)[:24])}</text></a>')
    parts.append("</svg></div>")
    return "".join(p for p in parts)

# ---------- index ----------
def build():
    # sources page data
    def build_source_page(which):
        # find source defs
        body = []
        for uid, s in sources.items():
            if which == "cms" and ".cms." not in uid: continue
            if which == "ga4" and ".ga4." not in uid: continue
            nm = s["name"]; schema = s["schema"]
            down = [k for k in nodes if uid in upstream(k)]
            body.append(f'<div class="card" data-search="source {esc(nm)} {esc(schema)}"><h2><span class="tag t-src">SOURCE</span><code>{esc(schema)}.{esc(nm)}</code></h2>')
            body.append(f'<p>{esc(s.get("description",""))}</p>')
            body.append(f'<p class="small">Loaded by: {esc(s.get("loader","dbt"))} · freshness: {esc(json.dumps(s.get("freshness") or {}))}</p>')
            body.append("<b>Feeds (staging models):</b><ul>" + "".join(f'<li><a href="model-{esc(k).replace(".","-")}.html">{esc(nodes[k]["alias"])}</a></li>' for k in sorted(down)) + "</ul></div>")
        return "".join(body)
    for which, fname in [("cms", "source-cms.html"), ("ga4", "source-ga4.html")]:
        OUT.joinpath(fname).write_text(page(f"Source — {which.upper()}", build_source_page(which)))

    # model pages
    for uid, n in nodes.items():
        fname = "model-" + uid.replace(".", "-") + ".html"
        pkg = n["package_name"]
        cls = "t-mart" if pkg == "newsroom_analytics" else "t-stg"
        up = upstream(uid)
        down = downstream(uid)
        b = [f'<h1>{tag(cls, "MART" if pkg=="newsroom_analytics" else "STAGING")} <code>{esc(n["alias"])}</code></h1>']
        b.append(f'<p class="lead">{esc(n.get("description","")) or "<i>(no description)</i>"}</p>')
        b.append(f'<p class="small">Relation: <code>{esc(n["relation_name"])}</code> · materialization: <code>{esc((n.get("config") or {}).get("materialized","view"))}</code> · file: <code>{esc(n["original_file_path"])}</code></p>')
        if node_tests(uid): b.append("<b>Model tests:</b><ul>" + "".join(f"<li>{esc(t)}</li>" for t in node_tests(uid)) + "</ul>")
        cols = node_cols(uid)
        if cols:
            b.append("<h2>Columns & tests</h2><table><tr><th>Column</th><th>Description</th><th>Tests</th></tr>")
            for c in cols:
                b.append(f"<tr><td><code>{esc(c['name'])}</code></td><td>{esc(c['desc'])}</td><td>{esc(', '.join(c['tests']))}</td></tr>")
            b.append("</table>")
        # lineage graph
        upcubes = sorted({cn for cn, ql in cube_to_queries.items() if any(find_model_by_table(t) == uid or any(t == m for m in cube_marts[cn]) for t in []) } )
        # which cubes build on this model (via cube sql FROM)
        mycubes = sorted(cn for cn, mts in cube_marts.items() if uid in {find_model_by_table(t) for t in mts} or any(t == n["alias"] for t in mts))
        mydash = sorted({q["page"] for cn in mycubes for q in cube_to_queries[cn]})
        b.append(lineage_graph(uid, up, mycubes, mydash))
        b.append("<h2>Upstream</h2><ul>" + "".join(
            f'<li>{"🔗 source: " if k.startswith("source.") else ""}<a href="{"source-cms.html" if k.startswith("source.newsroom_analytics.cms") else "source-ga4.html" if k.startswith("source.") else "model-"+k.replace(".","-")+".html"}">{esc(node_label(k))}</a></li>'
            for k in sorted(up)) + "</ul>")
        if mycubes:
            b.append("<h2>Cubes reading this model</h2><ul>" + "".join(f'<li><a href="cube-{esc(c)}.html">{esc(c)}</a></li>' for c in mycubes) + "</ul>")
        if down:
            b.append("<h2>Downstream dbt models</h2><ul>" + "".join(f'<li><a href="model-{esc(k).replace(".","-")}.html">{esc(nodes[k]["alias"])}</a></li>' for k in sorted(down)) + "</ul>")
        b.append("<h2>Compiled SQL</h2>" + code_block(n.get("compiled_code") or n.get("raw_code", "")))
        OUT.joinpath(fname).write_text(page(n["alias"], "".join(b)))

    # cube pages
    for c in cubes:
        cn = c["name"]
        b = [f'<h1>{tag("t-cube","CUBE")} <code>{esc(cn)}</code></h1>']
        b.append(f'<p class="lead">{esc(c.get("title",""))} — {esc((c.get("description") or "").strip())}</p>')
        marts_ = cube_marts[cn]
        b.append("<h2>Source dbt relation</h2><p>" + ", ".join(f'<a href="model-{esc(find_model_by_table(t)).replace(".","-")}.html">{esc(t)}</a>' if find_model_by_table(t) else esc(t) for t in marts_) + "</p>")
        b.append("<h2>Base SQL (cube definition)</h2>" + code_block(str(c.get("sql", ""))))
        # measures & dims
        b.append("<h2>Measures</h2><table><tr><th>Name</th><th>Type</th><th>SQL</th><th>Title</th></tr>")
        for ms in c.get("measures", []):
            seg = (ms.get("sql") or [None])[-1] if isinstance(ms.get("sql"), list) else ms.get("sql", "")
            b.append(f"<tr><td><code>{esc(ms['name'])}</code></td><td>{esc(ms.get('type',''))}</td><td><code>{esc(seg if isinstance(seg,str) else '')}</code></td><td>{esc(ms.get('title',''))}</td></tr>")
        b.append("</table><h2>Dimensions</h2><table><tr><th>Name</th><th>SQL</th><th>Title</th></tr>")
        for dm in c.get("dimensions", []):
            seg = (dm.get("sql") or [None])[-1] if isinstance(dm.get("sql"), list) else dm.get("sql", "")
            b.append(f"<tr><td><code>{esc(dm['name'])}</code></td><td><code>{esc(seg if isinstance(seg,str) else '')}</code></td><td>{esc(dm.get('title',''))}</td></tr>")
        b.append("</table>")
        b.append('<h2>Schema (full YAML)</h2><details><summary>' + esc(c["_file"]) + '</summary>' + code_block(open(ROOT / "cube/model" / c["_file"]).read()) + '</details>')
        sqls = []
        for e in cube_to_queries.get(cn, []):
            sqls.append(e)
        b.append("<h2>Dashboard queries using this cube</h2>")
        if sqls:
            b.append("<ul>" + "".join(f'<li><a href="dash-{esc(q["page"])}.html#q-{esc(q["var"])}">{esc(q["page"])} › {esc(q["var"])}</a></li>' for q in sqls) + "</ul>")
        else:
            b.append('<p class="small">(not used directly by a dashboard page)</p>')
        OUT.joinpath("cube-" + cn + ".html").write_text(page(cn, "".join(b)))

    # dashboard pages
    for p in DASH_PAGES:
        qs = dashboard[p]
        b = [f'<h1>{tag("t-dash","DASHBOARD PAGE")} {esc(p.title())}</h1>']
        b.append(f'<p class="lead"><code>dashboard/src/app/(dashboard)/{esc(p)}/page.tsx</code> · {len(qs)} Cube queries</p>')
        for q in qs:
            qjson = q["query"]
            if "_raw" in qjson:
                b.append(f'<div class="card" id="q-{esc(q["var"])}" data-search="{esc(q["var"])}"><h3>◆ {esc(q["var"])}</h3>' + code_block(qjson["_raw"]) + "</div>")
                continue
            cubes_used = sorted(cube_refs(qjson))
            # show equivalent SQL of cube base relations
            rel_marts = sorted({m for cn in cubes_used for m in cube_marts[cn]})
            b.append(f'<div class="card" id="q-{esc(q["var"])}" data-search="{esc(q["var"])} {esc(" ".join(cubes_used))}"><h3>◆ <code>{esc(q["var"])}</code></h3>')
            b.append('<p class="small">cubes: ' + ", ".join(f'<a href="cube-{esc(cn)}.html">{esc(cn)}</a>' for cn in cubes_used) +
                     " · underlying marts: " + ", ".join(f'<a href="model-{esc(find_model_by_table(m)).replace(".","-")}.html">{esc(m)}</a>' if find_model_by_table(m) else esc(m) for m in rel_marts) + "</p>")
            b.append("<b>Cube JSON query</b>" + code_block(json.dumps(qjson, indent=2)))
            # sql powering: cube base SQL join snippet
            sqlparts = []
            for cn in cubes_used:
                cbc = next(x for x in cubes if x["name"] == cn)
                sqlparts.append(f'-- cube: {cn}\nSELECT * FROM (\n{str(cbc.get("sql","")).strip()}\n) AS {cn}')
            b.append("<details><summary>SQL powering this visual (cube base SQL)</summary>" + code_block("\n\n".join(sqlparts) + "\n\n-- Cube wraps this with GROUP BY / filters per query above.") + "</details>")
            b.append("</div>")
        OUT.joinpath("dash-" + p + ".html").write_text(page(p.title(), "".join(b)))

    # metrics page
    mm = (ROOT / "METRICS.md")
    try:
        import markdown
        mtxt = markdown.markdown(mm.read_text())
    except Exception:
        mtxt = "<pre>" + esc(mm.read_text()) + "</pre>"
    OUT.joinpath("metrics.html").write_text(page("Metrics Catalog", '<h1>Metrics & Dimensions Catalog</h1>' + f'<div id="wrap">{mtxt}</div>'))

    # index
    b = [f'<h1>Meridian Data Docs</h1><p class="lead">The Meridian Post newsroom analytics — from raw exports to dashboard. Demo data: Apr 2025 → Mar 2026.</p>']
    b.append('<div class="grid">')
    for label, items, href_fn in [
        ("Sources", sorted(sources), lambda u: "source-cms.html" if ".cms." in u else "source-ga4.html"),
        ("Staging", sorted(k for k, n in nodes.items() if n["package_name"] == "ga4"), lambda u: "model-" + u.replace(".", "-") + ".html"),
        ("Marts", sorted(k for k, n in nodes.items() if n["package_name"] == "newsroom_analytics"), lambda u: "model-" + u.replace(".", "-") + ".html"),
        ("Cubes", sorted(c["name"] for c in cubes), lambda u: "cube-" + u + ".html"),
        ("Dashboard pages", DASH_PAGES, lambda u: "dash-" + u + ".html"),
    ]:
        b.append(f'<div class="card" data-search="{esc(label)}"><h3>{esc(label)} <span class="small">({len(items)})</span></h3><ul class="linklist">' +
                 "".join(f'<li><a href="{href_fn(i)}">{esc(node_label(i))}</a></li>' for i in items) + "</ul></div>")
    b.append("</div>")

    # ---- data-product view: how each dashboard product is built ----
    PRODUCT_CUBES = {
        "Sessions & audience": ["sessions", "traffic", "events"],
        "Content & articles": ["content", "contentTotals", "articles", "readerTypes", "pages"],
        "Paywall & conversion funnel": ["paywall", "paywallFunnel", "paywallSessions"],
        "Subscriptions & CRM": ["crm", "crmTotals", "subscriptions"],
    }
    DASH_LABEL = {
        "overview": "Overview", "audience": "Audience", "content": "Content",
        "paywall": "Paywall", "subscriptions": "Subscriptions",
    }
    def marts_for_cube(cname):
        cbc = next(x for x in cubes if x["name"] == cname)
        txt = str(cbc.get("sql", ""))
        rels = []
        for schema, tbl in re.findall(r"\b(?:FROM|JOIN)\s+(\w+)\.(\w+)", txt, re.I):
            rels.append((schema, tbl))
        out = []
        for schema, tbl in rels:
            uid = find_model_by_table(tbl) if schema == "ga4_marts" else None
            if uid:
                out.append(f'<a href="model-{uid.replace(".","-")}.html">{esc(tbl)}</a>')
            elif schema == "cms":
                out.append(f'<a href="source-cms.html">cms.{esc(tbl)}</a>')
            elif schema == "ga4_stg":
                out.append(f'<a href="model-model-ga4-{esc(tbl)}.html">{esc(tbl)}</a>')
            else:
                out.append(esc(f"{schema}.{tbl}"))
        return sorted(set(out))
    b.append('<h2>Data products — how the dashboard is fed</h2>')
    b.append('<p class="lead">Each dashboard product, traced back through cubes to the marts/staging/exports that build it.</p>')
    for prod, cns in PRODUCT_CUBES.items():
        pages_ = sorted({q["page"] for cn in cns for q in cube_to_queries.get(cn, [])})
        b.append(f'<div class="card" data-search="product {esc(prod)}"><h3>{esc(prod)}</h3>')
        if pages_:
            b.append('<p class="small">Dashboard: ' + ", ".join(f'<a href="dash-{esc(p)}.html">{esc(DASH_LABEL.get(p, p))}</a>' for p in pages_) + '</p>')
        b.append('<table><tr><th>Cube</th><th>Built from</th></tr>')
        for cn in cns:
            b.append(f'<tr><td><a href="cube-{esc(cn)}.html">{esc(cn)}</a></td><td>' + (", ".join(marts_for_cube(cn)) or "—") + "</td></tr>")
        b.append("</table></div>")
    # full lineage graph
    b.append(lineage_graph("index.html#all", upstream("model.newsroom_analytics.fct_newsroom__articles_daily") | upstream("model.newsroom_analytics.fct_newsroom__paywall_daily") | upstream("model.newsroom_analytics.fct_newsroom__traffic_sources_daily") | upstream("model.newsroom_analytics.fct_newsroom__subscription_last_touch") | set(nodes), sorted(cube_to_queries), DASH_PAGES))
    b.append('<p>Key decisions are documented on each model page (description + tests) and the metrics catalog. Stack: GA4 BigQuery export + CMS/CRM generator → Neon (Postgres) → dbt (staging <code>ga4_stg</code>, marts <code>ga4_marts</code>) → Cube.js semantic layer (Cloud Run, JWT) → Next.js dashboard (Vercel).</p>')
    OUT.joinpath("index.html").write_text(page("Home", "".join(b)))

build()
print("done", len(list(OUT.glob('*.html'))), "pages")
