"""Models: named SELECT queries kept as files, built in dependency order into Silver and Gold tables.

A model is `workspace/models/<layer>/<name>.sql` (plain SQL; it may name tables as `bronze.x`, `silver.y` or just `y`).
This module holds the parts that do not need the running app: reading references, ordering, tests, and the state file.
Building a model (run the SQL, write the Parquet file, register it) is done in app.py.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import polars as pl

LAYERS = ("silver", "gold")
_IDENT = r'(?:"(?:[^"]|"")+"|[A-Za-z_]\w*)'
_REF = re.compile(rf'\b(?:from|join)\s+(?:"?(?:bronze|silver|gold)"?\s*\.\s*)?({_IDENT})', re.I)
_CTE = re.compile(rf'(?:\bwith\s+(?:recursive\s+)?|,\s*)({_IDENT})\s*(?:\([^)]*\)\s*)?as\s*(?:not\s+materialized\s+)?\(', re.I)
_JUNK = re.compile(r"--[^\n]*|/\*.*?\*/|'(?:[^']|'')*'", re.S)


def _unq(s: str) -> str:
    return s[1:-1].replace('""', '"') if s.startswith('"') else s


def deps_of(sql: str, known: set[str]) -> list[str]:
    """Tables or models that the query reads (in order of first use). Names inside CTEs and string literals are ignored."""
    s = _JUNK.sub(" ", sql)
    ctes = {_unq(m.group(1)).lower() for m in _CTE.finditer(s)}
    by_lower = {k.lower(): k for k in known}
    out: list[str] = []
    for m in _REF.finditer(s):
        n = _unq(m.group(1))
        if n.lower() in ctes:
            continue
        real = n if n in known else by_lower.get(n.lower())
        if real and real not in out:
            out.append(real)
    return out


def build_order(graph: dict[str, list[str]]) -> list[str]:
    """Models in an order where every model comes after the models it reads. Raises ValueError on a cycle."""
    deps = {m: [d for d in ds if d in graph] for m, ds in graph.items()}
    order, done, visiting = [], set(), []

    def visit(m: str):
        if m in done:
            return
        if m in visiting:
            raise ValueError("These models read each other in a circle: " + " → ".join(visiting[visiting.index(m):] + [m]))
        visiting.append(m)
        for d in deps[m]:
            visit(d)
        visiting.pop()
        done.add(m)
        order.append(m)
    for m in graph:
        visit(m)
    return order


def downstream_of(name: str, graph: dict[str, list[str]]) -> list[str]:
    """Every model that reads `name`, directly or through other models."""
    out: list[str] = []
    grew = True
    seen = {name}
    while grew:
        grew = False
        for m, ds in graph.items():
            if m not in seen and any(d in seen for d in ds):
                seen.add(m)
                out.append(m)
                grew = True
    return out


def fold(old_sql: str, new_sql: str, name: str) -> str:
    """The query for a model that is extended: `new_sql` reads the model's own output (FROM name), so the model's current
    definition goes in front as a CTE with the same name. The result keeps every earlier step and adds the new ones."""
    cte = f'"{name}" AS (\n{old_sql.strip().rstrip(";")}\n)'
    m = re.match(r"\s*with\s+(recursive\s+)?", new_sql, flags=re.I)
    if m:
        return new_sql[:m.end()] + cte + ",\n" + new_sql[m.end():].lstrip()
    return f"WITH {cte}\n{new_sql.strip()}"


# --------------------------------------------------------------------------- tests (checked on the built table)
_KEY = re.compile(r"(^|_)(id|key|code|number|num|no)$|id$", re.I)


def suggest_tests(df: pl.DataFrame, limit: int = 6) -> list[dict]:
    """not_null / unique for columns that look like keys and already satisfy it."""
    out = []
    for c in df.columns:
        if not _KEY.search(c) or df[c].dtype.is_nested() or not df.height:
            continue
        if df[c].null_count() == 0:
            out.append({"test": "not_null", "column": c})
            if df[c].n_unique() == df.height:
                out.append({"test": "unique", "column": c})
    return out[:limit]


def run_tests(df: pl.DataFrame, tests: list[dict]) -> list[dict]:
    res = []
    for t in tests:
        c, kind = t.get("column"), t.get("test")
        if c not in df.columns or kind not in ("not_null", "unique"):
            res.append({**t, "ok": False, "failing": None, "note": "column or test not found"})
            continue
        bad = df[c].null_count() if kind == "not_null" else df.height - df[c].drop_nulls().n_unique()
        res.append({"test": kind, "column": c, "ok": bad == 0, "failing": int(bad)})
    return res


# --------------------------------------------------------------------------- files and state
class Store:
    def __init__(self, root: Path):
        self.root = root
        self.state_file = root / "_state.json"

    def sql_path(self, layer: str, name: str) -> Path:
        return self.root / layer / f"{name}.sql"

    def state(self) -> dict:
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def save_state(self, st: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(st, indent=1), encoding="utf-8")

    def read_sql(self, layer: str, name: str) -> str:
        p = self.sql_path(layer, name)
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def write_sql(self, layer: str, name: str, sql: str) -> None:
        p = self.sql_path(layer, name)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(sql.strip().rstrip(";") + "\n", encoding="utf-8")

    def delete_sql(self, layer: str, name: str) -> None:
        self.sql_path(layer, name).unlink(missing_ok=True)
