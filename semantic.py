"""Gold-layer business vocabulary: measures (a named, reusable calculation) and business names with synonyms for columns.
AI drafts wait for approval; only approved items reach the assistant, and a measure can be approved only while it runs."""
from __future__ import annotations

import json
import re
from pathlib import Path

LEN = {"name": 80, "expr": 400, "filter": 400, "desc": 300, "syn": 60}


def _s(x, n: int) -> str:
    return re.sub(r"\s+", " ", str(x or "")).strip()[:n]


def _syns(x) -> list[str]:
    items = re.split(r"[,;\n]", x) if isinstance(x, str) else (x or [])
    out, seen = [], set()
    for i in items:
        v = _s(i, LEN["syn"])
        if v and v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
    return out[:12]


def _mid(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "measure"


class Store:
    """semantic.json: {"measures": [{id, table, name, expr, filter, desc, syn, status, src}], "names": {table: {column: {label, syn, status, src}}}}."""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        ms = [m for m in (d.get("measures") if isinstance(d, dict) else None) or [] if isinstance(m, dict) and m.get("table") and m.get("name") and m.get("expr")]
        names = {t: {c: e for c, e in cs.items() if isinstance(e, dict) and (e.get("label") or e.get("syn"))}
                 for t, cs in ((d.get("names") if isinstance(d, dict) else None) or {}).items() if isinstance(cs, dict)}
        return {"measures": ms, "names": {t: c for t, c in names.items() if c}}

    def save(self, d: dict) -> None:
        self.path.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")

    # ---- measures
    def put_measure(self, table: str, name: str, expr: str, filt: str = "", desc: str = "", syn=None, status: str = "approved", src: str = "user", mid: str | None = None) -> dict:
        d = self.load()
        name = _s(name, LEN["name"])
        mid = mid or _mid(name)
        m = {"id": mid, "table": table, "name": name, "expr": _s(expr, LEN["expr"]), "filter": _s(filt, LEN["filter"]), "desc": _s(desc, LEN["desc"]),
             "syn": _syns(syn), "status": "draft" if status == "draft" else "approved", "src": src}
        d["measures"] = [x for x in d["measures"] if not (x["id"] == mid and x["table"] == table)] + [m]
        self.save(d)
        return m

    def delete_measure(self, table: str, mid: str) -> None:
        d = self.load()
        d["measures"] = [x for x in d["measures"] if not (x["id"] == mid and x["table"] == table)]
        self.save(d)

    def approve_measures(self, table: str, ids: list[str] | None = None) -> int:
        d, n = self.load(), 0
        for m in d["measures"]:
            if m["table"] == table and m["status"] == "draft" and (ids is None or m["id"] in ids):
                m["status"], n = "approved", n + 1
        self.save(d)
        return n

    # ---- business names
    def set_name(self, table: str, column: str, label: str, syn=None, status: str = "approved", src: str = "user") -> None:
        d = self.load()
        t = d["names"].setdefault(table, {})
        label, syn = _s(label, LEN["name"]), _syns(syn)
        if label or syn:
            t[column] = {"label": label, "syn": syn, "status": "draft" if status == "draft" else "approved", "src": src}
        else:
            t.pop(column, None)
        if not t:
            d["names"].pop(table, None)
        self.save(d)

    def approve_names(self, table: str, columns: list[str] | None = None) -> int:
        d, n = self.load(), 0
        for c, e in (d["names"].get(table) or {}).items():
            if e["status"] == "draft" and (columns is None or c in columns):
                e["status"], n = "approved", n + 1
        self.save(d)
        return n


def build_check_sql(table: str, expr: str, filt: str) -> str:
    if re.search(r";|--|/\*", expr + " " + filt):
        raise ValueError("Use a single expression, without semicolons or comments")
    if not expr.strip():
        raise ValueError("The expression is empty")
    t = table.replace('"', '""')
    return f'SELECT {expr} AS value FROM "{t}"' + (f" WHERE {filt}" if filt.strip() else "")


def parse_draft(reply: str) -> dict:
    """{"measures": [{name, expr, filter, description, synonyms}], "columns": {column: {label, synonyms}}} from the model's reply."""
    m = re.search(r"```(?:json)?\s*\n(.*?)```", reply, flags=re.S | re.I)
    body = m.group(1) if m else reply
    i, j = body.find("{"), body.rfind("}")
    if i < 0 or j <= i:
        return {"measures": [], "columns": {}}
    try:
        d = json.loads(re.sub(r",\s*([\]}])", r"\1", body[i:j + 1]))
    except ValueError:
        return {"measures": [], "columns": {}}
    ms = [{"name": _s(x.get("name"), LEN["name"]), "expr": _s(x.get("expr") or x.get("expression"), LEN["expr"]), "filter": _s(x.get("filter"), LEN["filter"]),
           "desc": _s(x.get("description"), LEN["desc"]), "syn": _syns(x.get("synonyms"))}
          for x in (d.get("measures") or []) if isinstance(x, dict) and x.get("name") and (x.get("expr") or x.get("expression"))]
    cols = {str(c): {"label": _s(v.get("label"), LEN["name"]), "syn": _syns(v.get("synonyms"))}
            for c, v in (d.get("columns") or {}).items() if isinstance(v, dict) and (v.get("label") or v.get("synonyms"))}
    return {"measures": ms, "columns": cols}


def prompt_block(measures: list[dict], names: dict[str, dict], question: str = "", budget: int = 4000) -> str:
    """Approved measures and business names as text for the assistant. Items the question mentions come first."""
    q = question.lower()
    hit = lambda words: any(w and w.lower() in q for w in words)
    ms = sorted([m for m in measures if m["status"] == "approved"], key=lambda m: not hit([m["name"]] + m["syn"]))
    lines, used = [], 0
    for m in ms:
        line = f'- {m["name"]}' + (f' (also called: {", ".join(m["syn"])})' if m["syn"] else "") + f' = {m["expr"]} on "{m["table"]}"' \
               + (f' WHERE {m["filter"]}' if m["filter"] else "") + (f'. {m["desc"]}' if m["desc"] else "")
        if used + len(line) > budget and lines:
            break
        lines.append(line)
        used += len(line)
    out = ("BUSINESS MEASURES (when a question asks for one of these, or a synonym, use exactly this expression and filter)\n" + "\n".join(lines)) if lines else ""
    nl = []
    for t, cs in names.items():
        for c, e in cs.items():
            if e["status"] != "approved":
                continue
            nl.append((not hit([e["label"]] + e["syn"]), f'- "{t}"."{c}" is called: {e["label"] or c}' + (f' (also: {", ".join(e["syn"])})' if e["syn"] else "")))
    nl.sort(key=lambda x: x[0])
    if nl:
        out += ("\n\n" if out else "") + "BUSINESS NAMES (what people call these columns; match their wording to the column)\n" + "\n".join(x[1] for x in nl[:60])
    return out
