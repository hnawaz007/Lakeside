"""Trust in Ask: which joins an answer's SQL used (and whether the ERD knows them), and the question/SQL pairs the user confirmed were right."""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope


def joins_in(sql: str) -> list[tuple[str, str, str, str]]:
    """Column pairs a query equates across two tables: join conditions, USING, and WHERE a.x = b.y. [(table, column, table, column)].
    Only tables that are real (not CTEs or sub-queries) and columns written with a table or alias are found."""
    try:
        tree = sqlglot.parse_one(sql, dialect="duckdb")
        scopes = traverse_scope(tree)
    except Exception:
        return []
    out: list[tuple[str, str, str, str]] = []
    for sc in scopes:
        real = {alias: src.name for alias, src in sc.sources.items() if isinstance(src, exp.Table)}
        sel = sc.expression
        if not isinstance(sel, exp.Select):
            continue
        conds = [j.args["on"] for j in sel.args.get("joins") or [] if j.args.get("on")]
        if sel.args.get("where"):
            conds.append(sel.args["where"].this)
        for c in conds:
            for eq in c.find_all(exp.EQ):
                a, b = eq.left, eq.right
                if isinstance(a, exp.Column) and isinstance(b, exp.Column) and a.table in real and b.table in real and real[a.table] != real[b.table]:
                    out.append((real[a.table], a.name, real[b.table], b.name))
        for j in sel.args.get("joins") or []:       # JOIN t USING (col): the column joins the new table to the one before it
            using = [u.name for u in j.args.get("using") or []]
            t = j.this if isinstance(j.this, exp.Table) else None
            prev = [n for n in real.values() if t is not None and n != t.name]
            if using and t is not None and prev:
                out += [(prev[0], u, t.name, u) for u in using]
    seen, uniq = set(), []
    for a, ac, b, bc in out:
        k = frozenset(((a.lower(), ac.lower()), (b.lower(), bc.lower())))
        if k not in seen:
            seen.add(k)
            uniq.append((a, ac, b, bc))
    return uniq


def tables_in(sql: str) -> set[str]:
    """Real table names a query reads (CTE names left out), lower-cased."""
    try:
        tree = sqlglot.parse_one(sql, dialect="duckdb")
    except Exception:
        return set()
    ctes = {c.alias.lower() for c in tree.find_all(exp.CTE)}
    return {t.name.lower() for t in tree.find_all(exp.Table) if t.name and t.name.lower() not in ctes}


_STOP = set("the and for are was with that this from have has per each all any how what which who when where why into than then them their there about show give list get can you your our out not but its did does".split())


def _words(q: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]{3,}", q.lower()) if w not in _STOP}


class Examples:
    """Question and SQL pairs the user marked as right. They go into later prompts when a new question is similar."""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> list[dict]:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return []
        return [e for e in d if isinstance(e, dict) and e.get("question") and e.get("sql")] if isinstance(d, list) else []

    def _save(self, items: list[dict]) -> None:
        self.path.write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")

    def add(self, question: str, sql: str) -> dict:
        items, q, s = self.load(), question.strip(), sql.strip().rstrip(";")
        for e in items:
            if e["question"].strip().lower() == q.lower() and e["sql"].strip().rstrip(";") == s:
                return e
        e = {"id": uuid.uuid4().hex[:10], "question": q[:500], "sql": s[:6000], "saved": int(time.time())}
        self._save(([e] + items)[:200])
        return e

    def delete(self, eid: str) -> bool:
        items = self.load()
        keep = [e for e in items if e["id"] != eid]
        if len(keep) == len(items):
            return False
        self._save(keep)
        return True

    def pick(self, question: str, tables: set[str], k: int = 3) -> list[dict]:
        """The saved examples most like this question, using only tables that still exist."""
        qw, scored = _words(question), []
        if not qw:
            return []
        for e in self.load():
            ew = _words(e["question"])
            shared = len(qw & ew)
            score = shared / len(qw | ew) if ew else 0
            if (shared >= 2 or score >= 0.5) and score >= 0.25 and tables_in(e["sql"]) <= tables:
                scored.append((score, e["saved"], e))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [e for _, _, e in scored[:k]]
