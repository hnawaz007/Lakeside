"""Documentation: descriptions of tables and columns, dbt style. AI drafts wait for the user's approval; only approved text reaches the assistant.
A column description carries down to models that pass the column through or rename it, unless the model's column has its own."""
from __future__ import annotations

import json
import re
from pathlib import Path

MAX_LEN = 600            # one description, in characters, as stored
PROMPT_LEN = 220         # one description, as the assistant sees it


def _clean(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:MAX_LEN]


def _entry(text, status: str, src: str) -> dict | None:
    t = _clean(text)
    return {"text": t, "status": "draft" if status == "draft" else "approved", "src": src} if t else None


class Store:
    """docs.json: {"tables": {table: {"desc": entry | None, "cols": {column: entry}}}}, an entry being {text, status: approved | draft, src: user | ai | dbt}."""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        out: dict = {}
        for t, v in ((d.get("tables") if isinstance(d, dict) else None) or {}).items():
            if not isinstance(v, dict):
                continue
            cols = {c: e for c, e in (v.get("cols") or {}).items() if isinstance(e, dict) and e.get("text")}
            desc = v.get("desc") if isinstance(v.get("desc"), dict) and v["desc"].get("text") else None
            if cols or desc:
                out[t] = {"desc": desc, "cols": cols}
        return out

    def save(self, tables: dict) -> None:
        self.path.write_text(json.dumps({"tables": tables}, indent=1, ensure_ascii=False), encoding="utf-8")

    def set(self, table: str, column: str | None, text: str, status: str = "approved", src: str = "user") -> None:
        """Write one description (column None: the table's). An empty text removes it."""
        d = self.load()
        t = d.setdefault(table, {"desc": None, "cols": {}})
        e = _entry(text, status, src)
        if column is None:
            t["desc"] = e
        elif e:
            t["cols"][column] = e
        else:
            t["cols"].pop(column, None)
        if not t["cols"] and not t["desc"]:
            d.pop(table, None)
        self.save(d)

    def approve(self, table: str, columns: list[str] | None = None, desc: bool = True) -> int:
        """Approve the drafts of one table (all of them, or the named columns). Returns how many."""
        d, n = self.load(), 0
        t = d.get(table)
        if not t:
            return 0
        if desc and t["desc"] and t["desc"]["status"] == "draft":
            t["desc"]["status"] = "approved"
            n += 1
        for c, e in t["cols"].items():
            if e["status"] == "draft" and (columns is None or c in columns):
                e["status"] = "approved"
                n += 1
        self.save(d)
        return n

    def put_many(self, items: dict, overwrite: bool, status: str, src: str) -> tuple[int, int]:
        """items: {table: {"desc": text | None, "cols": {column: text}}}. Existing approved text stays unless overwrite. (written, kept)"""
        d, wrote, kept = self.load(), 0, 0
        for table, v in items.items():
            t = d.setdefault(table, {"desc": None, "cols": {}})
            if v.get("desc"):
                if t["desc"] and t["desc"]["status"] == "approved" and not overwrite:
                    kept += 1
                elif (e := _entry(v["desc"], status, src)):
                    t["desc"], wrote = e, wrote + 1
            for c, text in (v.get("cols") or {}).items():
                old = t["cols"].get(c)
                if old and old["status"] == "approved" and not overwrite:
                    kept += 1
                elif (e := _entry(text, status, src)):
                    t["cols"][c], wrote = e, wrote + 1
            if not t["cols"] and not t["desc"]:
                d.pop(table, None)
        self.save(d)
        return wrote, kept


def inherit(own: dict, cols: dict[str, dict], lineage_of, rank: dict[str, int]) -> dict[tuple[str, str], tuple[str, str]]:
    """Approved descriptions carried to model columns that pass a column through or rename it: {(table, column): (text, "upstream.column")}.
    A column with its own approved description keeps it. `lineage_of(model)` is {column: [{model, column, transformation}]}."""
    def approved(t: str, c: str, got: dict) -> str | None:
        e = (own.get(t) or {"cols": {}})["cols"].get(c)
        if e and e["status"] == "approved":
            return e["text"]
        return got[(t, c)][0] if (t, c) in got else None
    got: dict[tuple[str, str], tuple[str, str]] = {}
    order = sorted(cols, key=lambda n: (rank.get(n, 0), n))
    for _ in range(6):
        grew = False
        for m in order:
            for col, deps in (lineage_of(m) or {}).items():
                if (m, col) in got or len(deps) != 1 or deps[0]["transformation"] not in ("passthrough", "rename"):
                    continue
                e = (own.get(m) or {"cols": {}})["cols"].get(col)
                if e and e["status"] == "approved":
                    continue
                up = approved(deps[0]["model"], deps[0]["column"], got)
                if up:
                    got[(m, col)] = (up, f'{deps[0]["model"]}.{deps[0]["column"]}')
                    grew = True
        if not grew:
            break
    return got


def parse_dbt(text: str) -> dict:
    """Descriptions from a dbt properties file: {table: {"desc": text | None, "cols": {column: text}}} for models and source tables."""
    import yaml
    doc = yaml.safe_load(text)
    if isinstance(doc, list):
        doc = {"models": doc}
    if not isinstance(doc, dict):
        raise ValueError("Expected a dbt YAML file with a models: or sources: list")
    tables = list(doc.get("models") or [])
    for src in doc.get("sources") or []:
        tables += [x for x in (src.get("tables") or []) if isinstance(x, dict)]
    out: dict = {}
    for m in tables:
        name = m.get("name")
        if not name:
            continue
        cols = {c["name"]: _clean(c.get("description")) for c in (m.get("columns") or []) if isinstance(c, dict) and c.get("name") and _clean(c.get("description"))}
        desc = _clean(m.get("description"))
        if cols or desc:
            out[str(name)] = {"desc": desc or None, "cols": cols}
    return out


def to_dbt(kinds: dict[str, str], docs: dict[str, dict], keys_text: str = "", sem: dict | None = None) -> str:
    """dbt YAML for the descriptions. `docs`: {table: {"desc": text | None, "cols": {column: text}}} (approved text only).
    `keys_text` is the key export from the ERD; when given, its columns and tests are merged in so one file carries both."""
    import yaml
    base = yaml.safe_load(keys_text) if keys_text.strip() else {}
    base = base if isinstance(base, dict) else {}
    models = {m["name"]: m for m in base.get("models") or []}
    sources = {t["name"]: t for s in base.get("sources") or [] for t in s.get("tables") or []}
    sem = sem or {"measures": [], "names": {}}
    for table in sorted(set(docs) | {m["table"] for m in sem["measures"]} | set(sem["names"])):
        d = docs.get(table) or {"desc": None, "cols": {}}
        ms = [m for m in sem["measures"] if m["table"] == table]
        nm = sem["names"].get(table) or {}
        if not d.get("desc") and not d.get("cols") and not ms and not nm:
            continue
        bucket = sources if kinds.get(table) == "source" else models
        node = bucket.setdefault(table, {"name": table})
        if d.get("desc"):
            node["description"] = d["desc"]
        cols = node.setdefault("columns", [])
        have = {c["name"]: c for c in cols}
        for c, text in d.get("cols", {}).items():
            col = have.get(c)
            if col is None:
                col = {"name": c}
                cols.append(col)
            col["description"] = text
        for c, e in nm.items():           # business names and synonyms ride in column meta
            col = {x["name"]: x for x in cols}.get(c)
            if col is None:
                col = {"name": c}
                cols.append(col)
            col.setdefault("meta", {}).update({k: v for k, v in (("business_name", e.get("label")), ("synonyms", e.get("syn"))) if v})
        if ms:                              # measures ride in model meta: dbt has no equivalent for an arbitrary expression plus filter
            node.setdefault("meta", {})["lakeside_measures"] = [{k: v for k, v in (("name", m["name"]), ("expr", m["expr"]), ("filter", m["filter"]), ("description", m["desc"]), ("synonyms", m["syn"])) if v} for m in ms]
        if not cols:
            node.pop("columns")
    def order(n: dict) -> dict:       # name, description, then the rest, the way dbt files read
        return {k: n[k] for k in ("name", "description") if k in n} | {k: v for k, v in n.items() if k not in ("name", "description")} | {}
    doc: dict = {"version": 2}
    if models:
        doc["models"] = [order(models[k]) | {"columns": [order(c) for c in models[k].get("columns", [])]} if models[k].get("columns") else order(models[k]) for k in sorted(models)]
    if sources:
        doc["sources"] = [{"name": "lakeside", "tables": [order(sources[k]) | ({"columns": [order(c) for c in sources[k]["columns"]]} if sources[k].get("columns") else {}) for k in sorted(sources)]}]
    class Indented(yaml.SafeDumper):
        def increase_indent(self, flow=False, indentless=False):
            return super().increase_indent(flow, False)
    return "# Documentation exported from Lakeside. Merge into your dbt properties files.\n" + yaml.dump(doc, Dumper=Indented, sort_keys=False, default_flow_style=False, width=100, allow_unicode=True)


def parse_draft(reply: str) -> dict:
    """The JSON object in the model's reply: {"description": text, "columns": {column: text}}. Tolerant of fences, prose and trailing commas."""
    m = re.search(r"```(?:json)?\s*\n(.*?)```", reply, flags=re.S | re.I)
    body = m.group(1) if m else reply
    i, j = body.find("{"), body.rfind("}")
    if i < 0 or j <= i:
        return {}
    try:
        d = json.loads(re.sub(r",\s*([\]}])", r"\1", body[i:j + 1]))
    except ValueError:
        return {}
    cols = d.get("columns") if isinstance(d, dict) else None
    return {"description": _clean(d.get("description")) if isinstance(d, dict) else "",
            "columns": {str(c): _clean(t) for c, t in cols.items() if _clean(t)} if isinstance(cols, dict) else {}}


def prompt_block(tables: dict[str, dict], order: list[str], budget: int = 5000) -> str:
    """The data dictionary as text for the assistant. `tables`: {table: {"desc": text | None, "cols": {column: text}}}, approved text only.
    `order` puts the tables most relevant to the question first; the block stops at `budget` characters."""
    lines, used = [], 0
    for t in order:
        d = tables.get(t)
        if not d or not (d.get("desc") or d.get("cols")):
            continue
        block = [f'- "{t}"' + (f': {d["desc"][:PROMPT_LEN]}' if d.get("desc") else "")] + [f'    - "{c}": {x[:PROMPT_LEN]}' for c, x in d.get("cols", {}).items()]
        size = sum(len(x) + 1 for x in block)
        if used + size > budget and lines:
            continue
        lines.append("\n".join(block))
        used += size
    return ("DATA DICTIONARY (the user's own descriptions of what the tables and columns mean; use them to interpret questions)\n" + "\n".join(lines)) if lines else ""


def parse_dbt_sem(text: str) -> dict:
    """The Lakeside vocabulary in a dbt file: {"measures": [{table, name, expr, filter, desc, syn}], "names": {table: {column: {label, syn}}}}."""
    import yaml
    doc = yaml.safe_load(text)
    doc = {"models": doc} if isinstance(doc, list) else (doc if isinstance(doc, dict) else {})
    nodes = list(doc.get("models") or [])
    for src in doc.get("sources") or []:
        nodes += [x for x in (src.get("tables") or []) if isinstance(x, dict)]
    ms, names = [], {}
    for n in nodes:
        t = n.get("name")
        if not t:
            continue
        for m in ((n.get("meta") or {}).get("lakeside_measures") or []):
            if isinstance(m, dict) and m.get("name") and m.get("expr"):
                ms.append({"table": str(t), "name": m["name"], "expr": m["expr"], "filter": m.get("filter") or "", "desc": m.get("description") or "", "syn": m.get("synonyms") or []})
        for c in n.get("columns") or []:
            meta = c.get("meta") or {} if isinstance(c, dict) else {}
            if meta.get("business_name") or meta.get("synonyms"):
                names.setdefault(str(t), {})[c["name"]] = {"label": meta.get("business_name") or "", "syn": meta.get("synonyms") or []}
    return {"measures": ms, "names": names}
