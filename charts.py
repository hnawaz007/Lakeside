"""Chart data preparation. The browser draws; this module does the statistics, exactly, with Polars.

A chart spec is {"type", "x", "y", "series", "title", "bins"}.
  bar / line / area / stacked / scatter / pie : the result rows are plotted as they are (first 5,000).
  hist    x = numeric column                    -> [bin, count]
  pareto  x = category, y = value               -> [x, y, cum_pct]       (top 20, rest lumped into "Other")
  box     y = numeric, x = optional group       -> [x, lo, q1, median, q3, hi, n, outliers]
  heatmap x = column, series = second column,
          y = optional value (summed; else rows are counted) -> [x, series, value]
"""
from __future__ import annotations

import math

import polars as pl

CLASSIC = {"bar", "line", "area", "stacked", "scatter", "pie"}
PREPARED = {"hist", "pareto", "box", "heatmap"}
TYPES = CLASSIC | PREPARED
MAX_POINTS = 5000
MAX_GROUPS = 12        # box plot groups
MAX_AXIS = 25          # heat-map categories per axis
PARETO_BARS = 20


def _num(df: pl.DataFrame, col: str | None) -> bool:
    return bool(col) and col in df.columns and df[col].dtype.is_numeric()


def valid_spec(df: pl.DataFrame, spec: dict | None) -> dict | None:
    """A cleaned copy of the spec if its columns exist and suit the chart type, else None."""
    if not isinstance(spec, dict):
        return None
    t = spec.get("type")
    if t not in TYPES:
        return None
    cols = set(df.columns)
    x, y, s = spec.get("x") or None, spec.get("y") or None, spec.get("series") or None
    for c in (x, y, s):
        if c is not None and c not in cols:
            return None
    ok = True
    if t == "hist":
        ok = _num(df, x)
    elif t == "box":
        ok = _num(df, y)
    elif t == "heatmap":
        ok = bool(x and s and x != s)
    elif t == "pareto":
        ok = bool(x and _num(df, y))
    elif t == "pie":
        ok = bool(x and y)
    else:
        ok = bool(x and y)
    if not ok:
        return None
    out = {"type": t, "x": x, "y": y, "series": s if t in ("bar", "line", "area", "stacked", "scatter", "heatmap") else None,
           "title": str(spec.get("title") or "")[:120] or None}
    if t in ("bar", "stacked") and spec.get("orient") in ("h", "v"):
        out["orient"] = spec["orient"]
    if t == "hist" and spec.get("bins"):
        try:
            out["bins"] = max(3, min(80, int(spec["bins"])))
        except (TypeError, ValueError):
            pass
    return out


def _fmt(v: float) -> str:
    a = abs(v)
    if a >= 1e9:
        return f"{v / 1e9:.3g}B"
    if a >= 1e6:
        return f"{v / 1e6:.3g}M"
    if a >= 1e4:
        return f"{v / 1e3:.3g}K"
    if a >= 100:
        return f"{v:.0f}"
    return f"{v:.3g}"


def hist(df: pl.DataFrame, x: str, bins: int | None = None) -> pl.DataFrame:
    s = df[x].drop_nulls().cast(pl.Float64)
    s = s.filter(s.is_finite())
    n = s.len()
    if n == 0:
        return pl.DataFrame({"bin": [], "count": []}, schema={"bin": pl.String, "count": pl.Int64})
    lo, hi = float(s.min()), float(s.max())
    if lo == hi:
        return pl.DataFrame({"bin": [_fmt(lo)], "count": [n]}, schema={"bin": pl.String, "count": pl.Int64})
    k = bins or min(40, max(8, math.ceil(math.log2(n) + 1)))
    w = (hi - lo) / k
    idx = ((s - lo) / w).floor().clip(0, k - 1).cast(pl.Int64)
    counts = idx.value_counts().to_dict(as_series=False)
    have = dict(zip(counts[idx.name], counts["count"]))
    labels = [f"{_fmt(lo + i * w)} – {_fmt(lo + (i + 1) * w)}" for i in range(k)]
    return pl.DataFrame({"bin": labels, "count": [have.get(i, 0) for i in range(k)]}, schema={"bin": pl.String, "count": pl.Int64})


def pareto(df: pl.DataFrame, x: str, y: str) -> pl.DataFrame:
    g = (df.select(pl.col(x).cast(pl.String).fill_null("(null)").alias(x), pl.col(y).cast(pl.Float64).alias(y))
           .group_by(x).agg(pl.col(y).sum()).sort(y, descending=True))
    if g.height > PARETO_BARS:
        head, tail = g.head(PARETO_BARS), g.tail(g.height - PARETO_BARS)
        g = pl.concat([head, pl.DataFrame({x: ["Other"], y: [float(tail[y].sum())]}, schema=head.schema)])
    total = float(g[y].sum()) or 1.0
    return g.with_columns((pl.col(y).cum_sum() / total * 100).round(2).alias("cum_pct"))


def box(df: pl.DataFrame, y: str, x: str | None) -> pl.DataFrame:
    if x:
        d = df.select(pl.col(x).cast(pl.String).fill_null("(null)").alias("g"), pl.col(y).cast(pl.Float64).alias("v"))
    else:
        d = df.select(pl.lit(y).alias("g"), pl.col(y).cast(pl.Float64).alias("v"))
    d = d.drop_nulls("v").filter(pl.col("v").is_finite())
    keep = d.group_by("g").len().sort("len", descending=True).head(MAX_GROUPS)["g"]
    d = d.filter(pl.col("g").is_in(keep))
    st = d.group_by("g").agg(pl.col("v").quantile(0.25).alias("q1"), pl.col("v").quantile(0.5).alias("median"),
                             pl.col("v").quantile(0.75).alias("q3"), pl.len().alias("n"))
    d = d.join(st, on="g").with_columns(iqr=pl.col("q3") - pl.col("q1"))
    inside = d.filter((pl.col("v") >= pl.col("q1") - 1.5 * pl.col("iqr")) & (pl.col("v") <= pl.col("q3") + 1.5 * pl.col("iqr")))
    wh = inside.group_by("g").agg(pl.col("v").min().alias("lo"), pl.col("v").max().alias("hi"), pl.len().alias("k"))
    out = (st.join(wh, on="g", how="left").with_columns(outliers=pl.col("n") - pl.col("k").fill_null(0))
             .select(pl.col("g").alias(x or y), "lo", "q1", "median", "q3", "hi", "n", "outliers").sort("median", descending=True))
    return out


def heatmap(df: pl.DataFrame, x: str, s: str, y: str | None) -> pl.DataFrame:
    base = df.select(pl.col(x).alias("a"), pl.col(s).alias("b"),
                     (pl.col(y).cast(pl.Float64) if y and _num(df, y) else pl.lit(1.0)).alias("v"))

    def axis(col: str) -> list:
        tot = base.group_by(col).agg(pl.col("v").sum().alias("t"))
        dt = base.schema[col]
        top = tot.sort("t", descending=True).head(MAX_AXIS)
        return top.sort(col)[col].to_list() if (dt.is_numeric() or dt.is_temporal()) else top[col].to_list()

    xa, ya = axis("a"), axis("b")
    g = base.filter(pl.col("a").is_in(xa) & pl.col("b").is_in(ya)).group_by("a", "b").agg(pl.col("v").sum())
    oa = {v: i for i, v in enumerate(xa)}
    ob = {v: i for i, v in enumerate(ya)}
    g = (g.with_columns(pl.col("a").replace_strict(oa, return_dtype=pl.Int64).alias("_i"),
                        pl.col("b").replace_strict(ob, return_dtype=pl.Int64).alias("_j"))
           .sort("_j", "_i").drop("_i", "_j")
           .with_columns(pl.col("a").cast(pl.String).fill_null("(null)"), pl.col("b").cast(pl.String).fill_null("(null)")))
    return g.rename({"a": x, "b": s, "v": y if y and _num(df, y) else "rows"})


def prepare(df: pl.DataFrame, spec: dict) -> tuple[pl.DataFrame, str]:
    """(frame to send to the browser, short note). `spec` must come from valid_spec."""
    t = spec["type"]
    if t == "hist":
        return hist(df, spec["x"], spec.get("bins")), f"{df.height:,} values in bins"
    if t == "pareto":
        return pareto(df, spec["x"], spec["y"]), ""
    if t == "box":
        return box(df, spec["y"], spec.get("x")), f"{df.height:,} values; whiskers reach 1.5×IQR"
    if t == "heatmap":
        return heatmap(df, spec["x"], spec["series"], spec.get("y")), ""
    if df.height > MAX_POINTS:
        return df.head(MAX_POINTS), f"Charting the first {MAX_POINTS:,} of {df.height:,} rows. Aggregate in SQL for the full picture."
    return df, ""
