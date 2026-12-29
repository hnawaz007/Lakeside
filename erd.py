"""Entity-relationship view: guess how the tables relate from shared key columns, and keep the user's own edits."""
from __future__ import annotations

import json
import re
from pathlib import Path

KEYISH = re.compile(r"(^|_)(id|key|sku|uuid|code)$", re.I)
MAX_CHECKS = 220


def _stem(s: str) -> str:
    s = re.sub(r"^(raw|stg|dim|fct|fact)_", "", s.lower())
    s = re.sub(r"_(bronze|silver|gold)$", "", s)
    s = re.sub(r"_(id|key|sku|uuid|code)$", "", s)
    return s[:-1] if s.endswith("s") and len(s) > 3 else s


def norm_keys(keys, cols: dict[str, dict[str, str]]) -> list[dict]:
    """The user's key definitions matched to real tables and columns (names compare without regard to case). Entries that match nothing are dropped."""
    low = {n.lower(): n for n in cols}
    out, seen = [], set()
    for k in keys or []:
        t = low.get(str(k.get("table", "")).lower())
        typ = str(k.get("type", "")).lower()
        if not t or typ not in ("primary", "foreign"):
            continue
        c = {x.lower(): x for x in cols[t]}.get(str(k.get("col", "")).lower())
        if not c or (t, c, typ) in seen:
            continue
        seen.add((t, c, typ))
        to = low.get(str(k.get("to") or "").lower())
        field = {x.lower(): x for x in cols[to]}.get(str(k.get("field") or "").lower()) if to else None
        out.append({"table": t, "col": c, "type": typ, "entity": str(k.get("entity") or "").strip(), "to": to, "field": field, "inherited": str(k.get("inherited") or "")})
    return out


def _explicit(uk: list[dict], info: dict, skip: set[frozenset], layer: dict) -> list[dict]:
    """Relationships the user's keys spell out. A foreign key points at the table that has a primary key of the same entity (dbt semantic models),
    or at the table it names (dbt `relationships` test); with neither, at a table whose primary key has the same column name or stem."""
    prim: dict[str, list[tuple[str, str]]] = {}
    for k in uk:
        if k["type"] == "primary":
            prim.setdefault((k["entity"] or _stem(k["col"])).lower(), []).append((k["table"], k["col"]))
    mine = {(k["table"], k["col"]) for k in uk if k["type"] == "primary"}
    rels = []
    for k in uk:
        if k["type"] != "foreign":
            continue
        t, c = k["table"], k["col"]
        ent = (k["entity"] or _stem(c)).lower()
        if k["to"]:
            tc = k["field"] or (info[k["to"]]["pk"] or [c])[0]
            cands = [(k["to"], tc)]
        else:
            cands = list(prim.get(ent, []))
            if not cands:
                cands = [(o, pc) for o, i in info.items() for pc in i["pk"] if pc.lower() == c.lower() or _stem(pc) == _stem(ent)]
            cands = [(o, oc) for o, oc in cands if o != t and frozenset((t, o)) not in skip]
            same = [x for x in cands if layer.get(x[0]) == layer.get(t)]
            cands = (same if k["inherited"] else same or cands)[:1]      # a carried-over key stays inside its own layer
        for o, oc in cands:
            rels.append({"from": t, "fcol": c, "to": o, "tcol": oc, "card": "1:1" if (t, c) in mine else "n:1", "auto": False, "keyed": True, "inherited": k["inherited"]})
    return rels


def detect(ctx, cols: dict[str, dict[str, str]], skip: set[frozenset], keys=None, layer: dict | None = None) -> tuple[list[dict], dict[str, dict]]:
    """Relationships guessed from key-like columns that share a name, and per table: row count and primary-key columns.
    `skip` holds table pairs that are not relations (a model and the tables it is built from).
    `keys` are the user's own primary / foreign keys: they win over the guess, and a guessed relationship that contradicts them is dropped."""
    given, uniq = keys, {}
    info: dict[str, dict] = {n: {"rows": None, "pk": []} for n in cols}
    checks = 0
    for n, cs in cols.items():
        for c in cs:
            if not KEYISH.search(c):
                continue
            if checks >= MAX_CHECKS:
                break
            checks += 1
            try:
                tot, dist = ctx.execute(f'SELECT COUNT(*) AS t, COUNT(DISTINCT "{c}") AS d FROM "{n}"').collect().row(0)
            except Exception:
                continue
            info[n]["rows"] = tot
            uniq[(n, c)] = bool(tot) and tot == dist
    for n, cs in cols.items():
        keys = [c for c in cs if uniq.get((n, c))]
        mine = [c for c in keys if _stem(c) == _stem(n) or c.lower() == "id"] or keys[:1]
        info[n]["pk"] = mine[:1]
    uk = norm_keys(given, cols)
    upk: dict[str, list[str]] = {}
    for k in uk:
        if k["type"] == "primary":
            upk.setdefault(k["table"], []).append(k["col"])
    for n, pk in upk.items():          # what the user says is the key replaces the guess
        info[n]["pk"] = pk
    by_col: dict[str, list[str]] = {}
    for n, cs in cols.items():
        for c in cs:
            if (n, c) in uniq and c.lower() != "id":      # a bare "id" means a different thing in every table
                by_col.setdefault(c, []).append(n)
    rels: list[dict] = []
    for c, ts in by_col.items():
        if len(ts) < 2:
            continue
        ones = [n for n in ts if uniq.get((n, c))]
        for n in ts:
            if uniq.get((n, c)):
                continue
            for o in ones:
                if frozenset((n, o)) not in skip:
                    rels.append({"from": n, "fcol": c, "to": o, "tcol": c, "card": "n:1", "auto": True})
        pairs = [(a, b) for i, a in enumerate(ones) for b in ones[i + 1:] if frozenset((a, b)) not in skip]
        for a, b in pairs[:1]:
            rels.append({"from": a, "fcol": c, "to": b, "tcol": c, "card": "1:1", "auto": True})
    ufk = {(k["table"], k["col"]) for k in uk if k["type"] == "foreign"}

    def clashes(r: dict) -> bool:
        a, b = (r["from"], r["fcol"]), (r["to"], r["tcol"])
        if a in ufk or (a in {(n, c) for n, p in upk.items() for c in p} and r["card"] == "n:1"):
            return True                                  # the user already said what this column is
        if r["to"] in upk and r["tcol"] not in upk[r["to"]]:
            return True                                  # the one side has a declared key, and this is not it
        return r["card"] == "1:1" and ((r["from"] in upk and r["fcol"] not in upk[r["from"]]) or b in ufk)
    rels = _explicit(uk, info, skip, layer or {}) + [r for r in rels if not clashes(r)]
    return rels, info


def inherit(uk: list[dict], cols: dict[str, dict[str, str]], lineage_of, unique, layer_rank: dict[str, int]) -> list[dict]:
    """Keys carried from the tables the user defined them on to the models built from them, one step at a time.
    A key moves along a column that is passed through or renamed. A primary key moves only if the model's column is still unique in its data.
    Keys the user set on a model itself are never overwritten. `lineage_of(model)` is {column: [{model, column, transformation}]}."""
    K: dict[tuple[str, str, str], dict] = {}
    for k in uk:
        if k["type"] == "primary":
            K[(k["table"], k["col"], "primary")] = {"entity": (k["entity"] or _stem(k["col"])).lower(), "src": ""}
    for k in uk:
        if k["type"] != "foreign":
            continue
        if k["to"]:       # pointing at a table.column makes that column the key of the other side, under one shared entity name
            tc = k["field"] or k["col"]
            pk = K.get((k["to"], tc, "primary"))
            ent = pk["entity"] if pk else (_stem(k["to"]) or f'{k["to"]}.{tc}').lower()      # raw_customers, dim_customers: one entity, "customer"
            if not pk:
                K[(k["to"], tc, "primary")] = {"entity": ent, "src": "", "implied": True}
        else:
            ent = (k["entity"] or _stem(k["col"])).lower()
        K[(k["table"], k["col"], "foreign")] = {"entity": ent, "src": ""}
    order = sorted(cols, key=lambda n: (layer_rank.get(n, 0), n))
    for _ in range(6):
        grew = False
        for m in order:
            for col, deps in (lineage_of(m) or {}).items():
                if len(deps) != 1 or deps[0]["transformation"] not in ("passthrough", "rename"):
                    continue
                d = deps[0]
                for typ in ("primary", "foreign"):
                    up = K.get((d["model"], d["column"], typ))
                    if not up or (m, col, typ) in K:
                        continue
                    if typ == "primary" and not unique(m, col):
                        continue
                    K[(m, col, typ)] = {"entity": up["entity"], "src": f'{d["model"]}.{d["column"]}'}
                    grew = True
        if not grew:
            break
    return [{"table": t, "col": c, "type": typ, "entity": v["entity"], "to": "", "field": "", "inherited": v["src"]} for (t, c, typ), v in K.items() if v["src"]]


def _count(ctx, sql: str) -> int | None:
    try:
        return int(ctx.execute(sql).collect().row(0)[0])
    except Exception:
        return None


def _pct(n: int, d: int) -> float:
    return round(100 * n / d, 1) if d else 0.0


def check_relationship(ctx, r: dict) -> dict:
    """How well one relationship holds in the data: rows whose foreign key matches nothing (orphans), and whether the key side is unique
    (if it is not, a join repeats rows). status: ok | warn (a few orphans) | bad (many orphans, a repeated key, or a join that cannot be tested)."""
    f, fc, t, tc = r["from"], r["fcol"], r["to"], r["tcol"]
    out = {"key": key(r), "from": f, "fcol": fc, "to": t, "tcol": tc, "card": r["card"], "notes": [], "status": "ok"}
    rows = _count(ctx, f'SELECT COUNT(*) FROM "{f}"')
    nonnull = _count(ctx, f'SELECT COUNT("{fc}") FROM "{f}"')
    if rows is None or nonnull is None:
        return out | {"status": "bad", "notes": [f"Could not read {f}"]}
    on = f'a."{fc}" = b."{tc}"'
    orphans = _count(ctx, f'SELECT COUNT(*) FROM "{f}" AS a LEFT JOIN "{t}" AS b ON {on} WHERE a."{fc}" IS NOT NULL AND b."{tc}" IS NULL')
    if orphans is None:      # different column types: compare as text
        on = f'CAST(a."{fc}" AS VARCHAR) = CAST(b."{tc}" AS VARCHAR)'
        orphans = _count(ctx, f'SELECT COUNT(*) FROM "{f}" AS a LEFT JOIN "{t}" AS b ON {on} WHERE a."{fc}" IS NOT NULL AND b."{tc}" IS NULL')
        if orphans is not None:
            out["notes"].append("The two columns have different types; compared as text.")
    trows = _count(ctx, f'SELECT COUNT(*) FROM "{t}"')
    tnon = _count(ctx, f'SELECT COUNT("{tc}") FROM "{t}"')
    tdist = _count(ctx, f'SELECT COUNT(DISTINCT "{tc}") FROM "{t}"')
    if orphans is None or trows is None or tnon is None or tdist is None:
        return out | {"rows": rows, "status": "bad", "notes": out["notes"] + ["Could not join these columns."]}
    dups = tnon - tdist                  # extra rows that repeat a key value on the "one" side
    out |= {"rows": rows, "nulls": rows - nonnull, "orphans": orphans, "orphan_pct": _pct(orphans, nonnull), "target_rows": trows, "target_dups": dups}
    if orphans:
        out["notes"].append(f'{out["orphan_pct"]}% of {f} rows have no match in {t} ({orphans:,} of {nonnull:,}).')
    if dups:
        out["notes"].append(f'{t}.{tc} is not unique: {dups:,} extra row{"s repeat" if dups != 1 else " repeats"} a value, so a join repeats {f} rows.')
    if r["card"] == "1:1":
        fd = _count(ctx, f'SELECT COUNT("{fc}") - COUNT(DISTINCT "{fc}") FROM "{f}"')
        if fd:
            out["notes"].append(f'{f}.{fc} is not unique either, so this is not one to one.')
            out["from_dups"] = fd
    if out["nulls"]:
        out["notes"].append(f'{out["nulls"]:,} {f} row{"s" if out["nulls"] != 1 else ""} have no {fc} value.')
    out["status"] = "bad" if (dups or out.get("from_dups") or out["orphan_pct"] >= 5) else "warn" if orphans else "ok"
    if out["status"] == "ok" and not out["notes"]:
        out["notes"].append(f"All {nonnull:,} {f} rows match a {t} row.")
    return out


def check_primary_key(ctx, table: str, cols: list[str]) -> dict:
    """Whether the declared primary key is unique and filled in."""
    q = ", ".join(f'"{c}"' for c in cols)
    rows = _count(ctx, f'SELECT COUNT(*) FROM "{table}"')
    nulls = _count(ctx, f'SELECT COUNT(*) FROM "{table}" WHERE ' + " OR ".join(f'"{c}" IS NULL' for c in cols))
    dist = _count(ctx, f'SELECT COUNT(*) FROM (SELECT DISTINCT {q} FROM "{table}") AS d')
    out = {"table": table, "cols": cols, "notes": [], "status": "ok"}
    if rows is None or nulls is None or dist is None:
        return out | {"status": "bad", "notes": ["Could not read this table."]}
    dups = rows - nulls - dist if len(cols) == 1 else rows - dist
    out |= {"rows": rows, "nulls": nulls, "dups": max(dups, 0)}
    if out["dups"]:
        out["notes"].append(f'{out["dups"]:,} row{"s repeat" if out["dups"] != 1 else " repeats"} a key value, so it is not unique.')
    if nulls:
        out["notes"].append(f'{nulls:,} row{"s" if nulls != 1 else ""} have no value in it.')
    out["status"] = "bad" if (out["dups"] or nulls) else "ok"
    if not out["notes"]:
        out["notes"].append(f"Unique across all {rows:,} rows.")
    return out


def to_dbt(kinds: dict[str, str], rels: list[dict], pks: dict[str, list[str]], ents: dict[tuple[str, str], str], fmt: str = "tests") -> str:
    """dbt properties YAML for the keys: models (and sources) with their primary-key and foreign-key columns.
    fmt: tests (unique + not_null, relationships), semantic (entity types on the columns), or both. `kinds` maps table -> "model" | "source";
    `ents` holds the entity name of a key column when the user gave one."""
    import yaml
    cols: dict[str, dict[str, dict]] = {}
    ent_of: dict[tuple[str, str], str] = {}
    for t, cs in pks.items():
        for c in cs:
            ent_of[(t, c)] = ents.get((t, c)) or _stem(c) or c
    for r in rels:              # a foreign key shares the entity name of the primary key it points at
        e = ent_of.get((r["to"], r["tcol"])) or ents.get((r["to"], r["tcol"])) or _stem(r["to"]) or r["tcol"]
        ent_of.setdefault((r["to"], r["tcol"]), e)
    ref = lambda t: f"ref('{t}')" if kinds.get(t) != "source" else f"source('lakeside', '{t}')"
    for t, cs in pks.items():
        for c in cs:
            cols.setdefault(t, {}).setdefault(c, {})["pk"] = True
    for r in rels:
        cols.setdefault(r["from"], {}).setdefault(r["fcol"], {}).setdefault("fk", []).append(r)
        cols.setdefault(r["to"], {}).setdefault(r["tcol"], {}).setdefault("target", True)
    def column(t: str, c: str, d: dict) -> dict:
        out: dict = {"name": c}
        tests: list = []
        if d.get("pk") or d.get("target"):          # the column a relationship points at is that table's key
            if fmt in ("semantic", "both"):
                out["entity"] = {"type": "primary", "name": ent_of[(t, c)]}
            if d.get("pk"):
                tests += ["unique", "not_null"]
        if not out.get("entity") and d.get("fk") and fmt in ("semantic", "both"):
            out["entity"] = {"type": "foreign", "name": ent_of.get((d["fk"][0]["to"], d["fk"][0]["tcol"]), _stem(d["fk"][0]["to"]))}
        for r in d.get("fk", []):
            tests.append({"relationships": {"arguments": {"to": ref(r["to"]), "field": r["tcol"]}}})
        if tests and fmt in ("tests", "both"):
            out["data_tests"] = tests
        return out
    models, sources = [], []
    for t in sorted(cols):
        body = [column(t, c, d) for c, d in cols[t].items() if d.get("pk") or d.get("fk") or d.get("target")]
        if not body:
            continue
        if kinds.get(t) == "source":
            sources.append({"name": t, "columns": body})
        else:
            m = {"name": t}
            if fmt in ("semantic", "both"):
                m["semantic_model"] = {"enabled": True}
            models.append(m | {"columns": body})
    doc: dict = {"version": 2}
    if models:
        doc["models"] = models
    if sources:
        doc["sources"] = [{"name": "lakeside", "tables": sources}]
    class Indented(yaml.SafeDumper):          # dbt files indent list items under their key
        def increase_indent(self, flow=False, indentless=False):
            return super().increase_indent(flow, False)
    return "# Keys exported from Lakeside. Merge into your dbt properties files.\n" + yaml.dump(doc, Dumper=Indented, sort_keys=False, default_flow_style=False, width=100)


def key(r: dict) -> str:
    return f'{r["from"]}.{r["fcol"]}>{r["to"]}.{r["tcol"]}'


def clean_keys(keys) -> list[dict]:
    out, seen = [], set()
    for k in keys or []:
        if not isinstance(k, dict) or str(k.get("type", "")).lower() not in ("primary", "foreign") or not k.get("table") or not k.get("col"):
            continue
        r = {f: str(k.get(f) or "") for f in ("table", "col", "type", "entity", "to", "field")}
        r["type"] = r["type"].lower()
        i = (r["table"].lower(), r["col"].lower(), r["type"], r["to"].lower())
        if i not in seen:
            seen.add(i)
            out.append(r)
    return out


def _ref(v) -> str:
    """`ref('dim_customers')`, `ref('pkg', 'dim_customers')` or `source('raw', 'customers')` down to the table name; a plain name stays as it is."""
    m = re.findall(r"""['"]([^'"]+)['"]""", str(v or ""))
    return m[-1] if m else str(v or "").strip()


def parse_dbt(text: str) -> list[dict]:
    """Keys from a dbt properties file: column `entity` types, unique + not_null tests, `relationships` tests, constraints, and semantic_models entities."""
    import yaml
    doc = yaml.safe_load(text)
    if isinstance(doc, list):
        doc = {"models": doc}
    if not isinstance(doc, dict):
        raise ValueError("Expected a dbt YAML file with a models:, sources: or semantic_models: list")
    out: list[dict] = []

    def add(table, col, typ, entity="", to="", field=""):
        if table and col:
            out.append({"table": str(table), "col": str(col), "type": typ, "entity": str(entity or ""), "to": _ref(to), "field": str(field or "")})

    def tests_of(col):
        for t in (col.get("data_tests") or col.get("tests") or []):
            if isinstance(t, str):
                yield t, {}
            elif isinstance(t, dict) and t:
                n, body = next(iter(t.items()))
                body = body or {}
                yield n, (body.get("arguments") if isinstance(body.get("arguments"), dict) else body)

    tables = list(doc.get("models") or [])
    for src in doc.get("sources") or []:          # source tables carry columns and tests just like models
        tables += [x for x in (src.get("tables") or []) if isinstance(x, dict)]
    for m in tables:
        t = m.get("name")
        for con in m.get("constraints") or []:           # model level: a composite key
            for c in con.get("columns") or []:
                if con.get("type") == "primary_key":
                    add(t, c, "primary")
                elif con.get("type") == "foreign_key":
                    add(t, c, "foreign", to=con.get("to") or con.get("expression"))
        for col in m.get("columns") or []:
            c = col.get("name")
            ent = col.get("entity")
            if isinstance(ent, dict) and str(ent.get("type", "")).lower() in ("primary", "foreign"):
                add(t, c, str(ent["type"]).lower(), ent.get("name"))
            uniq = nn = False
            for n, body in tests_of(col):
                uniq |= n == "unique"
                nn |= n == "not_null"
                if n == "relationships":
                    add(t, c, "foreign", to=body.get("to"), field=body.get("field"))
            for con in col.get("constraints") or []:
                if con.get("type") == "primary_key":
                    uniq = nn = True
                elif con.get("type") == "foreign_key":
                    tc = con.get("to_columns") or []
                    add(t, c, "foreign", to=con.get("to") or con.get("expression"), field=tc[0] if tc else "")
            if uniq and nn:
                add(t, c, "primary")
    for sm in doc.get("semantic_models") or []:
        t = _ref(sm.get("model") or sm.get("name"))
        for e in sm.get("entities") or []:
            typ = str(e.get("type", "")).lower()
            if typ in ("primary", "foreign"):
                add(t, e.get("expr") or e.get("name"), typ, e.get("name"))
    return clean_keys(out)


class Store:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        return {"pos": d.get("pos") or {}, "rels": d.get("rels") or [], "hidden": d.get("hidden") or [], "keys": clean_keys(d.get("keys"))}

    def save(self, d: dict) -> dict:
        clean = {"pos": {str(k): [float(v[0]), float(v[1])] for k, v in (d.get("pos") or {}).items() if isinstance(v, (list, tuple)) and len(v) == 2},
                 "rels": [{k: str(r[k]) for k in ("from", "fcol", "to", "tcol", "card")} | {"auto": False} for r in (d.get("rels") or []) if all(k in r for k in ("from", "fcol", "to", "tcol", "card"))],
                 "hidden": [str(h) for h in (d.get("hidden") or [])],
                 "keys": clean_keys(d["keys"]) if d.get("keys") is not None else self.load()["keys"]}
        self.path.write_text(json.dumps(clean, indent=1), encoding="utf-8")
        return clean
