"""Automated exploratory data analysis with Polars: exact numbers, computed section by section.

iter_sections() yields ("phase", text) before each step and ("section", {...}) as results become available.
A section is {"title", "df", "note", "chart"} where chart is {"type","x","y","title"} drawn from that section's own table.
"""
from __future__ import annotations

import math
import re

import polars as pl

SEV = {"high": "🔴 high", "medium": "🟠 medium", "info": "🔵 info"}
SEV_ORDER = {"high": 0, "medium": 1, "info": 2}
KEYISH = re.compile(r"(id|guid|uuid|key)$", re.I)


def key_like(name: str) -> bool:
    return bool(KEYISH.search(name))


def _r(x, nd=4):
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return round(f, nd) if math.isfinite(f) else None


def _is_numeric(t) -> bool:
    return t.is_numeric() and t != pl.Boolean


def _is_date(t) -> bool:
    return t == pl.Date or t == pl.Datetime


def overview(df: pl.DataFrame, name: str, total: int, sampled: bool) -> dict:
    n, w = df.shape
    try:
        dups = n - df.n_unique()
    except Exception:
        dups = None
    complete = df.drop_nulls().height
    kinds = {"numeric": 0, "text": 0, "date/time": 0, "other": 0}
    for t in df.schema.values():
        kinds["numeric" if _is_numeric(t) else "date/time" if _is_date(t) else "text" if t == pl.String else "other"] += 1
    rows = [("Rows", f"{total:,}"), ("Columns", f"{w}"),
            ("Column types", ", ".join(f"{v} {k}" for k, v in kinds.items() if v)),
            ("Fully complete rows", f"{complete:,} ({complete / n * 100:.1f}%)" if n else "0"),
            ("Duplicate rows", f"{dups:,}" if dups is not None else "n/a"),
            ("Size in memory", f"{df.estimated_size('mb'):.1f} MB")]
    if sampled:
        rows.insert(1, ("Analysed", f"a random sample of {n:,} rows (the table is larger)"))
    return {"title": f'Overview of "{name}"', "df": pl.DataFrame({"metric": [r[0] for r in rows], "value": [r[1] for r in rows]}),
            "note": None, "chart": None}


def quality(df: pl.DataFrame) -> dict:
    rows: list[tuple[str, str, str, str]] = []
    n = df.height
    for c, t in df.schema.items():
        s = df[c]
        nulls = s.null_count()
        if n == 0:
            continue
        pct = nulls / n * 100
        if nulls == n:
            rows.append((c, "all values missing", "100% null", "high"))
            continue
        if pct >= 20:
            rows.append((c, "many missing values", f"{pct:.1f}% null ({nulls:,} rows)", "high" if pct >= 50 else "medium"))
        elif pct >= 1:
            rows.append((c, "some missing values", f"{pct:.1f}% null ({nulls:,} rows)", "info"))
        if t.is_nested():
            continue
        v = s.drop_nulls()
        nu = v.n_unique()
        if nu == 1 and n > 1:
            rows.append((c, "constant column", f"every value is {str(v[0])[:40]!r}", "medium"))
        if nu == n and nulls == 0 and n > 1 and (t.is_integer() or t == pl.String):
            rows.append((c, "unique in every row", "possible key column", "info"))
        if t == pl.String:
            stripped = v.str.strip_chars()
            blank = int((stripped == "").sum())
            spaces = int((v != stripped).sum()) - blank
            if blank:
                rows.append((c, "blank text values", f"{blank:,} empty strings (treat as missing?)", "medium"))
            if spaces > 0:
                rows.append((c, "stray spaces", f"{spaces:,} values with leading/trailing spaces", "medium"))
            sample = v.head(2000)
            if sample.len() and nu > 1:
                as_num = sample.cast(pl.Float64, strict=False).drop_nulls().len()
                if as_num / sample.len() > 0.95:
                    rows.append((c, "numbers stored as text", "cast to a numeric type before analysing", "medium"))
                else:
                    try:
                        as_date = sample.str.to_date(strict=False).drop_nulls().len()
                    except Exception:
                        as_date = 0
                    if as_date / sample.len() > 0.95:
                        rows.append((c, "dates stored as text", "cast to a date type for time analysis", "medium"))
        elif _is_numeric(t):
            zeros = int((s == 0).sum())
            if nu > 1 and zeros / n > 0.5:
                rows.append((c, "mostly zeros", f"{zeros / n * 100:.0f}% of rows are 0", "info"))
            if t.is_float():
                bad = int(s.is_nan().sum() + s.is_infinite().sum())
                if bad:
                    rows.append((c, "NaN / infinite values", f"{bad:,} rows", "medium"))
    try:
        dups = n - df.n_unique() if n else 0
    except Exception:
        dups = 0
    if dups:
        pct = dups / n * 100
        rows.append(("(whole table)", "duplicate rows", f"{dups:,} rows ({pct:.1f}%) are exact copies of another row; may be legitimate repeats", "high" if pct >= 10 else "medium"))
    if not rows:
        rows = [("(all columns)", "no obvious issues", "no missing, constant or malformed columns found", "info")]
    rows.sort(key=lambda r: SEV_ORDER[r[3]])
    out = pl.DataFrame({"severity": [SEV[r[3]] for r in rows], "column": [r[0] for r in rows],
                        "issue": [r[1] for r in rows], "detail": [r[2] for r in rows]})
    return {"title": "Data quality checks", "df": out, "note": "Sorted by severity.", "chart": None}


def numeric_summary(df: pl.DataFrame) -> dict | None:
    rows = []
    for c, t in df.schema.items():
        if not _is_numeric(t):
            continue
        v = df[c].drop_nulls().cast(pl.Float64)
        if v.len() == 0:
            continue
        q1, q3 = v.quantile(0.25), v.quantile(0.75)
        iqr = (q3 - q1) if q1 is not None and q3 is not None else 0
        out = int(((v < q1 - 1.5 * iqr) | (v > q3 + 1.5 * iqr)).sum()) if iqr else 0
        rows.append({"column": c, "count": v.len(), "mean": _r(v.mean()), "std": _r(v.std()), "min": _r(v.min()),
                     "p25": _r(q1), "median": _r(v.median()), "p75": _r(q3), "max": _r(v.max()),
                     "skew": _r(v.skew(), 2), "outliers": out, "outlier_pct": _r(out / v.len() * 100, 2)})
        if len(rows) >= 25:
            break
    if not rows:
        return None
    return {"title": "Numeric columns", "df": pl.DataFrame(rows),
            "note": "Outliers use the 1.5×IQR rule. Skew far from 0 means a lopsided distribution.", "chart": None}


def histogram(df: pl.DataFrame, c: str, bins: int = 15) -> dict | None:
    v = df[c].drop_nulls().cast(pl.Float64)
    v = v.filter(v.is_finite())
    if v.len() < 2:
        return None
    lo, hi = float(v.min()), float(v.max())
    if lo == hi:
        return None
    w = (hi - lo) / bins
    idx = ((v - lo) / w).floor().cast(pl.Int32).clip(0, bins - 1)
    counts = idx.value_counts()
    cnt = {int(i): int(n) for i, n in zip(counts[idx.name].to_list(), counts["count"].to_list())}
    fmt = (lambda x: f"{x:,.0f}") if hi - lo >= 50 else (lambda x: f"{x:,.2f}")
    out = pl.DataFrame({"range": [f"{fmt(lo + i * w)} – {fmt(lo + (i + 1) * w)}" for i in range(bins)],
                        "count": [cnt.get(i, 0) for i in range(bins)]})
    return {"title": f"Distribution of {c}", "df": out, "note": None,
            "chart": {"type": "bar", "x": "range", "y": "count", "title": f"Distribution of {c}"}}


def categorical(df: pl.DataFrame, c: str) -> dict | None:
    s = df[c].drop_nulls()
    if s.len() == 0:
        return None
    vc = s.cast(pl.String).value_counts(sort=True).head(10)
    n = s.len()
    out = pl.DataFrame({"value": vc[c].to_list(), "count": vc["count"].to_list()})
    out = out.with_columns((pl.col("count") / n * 100).round(1).alias("share_pct"))
    return {"title": f"Top values of {c}", "df": out,
            "note": f"{s.n_unique():,} distinct values" + (" (showing the 10 most common)" if s.n_unique() > 10 else ""),
            "chart": {"type": "bar", "x": "value", "y": "count", "title": f"Top values of {c}"}}


def time_trend(df: pl.DataFrame) -> dict | None:
    dcol = next((c for c, t in df.schema.items() if _is_date(t)), None)
    if not dcol:
        return None
    d = df[dcol].drop_nulls()
    if d.len() < 2:
        return None
    lo, hi = d.min(), d.max()
    span = (hi - lo).days if hasattr(hi - lo, "days") else 0
    every, fmt = (("1y", "%Y") if span > 3650 else ("1mo", "%Y-%m") if span > 60 else ("1w", "%Y-%m-%d") if span > 14 else ("1d", "%Y-%m-%d"))
    measure = None
    cands = [c for c, t in df.schema.items() if _is_numeric(t) and not key_like(c) and df[c].n_unique() > 10]
    for c in cands:
        if re.search(r"amount|sales|revenue|total|price|cost|qty|quantity", c, re.I):
            measure = c
            break
    measure = measure or (cands[0] if cands else None)
    agg = [pl.len().alias("rows")] + ([pl.col(measure).sum().alias(f"sum_{measure}")] if measure else [])
    out = (df.select([dcol] + ([measure] if measure else [])).drop_nulls(dcol).sort(dcol)
           .group_by_dynamic(dcol, every=every).agg(agg)
           .with_columns(pl.col(dcol).dt.strftime(fmt).alias("period")).drop(dcol))
    out = out.select(["period"] + [c for c in out.columns if c != "period"])
    ycol = f"sum_{measure}" if measure else "rows"
    return {"title": f"Trend over time ({dcol})", "df": out,
            "note": f"{lo} to {hi}, grouped by {every.replace('1', '').replace('mo', 'month').replace('y', 'year').replace('w', 'week').replace('d', 'day')}.",
            "chart": {"type": "line", "x": "period", "y": ycol, "title": f"{ycol} by {dcol}"}}


def correlations(df: pl.DataFrame) -> dict | None:
    cols = [c for c, t in df.schema.items() if _is_numeric(t) and not key_like(c) and df[c].n_unique() > 1][:12]
    if len(cols) < 2:
        return None
    exprs, names = [], []
    for i, a in enumerate(cols):
        for b in cols[i + 1:]:
            exprs.append(pl.corr(pl.col(a), pl.col(b)).alias(f"{len(names)}"))
            names.append((a, b))
    r = df.select(exprs).row(0)
    pairs = [(a, b, v) for (a, b), v in zip(names, r) if v is not None and math.isfinite(v)]
    pairs.sort(key=lambda p: -abs(p[2]))
    pairs = [p for p in pairs if abs(p[2]) >= 0.2][:15]
    if not pairs:
        return {"title": "Correlations", "df": pl.DataFrame({"result": ["No numeric pair has |correlation| ≥ 0.2"]}), "note": None, "chart": None}
    strength = lambda v: "strong" if abs(v) >= 0.7 else "moderate" if abs(v) >= 0.4 else "weak"
    out = pl.DataFrame({"column_a": [p[0] for p in pairs], "column_b": [p[1] for p in pairs],
                        "correlation": [round(p[2], 3) for p in pairs], "strength": [strength(p[2]) for p in pairs]})
    return {"title": "Correlations between numeric columns", "df": out,
            "note": "Pearson correlation; ID-like columns are left out. Correlation is not causation.", "chart": None}


def iter_sections(df: pl.DataFrame, name: str, total: int, sampled: bool):
    yield "phase", "Counting rows, duplicates and column types…"
    yield "section", overview(df, name, total, sampled)
    yield "phase", "Checking data quality…"
    yield "section", quality(df)
    yield "phase", "Summarising numeric columns…"
    ns = numeric_summary(df)
    if ns:
        yield "section", ns
    yield "phase", "Drawing distributions…"
    drawn = 0
    for c, t in df.schema.items():
        if drawn >= 4:
            break
        if _is_numeric(t) and not key_like(c) and df[c].n_unique() > 8:
            h = histogram(df, c)
            if h:
                drawn += 1
                yield "section", h
    yield "phase", "Counting the most common values…"
    cands = []
    for c, t in df.schema.items():
        if t in (pl.String, pl.Categorical) and not key_like(c):
            nu = df[c].drop_nulls().n_unique()
            if 2 <= nu <= max(50, df.height // 2) and nu < 0.5 * max(df.height, 1):   # skip near-unique text (names, addresses, GUIDs)
                cands.append((nu, c))
    for _, c in sorted(cands)[:4]:                      # the four lowest-cardinality text columns
        sec = categorical(df, c)
        if sec:
            yield "section", sec
    yield "phase", "Looking for time trends…"
    tt = time_trend(df)
    if tt:
        yield "section", tt
    yield "phase", "Measuring correlations…"
    co = correlations(df)
    if co:
        yield "section", co


def suggest_followups(df: pl.DataFrame | None) -> list[str]:
    """Deterministic next questions from the shape of a result, for when the model gives none."""
    if df is None or df.width == 0:
        return []
    cats, nums, dates = [], [], []
    for c, t in df.schema.items():
        if _is_date(t):
            dates.append(c)
        elif _is_numeric(t) and not key_like(c):
            nums.append(c)
        elif t == pl.String and not key_like(c):
            try:
                if 2 <= df[c].n_unique() <= 50:
                    cats.append(c)
            except Exception:
                pass
    out = []
    if dates and nums:
        out.append(f"How has {nums[0]} changed over time?")
    if cats and nums:
        out.append(f"Which {cats[0]} has the lowest {nums[0]}?")
    if len(cats) > 1 and nums:
        out.append(f"Break down {nums[0]} by {cats[1]}")
    elif cats and len(nums) > 1:
        out.append(f"How does {nums[1]} compare across {cats[0]}?")
    if nums:
        out.append(f"Are there any outliers in {nums[0]}?")
    return out[:3]
