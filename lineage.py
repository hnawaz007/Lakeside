"""Column-level lineage for models, via sqlglot. Output shape follows dbt-style column lineage:
   {output column: [{"model": upstream table/model, "column": upstream column, "transformation": kind}]}
kind is one of passthrough | rename | aggregated | derived | unknown."""
from __future__ import annotations

import re

import sqlglot
from sqlglot import exp
from sqlglot.lineage import lineage

_cache: dict[tuple, list[dict]] = {}


def _kind(computed, out_col: str, src_col: str) -> str:
    if computed is None:
        return "passthrough" if src_col.lower() == out_col.lower() else "rename"
    if computed.find(exp.AggFunc) or computed.find(exp.Window):
        return "aggregated"
    return "derived"


def _leaf_col(name: str) -> str:
    return name.rsplit(".", 1)[-1].strip('"').strip("`")


def _paths(node, path=()):
    path = path + (node,)
    if not node.downstream:
        yield path
    for d in node.downstream:
        yield from _paths(d, path)


def _computed(path):
    """The first step on the way down that actually computes something (not just a column reference)."""
    for n in path:
        e = n.expression
        e = e.this if isinstance(e, exp.Alias) else e
        if not (isinstance(e, (exp.Column, exp.Star, exp.Table)) or e is None):
            return e
    return None


def _expr_text(e, real: dict[str, str]) -> str:
    e = e.copy()
    for c in list(e.find_all(exp.Column)):
        c.set("table", None)
        c.this.set("this", real.get(c.name.lower(), c.name))
    txt = re.sub(r"\s+", " ", e.sql(dialect="duckdb")).strip()
    return txt if len(txt) <= 400 else txt[:397] + "…"


def trace(sql: str, out_cols: list[str], schema: dict[str, list[str]]) -> dict[str, list[dict]]:
    """schema: real table/model name -> its real column names (used to expand `*` and to restore the original capitalisation)."""
    key = (sql, tuple(out_cols), tuple((t, tuple(c)) for t, c in sorted(schema.items())))
    if key in _cache:
        return _cache[key]
    tabs = {t.lower(): t for t in schema}
    cols = {t.lower(): {c.lower(): c for c in cs} for t, cs in schema.items()}
    sg = {t: {c: "text" for c in cs} for t, cs in schema.items()}
    real = {c.lower(): c for cs in schema.values() for c in cs} | {c.lower(): c for c in out_cols}
    result: dict[str, list[dict]] = {}
    for col in out_cols:
        found: list[dict] = []
        try:
            node = lineage(col, sql, schema=sg, dialect="duckdb")
            for path in _paths(node):
                leaf = path[-1]
                if not isinstance(leaf.source, exp.Table):
                    continue
                t = tabs.get(leaf.source.name.lower())
                if not t:
                    continue
                c = cols[t.lower()].get(_leaf_col(leaf.name).lower(), _leaf_col(leaf.name))
                comp = _computed(path)
                dep = {"model": t, "column": c, "transformation": _kind(comp, col, c), "expr": _expr_text(comp, real) if comp is not None else None}
                if dep not in found:
                    found.append(dep)
        except Exception:
            found = []
        result[col] = found
    if len(_cache) > 200:
        _cache.clear()
    _cache[key] = result
    return result
