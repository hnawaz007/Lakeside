"""Dashboard board: storage, automatic tile proposals, model prompt/parsing, and the single-file HTML export."""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import polars as pl

import charts
import eda

MAX_TILES = 40
_file_lock = threading.Lock()


# --------------------------------------------------------------------------- storage
def clean_tile(t: dict) -> dict | None:
    """Keep only known fields; return None if the tile is unusable."""
    if not isinstance(t, dict) or not isinstance(t.get("sql"), str) or not t["sql"].strip():
        return None
    spec = t.get("spec")
    if not isinstance(spec, dict) or spec.get("type") not in charts.TYPES:
        return None
    keep = {k: spec.get(k) for k in ("type", "x", "y", "series", "title", "bins", "orient") if spec.get(k) not in (None, "")}
    title = str(t.get("title") or spec.get("title") or "Untitled")[:120]
    return {"id": str(t.get("id") or uuid.uuid4().hex[:10]), "title": title, "sql": t["sql"].strip()[:20000],
            "spec": keep, "span": 2 if t.get("span") == 2 else 1}


def clean_kpi(k: dict) -> dict | None:
    if not isinstance(k, dict) or not isinstance(k.get("sql"), str) or not k["sql"].strip() or not k.get("label"):
        return None
    fmt = k.get("fmt") if k.get("fmt") in ("money", "num", "int", "text") else "num"
    return {"label": str(k["label"])[:60], "sql": k["sql"].strip()[:4000], "fmt": fmt, "note": str(k.get("note") or "")[:90]}


def _tidy(b: dict) -> dict:
    tiles = [c for c in (clean_tile(t) for t in b.get("tiles", [])) if c]
    kpis = [c for c in (clean_kpi(k) for k in b.get("kpis", []) or []) if c]
    return {"title": str(b.get("title") or "Dashboard")[:120], "subtitle": str(b.get("subtitle") or "")[:200],
            "summary": str(b.get("summary") or "")[:2000], "kpis": kpis[:4], "tiles": tiles[:MAX_TILES],
            "refreshed": str(b.get("refreshed") or "")[:40],
            "kpi_cache": [{"label": str(k.get("label", ""))[:60], "text": str(k.get("text", ""))[:60]} for k in (b.get("kpi_cache") or []) if isinstance(k, dict)][:4]}


def load_board(path: Path) -> dict:
    with _file_lock:
        try:
            b = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            b = {}
    out = _tidy(b if isinstance(b, dict) else {})
    out["id"] = path.name[:-5] if path.name.endswith(".json") else path.stem
    return out


def list_boards(folder: Path) -> list[dict]:
    """Summaries of every saved dashboard, most recently changed first."""
    items = []
    for f in folder.glob("*.json") if folder.exists() else []:
        if f.name.endswith(".bak.json"):
            continue
        b = load_board(f)
        items.append({"id": b["id"], "title": b["title"], "subtitle": b["subtitle"], "kpis": b["kpi_cache"][:3],
                      "refreshed": b["refreshed"], "sections": len(b["tiles"]), "_m": f.stat().st_mtime})
    items.sort(key=lambda i: i["_m"], reverse=True)
    for i in items:
        i.pop("_m")
    return items


def save_board(path: Path, board: dict) -> dict:
    out = _tidy(board)
    with _file_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:        # keep the previous board when this save removes charts, so a Clear / replace can be undone by hand
            old = json.loads(path.read_text(encoding="utf-8"))
            if len(old.get("tiles", [])) > len(out["tiles"]):
                path.with_suffix(".bak.json").write_text(json.dumps(old, indent=1), encoding="utf-8")
        except (OSError, ValueError):
            pass
        path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


# --------------------------------------------------------------------------- automatic tiles (no model needed)
_MEASURE = re.compile(r"amount|sales|revenue|total|price|cost|profit|qty|quantity|value|spend|income|salary|score|count", re.I)


def _q(c: str) -> str:
    return '"' + c.replace('"', '""') + '"'


def auto_tiles(name: str, df: pl.DataFrame) -> list[dict]:
    """Up to six sensible tiles for one table: ranking, trend, Pareto, mix, distribution, and a breakdown."""
    T = _q(name)
    n = df.height
    nuniq = {c: df[c].n_unique() for c in df.columns}
    nums = [c for c, dt in df.schema.items() if dt.is_numeric() and not eda.key_like(c) and nuniq[c] > 10]
    measure = next((c for c in nums if _MEASURE.search(c)), nums[0] if nums else None)
    cats = [c for c, dt in df.schema.items() if dt in (pl.String, pl.Categorical, pl.Boolean) and not eda.key_like(c)]
    low = sorted((c for c in cats if 2 <= nuniq[c] <= 50), key=lambda c: nuniq[c])
    mid = [c for c in low if nuniq[c] >= 3] or low
    high = [c for c in cats if nuniq[c] > 15 and df.schema[c] == pl.String]
    dates = [c for c, dt in df.schema.items() if dt in (pl.Date, pl.Datetime)]
    if measure:
        agg, mlabel = f"SUM({_q(measure)})", f"total {measure}"
    else:
        agg, mlabel = "COUNT(*)", "rows"
    ma = _q(mlabel)
    cap = mlabel[0].upper() + mlabel[1:]
    tiles: list[dict] = []

    def add(title, sql, **spec):
        tiles.append({"id": uuid.uuid4().hex[:10], "title": title, "sql": sql, "spec": spec, "span": 1})

    if mid:
        c = mid[0]
        add(f"{cap} by {c}", f"SELECT {_q(c)}, {agg} AS {ma} FROM {T} GROUP BY {_q(c)} ORDER BY {ma} DESC LIMIT 12",
            type="bar", x=c, y=mlabel)
    if dates:
        d = dates[0]
        span_days = (df[d].max() - df[d].min()).days if n else 0
        fmt = "%Y-%m-%d" if span_days <= 90 else ("%Y" if span_days > 365 * 6 else "%Y-%m")
        per = {"%Y-%m-%d": "day", "%Y": "year", "%Y-%m": "month"}[fmt]
        add(f"{cap} per {per}", f"SELECT STRFTIME({_q(d)}, '{fmt}') AS {_q(per)}, {agg} AS {ma} FROM {T} "
            f"WHERE {_q(d)} IS NOT NULL GROUP BY 1 ORDER BY 1", type="line", x=per, y=mlabel)
    pool = high or [c for c in mid if c not in (mid[0],)] or mid
    if pool:
        c = pool[0]
        add(f"Top {c} (Pareto)", f"SELECT {_q(c)}, {agg} AS {ma} FROM {T} GROUP BY {_q(c)}", type="pareto", x=c, y=mlabel)
    mixc = next((c for c in low if nuniq[c] <= 8 and c != (mid[0] if mid else None)), None) or next((c for c in low if nuniq[c] <= 8), None)
    if mixc:
        add(f"Share of rows by {mixc}", f"SELECT {_q(mixc)}, COUNT(*) AS \"rows\" FROM {T} GROUP BY {_q(mixc)} ORDER BY 2 DESC", type="pie", x=mixc, y="rows")
    if measure:
        add(f"Distribution of {measure}", f"SELECT {_q(measure)} FROM {T} WHERE {_q(measure)} IS NOT NULL", type="hist", x=measure)
    two = [c for c in low if nuniq[c] <= 12]
    if len(two) >= 2:
        a, b = two[0], two[1]
        add(f"{cap} by {a} and {b}", f"SELECT {_q(a)}, {_q(b)}, {agg} AS {ma} FROM {T} GROUP BY {_q(a)}, {_q(b)}",
            type="stacked", x=a, y=mlabel, series=b)
    elif measure and mid:
        add(f"{measure} spread by {mid[0]}", f"SELECT {_q(mid[0])}, {_q(measure)} FROM {T}", type="box", x=mid[0], y=measure)
    return tiles[:6]


# --------------------------------------------------------------------------- numbers, insights, KPIs, summary
_MONEY = re.compile(r"amount|sales|revenue|price|cost|profit|spend|income|salary|margin\b", re.I)
_NONADD = re.compile(r"avg|average|mean|median|rate|ratio|pct|percent|per\b|margin|score|price", re.I)


def fnum(v, money: bool = False) -> str:
    """29358677 -> 29.4M, 486.09 -> 486, 0.5 -> 0.5; $ prefix for money."""
    if v is None:
        return "–"
    try:
        v = float(v)
    except (TypeError, ValueError):
        return str(v)
    a, sign, pre = abs(v), "-" if v < 0 else "", "$" if money else ""
    for lim, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= lim:
            s = f"{a / lim:.1f}"
            return f"{sign}{pre}{s[:-2] if s.endswith('.0') else s}{suf}"
    if a >= 100 or a == int(a):
        return f"{sign}{pre}{a:,.0f}"
    return f"{sign}{pre}{a:,.2f}"


def kpi_text(v, fmt: str | None) -> str:
    if v is None:
        return "–"
    if fmt == "text":
        return str(v)
    if fmt == "int":
        return fnum(v)
    return fnum(v, fmt == "money")


def _lab(v, n: int = 34) -> str:
    s = "–" if v is None else str(v)
    return s if len(s) <= n else s[: n - 1] + "…"


def _pct(p: float) -> str:
    return f"{p * 100:.1f}%"


def insights(df: pl.DataFrame, spec: dict) -> dict | None:
    """A headline plus a few facts computed exactly from the query result. None when the chart has nothing to say."""
    t, x, y, s = spec.get("type"), spec.get("x"), spec.get("y"), spec.get("series")
    cols = df.columns
    num = lambda c: c in cols and df.schema[c].is_numeric()
    money = bool(y) and bool(_MONEY.search(y))
    f = lambda v: fnum(v, money)
    what = y if y and num(y) else "rows"
    pts: list[str] = []
    head = ""
    try:
        if t in ("bar", "pareto", "pie", "stacked") and x in cols:
            val = pl.col(y).sum() if num(y) else pl.len()
            g = df.group_by(x).agg(val.alias("v")).drop_nulls().sort("v", descending=True)
            labels, vals = g[x].to_list(), g["v"].to_list()
            n, tot = len(vals), sum(vals)
            if not n:
                return None
            add = not _NONADD.search(what) and tot > 0 and all(v >= 0 for v in vals)
            if add:
                head = f"{_lab(labels[0])} leads with {_pct(vals[0] / tot)} of {what}" if n > 1 else f"{_lab(labels[0])} is the only group"
                pts.append(f"{_lab(labels[0])}: {f(vals[0])} ({_pct(vals[0] / tot)} of the total)")
                if n >= 4:
                    pts.append(f"The top 3 together make up {_pct(sum(vals[:3]) / tot)}")
                if t == "pareto" and n > 3:
                    run, k = 0.0, 0
                    for v in vals:
                        run += v
                        k += 1
                        if run / tot >= 0.8:
                            break
                    pts.append(f"{k} of {n} groups account for 80% of the total")
            else:
                head = f"{_lab(labels[0])} is highest at {f(vals[0])}"
                pts.append(f"Highest: {_lab(labels[0])} at {f(vals[0])}")
            if n >= 2:
                pts.append(f"Lowest: {_lab(labels[-1])} at {f(vals[-1])}; the gap to the top is {f(vals[0] - vals[-1])}")
            pts.append(f"{n} groups" + (f", {f(tot)} in total" if add else ""))
        elif t in ("line", "area") and x in cols and num(y):
            g = df.group_by(x).agg(pl.col(y).sum().alias("v")).drop_nulls().sort(x)
            labels, vals = [str(v) for v in g[x].to_list()], g["v"].to_list()
            if len(vals) < 2:
                return None
            hi, lo = max(range(len(vals)), key=vals.__getitem__), min(range(len(vals)), key=vals.__getitem__)
            head = f"{y} peaks at {f(vals[hi])} in {labels[hi]}"
            if vals[0]:
                pts.append(f"From {labels[0]} ({f(vals[0])}) to {labels[-1]} ({f(vals[-1])}): {(vals[-1] / vals[0] - 1) * 100:+.0f}%")
            pts.append(f"Lowest point: {f(vals[lo])} in {labels[lo]}")
            pts.append(f"Average per period: {f(sum(vals) / len(vals))} over {len(vals)} periods")
        elif t == "hist" and num(x):
            sr = df[x].drop_nulls()
            if sr.len() < 2:
                return None
            money = bool(_MONEY.search(x))
            head = f"Half of the values are below {fnum(sr.median(), money)}"
            pts += [f"Average {fnum(sr.mean(), money)} against a median of {fnum(sr.median(), money)}",
                    f"Range {fnum(sr.min(), money)} to {fnum(sr.max(), money)}; the top 10% start at {fnum(sr.quantile(0.9), money)}"]
        elif t == "box" and num(y):
            if x in cols:
                g = df.group_by(x).agg(pl.col(y).median().alias("m"), pl.len().alias("n")).drop_nulls().sort("m", descending=True)
                if not g.height:
                    return None
                head = f"{_lab(g[x][0])} has the highest median {y} ({f(g['m'][0])})"
                if g.height > 1:
                    pts.append(f"Lowest median: {_lab(g[x][-1])} at {f(g['m'][-1])}")
            else:
                head = f"The median {y} is {f(df[y].median())}"
            pts.append(f"Overall median {f(df[y].median())}, average {f(df[y].mean())}")
        elif t == "scatter" and num(x) and num(y):
            r = df.select(pl.corr(x, y)).item()
            if r is None or r != r:
                return None
            word = "strongly" if abs(r) >= 0.7 else "moderately" if abs(r) >= 0.4 else "weakly"
            head = f"{x} and {y} move {word} {'together' if r >= 0 else 'in opposite directions'} (r = {r:.2f})"
            pts.append(f"Based on {df.height:,} points")
        elif t == "heatmap" and x in cols and s in cols:
            val = pl.col(y).sum() if num(y) else pl.len()
            g = df.group_by([x, s]).agg(val.alias("v")).drop_nulls().sort("v", descending=True)
            if not g.height:
                return None
            head = f"{_lab(g[x][0])} × {_lab(g[s][0])} is the strongest combination at {f(g['v'][0])}"
            pts.append(f"{g.height} combinations shown; the weakest is {_lab(g[x][-1])} × {_lab(g[s][-1])} at {f(g['v'][-1])}")
        else:
            return None
    except Exception:
        return None
    return {"headline": head[:1].upper() + head[1:], "points": pts[:3]}


def auto_kpis(name: str, df: pl.DataFrame) -> list[dict]:
    """Three or four headline numbers for one table: total, count, average, and the leading category."""
    T = _q(name)
    nuniq = {c: df[c].n_unique() for c in df.columns}
    nums = [c for c, dt in df.schema.items() if dt.is_numeric() and not eda.key_like(c) and nuniq[c] > 10]
    measure = next((c for c in nums if _MEASURE.search(c)), nums[0] if nums else None)
    cats = [c for c, dt in df.schema.items() if dt in (pl.String, pl.Categorical) and not eda.key_like(c) and 2 <= nuniq[c] <= 50]
    key = next((c for c in df.columns if re.search(r"(order|invoice|transaction|ticket)\w*(id|number|num|no|key|code)$", c, re.I)
                and df.schema[c] not in (pl.Date, pl.Datetime) and nuniq[c] > 1), None)
    money = bool(measure) and bool(_MONEY.search(measure))
    unit, cnt = ("order", f"COUNT(DISTINCT {_q(key)})") if key else ("row", "COUNT(*)")
    out = []
    if measure:
        out.append({"label": f"Total {measure}", "sql": f"SELECT SUM({_q(measure)}) FROM {T}", "fmt": "money" if money else "num", "note": "All rows"})
    out.append({"label": f"{unit.capitalize()} count", "sql": f"SELECT {cnt} FROM {T}", "fmt": "int", "note": f"Distinct {unit}s in {name}" if key else f"Rows in {name}"})
    if measure:
        out.append({"label": f"Average {measure} per {unit}", "sql": f"SELECT SUM({_q(measure)}) / {cnt} FROM {T}", "fmt": "money" if money else "num", "note": f"Total ÷ {unit} count"})
    if cats:
        c = min(cats, key=lambda c: abs(nuniq[c] - 8))
        order = f"SUM({_q(measure)})" if measure else "COUNT(*)"
        out.append({"label": f"Top {c}", "sql": f"SELECT {_q(c)} FROM {T} GROUP BY {_q(c)} ORDER BY {order} DESC LIMIT 1", "fmt": "text",
                    "note": f"Largest by {measure or 'rows'}"})
    return out[:4]


def table_of(board: dict, names: list[str]) -> str | None:
    """The table the board's queries read from most often."""
    counts = {n: sum(len(re.findall(rf'(?i)\b(?:from|join)\s+"?{re.escape(n)}"?(?![\w])', t["sql"])) for t in board["tiles"]) for n in names}
    best = max(counts, key=counts.get) if counts else None
    return best if best and counts[best] else (names[0] if names else None)


def facts_text(kpis: list[dict], tiles: list[dict]) -> str:
    lines = ["KEY NUMBERS"] + [f"- {k['label']}: {k['text']}" + (f" ({k['note']})" if k.get("note") else "") for k in kpis if not k.get("error")]
    lines.append("CHARTS")
    for r in tiles:
        i = r.get("insight")
        if i and not r.get("error"):
            lines.append(f"- {r['title']}: {i['headline']}. " + "; ".join(i["points"]))
    return "\n".join(lines)


def fallback_summary(title: str, rows: int | None, kpis: list[dict], tiles: list[dict]) -> str:
    bits = []
    ok = [k for k in kpis if not k.get("error")]
    if rows:
        bits.append(f"{title} covers {rows:,} rows.")
    nums = [f"{k['label'].lower()} is {k['text']}" for k in ok if k["text"] not in ("–", "")][:3]
    if nums:
        bits.append((nums[0][0].upper() + nums[0][1:]) + ("; " + "; ".join(nums[1:]) if len(nums) > 1 else "") + ".")
    for r in tiles:
        i = r.get("insight")
        if i and not r.get("error"):
            bits.append(i["headline"] + ".")
        if len(bits) >= 5:
            break
    return " ".join(bits)


SUMMARY_SYSTEM = """You write the executive summary at the top of a business dashboard.
Write 3 or 4 plain sentences (no markdown, no bullet points, no headings) that tell a busy reader what matters most.
Use ONLY the figures in FACTS, copied exactly as written there. Do not calculate new numbers, do not guess causes, and do not mention charts or the dashboard itself.
Point out the main driver, the trend if one is listed, and one thing that deserves attention."""


def summary_ok(text: str, facts: str) -> bool:
    """Every figure in the summary must appear in the facts (so the model cannot invent numbers)."""
    f = facts.replace(",", "")
    for m in re.findall(r"\d[\d,]*\.?\d*", text):
        m = m.replace(",", "").rstrip(".")
        if m and (len(m) > 1 or int(m) > 9) and m not in f:
            return False
    return True


# --------------------------------------------------------------------------- model proposals
DASH_SYSTEM = """You design small analytics dashboards over the user's loaded tables (Polars SQL dialect).

Reply with ONE ```json block holding an array of 4 to 6 objects, nothing else of importance:
{"title": "<short title>", "sql": "<ONE SELECT query>", "chart": {"type": "...", "x": "...", "y": "...", "series": "..."}}

Chart types and what the query must return (x, y and series are column names of the QUERY OUTPUT):
- bar | line | area: x = category or time, y = numeric. For a time axis use STRFTIME("<date column>", '%Y-%m') AS month and ORDER BY it.
- stacked: x = category, series = second category, y = numeric (one row per x and series).
- pie: x = category, y = numeric, at most 8 rows.
- pareto: x = category, y = numeric (any number of rows; sorted and accumulated for you).
- hist: x = a numeric column; the query returns the raw values: SELECT "col" FROM "table".
- box: y = numeric, x = optional group column; the query returns raw rows: SELECT "grp", "val" FROM "table".
- heatmap: x and series = two categories, y = optional numeric (sum); GROUP BY both.

Rules:
- Queries may JOIN tables. When JOIN HINTS are given, join on those keys. Joining a "one" table to a "many" table repeats the one-side rows, so never SUM or AVG a measure that lives on the one side after such a join; aggregate the many side first, or take the measure from the many side.
- GROUP BY exactly the label columns you select, nothing extra (an extra column in GROUP BY multiplies the rows). To put categories like weekdays or months in natural order, sort by MIN() or MAX() of a numeric column instead of grouping by it.
- Every tile answers a different question; use at least three different chart types. Prefer what matters most to the business (revenue, volume, trend, mix, top items, spread).
- Aggregate in SQL, give aggregate columns clear aliases, and ORDER BY / LIMIT (at most 20 rows) for rankings.
- Use only tables and columns in the SCHEMA below, double-quote identifiers, and obey the BUSINESS DEFINITIONS when present.
- Each query must be a single SELECT (or WITH ... SELECT)."""


_KEYISH = re.compile(r"(^|_)(id|key|sku|uuid|code)$", re.I)


def join_hints(ctx, names: list[str], dates_only: bool = False) -> str:
    """Join keys between the given tables, found by shared key-like column names, with which side is the 'one' (unique) side;
    plus a date-table hint. The model is told to join only on these."""
    cols: dict[str, dict[str, str]] = {}
    for n in names:
        try:
            cols[n] = {c: str(t) for c, t in ctx.execute(f'SELECT * FROM "{n}"').collect_schema().items()}
        except Exception:
            continue
    keys: dict[str, list[str]] = {}
    for n, cs in cols.items():
        for c in cs:
            if not dates_only and _KEYISH.search(c):        # dates_only: the ERD relationships already say how the tables join
                keys.setdefault(c, []).append(n)
    lines, checked = [], 0
    for c, ts in keys.items():
        if len(ts) < 2:
            continue
        uniq = {}
        for n in ts:
            checked += 1
            if checked > 60:
                break
            try:
                tot, dist = ctx.execute(f'SELECT COUNT(*) AS t, COUNT(DISTINCT "{c}") AS d FROM "{n}"').collect().row(0)
                uniq[n] = bool(tot) and tot == dist
            except Exception:
                uniq[n] = False
        ones = [n for n in ts if uniq.get(n)]
        for n in ts:
            if uniq.get(n):
                continue
            for o in ones:
                lines.append(f'"{n}"."{c}" = "{o}"."{c}"   (many "{n}" rows to one "{o}" row)')
        if len(ones) > 1:
            lines.append(f'"{ones[0]}"."{c}" = "{ones[1]}"."{c}"   (one to one)')
    for d, cs in cols.items():
        dcol = next((c for c, t in cs.items() if re.search(r"date", t, re.I) and re.search(r"date_day|^date$|day$", c, re.I)), None)
        if dcol and re.search(r"date|calendar", d, re.I):
            for n, ocs in cols.items():
                if n == d:
                    continue
                for c, t in ocs.items():
                    if re.search(r"date|datetime", t, re.I) and not _KEYISH.search(c):
                        lines.append(f'"{d}"."{dcol}" = CAST("{n}"."{c}" AS DATE)   (calendar attributes such as month and weekday for "{n}")')
    return (("DATE TABLE HINTS" if dates_only else "JOIN HINTS (join only on these)") + "\n" + "\n".join(lines[:40])) if lines else ""


def parse_tiles(text: str) -> list[dict]:
    """Tiles from the model's reply: tolerant of ```json fences, prose around it and trailing commas."""
    m = re.search(r"```(?:json)?\s*\n(.*?)```", text, flags=re.S | re.I)
    body = m.group(1) if m else text
    i, j = body.find("["), body.rfind("]")
    if i < 0 or j <= i:
        return []
    raw = re.sub(r",\s*([\]}])", r"\1", body[i:j + 1])
    try:
        arr = json.loads(raw)
    except ValueError:
        return []
    out = []
    for o in arr if isinstance(arr, list) else []:
        if not isinstance(o, dict):
            continue
        ch = o.get("chart") or o.get("spec") or {}
        t = clean_tile({"title": o.get("title"), "sql": o.get("sql"), "spec": ch})
        if t:
            out.append(t)
    return out[:8]


_DASH_WORDS = re.compile(r"\bdash\s?board\b", re.I)
_DASH_VERBS = re.compile(r"\b(build|create|make|generate|give|design|produce|put together|draw|show|need|want|prepare|set up)\b", re.I)


def dashboard_target(question: str, tables: list[str]) -> dict | None:
    """{'table': name or None} when the question asks for a dashboard to be built, else None."""
    q = question.strip()
    if not _DASH_WORDS.search(q) or not _DASH_VERBS.search(q) or re.search(r"\b(explain|what is a|what's a|what does)\b", q, re.I):
        return None
    hit = [t for t in tables if re.search(rf"(?<![\w]){re.escape(t)}(?![\w])", q, re.I)]
    return {"table": hit[0] if hit else None}


# --------------------------------------------------------------------------- export
_PAGE_CSS = """
:root{--bg:#0e1014;--panel:#16191f;--panel2:#1b1f26;--line:#262a33;--line2:#646b7a;--text:#eceef2;--ink2:#b4b9c4;--mute:#8d93a0;--accent:#8b9bff;--drop:#1e2340;--onaccent:#0e1014;--ok:#45c47a;--err:#f0786a;--lineblue:#5aa9ef;
 --s1:#8b9bff;--s2:#5aa9ef;--s3:#3cc7c0;--s4:#e6a23c;--s5:#b99cf0;--s6:#9cc45a;--s7:#e07fb0;--s8:#8d93a0;--shadow:0 1px 2px rgba(0,0,0,.4);
 --font:"Segoe UI","Segoe UI Variable Text",system-ui,-apple-system,sans-serif;color-scheme:dark}
:root[data-theme=light]{--bg:#f4f5f7;--panel:#fff;--panel2:#f7f8fa;--line:#e4e6eb;--line2:#868c99;--text:#16191f;--ink2:#4a505c;--mute:#646a78;--accent:#3b4fd8;--drop:#eef0fd;--onaccent:#fff;--ok:#13753a;--err:#c0392b;--lineblue:#2f7fc1;
 --s1:#3b4fd8;--s2:#2f7fc1;--s3:#0f8b8d;--s4:#a85207;--s5:#7a4fb8;--s6:#5b8c2a;--s7:#b0457a;--s8:#646a78;--shadow:0 1px 2px rgba(16,24,40,.05),0 1px 3px rgba(16,24,40,.04);color-scheme:light}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 var(--font);-webkit-font-smoothing:antialiased;padding:28px}
.wrap{max-width:1240px;margin:0 auto;display:flex;flex-direction:column;gap:16px}
.eyebrow{font-size:10px;line-height:14px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--mute)}
.top{display:flex;justify-content:flex-end}
button{font:500 13px var(--font);color:var(--ink2);background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:0 12px;height:32px;cursor:pointer}
.hero{position:relative;background:var(--panel);border:1px solid var(--line);border-radius:16px;box-shadow:var(--shadow);padding:26px 30px 24px;overflow:hidden}
.hero::before{content:"";position:absolute;left:0;right:0;top:0;height:4px;background:linear-gradient(90deg,var(--accent),var(--lineblue))}
.hero .acc{color:var(--accent)}h1{margin:6px 0 0;font-size:32px;line-height:40px;font-weight:700;letter-spacing:-.01em}
.sub{color:var(--ink2);font-size:15px;margin-top:2px}.chips{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px}
.chips span{background:var(--panel2);border:1px solid var(--line);border-radius:999px;padding:2px 11px;font-size:12px;font-weight:600;color:var(--ink2)}
.hero hr{border:0;border-top:1px solid var(--line);margin:20px 0 16px}.hero p{margin:6px 0 0;font-size:15px;line-height:25px;color:var(--ink2);max-width:1020px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(240px,100%),1fr));gap:16px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow);padding:16px 20px;min-width:0}
.kpi:first-child{background:var(--drop);border-left:3px solid var(--accent)}.kpi:first-child .eyebrow{color:var(--accent)}
.kpi .val{font:700 30px/38px var(--font);font-variant-numeric:tabular-nums;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.kpi .note{color:var(--mute);font-size:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(430px,100%),1fr));gap:16px;align-items:stretch}
.tile{background:var(--panel);border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow);padding:18px 20px;min-width:0;display:flex;flex-direction:column}
.th{display:flex;gap:10px;align-items:flex-start;margin-bottom:6px}.num{flex:none;width:28px;height:28px;border-radius:8px;background:var(--accent);color:var(--onaccent);font:700 12px/28px var(--font);text-align:center}
.tile h3{margin:2px 0 0;font-size:15px;line-height:22px;font-weight:600}.insight{font-size:13.5px;line-height:20px;font-weight:500;color:var(--ink2);margin:0 0 8px;min-height:20px}
.viz{position:relative;height:300px;flex:none}.err{color:var(--err);font-size:13px}
.points{margin:12px 0 0;min-height:104px;padding:10px 14px;background:var(--panel2);border:1px solid var(--line);border-radius:10px;list-style:none;counter-reset:p}
.points li{counter-increment:p;display:grid;grid-template-columns:18px 1fr;gap:6px;font-size:12.5px;line-height:18px;color:var(--ink2);padding:2px 0}
.points li::before{content:counter(p);width:16px;height:16px;border-radius:50%;background:var(--panel);border:1px solid var(--line);font-size:10px;line-height:14px;text-align:center;color:var(--mute);margin-top:1px}
details{margin-top:auto;padding-top:10px}summary{cursor:pointer;color:var(--mute);font-size:12px}pre{margin:6px 0 0;padding:8px 10px;background:var(--bg);border:1px solid var(--line);border-radius:8px;overflow:auto;font:12px/1.5 ui-monospace,Consolas,monospace;white-space:pre-wrap}
.note{color:var(--mute);font-size:11px;margin-top:6px}
@media print{.top{display:none}body{padding:0}.tile,.kpi{break-inside:avoid}}
"""

_LABEL = {"bar": "Bar", "line": "Line", "area": "Area", "stacked": "Stacked bar", "scatter": "Scatter", "pie": "Share",
          "hist": "Histogram", "pareto": "Pareto", "box": "Box plot", "heatmap": "Heat map"}


def export_html(board: dict, results: list[dict], kpis: list[dict], charts_js: str) -> str:
    def safe(o) -> str:  # JSON that cannot close the script tag
        return json.dumps(o, default=str).replace("</", "<\\/").replace("<!--", "<\\!--")

    esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    title = board["title"]
    stamp = datetime.now().strftime("%b %d, %Y, %I:%M %p").replace(" 0", " ")
    cards = []
    for i, r in enumerate(results):
        body = f'<div class="err">{esc(r["error"])}</div>' if r.get("error") else f'<div class="viz" id="v{i}"></div>'
        ins = r.get("insight") or {}
        head = f'<div class="insight">{esc(ins.get("headline", ""))}</div>'
        pts = "".join(f"<li>{esc(p)}</li>" for p in ins.get("points", []))
        points = f'<ul class="points"><span class="eyebrow">Key insights</span>{pts}</ul>' if pts else ""
        note = f'<div class="note">{esc(r["note"])}</div>' if r.get("note") else ""
        cards.append(f'<section class="tile"><div class="th"><span class="num">{i + 1:02d}</span><div><div class="eyebrow">{esc(_LABEL.get(r["spec"].get("type"), ""))}</div>'
                     f'<h3>{esc(r["title"])}</h3></div></div>{head}{body}{points}{note}'
                     f'<details><summary>SQL</summary><pre>{esc(r["sql"])}</pre></details></section>')
    data = [{"i": i, "spec": r["spec"], "columns": r["columns"], "rows": r["rows"]} for i, r in enumerate(results) if not r.get("error")]
    tables = {m for r in results for m in re.findall(r'(?i)\b(?:from|join)\s+"?([\w .-]+?)"?(?=\s|$|\)|,)', r["sql"])}
    chips = [f"{len(results)} section{'s' if len(results) != 1 else ''}", f"{len(results)} visual{'s' if len(results) != 1 else ''}"] + \
            ([f"{len(tables)} dataset{'s' if len(tables) != 1 else ''}"] if tables else [])
    summary = f'<hr><div class="eyebrow">Executive summary</div><p>{esc(board["summary"])}</p>' if board.get("summary") else ""
    sub = f'<div class="sub">{esc(board["subtitle"])}</div>' if board.get("subtitle") else ""
    kp = "".join(f'<div class="kpi"><div class="eyebrow">{esc(k["label"])}</div><div class="val">{esc(k.get("text", "–"))}</div><div class="note">{esc(k.get("note", ""))}</div></div>' for k in kpis)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title><style>{_PAGE_CSS}</style>
<script>document.documentElement.dataset.theme=matchMedia("(prefers-color-scheme: light)").matches?"light":"dark"</script>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.7/dist/chart.umd.min.js"></script></head><body><div class="wrap">
<div class="top"><button id="t">Light / dark</button></div>
<section class="hero"><div class="eyebrow acc">Snapshot {stamp}</div><h1>{esc(title)}</h1>{sub}
<div class="chips">{''.join(f'<span>{esc(c)}</span>' for c in chips)}</div>{summary}</section>
{f'<div class="kpis">{kp}</div>' if kp else ''}
<div class="grid">{''.join(cards)}</div>
<div class="note">The data is inside this file; the chart library loads from the internet.</div></div>
<script>{charts_js}</script>
<script>
const TILES={safe(data)};
const draw=()=>TILES.forEach(t=>PQ.renderViz(document.getElementById('v'+t.i),{{...t.spec,title:null}},t.columns,t.rows));
document.getElementById('t').onclick=()=>{{const d=document.documentElement;d.dataset.theme=d.dataset.theme==='dark'?'light':'dark';PQ.rethemeAll()}};
if(window.Chart)draw();else document.querySelectorAll('.viz').forEach(v=>v.innerHTML='<div class="err">The chart library could not be loaded (no internet?).</div>');
</script></body></html>"""
