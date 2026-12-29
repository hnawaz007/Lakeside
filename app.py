"""Lakeside: query CSV, TSV, TXT, Parquet, JSON, NDJSON and Excel files with SQL in the browser.

A local web app: a FastAPI backend that runs the queries with Polars' SQL engine (pl.SQLContext)
and serves a single-page UI. Everything stays on this machine: the server only listens on
127.0.0.1 and rejects requests whose Host or Origin is not local.

    python app.py            # then open http://127.0.0.1:8765
"""
from __future__ import annotations

import io
import json
from datetime import datetime
import math
import os
import sys
import re
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlparse

import polars as pl
import uvicorn

import charts
import dash
import eda
import engine
import docs
import erd
import semantic
import trust
import execlog
import lineage
import llm
import models
import verify
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

FROZEN = getattr(sys, "frozen", False)                       # True inside the packaged desktop app
BASE = Path(getattr(sys, "_MEIPASS", None) or Path(__file__).parent)   # where static/ and the code live
DATA_DIR = Path(os.environ.get("LAKESIDE_DATA") or (BASE / "workspace"))   # the desktop app sets LAKESIDE_DATA to a per-user folder
UPLOAD_DIR = DATA_DIR / "uploads"
MANIFEST = DATA_DIR / "manifest.json"
BOARD = DATA_DIR / "dashboard.json"          # the old single-board file; copied into BOARDS on first start
BOARDS = DATA_DIR / "boards"
HOST, PORT = "127.0.0.1", int(os.environ.get("LAKESIDE_PORT") or 8765)
LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}
MAX_PAGE = 5000
MAX_RESULTS_KEPT = 20
FILE_KINDS = {
    ".csv": "csv", ".tsv": "csv", ".txt": "csv", ".psv": "csv",
    ".parquet": "parquet", ".pq": "parquet",
    ".json": "json", ".ndjson": "ndjson", ".jsonl": "ndjson",
    ".xlsx": "excel", ".xlsm": "excel", ".xls": "excel", ".ods": "excel",
}

DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(exist_ok=True)

app = FastAPI(title="Lakeside")
lock = threading.RLock()  # the SQL engines are used from one thread at a time
settings_store = llm.Settings(DATA_DIR / "settings.json")
ENGINE = os.environ.get("PQ_ENGINE") or settings_store.load().get("engine", "polars")   # chosen in Settings; applied at start-up
ENGINE = ENGINE if ENGINE in ("polars", "duckdb") else "polars"
try:
    ctx = engine.make(ENGINE)
except Exception as e:                           # e.g. duckdb not installed: fall back rather than not start
    print(f"engine {ENGINE!r} unavailable ({e}); using Polars")
    ENGINE, ctx = "polars", engine.make("polars")
llm.use_engine(ENGINE)
dash.DASH_SYSTEM = llm.dialect_text(dash.DASH_SYSTEM)
sources: dict[str, dict] = {}   # table name -> {"type": "file", path, kind, sheet?} | {"type": "view", sql}
row_counts: dict[str, int] = {}
results: "OrderedDict[str, dict]" = OrderedDict()


# --------------------------------------------------------------------------- safety
@app.middleware("http")
async def local_only(request: Request, call_next):
    """Refuse DNS-rebinding and cross-site requests: only this machine's own page may call the API."""
    host = request.headers.get("host", "").rsplit(":", 1)[0] if not request.headers.get("host", "").startswith("[") \
        else request.headers["host"].split("]")[0] + "]"
    origin = request.headers.get("origin")
    if host not in LOCAL_HOSTS or (origin and (urlparse(origin).hostname or "") not in {h.strip("[]") for h in LOCAL_HOSTS}):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return await call_next(request)


# --------------------------------------------------------------------------- loading files
def clean_name(text: str) -> str:
    name = re.sub(r"\W+", "_", text).strip("_").lower() or "table"
    return "t_" + name if name[0].isdigit() else name


def unique_name(base: str) -> str:
    name, n = base, 2
    while name in ctx.tables():
        name, n = f"{base}_{n}", n + 1
    return name


def register_source(name: str, src: dict) -> str:
    ctx.add_file(name, src)
    sources[name] = src
    row_counts.pop(name, None)
    return name


def add_file(path: Path, display_stem: str | None = None) -> list[str]:
    kind = FILE_KINDS.get(path.suffix.lower())
    if not kind:
        raise HTTPException(400, f"Unsupported file type: {path.suffix or path.name}")
    stem = clean_name(display_stem or path.stem)
    created = []
    try:
        if kind == "excel":
            sheets = pl.read_excel(path, sheet_id=0)  # dict: sheet name -> DataFrame
            multi = len(sheets) > 1
            for sheet in sheets:
                name = unique_name(clean_name(f"{stem}_{sheet}") if multi else stem)
                created.append(register_source(name, {"type": "file", "path": str(path), "kind": kind, "sheet": sheet}))
        else:
            created.append(register_source(unique_name(stem), {"type": "file", "path": str(path), "kind": kind}))
    except HTTPException:
        raise
    except Exception as e:  # unreadable content
        raise HTTPException(400, f"Could not read {path.name}: {e}")
    save_manifest()
    return created


def _rel(path: str) -> str:
    """Paths inside the workspace are stored relative to it (so the folder can be moved or shared); others stay absolute."""
    try:
        return Path(path).resolve().relative_to(DATA_DIR.resolve()).as_posix()
    except (ValueError, OSError):
        return path


def _abs(path: str) -> str:
    p = Path(path)
    return str(p if p.is_absolute() else (DATA_DIR / p))


def save_manifest() -> None:
    items = [{"name": n, **s, **({"path": _rel(s["path"])} if s.get("path") else {})} for n, s in sources.items()]
    MANIFEST.write_text(json.dumps(items, indent=1), encoding="utf-8")


def load_manifest() -> None:
    if not MANIFEST.exists():
        return
    for item in json.loads(MANIFEST.read_text(encoding="utf-8")):
        name = item.pop("name")
        try:
            if item["type"] == "file":
                item["path"] = _abs(item["path"])
                if Path(item["path"]).exists():
                    register_source(name, item)
            else:
                ctx.add_view(name, item["sql"])
                sources[name] = item
        except Exception as e:
            print(f"skipped {name}: {e}")


load_manifest()


# --------------------------------------------------------------------------- helpers
def kind_of(dtype: pl.DataType) -> str:
    if dtype.is_numeric():
        return "num"
    if dtype == pl.Boolean:
        return "bool"
    if dtype.is_temporal():
        return "date"
    return "text"


def schema_info(schema: pl.Schema) -> list[dict]:
    return [{"name": n, "dtype": str(t), "kind": kind_of(t)} for n, t in schema.items()]


def cells(s: pl.Series) -> list:
    dt = s.dtype
    if dt.is_integer():
        return [None if v is None else (v if abs(v) < 2**53 else str(v)) for v in s.to_list()]
    if dt.is_float():
        return [None if v is None or not math.isfinite(v) else v for v in s.to_list()]
    if dt == pl.Boolean:
        return s.to_list()
    try:
        return s.cast(pl.String).to_list()
    except Exception:
        return [None if v is None else str(v) for v in s.to_list()]


def page_rows(df: pl.DataFrame) -> list[list]:
    cols = [cells(df[c]) for c in df.columns]
    return [list(r) for r in zip(*cols)] if cols else []


def split_statements(sql: str) -> list[str]:
    out, buf, quote = [], [], None
    for ch in sql:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch == ";":
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    out.append("".join(buf))
    return [s.strip() for s in out if s.strip()]


def get_result(rid: str) -> dict:
    r = results.get(rid)
    if r is None:
        raise HTTPException(404, "Result expired; run the query again.")
    results.move_to_end(rid)
    return r


def validate_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name or ""):
        raise HTTPException(400, "Name must be letters, digits and underscores, not starting with a digit.")
    return name


# --------------------------------------------------------------------------- schemas (medallion layers)
SCHEMAS = ["bronze", "silver", "gold"]   # bronze: imported files · silver: transformed tables and views · gold: final, cleaned


def schema_of(name: str) -> str:
    src = sources.get(name)
    if src is None:
        return "silver"                                    # a table made by SQL in the editor
    return src.get("schema") or ("bronze" if src["type"] == "file" else "silver")


engine.Layers.lookup = lambda name: schema_of(name) if name in sources or name in ctx.tables() else None
TRANSFORM_WORDS = re.compile(r"\b(add|create|derive|new column|transform|clean|convert|map|rename|split|extract|flag|calculate|combine|merge|save|build)\b", re.I)


def requested_model(question: str) -> tuple[str | None, str | None]:
    """The layer and name the user asked for ("create a Gold model named products ..."), if they said so."""
    lay = re.search(r"\b(?:create|add|make|build|new)\b[^.\n]{0,40}?\b(gold|silver)\b", question, re.I)
    nm = re.search(r"\bnamed\s+[\"'`]?([A-Za-z_][A-Za-z0-9_]*)", question, re.I)
    return (lay.group(1).lower() if lay else None), (nm.group(1) if nm else None)


def suggest_name(sql: str, schema: str = "silver") -> str:
    """A table name from the first table in the query, made unique among the tables and models that exist."""
    m = re.search(r'\bfrom\s+(?:"?(?:bronze|silver|gold)"?\s*\.\s*)?"?([A-Za-z_][A-Za-z0-9_]*)"?', sql, flags=re.I)
    base = re.sub(r"_(silver|gold|bronze)$", "", m.group(1)) if m else "result"
    taken = set(ctx.tables()) | set(MODELS.state())
    name, n = f"{base}_{schema}", 2
    while name in taken:
        name, n = f"{base}_{schema}_v{n}", n + 1
    return name


class SaveBody(BaseModel):
    name: str
    sql: str
    schema_: str = Field("silver", alias="schema")
    replace: bool = False


@app.post("/api/tables/save")
def save_table(body: SaveBody):
    """Run one SELECT and keep its full result as a table (a parquet file in workspace/<schema>/) in the chosen layer."""
    name, schema = validate_name(body.name), body.schema_.lower()
    if schema not in SCHEMAS:
        raise HTTPException(400, "Schema must be bronze, silver or gold.")
    sql = body.sql.strip().rstrip(";")
    llm.check_read_only(sql)
    with lock:
        old = sources.get(name)
        if name in ctx.tables() and not (body.replace and old and old.get("saved")):
            raise HTTPException(409, f'"{name}" already exists' + ("" if not old or old.get("saved") else " and is not a saved table; pick another name."))
        try:
            df = ctx.execute(sql).collect()
        except Exception as e:
            raise HTTPException(400, f"Cannot save: {e}")
        if not df.width:
            raise HTTPException(400, "The query returned no columns.")
        folder = DATA_DIR / schema
        folder.mkdir(exist_ok=True)
        dest, tmp = folder / f"{name}.parquet", folder / f".{name}.tmp.parquet"
        df.write_parquet(tmp)
        if name in ctx.tables():
            ctx.unregister(name)
        try:
            os.replace(tmp, dest)
        except OSError as e:
            raise HTTPException(500, f"Could not write {dest.name}: {e}")
        src = {"type": "file", "path": str(dest), "kind": "parquet", "schema": schema, "saved": True, "sql": sql}
        register_source(name, src)
        save_manifest()
    return {"name": name, "schema": schema, "rows": df.height, "columns": df.width, "path": str(dest)}


# --------------------------------------------------------------------------- models
MODELS = models.Store(DATA_DIR / "models")


def model_graph(state: dict | None = None, extra: dict | None = None) -> dict[str, list[str]]:
    """model name -> the tables/models it reads."""
    st = state if state is not None else MODELS.state()
    known = set(ctx.tables()) | set(st) | set(extra or {})
    g = {n: models.deps_of(MODELS.read_sql(m["layer"], n), known - {n}) for n, m in st.items()}
    for n, sql in (extra or {}).items():
        g[n] = models.deps_of(sql, known - {n})
    return g


def _mtime(path) -> float:
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return 0.0


def model_info(name: str, st: dict, graph: dict) -> dict:
    m = st[name]
    ran = m.get("ran") or 0
    deps = graph.get(name, [])
    edited = bool(ran) and _mtime(MODELS.sql_path(m["layer"], name)) > ran + 1      # the .sql file was edited by hand after the last build
    stale = edited or bool(ran) and any((st[d].get("ran") or 0) > ran if d in st else _mtime(sources.get(d, {}).get("path")) > ran for d in deps)
    status = "not built" if not ran else m.get("status", "ok")
    return {"name": name, "layer": m["layer"], "sql": MODELS.read_sql(m["layer"], name),
            "deps": [{"name": d, "layer": st[d]["layer"] if d in st else schema_of(d), "model": d in st} for d in deps],
            "downstream": models.downstream_of(name, graph), "status": status, "stale": stale and status != "error",
            "ran": datetime.fromtimestamp(ran).isoformat(timespec="seconds") if ran else None,
            "rows": m.get("rows"), "cols": m.get("cols"), "error": m.get("error"),
            "tests": m.get("tests", []), "results": m.get("results", []),
            "tested": datetime.fromtimestamp(m["tested"]).isoformat(timespec="seconds") if m.get("tested") else None}


EXECS = execlog.ExecLog(DATA_DIR / "executions.json")


def build_model(name: str, st: dict, trigger: str = "manual", action: str = "Build") -> None:
    """Run one model's SQL, write its Parquet file in the layer folder, register it, run its tests. Updates `st`; caller holds the lock.
    Every build is written to the execution log."""
    m = st[name]
    layer, sql = m["layer"], MODELS.read_sql(m["layer"], name)
    t0, logs = time.time(), [execlog.stamp(f"{action} {layer}.{name} started ({trigger})")]
    try:
        llm.check_read_only(sql)
        deps = models.deps_of(sql, set(ctx.tables()) | set(st))
        logs.append(execlog.stamp("reads: " + (", ".join(f"{st[d]['layer'] if d in st else schema_of(d)}.{d}" for d in deps) or "nothing")))
        df = ctx.execute(sql).collect()
        logs.append(execlog.stamp(f"query ok: {df.height:,} rows × {df.width} columns"))
        if not df.width:
            raise ValueError("The query returned no columns.")
        folder = DATA_DIR / layer
        folder.mkdir(exist_ok=True)
        dest, tmp = folder / f"{name}.parquet", folder / f".{name}.tmp.parquet"
        df.write_parquet(tmp)
        if name in ctx.tables():
            ctx.unregister(name)
        os.replace(tmp, dest)
        register_source(name, {"type": "file", "path": str(dest), "kind": "parquet", "schema": layer, "saved": True, "model": True, "sql": sql.strip()})
        logs.append(execlog.stamp(f"wrote {dest}"))
        m["tested"] = time.time()
        results = models.run_tests(df, m.get("tests", []))
        for r in results:
            logs.append(execlog.stamp(f"check {r['test']}({r['column']}): " + ("passed" if r["ok"] else f"FAILED, {r['failing']} rows")))
        m.update(ran=time.time(), rows=df.height, cols=df.width, error=None, results=results,
                 status="tests failed" if any(not r["ok"] for r in results) else "ok")
        logs.append(execlog.stamp(f"done in {time.time() - t0:.1f}s"))
    except Exception as e:
        m.update(status="error", error=str(getattr(e, "detail", e)), results=[])
        logs.append(execlog.stamp("ERROR: " + m["error"]))
    row_counts.pop(name, None)
    EXECS.add(kind="model", name=f"{action} model {layer}.{name}", label=layer, status="failed" if m["status"] == "error" else "completed",
              trigger=trigger, started=t0, records=m.get("rows") if m["status"] != "error" else None, error=m.get("error"), logs=logs, code=sql.strip(),
              extra={"model": name, "tests_failed": m["status"] == "tests failed"})


def mentioned_models(question: str) -> list[str]:
    """Models the question names, plain or schema-qualified (silver.name)."""
    return [n for n in MODELS.state() if re.search(rf'(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])', question, flags=re.I)]


def adopt_snapshots() -> None:
    """Tables saved before models existed carry the query that made them: turn each into a model, so it can be rebuilt and extended."""
    st, changed = MODELS.state(), False
    for name, src in list(sources.items()):
        layer = src.get("schema")
        if not (src.get("saved") and src.get("sql") and name not in st and layer in models.LAYERS):
            continue
        try:
            llm.check_read_only(src["sql"])
            lf = pl.scan_parquet(src["path"])
            rows, cols = int(lf.select(pl.len()).collect().item()), len(lf.collect_schema())
        except Exception:
            continue
        MODELS.write_sql(layer, name, src["sql"])
        st[name] = {"layer": layer, "tests": [], "ran": _mtime(src["path"]), "rows": rows, "cols": cols, "error": None, "results": [], "status": "ok"}
        src["model"] = True
        changed = True
    if changed:
        MODELS.save_state(st)
        save_manifest()


adopt_snapshots()


class ModelBody(BaseModel):
    name: str
    sql: str
    layer: str = "silver"
    tests: list[dict] = []
    replace: bool = False
    source: str = "editor"            # who is adding it: "assistant" (the Ask card) or "editor"


def _table_cols(name: str) -> dict[str, str]:
    try:
        return {c: str(t) for c, t in ctx.execute(f'SELECT * FROM "{name}"').collect_schema().items()}
    except Exception:
        return {}


ERD = erd.Store(DATA_DIR / "erd.json")
EXAMPLES = trust.Examples(DATA_DIR / "examples.json")
DOCS = docs.Store(DATA_DIR / "docs.json")
SEM = semantic.Store(DATA_DIR / "semantic.json")


def _lineage_fn(st: dict, graph: dict):
    """A function model -> column lineage that works each model out once. Callers hold the lock."""
    memo: dict[str, dict] = {}

    def lin(m: str) -> dict:
        if m not in st:
            return {}
        if m not in memo:
            try:
                memo[m] = _model_lineage(m, st, graph)
            except Exception:
                memo[m] = {}
        return memo[m]
    return lin


def _erd_compute():
    """Every table's columns, its layer, the relationships between them and the user's keys. Callers hold the lock."""
    st = MODELS.state()
    graph = model_graph(st)
    cols = {n: _table_cols(n) for n in ctx.tables()}
    cols = {n: c for n, c in cols.items() if c}
    layer = {n: (st[n]["layer"] if n in st else schema_of(n)) for n in cols}
    # a model and the table it is built from in a lower layer are the same data, not a relationship; models reading each other in one layer are
    skip = {frozenset((m, d)) for m, ds in graph.items() for d in ds if layer.get(m) != layer.get(d)}
    state = ERD.load()
    uk = erd.norm_keys(state["keys"], cols)
    inh: list[dict] = []
    if uk:           # keys the user set carry to the models built from those tables
        rank = {"bronze": 0, "silver": 1, "gold": 2}
        lin = _lineage_fn(st, graph)

        def unique(m: str, c: str) -> bool:
            try:
                tot, dist = ctx.execute(f'SELECT COUNT(*) AS t, COUNT(DISTINCT "{c}") AS d FROM "{m}"').collect().row(0)
                return bool(tot) and tot == dist
            except Exception:
                return False
        inh = erd.inherit(uk, cols, lin, unique, {n: rank.get(layer[n], 0) for n in cols})
    keys = state["keys"] + inh
    rels, info = erd.detect(ctx, cols, skip, keys, layer)
    state["inherited"] = inh
    return st, cols, layer, state, rels, info


def relations_text(only: set[str] | None = None) -> str:
    """What the user defined in the ERD, as text for the assistant: relationships from their keys or added by hand, and the primary keys they set.
    Guessed relationships are left out: the assistant works those joins out itself. Limited to `only` when given."""
    try:
        with lock:
            st, cols, layer, state, rels, info = _erd_compute()
    except Exception:
        return ""
    seen, lines = set(), []
    for r in rels + state["rels"]:
        k = erd.key(r)
        if k in seen or r.get("auto") is not False or r["from"] not in cols or r["to"] not in cols:
            continue                                      # a guess, or a table that is gone
        seen.add(k)
        if only is not None and (r["from"] not in only or r["to"] not in only):
            continue
        how = "one to one" if r["card"] == "1:1" else "many rows of the first table to one row of the second"
        lines.append(f'- "{r["from"]}"."{r["fcol"]}" = "{r["to"]}"."{r["tcol"]}"   ({how})')
    upk: dict[str, list[str]] = {}
    for k in erd.norm_keys(state["keys"] + state["inherited"], cols):
        if k["type"] == "primary" and (only is None or k["table"] in only):
            upk.setdefault(k["table"], []).append(k["col"])
    if not lines and not upk:
        return ""
    pks = [f'- "{n}": ' + ", ".join(f'"{c}"' for c in cs) for n, cs in upk.items()]
    return (("RELATIONSHIPS defined by the user (join these tables on exactly these columns; for any other pair of tables, work out the join yourself)\n" + "\n".join(lines[:60])) if lines else "") \
        + (("\n\n" if lines else "") + "PRIMARY KEYS defined by the user (every value appears once)\n" + "\n".join(pks[:60]) if pks else "")


@app.get("/api/erd")
def erd_graph():
    """Tables with their columns and the relationships between them: guessed from shared key columns, plus the user's own edits."""
    with lock:
        st, cols, layer, state, rels, info = _erd_compute()
        uk = erd.norm_keys(state["keys"], cols)
        mine = {(k["table"], k["col"]) for k in uk}
        inh = {(k["table"], k["col"]): k["inherited"] for k in state["inherited"]}
        fks = {(r["from"], r["fcol"]) for r in rels + state["rels"]} | {(k["table"], k["col"]) for k in uk if k["type"] == "foreign"}
        tables = [{"id": n, "layer": layer[n], "kind": "model" if n in st else "source", "rows": info[n]["rows"],
                   "columns": [{"name": c, "type": t, "pk": c in info[n]["pk"], "fk": (n, c) in fks, "user": (n, c) in mine, "inh": inh.get((n, c), "")} for c, t in cs.items()]} for n, cs in cols.items()]
        return {"tables": tables, "auto": rels, "state": state}


_RANK = {"bronze": 0, "silver": 1, "gold": 2}


def _docs_state() -> list[dict]:
    """Every table with its description and column descriptions: the user's own (approved or draft) and those carried from the tables it is built from."""
    with lock:
        st = MODELS.state()
        graph = model_graph(st)
        cols = {n: _table_cols(n) for n in ctx.tables()}
        cols = {n: c for n, c in cols.items() if c}
        layer = {n: (st[n]["layer"] if n in st else schema_of(n)) for n in cols}
        own = DOCS.load()
        got = docs.inherit(own, cols, _lineage_fn(st, graph), {n: _RANK.get(layer[n], 0) for n in cols})
    out = []
    for n, cs in cols.items():
        t = own.get(n) or {"desc": None, "cols": {}}
        columns = []
        for c, typ in cs.items():
            e, inh = t["cols"].get(c), got.get((n, c))
            if e:
                status, text, frm = e["status"], e["text"], ""
            elif inh:
                status, text, frm = "inherited", inh[0], inh[1]
            else:
                status, text, frm = "none", "", ""
            columns.append({"name": c, "type": typ, "text": text, "status": status, "from": frm, "src": (e or {}).get("src", ""),
                            "inh": {"text": inh[0], "from": inh[1]} if inh and e and e["status"] == "draft" else None})
        out.append({"id": n, "layer": layer[n], "kind": "model" if n in st else "source", "desc": t["desc"], "columns": columns})
    return sorted(out, key=lambda x: (_RANK.get(x["layer"], 0), x["id"]))


def _docs_approved() -> dict[str, dict]:
    """{table: {"desc": text | None, "cols": {column: text}}}: approved text only, carried descriptions included."""
    out = {}
    for t in _docs_state():
        cols = {c["name"]: c["text"] for c in t["columns"] if c["status"] in ("approved", "inherited") and c["text"]}
        desc = t["desc"]["text"] if t["desc"] and t["desc"]["status"] == "approved" else None
        if cols or desc:
            out[t["id"]] = {"desc": desc, "cols": cols}
    return out


def docs_text(question: str = "", only: set[str] | None = None) -> str:
    """The approved data dictionary as text for the assistant, tables the question mentions first."""
    try:
        d = _docs_approved()
    except Exception:
        return ""
    names = [n for n in d if only is None or n in only]
    q = question.lower()
    mentioned = lambda n: n.lower() in q or any(c.lower() in q for c in d[n]["cols"])
    out = docs.prompt_block(d, sorted(names, key=lambda n: (not mentioned(n), n)))
    sem = SEM.load()
    with lock:
        live = set(ctx.tables())
    block = semantic.prompt_block([m for m in sem["measures"] if m["table"] in live and (only is None or m["table"] in only)],
                                  {t: c for t, c in sem["names"].items() if t in live and (only is None or t in only)}, question)
    return out + ("\n\n" if out and block else "") + block


class DocSet(BaseModel):
    table: str
    column: str | None = None          # None: the table's own description
    text: str = ""


class DocApprove(BaseModel):
    table: str
    columns: list[str] | None = None
    desc: bool = True


class DocTable(BaseModel):
    table: str


class DocImport(BaseModel):
    yaml: str
    overwrite: bool = False


@app.get("/api/docs")
def docs_list():
    tables = _docs_state()
    cols = [c for t in tables for c in t["columns"]]
    return {"tables": tables, "columns": len(cols), "documented": sum(1 for c in cols if c["status"] in ("approved", "inherited")), "drafts": sum(1 for c in cols if c["status"] == "draft")}


@app.put("/api/docs/set")
def docs_set(body: DocSet):
    """Write a description by hand. Typing it is the approval; an empty text removes it."""
    DOCS.set(body.table, body.column, body.text, "approved", "user")
    return {"ok": True}


@app.post("/api/docs/approve")
def docs_approve(body: DocApprove):
    return {"approved": DOCS.approve(body.table, body.columns, body.desc)}


@app.post("/api/docs/import")
def docs_import(body: DocImport):
    """Descriptions from dbt YAML (models and sources). Only tables that are loaded are kept."""
    try:
        items = docs.parse_dbt(body.yaml)
    except Exception as e:
        raise HTTPException(400, f"Could not read the YAML: {e}")
    with lock:
        real = {n.lower(): n for n in ctx.tables()}
        cols = {n: set(_table_cols(n)) for n in real.values()}
    keep, skipped = {}, []
    for t, v in items.items():
        n = real.get(t.lower())
        if not n:
            skipped.append(t)
            continue
        low = {c.lower(): c for c in cols[n]}
        good = {low[c.lower()]: x for c, x in v["cols"].items() if c.lower() in low}
        skipped += [f"{t}.{c}" for c in v["cols"] if c.lower() not in low]
        keep[n] = {"desc": v["desc"], "cols": good}
    wrote, kept = DOCS.put_many(keep, body.overwrite, "approved", "dbt")
    # Lakeside's own vocabulary (measures, business names), written by the export into meta: Gold tables only, and a measure must run
    try:
        sem = docs.parse_dbt_sem(body.yaml)
    except Exception:
        sem = {"measures": [], "names": {}}
    layers = {t["id"]: t["layer"] for t in _docs_state()}
    have = SEM.load()
    mi = ni = 0
    for m in sem["measures"]:
        n = real.get(m["table"].lower())
        if not n or layers.get(n) != "gold":
            skipped.append(f'measure {m["name"]} ({m["table"]})')
        elif any(x["table"] == n and x["id"] == semantic._mid(m["name"]) and x["status"] == "approved" for x in have["measures"]) and not body.overwrite:
            kept += 1
        elif _run_measure(n, m["expr"], m["filter"])["ok"]:
            SEM.put_measure(n, m["name"], m["expr"], m["filter"], m["desc"], m["syn"], "approved", "dbt")
            mi += 1
        else:
            skipped.append(f'measure {m["name"]} (does not run)')
    for t, cs in sem["names"].items():
        n = real.get(t.lower())
        if not n or layers.get(n) != "gold":
            skipped.append(f"names on {t}")
            continue
        low = {c.lower(): c for c in cols[n]}
        for c, e in cs.items():
            old = (have["names"].get(n) or {}).get(low.get(c.lower(), ""))
            if c.lower() not in low:
                skipped.append(f"{t}.{c}")
            elif old and old["status"] == "approved" and not body.overwrite:
                kept += 1
            else:
                SEM.set_name(n, low[c.lower()], e["label"], e["syn"], "approved", "dbt")
                ni += 1
    return {"written": wrote, "kept": kept, "skipped": skipped, "measures": mi, "names": ni}


@app.get("/api/docs/dbt")
def docs_dbt(layers: str = "bronze,silver,gold", with_keys: bool = True, format: str = "tests"):
    """Approved descriptions as dbt YAML, merged with the keys from the ERD when with_keys."""
    want = {x for x in layers.split(",") if x}
    state = _docs_state()
    kinds = {t["id"]: t["kind"] for t in state if t["layer"] in want}
    approved = {t: v for t, v in _docs_approved().items() if t in kinds}
    keys_text = erd_dbt(layers, "defined", format)["yaml"] if with_keys else ""
    sem = SEM.load()
    gold = {t for t, k in kinds.items() if k and next((x["layer"] for x in state if x["id"] == t), "") == "gold"}
    sem = {"measures": [m for m in sem["measures"] if m["status"] == "approved" and m["table"] in gold],
           "names": {t: {c: e for c, e in cs.items() if e["status"] == "approved"} for t, cs in sem["names"].items() if t in gold}}
    text = docs.to_dbt(kinds, approved, keys_text, sem)
    return {"yaml": text, "tables": len(approved), "columns": sum(len(v["cols"]) for v in approved.values()), "measures": len(sem["measures"]), "names": sum(len(c) for c in sem["names"].values())}


# ---- Gold vocabulary: measures, business names and synonyms
def _gold_table(name: str) -> dict:
    t = {x["id"]: x for x in _docs_state()}.get(name)
    if not t:
        raise HTTPException(404, f"No table named {name}")
    if t["layer"] != "gold":
        raise HTTPException(400, "Measures and business names belong on Gold tables. Promote or build this table into Gold first.")
    return t


def _run_measure(table: str, expr: str, filt: str) -> dict:
    """Run a measure over its table. Returns {"ok": True, "value": ..} or {"ok": False, "error": ..}."""
    try:
        sql = semantic.build_check_sql(table, expr, filt)
        llm.check_read_only(sql)
        with lock:
            df = ctx.execute(sql).collect()
    except HTTPException as e:
        return {"ok": False, "error": str(e.detail)}
    except Exception as e:
        return {"ok": False, "error": re.sub(r"\s+", " ", str(e)).split(" Resolved plan")[0][:240]}
    if df.height != 1 or df.width != 1:
        return {"ok": False, "error": "A measure must be one aggregate that returns a single value, such as SUM(amount)"}
    v = df.item()
    if hasattr(v, "as_tuple"):          # Decimal
        v = float(v)
    return {"ok": True, "value": v if isinstance(v, (int, float, str, type(None))) else str(v)}


class MeasureBody(BaseModel):
    table: str
    id: str | None = None
    name: str
    expr: str
    filter: str = ""
    desc: str = ""
    syn: list[str] | str = []


class MeasureCheck(BaseModel):
    table: str
    expr: str
    filter: str = ""


class NameBody(BaseModel):
    table: str
    column: str
    label: str = ""
    syn: list[str] | str = []


class SemApprove(BaseModel):
    table: str
    measures: list[str] | None = None
    names: bool = True


@app.get("/api/semantic")
def semantic_list():
    d = SEM.load()
    with lock:
        live = set(ctx.tables())
    return {"measures": [m for m in d["measures"] if m["table"] in live], "names": {t: c for t, c in d["names"].items() if t in live}}


@app.post("/api/semantic/check")
def semantic_check(body: MeasureCheck):
    _gold_table(body.table)
    return _run_measure(body.table, body.expr, body.filter)


@app.put("/api/semantic/measure")
def semantic_put(body: MeasureBody):
    """Save a measure the user wrote. It is approved at once, but only if it runs."""
    _gold_table(body.table)
    if not body.name.strip() or not body.expr.strip():
        raise HTTPException(400, "A measure needs a name and an expression")
    r = _run_measure(body.table, body.expr, body.filter)
    if not r["ok"]:
        raise HTTPException(400, "The expression does not run: " + r["error"])
    m = SEM.put_measure(body.table, body.name, body.expr, body.filter, body.desc, body.syn, "approved", "user", body.id)
    return {"measure": m, "value": r["value"]}


@app.delete("/api/semantic/measure/{table}/{mid}")
def semantic_delete(table: str, mid: str):
    SEM.delete_measure(table, mid)
    return {"ok": True}


@app.put("/api/semantic/name")
def semantic_name(body: NameBody):
    t = _gold_table(body.table)
    if body.column not in {c["name"] for c in t["columns"]}:
        raise HTTPException(404, f"No column {body.column} in {body.table}")
    SEM.set_name(body.table, body.column, body.label, body.syn, "approved", "user")
    return {"ok": True}


@app.post("/api/semantic/approve")
def semantic_approve(body: SemApprove):
    """Approve drafts. A measure that no longer runs stays a draft and is reported."""
    _gold_table(body.table)
    bad = []
    ok_ids = []
    for m in SEM.load()["measures"]:
        if m["table"] == body.table and m["status"] == "draft" and (body.measures is None or m["id"] in body.measures):
            r = _run_measure(m["table"], m["expr"], m["filter"])
            (ok_ids if r["ok"] else bad).append(m["id"] if r["ok"] else f'{m["name"]}: {r["error"]}')
    n = SEM.approve_measures(body.table, ok_ids) if ok_ids else 0
    k = SEM.approve_names(body.table) if body.names else 0
    return {"measures": n, "names": k, "failed": bad}


SEM_SYSTEM = """You propose the business vocabulary for one Gold table. A person reviews every item before it is used, so be accurate.
Reply with ONE ```json block: {"measures": [{"name": "Revenue", "expr": "SUM(\"amount\")", "filter": "", "description": "one sentence", "synonyms": ["sales"]}], "columns": {"<column>": {"label": "Customer lifetime value", "synonyms": ["LTV"]}}} and nothing else.
Rules:
- A measure is ONE aggregate expression over this table only (SUM, COUNT, COUNT(DISTINCT ...), AVG, MIN, MAX, or a ratio of two of them). Quote column names with double quotes. Use only columns listed below.
- Put a row restriction in "filter" (a WHERE condition on this table, empty when none) instead of inside the expression.
- Propose 2 to 6 measures a business person would ask for. Do not repeat the measures already defined. Skip measures that need other tables.
- "columns": give a plain business label and 0 to 3 synonyms only for columns whose name is technical or abbreviated. Leave out columns that are already clear."""


@app.post("/api/semantic/draft")
def semantic_draft(body: DocTable):
    """Ask the model to propose measures and business names for one Gold table. Each measure is run first; those that fail are dropped. Results are drafts."""
    t = _gold_table(body.table)
    s = settings_store.load()
    cols = [c["name"] for c in t["columns"]]
    sem = SEM.load()
    have = [m for m in sem["measures"] if m["table"] == body.table]
    with lock:
        st = MODELS.state()
        sql = MODELS.read_sql(st[body.table]["layer"], body.table).strip() if body.table in st else ""
    approved_docs = _docs_approved().get(body.table, {"desc": None, "cols": {}})
    user = (f'TABLE "{body.table}"' + (f': {approved_docs["desc"]}' if approved_docs["desc"] else "") + "\n"
            + (f"BUILT BY:\n```sql\n{sql[:2000]}\n```\n" if sql else "")
            + f"COLUMNS\n{_digest(body.table, cols[:60])}\n"
            + (("DESCRIPTIONS\n" + "\n".join(f'- "{c}": {x}' for c, x in approved_docs["cols"].items())[:2000] + "\n") if approved_docs["cols"] else "")
            + (("MEASURES ALREADY DEFINED\n" + "\n".join(f'- {m["name"]}: {m["expr"]}' for m in have) + "\n") if have else "")
            + (" /no_think" if s.get("no_think") else ""))
    parts = []
    for kind, piece in llm.chat_stream(s, [{"role": "system", "content": SEM_SYSTEM}, {"role": "user", "content": user}]):
        if kind == "token":
            parts.append(piece)
    d = semantic.parse_draft(llm.strip_thinking("".join(parts)))
    made, dropped = 0, []
    taken = {(m["id"]) for m in have if m["status"] == "approved"}
    for m in d["measures"]:
        if semantic._mid(m["name"]) in taken:
            continue
        r = _run_measure(body.table, m["expr"], m["filter"])
        if not r["ok"]:
            dropped.append(m["name"])
            continue
        SEM.put_measure(body.table, m["name"], m["expr"], m["filter"], m["desc"], m["syn"], "draft", "ai")
        made += 1
    named = 0
    for c, v in d["columns"].items():
        e = (sem["names"].get(body.table) or {}).get(c)
        if c in cols and not (e and e["status"] == "approved"):
            SEM.set_name(body.table, c, v["label"], v["syn"], "draft", "ai")
            named += 1
    if not made and not named:
        raise HTTPException(502, "The model did not return usable measures or names" + (f" ({len(dropped)} did not run)" if dropped else "") + ". Try again, or use a larger model.")
    return {"measures": made, "names": named, "dropped": dropped}


def _digest(table: str, names: list[str]) -> str:
    """What the data shows about some columns of a table: type, empty share, distinct count, example values, range."""
    with lock:
        df = ctx.execute(f'SELECT * FROM "{table}" LIMIT 5000').collect()
    out = []
    for c in names:
        if c not in df.columns:
            continue
        s_ = df[c]
        vals = [str(v)[:40] for v in s_.drop_nulls().unique().head(6).to_list()]
        bits = [f"type {s_.dtype}", f"{round(100 * s_.null_count() / max(df.height, 1))}% empty", f"{s_.n_unique()} distinct"]
        if s_.dtype.is_numeric() or s_.dtype in (pl.Date, pl.Datetime):
            try:
                bits.append(f"range {s_.min()} to {s_.max()}")
            except Exception:
                pass
        out.append(f'- "{c}": ' + ", ".join(bits) + (f"; examples: {vals}" if vals else ""))
    return "\n".join(out)


DRAFT_SYSTEM = """You write the data dictionary for a table. A person reviews every line before it is used, so be accurate and plain.
Rules:
- One short sentence per column (at most 20 words) saying what it holds in business terms. Mention units, formats or allowed values only when the examples show them.
- Never invent facts the data does not support. You may read a clear abbreviation in the name (cst = customer, amt = amount, dt = date) and say "probably" when you are not certain. If the meaning is unclear, say what the column looks like, for example "Text code such as A12".
- The table description says what one row represents and what the table is for. Do not mention the layer, the row count, the number of columns or the sample.
- Describe only the columns listed under COLUMNS TO DESCRIBE, using their exact names.
- Reply with ONE ```json block: {"description": "<one sentence about the table>", "columns": {"<column>": "<description>"}} and nothing else."""


@app.post("/api/docs/draft")
def docs_draft(body: DocTable):
    """Ask the model to draft descriptions for the columns of one table that have none yet (and the table's own). The drafts wait for approval."""
    s = settings_store.load()
    state = {t["id"]: t for t in _docs_state()}
    t = state.get(body.table)
    if not t:
        raise HTTPException(404, f"No table named {body.table}")
    todo = [c["name"] for c in t["columns"] if c["status"] in ("none", "draft")]
    need_desc = not (t["desc"] and t["desc"]["status"] == "approved")
    if not todo and not need_desc:
        return {"drafted": 0, "note": "Everything here is already described."}
    with lock:
        st = MODELS.state()
        sql = MODELS.read_sql(st[body.table]["layer"], body.table).strip() if body.table in st else ""
        rows = ctx.execute(f'SELECT COUNT(*) AS n FROM "{body.table}"').collect().item()
    known = "\n".join(f'- "{c["name"]}": {c["text"]}' for c in t["columns"] if c["status"] in ("approved", "inherited") and c["text"])[:2500]
    drafted, desc_done = 0, False
    for i in range(0, max(len(todo), 1), 30):
        batch = todo[i:i + 30]
        user = (f'TABLE "{body.table}" ({t["layer"]} layer, {t["kind"]}, {rows:,} rows)\n'
                + (f"IT IS BUILT BY THIS QUERY:\n```sql\n{sql[:2500]}\n```\n" if sql else "")
                + (f"ALREADY DOCUMENTED COLUMNS (for context):\n{known}\n" if known else "")
                + f"\nCOLUMNS TO DESCRIBE\n{_digest(body.table, batch) if batch else '(none: only describe the table)'}\n"
                + ("" if not desc_done and need_desc else "\nLeave the table description empty.\n") + (" /no_think" if s.get("no_think") else ""))
        parts = []
        for kind, piece in llm.chat_stream(s, [{"role": "system", "content": DRAFT_SYSTEM}, {"role": "user", "content": user}]):
            if kind == "token":
                parts.append(piece)
        d = docs.parse_draft(llm.strip_thinking("".join(parts)))
        if not d:
            continue
        for c, text in d["columns"].items():
            if c in batch:
                DOCS.set(body.table, c, text, "draft", "ai")
                drafted += 1
        if need_desc and not desc_done and d["description"]:
            DOCS.set(body.table, None, d["description"], "draft", "ai")
            desc_done = True
            drafted += 1
    if not drafted:
        raise HTTPException(502, "The model did not return usable descriptions. Try again, or use a larger model.")
    return {"drafted": drafted}


def examples_text(question: str) -> str:
    """Saved question and SQL pairs like this question, for the assistant's prompt."""
    try:
        with lock:
            known = {n.lower() for n in ctx.tables()}
        picks = EXAMPLES.pick(question, known)
    except Exception:
        return ""
    if not picks:
        return ""
    return ("EXAMPLES THE USER CONFIRMED WERE RIGHT (for similar questions; reuse their joins and approach where they fit this question)\n"
            + "\n\n".join(f'Question: {e["question"]}\n```sql\n{e["sql"][:1500]}\n```' for e in picks))


class JoinsBody(BaseModel):
    sqls: list[str] = []


@app.post("/api/ask/joins")
def ask_joins(body: JoinsBody):
    """The joins in an answer's SQL, each marked: in the ERD as you defined it, in the ERD as a guess, or not in the ERD."""
    with lock:
        st, cols, layer, state, rels, info = _erd_compute()
    real = {n.lower(): n for n in cols}
    known, hidden = {}, set(state["hidden"])
    for r in rels + state["rels"]:
        k = erd.key(r)
        if r.get("auto") is not False and k in hidden:
            continue
        pair = frozenset(((r["from"].lower(), r["fcol"].lower()), (r["to"].lower(), r["tcol"].lower())))
        mine = r.get("auto") is False
        if pair not in known or (mine and known[pair]["status"] != "defined"):
            known[pair] = {"key": k, "status": "defined" if mine else "guessed", "inherited": r.get("inherited") or ""}
    out, seen = [], set()
    for sql in body.sqls[-6:]:
        for a, ac, b, bc in trust.joins_in(sql):
            ta, tb = real.get(a.lower()), real.get(b.lower())
            if not ta or not tb:
                continue
            pair = frozenset(((ta.lower(), ac.lower()), (tb.lower(), bc.lower())))
            if pair in seen:
                continue
            seen.add(pair)
            m = known.get(pair)
            out.append({"from": ta, "fcol": ac, "to": tb, "tcol": bc, "status": m["status"] if m else "none", "key": m["key"] if m else None, "inherited": m["inherited"] if m else "",
                        "layers": sorted({layer[ta], layer[tb]})})
    return {"joins": out}


class ExampleBody(BaseModel):
    question: str
    sql: str


@app.get("/api/examples")
def examples_list():
    return {"examples": EXAMPLES.load()}


@app.post("/api/examples")
def examples_add(body: ExampleBody):
    """Remember a question and the SQL that answered it, because the user said it was right."""
    if not body.question.strip() or not body.sql.strip():
        raise HTTPException(400, "Nothing to save.")
    llm.check_read_only(body.sql)
    return EXAMPLES.add(body.question, body.sql)


@app.delete("/api/examples/{eid}")
def examples_delete(eid: str):
    if not EXAMPLES.delete(eid):
        raise HTTPException(404, "No such example.")
    return {"ok": True}


@app.get("/api/erd/check")
def erd_check():
    """Test every relationship in the diagram, and every key the user set, against the data."""
    with lock:
        st, cols, layer, state, rels, info = _erd_compute()
        hidden, seen, todo = set(state["hidden"]), set(), []
        for r in rels + state["rels"]:
            k = erd.key(r)
            if k in seen or (r.get("auto") is not False and k in hidden) or r["from"] not in cols or r["to"] not in cols:
                continue
            seen.add(k)
            todo.append(r)
        checks = [erd.check_relationship(ctx, r) for r in todo[:60]]
        pks: dict[str, list[str]] = {}
        for k in erd.norm_keys(state["keys"] + state["inherited"], cols):
            if k["type"] == "primary":
                pks.setdefault(k["table"], []).append(k["col"])
        keys = [erd.check_primary_key(ctx, n, cs) for n, cs in pks.items()]
    return {"relationships": checks, "primary_keys": keys}


@app.get("/api/erd/dbt")
def erd_dbt(layers: str = "bronze,silver,gold", scope: str = "defined", format: str = "tests"):
    """The keys as dbt YAML. scope: "defined" is the keys you set (and the ones carried to models) plus relationships you added;
    "all" adds the relationships and primary keys the app guessed. Limited to tables in `layers`."""
    want = {x for x in layers.split(",") if x}
    with lock:
        st, cols, layer, state, rels, info = _erd_compute()
        names = {n for n in cols if layer[n] in want}
        hidden, seen, use = set(state["hidden"]), set(), []
        for r in rels + state["rels"]:
            k = erd.key(r)
            if k in seen or (r.get("auto") is not False and k in hidden) or r["from"] not in names or r["to"] not in names:
                continue
            seen.add(k)
            if scope == "all" or r.get("auto") is False:
                use.append(r)
        ukeys = erd.norm_keys(state["keys"] + state["inherited"], cols)
        pks: dict[str, list[str]] = {}
        for k in ukeys:
            if k["type"] == "primary" and k["table"] in names:
                pks.setdefault(k["table"], []).append(k["col"])
        if scope == "all":
            for n in names:
                if n not in pks and info[n]["pk"]:
                    pks[n] = list(info[n]["pk"])
        ents = {(k["table"], k["col"]): k["entity"] for k in ukeys if k["entity"]}
        kinds = {n: ("model" if n in st else "source") for n in names}
    text = erd.to_dbt(kinds, use, pks, ents, format if format in ("tests", "semantic", "both") else "tests")
    return {"yaml": text, "relationships": len(use), "primary_keys": sum(len(v) for v in pks.values())}


class ErdState(BaseModel):
    pos: dict = Field(default_factory=dict)
    rels: list = Field(default_factory=list)
    hidden: list = Field(default_factory=list)
    keys: list | None = None           # None: leave the keys as they are


class ErdKeys(BaseModel):
    keys: list = Field(default_factory=list)


class ErdKeysImport(BaseModel):
    yaml: str
    replace: bool = False


@app.put("/api/erd/keys")
def erd_keys_save(body: ErdKeys):
    """The primary and foreign keys the user defined. They win over the relationships guessed from column names."""
    return {"keys": ERD.save({**ERD.load(), "keys": body.keys})["keys"]}


@app.post("/api/erd/keys/import")
def erd_keys_import(body: ErdKeysImport):
    """Read keys from dbt YAML (column entity types, unique + not_null, relationships tests) and add them to the ones already defined."""
    try:
        new = erd.parse_dbt(body.yaml)
    except Exception as e:
        raise HTTPException(400, f"Could not read the YAML: {e}")
    with lock:
        cols = {n: _table_cols(n) for n in ctx.tables()}
    cols = {n: c for n, c in cols.items() if c}
    ok = erd.norm_keys(new, cols)
    known = {(k["table"].lower(), k["col"].lower(), k["type"]) for k in ok}
    skipped = sorted({f'{k["table"]}.{k["col"]}' for k in new if (k["table"].lower(), k["col"].lower(), k["type"]) not in known})
    have = [] if body.replace else erd.clean_keys(ERD.load()["keys"])
    keep = [k for k in have if not any(k["table"].lower() == o["table"].lower() and k["col"].lower() == o["col"].lower() and k["type"] == o["type"] for o in ok)]
    saved = ERD.save({**ERD.load(), "keys": keep + ok})["keys"]
    return {"keys": saved, "added": len(ok), "skipped": skipped}


@app.put("/api/erd")
def erd_save(body: ErdState):
    """Positions of the boxes, relationships the user added, and guessed ones the user removed."""
    return ERD.save(body.model_dump())


@app.get("/api/lineage")
def lineage_graph():
    """Every model plus the tables it reads, with their columns and the arrows between them."""
    with lock:
        st = MODELS.state()
        graph = model_graph(st)
        nodes: dict[str, dict] = {}

        def add(n: str) -> None:
            if n in nodes:
                return
            is_model = n in st
            src = sources.get(n, {})
            info = model_info(n, st, graph) if is_model else {}
            nodes[n] = {"id": n, "kind": "model" if is_model else "view" if src.get("type") == "view" else "source",
                        "layer": st[n]["layer"] if is_model else schema_of(n), "columns": _table_cols(n),
                        "sql": info.get("sql"), "status": info.get("status"), "stale": info.get("stale", False),
                        "tests": info.get("tests", []), "results": info.get("results", []), "ran": info.get("tested") or info.get("ran")}
        edges = []
        for m, ds in graph.items():
            if m not in st:
                continue
            add(m)
            for d in ds:
                add(d)
                edges.append({"from": d, "to": m})
    return {"nodes": list(nodes.values()), "edges": edges}


def _model_lineage(name: str, st: dict, graph: dict) -> dict:
    """Column lineage of one model: {column: [{model, column, transformation}]}. Callers hold the lock."""
    sql = MODELS.read_sql(st[name]["layer"], name)
    schema = {d: list(_table_cols(d)) for d in graph.get(name, [])}
    outs = list(ctx.execute(sql).collect_schema())
    return lineage.trace(engine.Layers.qualify(sql), outs, schema)


@app.get("/api/lineage/columns")
def lineage_columns():
    """Column lineage of every model: {model: {column: [{model, column, transformation}]}}."""
    with lock:
        st = MODELS.state()
        graph = model_graph(st)
        out: dict[str, dict] = {}
        for name in st:
            try:
                out[name] = _model_lineage(name, st, graph)
            except Exception as e:
                out[name] = {}
                print(f"lineage skipped for {name}: {e}")
    return out


@app.get("/api/lineage/export")
def lineage_export(focus: str = "", theme: str = "dark"):
    """A single self-contained HTML file: the same lineage view (graph, column trace, SQL, tests) with the data embedded."""
    page = (BASE / "static" / "index.html").read_text(encoding="utf-8")
    css = page.split("<style>", 1)[1].split("</style>", 1)[0]
    markup = page.split("<!--LIN-START-->", 1)[1].split("<!--LIN-END-->", 1)[0].replace('style="display:none"', 'style="display:block"', 1)
    markup = re.sub(r'<button id="linexport".*?</button>', "", markup)       # no export button inside the export
    js = page.split("// ---------- lineage", 1)[1].split("// ---------- /lineage", 1)[0].split("\n", 1)[1]   # drop the rest of the marker line
    data = json.dumps({"graph": lineage_graph(), "cols": lineage_columns(), "focus": focus}, default=str).replace("<", "\\u003c")
    when = datetime.now().strftime("%Y-%m-%d %H:%M")
    html = ("<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<title>Lakeside lineage</title><script>document.documentElement.dataset.theme=" + json.dumps("light" if theme == "light" else "dark") + ";</script><style>" + css +
            "\nhtml,body{height:auto;overflow:auto} #exwrap{max-width:1280px;margin:0 auto;padding:22px 24px 48px} #exwrap h2{margin:0 0 4px;font-size:20px}</style></head><body><div id=\"exwrap\">"
            "<h2>Model lineage</h2><div class=\"msub\" style=\"margin-bottom:14px\">Exported from Lakeside on " + when + ". Click a model to open its columns, a column to trace where it comes from, and the tabs below for SQL and tests.</div>"
            + markup + "</div><script>\nconst DATA = " + data + ";\nconst $ = s => document.querySelector(s);\n"
            "const esc = s => String(s).replace(/[&<>\"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'}[c]));\n"
            "const fmt = n => Number(n).toLocaleString(); const toast = m => { const t = document.createElement('div'); t.textContent = m; t.style.cssText = 'position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:#222;color:#fff;padding:8px 14px;border-radius:8px;z-index:99'; document.body.appendChild(t); setTimeout(() => t.remove(), 1500); };\n"
            "const api = async u => ({ json: async () => u.includes('/columns') ? DATA.cols : DATA.graph });\n" + js +
            "\nloadLineage(DATA.focus || '');\n</script></body></html>")
    return Response(html, media_type="text/html; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="lakeside-lineage.html"'})


# ---------- chat history: one JSON file per conversation in workspace/chats/, newest 50 kept
CHATS_DIR = DATA_DIR / "chats"
CHAT_KEEP = 50
_KEEP_EVENTS = {"step": 30, "section": 200, "tile": 200, "chart": 1000, "verify": None, "final": None}   # event type -> max result rows stored


def _chat_path(cid: str) -> Path:
    if not re.fullmatch(r"c_[0-9a-f]{12}", cid or ""):
        raise HTTPException(400, "Bad chat id.")
    return CHATS_DIR / f"{cid}.json"


def _slim_event(e: dict) -> dict | None:
    """Keep what is needed to redraw an answer; cut stored result rows so a chat file stays small."""
    t = e.get("type")
    if t not in _KEEP_EVENTS:
        return None
    cap = _KEEP_EVENTS[t]
    e = json.loads(json.dumps(e, default=str))
    if cap is not None:
        for holder in (e, e.get("result"), e.get("tile")):
            if isinstance(holder, dict) and isinstance(holder.get("rows"), list):
                holder["rows"] = holder["rows"][:cap]
    if t == "final":
        e.pop("save", None)   # the "add as model" card depends on the current state of the models
    return e


class ChatTurn(BaseModel):
    chat_id: str | None = None
    q: str
    events: list[dict]
    secs: float = 0


@app.post("/api/chats/turn")
def chat_turn(body: ChatTurn):
    """Append one finished question and its answer to a conversation (created on the first turn)."""
    CHATS_DIR.mkdir(exist_ok=True)
    with lock:
        cid = body.chat_id or f"c_{uuid.uuid4().hex[:12]}"
        path = _chat_path(cid)
        chat = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"id": cid, "title": body.q.strip()[:70] or "Chat", "created": time.time(), "turns": []}
        chat["turns"].append({"q": body.q, "secs": body.secs, "at": time.time(), "events": [x for x in map(_slim_event, body.events) if x]})
        chat["updated"] = time.time()
        tmp = path.with_suffix(".tmp"); tmp.write_text(json.dumps(chat), encoding="utf-8"); os.replace(tmp, path)
        files = sorted(CHATS_DIR.glob("c_*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        for old in files[CHAT_KEEP:]:
            old.unlink(missing_ok=True)
    return {"id": cid, "title": chat["title"]}


@app.get("/api/chats")
def list_chats():
    out = []
    for f in CHATS_DIR.glob("c_*.json") if CHATS_DIR.exists() else []:
        try:
            c = json.loads(f.read_text(encoding="utf-8"))
            out.append({"id": c["id"], "title": c["title"], "updated": c.get("updated", 0), "turns": len(c.get("turns", []))})
        except Exception:
            continue
    return sorted(out, key=lambda c: c["updated"], reverse=True)


@app.get("/api/chats/{cid}")
def get_chat(cid: str):
    path = _chat_path(cid)
    if not path.exists():
        raise HTTPException(404, "That conversation no longer exists.")
    return json.loads(path.read_text(encoding="utf-8"))


@app.delete("/api/chats/{cid}")
def delete_chat(cid: str):
    _chat_path(cid).unlink(missing_ok=True)
    return {"ok": True}


@app.delete("/api/chats")
def clear_chats():
    n = 0
    for f in CHATS_DIR.glob("c_*.json") if CHATS_DIR.exists() else []:
        f.unlink(missing_ok=True); n += 1
    return {"deleted": n}



@app.get("/api/executions")
def list_executions():
    items = EXECS.list()
    done = [e for e in items if e["status"] == "completed"]
    return {"items": items, "stats": {"total": len(items), "completed": len(done), "failed": sum(e["status"] == "failed" for e in items),
            "avg_ms": int(sum(e["duration_ms"] for e in done) / len(done)) if done else None}}


@app.get("/api/executions/{eid}")
def get_execution(eid: str):
    e = EXECS.get(eid)
    if not e:
        raise HTTPException(404, "No such execution.")
    return e


@app.delete("/api/executions")
def clear_executions():
    EXECS.clear()
    return {"cleared": True}


@app.get("/api/models")
def list_models():
    with lock:
        st = MODELS.state()
        g = model_graph(st)
        order = models.build_order(g) if g else []
        return {"models": [model_info(n, st, g) for n in order]}


@app.post("/api/models")
def add_model(body: ModelBody):
    """Keep a SELECT as a model (a .sql file) and build it now."""
    name, layer = validate_name(body.name), body.layer.lower()
    if layer not in models.LAYERS:
        raise HTTPException(400, "A model belongs in silver or gold; bronze is for imported files.")
    sql = body.sql.strip().rstrip(";")
    llm.check_read_only(sql)
    tests = [t for t in body.tests if t.get("test") in ("not_null", "unique") and t.get("column")]
    with lock:
        st = MODELS.state()
        if (name in ctx.tables() or name in st) and not (body.replace and name in st):
            what = "a model" if name in st else "a table"
            raise HTTPException(409, f'"{name}" already exists as {what}' + ("" if name in st else "; pick another name."))
        prev = st.get(name)
        try:
            if name in models.deps_of(sql, set(ctx.tables()) | set(st) | {name}):
                if not prev:
                    raise ValueError("A query cannot read the table it creates. Use a different name, or add the table as a model first.")
                sql = models.fold(MODELS.read_sql(prev["layer"], name), sql, name)   # extend: keep the current steps, add the new ones
                llm.check_read_only(sql)
            if not tests and prev and body.replace:
                tests = prev.get("tests", [])
            g = model_graph(st, {name: sql})
            models.build_order(g)
        except ValueError as e:
            raise HTTPException(400, str(e))
        prev_sql = MODELS.read_sql(prev["layer"], name) if prev else None
        prev = dict(prev) if prev else None
        if prev and prev["layer"] != layer:
            MODELS.delete_sql(prev["layer"], name)
        MODELS.write_sql(layer, name, sql)
        st[name] = {"layer": layer, "tests": tests, "ran": 0}
        build_model(name, st, trigger=body.source if body.source in ("assistant", "editor") else "editor", action="Update" if prev else "Add")
        if st[name]["status"] == "error":
            err = st[name]["error"]
            if prev:
                st[name] = prev
                MODELS.write_sql(prev["layer"], name, prev_sql or "")
                if prev["layer"] != layer:
                    MODELS.delete_sql(layer, name)
            else:
                st.pop(name)
                MODELS.delete_sql(layer, name)
            MODELS.save_state(st)
            raise HTTPException(400, f"The model could not be built: {err}")
        MODELS.save_state(st)
        save_manifest()
        return model_info(name, st, model_graph(st))


class TestsBody(BaseModel):
    tests: list[dict]


@app.post("/api/models/{name}/tests")
def set_model_tests(name: str, body: TestsBody):
    """Replace a model's tests (not_null / unique per column) and run them on the table it already built."""
    t0 = time.time()
    with lock:
        st = MODELS.state()
        if name not in st:
            raise HTTPException(404, "No such model.")
        m, clean = st[name], []
        have = list(_table_cols(name)) if name in ctx.tables() else []
        for t in body.tests:
            kind, col = t.get("test"), t.get("column")
            if kind not in ("not_null", "unique"):
                raise HTTPException(400, f"Unknown test '{kind}'. Use not_null or unique.")
            if not col or (have and col not in have):
                raise HTTPException(400, f"{name} has no column '{col}'.")
            if not any(c["test"] == kind and c["column"] == col for c in clean):
                clean.append({"test": kind, "column": col})
        m["tests"] = clean
        logs = [execlog.stamp(f"Set {len(clean)} test{'s' if len(clean) != 1 else ''} on {m['layer']}.{name}: " + (", ".join(f"{c['test']}({c['column']})" for c in clean) or "none"))]
        if m.get("ran") and m.get("status") != "error" and name in ctx.tables():
            results = models.run_tests(ctx.execute(f'SELECT * FROM "{name}"').collect(), clean)
            m["results"], m["tested"] = results, time.time()
            m["status"] = "tests failed" if any(not r["ok"] for r in results) else "ok"
            for r in results:
                logs.append(execlog.stamp(f"check {r['test']}({r['column']}): " + ("passed" if r["ok"] else f"FAILED, {r['failing']} rows")))
        else:
            m["results"] = []
            logs.append(execlog.stamp("model not built yet, tests will run on its next build"))
        MODELS.save_state(st)
        EXECS.add(kind="model", name=f"Update tests on {m['layer']}.{name}", label=m["layer"], status="completed", trigger="manual", started=t0,
                  logs=logs, extra={"model": name, "tests_failed": m["status"] == "tests failed"})
        return model_info(name, st, model_graph(st))


class RunBody(BaseModel):
    name: str | None = None
    downstream: bool = True
    layer: str | None = None          # "silver" or "gold": build only that layer's models, still in dependency order


@app.post("/api/models/run")
def run_models(body: RunBody):
    """Build every model, one layer's models, or one model and everything that reads it, in dependency order. A model that fails skips what depends on it."""
    with lock:
        st = MODELS.state()
        g = model_graph(st)
        try:
            order = models.build_order(g)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if body.name:
            if body.name not in st:
                raise HTTPException(404, "No such model.")
            keep = {body.name} | (set(models.downstream_of(body.name, g)) if body.downstream else set())
            order = [n for n in order if n in keep]
        elif body.layer:
            if body.layer not in ("silver", "gold"):
                raise HTTPException(400, "Layer must be silver or gold.")
            order = [n for n in order if st[n]["layer"] == body.layer]
        failed: set[str] = set()
        for n in order:
            if any(d in failed for d in g.get(n, [])):
                st[n].update(status="skipped", error="An upstream model failed.")
                failed.add(n)
                continue
            build_model(n, st, trigger="run all" if not body.name and not body.layer else "run layer" if body.layer and not body.name else "manual")
            if st[n]["status"] == "error":
                failed.add(n)
        MODELS.save_state(st)
        save_manifest()
        g = model_graph(st)
        return {"models": [model_info(n, st, g) for n in models.build_order(g)], "ran": order}


@app.delete("/api/models/{name}")
def delete_model(name: str, force: bool = False, delete_file: bool = False):
    """Remove a model and its table from the app. The built Parquet file is deleted only when delete_file is true."""
    t0 = time.time()
    with lock:
        st = MODELS.state()
        if name not in st:
            raise HTTPException(404, "No such model.")
        down = models.downstream_of(name, model_graph(st))
        if down and not force:
            raise HTTPException(409, f"{', '.join(down)} read{'s' if len(down) == 1 else ''} this model.")
        layer = st[name]["layer"]
        path = Path(sources.get(name, {}).get("path") or DATA_DIR / layer / f"{name}.parquet")
        logs = [execlog.stamp(f"Delete model {layer}.{name} started")]
        MODELS.delete_sql(layer, name)
        st.pop(name)
        MODELS.save_state(st)
        if name in ctx.tables():
            ctx.unregister(name)
        sources.pop(name, None)
        row_counts.pop(name, None)
        save_manifest()
        logs.append(execlog.stamp("removed the model definition and its table"))
        removed = False
        # only ever delete a file that sits inside this layer's folder in the workspace
        if delete_file and path.suffix == ".parquet" and path.resolve().parent == (DATA_DIR / layer).resolve():
            try:
                path.unlink(missing_ok=True)
                removed = True
                logs.append(execlog.stamp(f"deleted {path}"))
            except OSError as e:
                logs.append(execlog.stamp(f"ERROR: could not delete {path}: {e}"))
        else:
            logs.append(execlog.stamp(f"kept {path}"))
        EXECS.add(kind="model", name=f"Delete model {layer}.{name}", label=layer, status="completed", trigger="manual", started=t0, logs=logs,
                  extra={"model": name})
    return {"deleted": name, "file_deleted": removed}


class SchemaBody(BaseModel):
    schema_: str = Field(alias="schema")


@app.post("/api/tables/{name}/schema")
def move_table(name: str, body: SchemaBody):
    schema = body.schema_.lower()
    if schema not in SCHEMAS:
        raise HTTPException(400, "Schema must be bronze, silver or gold.")
    with lock:
        if name not in sources:
            raise HTTPException(404, "Only loaded files, saved tables and views can be moved.")
        if sources[name].get("model"):
            raise HTTPException(400, "This table is built by a model; its layer is set in the Models tab (add the model again in the other layer).")
        sources[name]["schema"] = schema
        save_manifest()
    return {"name": name, "schema": schema}


@app.get("/api/tables")
def list_tables():
    with lock:
        # tables dropped by SQL (DROP TABLE) leave the manifest too
        gone = [n for n in sources if n not in ctx.tables()]
        for n in gone:
            sources.pop(n, None)
        if gone:
            save_manifest()
        out = []
        for name in ctx.tables():
            try:
                schema = ctx.execute(f'SELECT * FROM "{name}"').collect_schema()
                cols = schema_info(schema)
            except Exception as e:
                cols = []
            src = sources.get(name)
            kind = "derived" if src is None else ("view" if src["type"] == "view" else src["kind"])
            out.append({"name": name, "kind": kind, "schema": schema_of(name), "saved": bool(src and src.get("saved")), "model": bool(src and src.get("model")),
                        "columns": cols, "rows": row_counts.get(name),
                        "sql": src.get("sql") if src else None,
                        "path": src.get("path") if src else None})
        return out


@app.get("/api/tables/{name}/count")
def count_rows(name: str):
    with lock:
        if name not in ctx.tables():
            raise HTTPException(404, "No such table")
        n = ctx.execute(f'SELECT COUNT(*) AS n FROM "{name}"').collect().item()
        row_counts[name] = n
        return {"rows": n}


@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(...)):
    created = []
    for f in files:
        filename = Path(f.filename or "upload").name
        dest = UPLOAD_DIR / filename
        if dest.exists():
            dest = UPLOAD_DIR / f"{dest.stem}_{uuid.uuid4().hex[:6]}{dest.suffix}"
        with open(dest, "wb") as out:
            while chunk := await f.read(1 << 20):
                out.write(chunk)
        try:
            with lock:
                created += add_file(dest, Path(filename).stem)
        except HTTPException:
            dest.unlink(missing_ok=True)
            raise
    return {"created": created}


class OpenBody(BaseModel):
    path: str


PICK_SCRIPT = """
import sys, tkinter
from tkinter import filedialog
r = tkinter.Tk(); r.withdraw(); r.attributes('-topmost', True)
p = filedialog.askopenfilename(title='Open a data file (it is used where it is, not copied)',
    filetypes=[('Data files', '*.csv *.tsv *.txt *.psv *.parquet *.pq *.json *.ndjson *.jsonl *.xlsx *.xls'), ('All files', '*.*')])
sys.stdout.write(p or '')
"""


@app.post("/api/pick")
def pick_file():
    """Show the operating system's file dialog on this computer (the server runs locally) and return the chosen path."""
    import subprocess, sys
    try:
        cmd = [sys.executable, "--pick"] if FROZEN else [sys.executable, "-c", PICK_SCRIPT]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except Exception as e:
        raise HTTPException(500, f"Could not open the file dialog: {e}")
    if out.returncode != 0:
        why = (out.stderr or "").strip().splitlines()[-1:] or [""]
        raise HTTPException(500, "Could not open the file dialog on this computer; type the path instead." + (f" ({why[0][:160]})" if why[0] else ""))
    return {"path": out.stdout.strip()}


@app.post("/api/open")
def open_path(body: OpenBody):
    """Register a file where it is, without copying it (good for big files)."""
    p = Path(body.path.strip().strip('"')).expanduser().resolve()
    if not p.is_file():
        raise HTTPException(400, f"No such file: {p}")
    with lock:
        return {"created": add_file(p)}


class ViewBody(BaseModel):
    name: str
    sql: str


@app.post("/api/views")
def create_view(body: ViewBody):
    name = validate_name(body.name)
    sql = body.sql.strip().rstrip(";")
    with lock:
        try:
            ctx.add_view(name, sql)
        except Exception as e:
            raise HTTPException(400, f"Cannot create view: {e}")
        sources[name] = {"type": "view", "sql": sql}
        row_counts.pop(name, None)
        save_manifest()
    return {"created": name}


@app.delete("/api/tables/{name}")
def drop_table(name: str):
    with lock:
        if name not in ctx.tables():
            raise HTTPException(404, "No such table")
        if sources.get(name, {}).get("model"):
            raise HTTPException(400, "This table is built by a model. Delete the model in the Models tab instead.")
        ctx.unregister(name)
        src = sources.pop(name, None)
        row_counts.pop(name, None)
        save_manifest()
    return {"dropped": name}


class QueryBody(BaseModel):
    sql: str
    limit: int = 200


def execute_sql(sql: str, limit: int = 200) -> dict:
    statements = split_statements(sql)
    if not statements:
        raise HTTPException(400, "Nothing to run.")
    t0 = time.perf_counter()
    with lock:
        try:
            df = None
            for s in statements:
                df = ctx.execute(s).collect()
        except Exception as e:
            raise HTTPException(400, str(e))
        row_counts.clear()  # derived tables may have changed
    return store_result(df, sql, t0, limit)


def store_result(df: pl.DataFrame, sql: str, t0: float, limit: int) -> dict:
    rid = uuid.uuid4().hex
    results[rid] = {"df": df, "sql": sql}
    while len(results) > MAX_RESULTS_KEPT:
        results.popitem(last=False)
    limit = max(1, min(limit, MAX_PAGE))
    return {
        "result_id": rid,
        "columns": schema_info(df.schema),
        "rows": page_rows(df.head(limit)),
        "total": df.height,
        "offset": 0,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


def profile_df(name: str) -> pl.DataFrame:
    """One row per column: type, nulls, distinct values, min, max, mean. One pass over the table."""
    if name not in ctx.tables():
        raise HTTPException(404, "No such table")
    lf = ctx.execute(f'SELECT * FROM "{name}"')
    schema = lf.collect_schema()
    exprs = [pl.len().alias("rows")]
    for i, (c, t) in enumerate(schema.items()):
        col = pl.col(c)
        exprs.append(col.null_count().alias(f"nulls{i}"))
        if t.is_nested():
            continue
        exprs.append(col.n_unique().alias(f"distinct{i}"))
        if t.is_numeric() or t.is_temporal() or t == pl.String:
            exprs += [col.min().cast(pl.String).alias(f"min{i}"), col.max().cast(pl.String).alias(f"max{i}")]
        if t.is_numeric():
            exprs.append(col.mean().cast(pl.Float64).alias(f"mean{i}"))
    try:
        r = lf.select(exprs).collect().row(0, named=True)
    except Exception as e:
        raise HTTPException(400, f"Profiling failed: {e}")
    n = r["rows"]
    out = []
    for i, (c, t) in enumerate(schema.items()):
        nulls = r[f"nulls{i}"]
        out.append({"column": c, "dtype": str(t), "rows": n, "nulls": nulls,
                    "null_pct": round(100 * nulls / n, 2) if n else 0.0,
                    "distinct": r.get(f"distinct{i}"), "min": r.get(f"min{i}"), "max": r.get(f"max{i}"),
                    "mean": r.get(f"mean{i}")})
    return pl.DataFrame(out, schema={"column": pl.String, "dtype": pl.String, "rows": pl.Int64, "nulls": pl.Int64,
                                     "null_pct": pl.Float64, "distinct": pl.Int64, "min": pl.String,
                                     "max": pl.String, "mean": pl.Float64})


@app.post("/api/tables/{name}/profile")
def profile_table(name: str, limit: int = 200):
    t0 = time.perf_counter()
    with lock:
        df = profile_df(name)
    return store_result(df, f'-- profile of "{name}"', t0, limit)


@app.post("/api/query")
def run_query(body: QueryBody):
    return execute_sql(body.sql, body.limit)


# --------------------------------------------------------------------------- local model: settings and Ask

def _app_version() -> str:
    """The release version: the desktop app hands it over (its package version, which names the installers); from source it is read from desktop/package.json."""
    v = os.environ.get("LAKESIDE_VERSION", "").strip()
    if not v:
        try:
            v = json.loads((Path(__file__).parent / "desktop" / "package.json").read_text(encoding="utf-8")).get("version", "")
        except Exception:
            v = ""
    return v or "dev"


@app.get("/api/version")
def version():
    return {"version": _app_version(), "desktop": bool(os.environ.get("LAKESIDE_VERSION"))}


@app.get("/api/settings")
def get_settings():
    return {"settings": settings_store.public(), "providers": llm.PROVIDERS, "engine_active": ENGINE}


@app.put("/api/settings")
def put_settings(body: dict):
    settings_store.save(body)
    return {"settings": settings_store.public()}


@app.post("/api/llm/models")
def llm_models(body: dict):
    s = settings_store.resolve(body)
    return {"models": llm.list_models(s)}


@app.post("/api/llm/test")
def llm_test(body: dict):
    s = settings_store.resolve(body)
    t0 = time.perf_counter()
    reply = llm.chat(s, [{"role": "user", "content": "Reply with the single word: ready"}], max_tokens=64)
    return {"ok": True, "reply": reply[:200], "elapsed_ms": round((time.perf_counter() - t0) * 1000)}


class AskBody(BaseModel):
    question: str
    previous_sql: str | None = None
    limit: int = 200


def ask_events(body: AskBody):
    """The Ask pipeline as a stream of events: phase, think, token, then final (or error)."""
    try:
        if not body.question.strip():
            raise HTTPException(400, "Type a question first.")
        s = settings_store.load()
        yield {"type": "phase", "text": "Reading your table schemas…"}
        with lock:
            table = llm.profile_target(body.question, list(ctx.tables()))
            if table:  # profiling is deterministic: no model, no invented SQL, every column covered
                yield {"type": "phase", "text": f'Profiling "{table}"…'}
                t0 = time.perf_counter()
                result = store_result(profile_df(table), f'-- profile of "{table}"', t0, body.limit)
                yield {"type": "final", "sql": None, "result": result, "model": None, "attempts": 0,
                       "text": f'Built-in profile of "{table}": one row per column with type, nulls, distinct values, min, max and mean. '
                               'Ask for specifics (e.g. "top 10 cities by count") to have the model write a query.'}
                return
            schema = llm.schema_text(ctx, s["sample_rows"])
        rel, ex, dd = relations_text(), examples_text(body.question), docs_text(body.question)
        messages = llm.build_messages(s, schema + ("\n\n" + dd if dd else "") + ("\n\n" + rel if rel else "") + ("\n\n" + ex if ex else ""), body.question, body.previous_sql)
        sql, text, error = None, "", None
        for attempt in range(3):  # up to two automatic repair rounds
            if attempt == 0:
                yield {"type": "phase", "text": f"Waiting for {s['model'] or 'the model'}…", "attempt": 1}
            else:
                yield {"type": "phase", "text": f"Retrying (attempt {attempt + 1} of 3): {error[:110]}", "attempt": attempt + 1, "reset": True}
            parts = []
            for kind, piece in llm.chat_stream(s, messages):
                if kind == "token":
                    parts.append(piece)
                yield {"type": kind, "text": piece}
            reply = llm.strip_thinking("".join(parts))
            sql, text = llm.extract_sql(reply)
            if not sql:
                yield {"type": "final", "sql": None, "text": text or "The model did not return a query.", "model": s["model"]}
                return
            yield {"type": "phase", "text": "Running the query…"}
            try:
                llm.check_read_only(sql)
                result = execute_sql(sql, body.limit)
                yield {"type": "final", "sql": sql, "text": text, "result": result, "model": s["model"], "attempts": attempt + 1}
                return
            except HTTPException as e:
                error = str(e.detail)
                messages += [{"role": "assistant", "content": reply},
                             {"role": "user", "content": f"That query failed:\n{error}\nReturn a corrected query in a ```sql block."}]
        yield {"type": "final", "sql": sql, "text": text, "error": error, "model": s["model"], "attempts": 3}
    except HTTPException as e:
        yield {"type": "error", "message": str(e.detail)}
    except Exception as e:  # never leave the page waiting
        yield {"type": "error", "message": f"Unexpected error: {e}"}


@app.post("/api/ask/stream")
def ask_stream(body: AskBody):
    """Newline-delimited JSON events. Closing the connection stops the model (the stream is closed with it)."""
    def lines():
        for e in ask_events(body):
            yield json.dumps(e, default=str) + "\n"
    return StreamingResponse(lines(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache"})


@app.post("/api/ask")
def ask(body: AskBody):
    """Same pipeline without streaming: returns the final event."""
    last = None
    for e in ask_events(body):
        last = e
        if e["type"] == "error":
            raise HTTPException(400, e["message"])
    return last


@app.get("/api/result/{rid}")
def result_page(rid: str, offset: int = 0, limit: int = 200, sort: str | None = None, desc: bool = False):
    df: pl.DataFrame = get_result(rid)["df"]
    if sort:
        if sort not in df.columns:
            raise HTTPException(400, "Unknown column")
        df = df.sort(sort, descending=desc, nulls_last=True)
    limit = max(1, min(limit, MAX_PAGE))
    offset = max(0, offset)
    return {"columns": schema_info(df.schema), "rows": page_rows(df.slice(offset, limit)),
            "total": df.height, "offset": offset}


@app.get("/api/result/{rid}/profile")
def result_profile(rid: str, column: str):
    df: pl.DataFrame = get_result(rid)["df"]
    if column not in df.columns:
        raise HTTPException(400, "Unknown column")
    return series_profile(df[column], column)


@app.get("/api/tables/{name}/columns/{column}/profile")
def table_column_profile(name: str, column: str):
    """Profile one column of a loaded table or view (the whole table, not a result page)."""
    with lock:
        if name not in ctx.tables():
            raise HTTPException(404, "No such table")
        try:
            df = ctx.execute(f'SELECT "{column.replace(chr(34), chr(34) * 2)}" FROM "{name}"').collect()
        except Exception as e:
            raise HTTPException(400, f"Cannot read column: {e}")
    return series_profile(df[df.columns[0]], column)


def series_profile(s: pl.Series, column: str) -> dict:
    info = {"column": column, "dtype": str(s.dtype), "rows": s.len(), "nulls": s.null_count()}
    if s.dtype.is_nested():
        info["note"] = "Nested column: no distinct/min/max."
        return info
    info["null_pct"] = round(100 * s.null_count() / s.len(), 2) if s.len() else 0.0
    info["distinct"] = s.n_unique()
    if s.dtype.is_numeric() or s.dtype.is_temporal() or s.dtype == pl.String:
        info.update(min=str(s.min()), max=str(s.max()))
    if s.dtype.is_numeric():
        info.update(mean=s.mean(), median=s.median(), std=s.std())
    top = s.drop_nulls().value_counts(sort=True).head(8)
    info["top"] = [[str(v), n] for v, n in zip(top[s.name].to_list(), top["count"].to_list())]
    return info


@app.get("/api/result/{rid}/export")
def export_result(rid: str, fmt: str = Query("csv", pattern="^(csv|parquet|json|ndjson)$")):
    df: pl.DataFrame = get_result(rid)["df"]
    if fmt == "csv":
        body, mime = df.write_csv().encode("utf-8"), "text/csv"
    elif fmt == "json":
        body, mime = df.write_json().encode("utf-8"), "application/json"
    elif fmt == "ndjson":
        body, mime = df.write_ndjson().encode("utf-8"), "application/x-ndjson"
    else:
        buf = io.BytesIO()
        df.write_parquet(buf)
        body, mime = buf.getvalue(), "application/octet-stream"
    return Response(body, media_type=mime, headers={"Content-Disposition": f'attachment; filename="result.{fmt}"'})


class ChartBody(BaseModel):
    spec: dict


def chart_payload(df: pl.DataFrame, spec: dict) -> dict:
    """Prepared, chart-ready data for a spec (histogram bins, box stats, ...). Raises 400 if the spec does not fit the frame."""
    clean = charts.valid_spec(df, spec)
    if clean is None:
        raise HTTPException(400, "That chart type does not fit these columns (for example: a histogram needs a numeric X, a box plot a numeric Y, a heat map two different columns).")
    prep, note = charts.prepare(df, clean)
    return {"spec": clean, "columns": schema_info(prep.schema), "rows": page_rows(prep), "total": df.height, "note": note}


@app.post("/api/result/{rid}/chart")
def result_chart(rid: str, body: ChartBody):
    with lock:
        df = get_result(rid)["df"]
    return chart_payload(df, body.spec)


# --------------------------------------------------------------------------- dashboard
def run_tile(t: dict) -> dict:
    """Run one tile's query (read-only) and prepare its chart data. Never raises: errors come back in `error`."""
    out = {"id": t.get("id"), "title": t.get("title"), "sql": t["sql"], "spec": t["spec"], "span": t.get("span", 1)}
    t0 = time.perf_counter()
    try:
        llm.check_read_only(t["sql"])
        with lock:
            df = ctx.execute(t["sql"].strip().rstrip(";")).collect()
        out["src_columns"] = schema_info(df.schema)      # the query's own columns, for the tile editor's pickers
        out.update(chart_payload(df, t["spec"]))
        out["insight"] = dash.insights(df, out["spec"])
    except HTTPException as e:
        out["error"] = str(e.detail)
    except Exception as e:
        out["error"] = str(e)
    out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


def run_kpi(k: dict) -> dict:
    out = {"label": k["label"], "note": k.get("note", ""), "fmt": k.get("fmt")}
    try:
        llm.check_read_only(k["sql"])
        with lock:
            df = ctx.execute(k["sql"].strip().rstrip(";")).collect()
        out["text"] = dash.kpi_text(df.item(0, 0) if df.height and df.width else None, k.get("fmt"))
    except Exception as e:
        out["text"], out["error"] = "–", str(getattr(e, "detail", e))[:200]
    return out


def bpath(bid: str | None) -> Path:
    """File of the dashboard `bid`; with no id, the most recently changed one (a first one is created if there is none)."""
    BOARDS.mkdir(parents=True, exist_ok=True)
    if bid:
        if not re.fullmatch(r"[a-z0-9]{1,16}", bid):
            raise HTTPException(400, "Bad dashboard id.")
        return BOARDS / f"{bid}.json"
    items = dash.list_boards(BOARDS)
    if items:
        return BOARDS / f"{items[0]['id']}.json"
    p = BOARDS / "main.json"
    dash.save_board(p, {"title": "Dashboard"})
    return p


def migrate_boards() -> None:
    BOARDS.mkdir(parents=True, exist_ok=True)
    if BOARD.exists() and not any(f for f in BOARDS.glob("*.json") if not f.name.endswith(".bak.json")):
        (BOARDS / "main.json").write_bytes(BOARD.read_bytes())


migrate_boards()
B = Query(None, alias="board")        # ?board=<id> on every dashboard endpoint


@app.get("/api/boards")
def api_boards():
    BOARDS.mkdir(parents=True, exist_ok=True)
    return {"boards": dash.list_boards(BOARDS)}


@app.post("/api/boards")
def api_board_create(body: dict):
    bid = uuid.uuid4().hex[:8]
    saved = dash.save_board(BOARDS / f"{bid}.json", {"title": str(body.get("title") or "New dashboard")})
    return {**saved, "id": bid}


@app.delete("/api/boards/{bid}")
def api_board_delete(bid: str):
    p = bpath(bid)
    if not p.exists():
        raise HTTPException(404, "No such dashboard.")
    trash = BOARDS / "_trash"
    trash.mkdir(exist_ok=True)
    p.replace(trash / f"{bid}-{int(time.time())}.json")      # moved aside, not erased
    return {"ok": True}


def stamp_board(board: dict, kpis: list[dict]) -> dict:
    return {**board, "refreshed": datetime.now().isoformat(timespec="seconds"), "kpi_cache": [{"label": k["label"], "text": k.get("text", "")} for k in kpis]}


@app.get("/api/dashboard")
def get_dashboard(bid: str | None = B):
    return dash.load_board(bpath(bid))


@app.put("/api/dashboard")
def put_dashboard(body: dict, bid: str | None = B):
    return dash.save_board(bpath(bid), {**dash.load_board(bpath(bid)), **body})


@app.post("/api/dashboard/tiles")
def add_tiles(body: dict, bid: str | None = B):
    """Append tiles (pin). {"tiles": [...], "replace": false}"""
    board = dash.load_board(bpath(bid))
    new = [c for c in (dash.clean_tile({**t, "id": None}) for t in body.get("tiles", [])) if c]
    if not new:
        raise HTTPException(400, "Nothing to pin: the query or chart settings are missing.")
    if body.get("replace"):
        board.update(tiles=new, summary="", subtitle="", kpis=[])      # a new board gets a new overview
    else:
        board["tiles"] = board["tiles"] + new
    if len(board["tiles"]) > dash.MAX_TILES:
        raise HTTPException(400, f"A dashboard holds at most {dash.MAX_TILES} charts. Remove some first.")
    return {**dash.save_board(bpath(bid), board), "id": bpath(bid).stem}


@app.post("/api/dashboard/run")
def run_dashboard(body: dict, bid: str | None = B):
    """Run the saved tiles and KPIs (or the `tiles` sent in the body, e.g. an unsaved preview). One result per tile."""
    tiles = body.get("tiles")
    board = dash.load_board(bpath(bid)) if tiles is None else None
    if tiles is None:
        tiles = board["tiles"]
    tiles = [c for c in (dash.clean_tile(t) for t in tiles) if c][: dash.MAX_TILES]
    out = {"results": [run_tile(t) for t in tiles]}
    if board is not None:
        out["kpis"] = [run_kpi(k) for k in board["kpis"]]
        dash.save_board(bpath(bid), stamp_board(board, out["kpis"]))
    return out


@app.post("/api/dashboard/overview")
def dashboard_overview(body: dict, bid: str | None = B):
    """(Re)build the board's subtitle, KPIs and executive summary from its charts. {"ai": bool, "reset": bool}.
    The numbers always come from queries; the model only phrases them, and its text is dropped if it introduces a figure."""
    board = dash.load_board(bpath(bid))
    if not board["tiles"]:
        raise HTTPException(400, "Add some charts first.")
    reset, want_ai = bool(body.get("reset")), bool(body.get("ai"))
    with lock:
        names = list(ctx.tables())
    table = dash.table_of(board, names)
    rows = None
    if table:
        with lock:
            df = ctx.execute(f'SELECT * FROM "{table}" LIMIT 200000').collect()
            rows = int(ctx.execute(f'SELECT COUNT(*) FROM "{table}"').collect().item(0, 0))
        if reset or not board["kpis"]:
            board["kpis"] = dash.auto_kpis(table, df)
    results = [run_tile(t) for t in board["tiles"]]
    kpis = [run_kpi(k) for k in board["kpis"]]
    if table and board["title"] == "Dashboard":
        board["title"] = table.replace("_", " ").strip().title() + " overview"
    board["subtitle"] = f"{table} — {rows:,} rows" if table and rows is not None else (board["subtitle"] or "")
    facts = dash.facts_text(kpis, results)
    summary, note = "", ""
    s = settings_store.load()
    if want_ai and s.get("model"):
        try:
            msgs = [{"role": "system", "content": dash.SUMMARY_SYSTEM},
                    {"role": "user", "content": f"Dashboard: {board['title']}\n\nFACTS\n{facts}" + (" /no_think" if s.get("no_think") else "")}]
            text = llm.strip_thinking(llm.chat(s, msgs, max_tokens=1500)).strip()
            if text and dash.summary_ok(text, facts):
                summary = text
            else:
                note = "The model's summary used a figure that is not in the data, so a plain summary was used instead."
        except Exception as e:
            note = f"The model was unavailable ({getattr(e, 'detail', e)}); a plain summary was used."
    if not summary and (reset or want_ai or not board["summary"]):
        summary = dash.fallback_summary(board["title"], rows, kpis, results)
    if summary:
        board["summary"] = summary
    saved = {**dash.save_board(bpath(bid), stamp_board(board, kpis)), "id": bpath(bid).stem}
    return {"board": saved, "results": results, "kpis": kpis, "note": note}


@app.get("/api/dashboard/export")
def export_dashboard(bid: str | None = B):
    board = dash.load_board(bpath(bid))
    page = dash.export_html(board, [run_tile(t) for t in board["tiles"]], [run_kpi(k) for k in board["kpis"]],
                            (BASE / "static" / "charts.js").read_text(encoding="utf-8"))
    name = re.sub(r"[^A-Za-z0-9_-]+", "_", board["title"]).strip("_") or "dashboard"
    return Response(page, media_type="text/html; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}.html"'})


def dash_events(table: str | None, request: str, s: dict, glossary: str, source: str | None = None):
    """Design and run a dashboard. Events: phase, think, token, note, tile, final. The model proposes; failed tiles are dropped
    and the set is topped up with automatic tiles so there are always at least four charts."""
    with lock:
        names = list(ctx.tables())
        if source in ("bronze", "silver", "gold"):
            names = [n for n in names if engine.Layers.lookup(n) == source]
        elif table in names:
            names = [table]
        if not names:
            yield {"type": "error", "message": f"There are no {source} tables yet. Pick another source, or build some first." if source in ("bronze", "silver", "gold") else "Add a table first, then I can build a dashboard from it."}
            return
        schema = llm.schema_text(ctx, s["sample_rows"], set(names))
        rel = relations_text(set(names)) if len(names) > 1 else ""
        hints = dash.join_hints(ctx, names, bool(rel)) if len(names) > 1 else ""     # with keys defined, the guessed joins stay out: only the date-table hints remain
        hints = (rel + ("\n\n" + hints if hints else "")) if rel else hints
        dd = docs_text(request, set(names))
        hints = (dd + ("\n\n" + hints if hints else "")) if dd else hints
        if table not in names:        # the table the automatic charts fall back to: the biggest one in scope
            sizes = {}
            for n in names:
                try:
                    sizes[n] = ctx.execute(f'SELECT COUNT(*) AS n FROM "{n}"').collect().item()
                except Exception:
                    sizes[n] = 0
            table = max(names, key=lambda n: sizes[n])
    good, notes, seen = [], [], set()

    def keep(t: dict, auto: bool):
        r = run_tile(t)
        if r.get("error"):
            notes.append(f'Skipped "{t.get("title")}": {r["error"][:140]}')
            return None
        sig = (r["spec"]["type"], r["spec"].get("x"), r["spec"].get("y"))
        if sig in seen:
            return None
        seen.add(sig)
        good.append(r)
        return {"type": "tile", "n": len(good), "auto": auto, "tile": r}

    if s.get("model"):
        yield {"type": "phase", "text": f"Asking {s['model']} to design the dashboard…"}
        messages = [{"role": "system", "content": dash.DASH_SYSTEM + glossary + "\n\nSCHEMA\n" + schema + ("\n\n" + hints if hints else "")},
                    {"role": "user", "content": f"Design a dashboard. The user asked: {request}" + (" /no_think" if s.get("no_think") else "")}]
        parts = []
        try:
            for kind, piece in llm.chat_stream(s, messages):
                if kind == "token":
                    parts.append(piece)
                yield {"type": kind, "text": piece}
            proposals = dash.parse_tiles(llm.strip_thinking("".join(parts)))
            if not proposals:
                notes.append("The model did not return a usable dashboard design.")
        except Exception as e:
            proposals = []
            notes.append(f"The model was unavailable ({getattr(e, 'detail', e)}).")
        yield {"type": "phase", "text": "Running the charts…", "reset": True}
        for t in proposals:
            ev = keep(t, False)
            if ev:
                yield ev
    if len(good) < 4:
        yield {"type": "phase", "text": "Adding automatic charts…", "reset": True}
        with lock:
            sample = ctx.execute(f'SELECT * FROM "{table}" LIMIT 200000').collect()
        for t in dash.auto_tiles(table, sample):
            if len(good) >= 6:
                break
            ev = keep(t, True)
            if ev:
                yield ev
        notes.append(f'Filled up with automatic charts for "{table}".' if good else "")
    if not good:
        yield {"type": "error", "message": "Could not build any chart from this data. " + " ".join(n for n in notes if n)}
        return
    text = f"I built a dashboard with {len(good)} chart{'s' if len(good) != 1 else ''}: " + ", ".join(f"**{g['title']}**" for g in good) + \
           ". Pin them to the Dashboard tab to keep them, re-run them any time, or export them as one HTML file."
    if any(n for n in notes):
        text += "\n\n" + " ".join(n for n in notes if n)
    yield {"type": "final", "text": text, "queries": [g["sql"] for g in good], "model": s.get("model"), "followups": [], "dash": True}


class BuildBody(BaseModel):
    table: str | None = None
    source: str | None = None         # "bronze" | "silver" | "gold": design from every table in that layer, joins allowed
    request: str = "Build me a dashboard"


@app.post("/api/dashboard/build")
def build_dashboard(body: BuildBody):
    s = settings_store.load()
    gloss = llm.glossary_block(s)

    def lines():
        try:
            for e in dash_events(body.table, body.request.strip() or "Build me a dashboard", s, gloss, body.source):
                yield json.dumps(e, default=str) + "\n"
        except Exception as e:
            yield json.dumps({"type": "error", "message": f"Unexpected error: {e}"}) + "\n"
    return StreamingResponse(lines(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache"})


class ChatTurn(BaseModel):
    q: str
    a: str
    sqls: list[str] = []


class ChatBody(BaseModel):
    question: str
    history: list[ChatTurn] = []


EDA_MAX_ROWS = 500_000


def safe_verify(text: str, frames, extras, mentions: bool = True) -> dict:
    try:
        return verify.check(text, frames, extras, mentions)
    except Exception as e:  # a failed check must never break an answer
        return {"checked": 0, "ok": 0, "unsupported": 0, "mismatch": 0, "ignored": 0, "items": [], "error": str(e)}


def eda_events(table: str, s: dict, glossary: str, extras: list[str]):
    """Full exploratory analysis of one table: exact sections first, then the model's briefing on top of them."""
    yield {"type": "phase", "text": f'Loading "{table}"…'}
    with lock:
        try:
            df = ctx.execute(f'SELECT * FROM "{table}"').collect()
        except Exception as e:
            raise HTTPException(400, f"Cannot read {table}: {e}")
    total, sampled = df.height, False
    if total > EDA_MAX_ROWS:
        df, sampled = df.sample(n=EDA_MAX_ROWS, seed=0), True
    frames, sections, n = [], [], 0
    for kind, item in eda.iter_sections(df, table, total, sampled):
        if kind == "phase":
            yield {"type": "phase", "text": item}
            continue
        n += 1
        res = store_result(item["df"], f'-- EDA: {item["title"]}', time.perf_counter(), 200)
        frames.append((item["title"], item["df"]))
        sections.append(item)
        yield {"type": "section", "n": n, "title": item["title"], "note": item.get("note"), "result": res, "chart": item.get("chart")}
    digest = [f'TABLE "{table}": {total:,} rows' + (f" (analysis on a random sample of {df.height:,} rows)" if sampled else "")]
    for sec in sections:
        digest.append(f"## {sec['title']}\n" + llm.result_text(sec["df"], max_rows=12, max_chars=1200))
    messages = [{"role": "system", "content": llm.EDA_SYSTEM + glossary}, {"role": "user", "content": "\n\n".join(digest)[:7000]}]
    text, fups = "", []
    try:
        yield {"type": "phase", "text": f"Waiting for {s['model'] or 'the model'} to write the briefing…", "reset": True}
        parts, cut = [], False
        for kind, piece in llm.chat_stream(s, messages):
            if kind == "token":
                parts.append(piece)
            elif kind == "truncated":
                cut = True
            yield {"type": kind, "text": piece}
        text, fups = llm.split_followups(llm.strip_thinking("".join(parts)))
        if cut:
            text += llm.CUT_OFF_NOTE
    except HTTPException as e:  # no model configured / server down: the exact sections above still stand
        text = f"_The analysis above is complete and exact, but no written briefing could be produced: {e.detail}_"
    if not fups:
        fups = eda.suggest_followups(df)
    yield {"type": "verify", **safe_verify(text, frames, extras, mentions=False)}   # EDA columns are statistic names (median, rows...), so no wrong-measure check
    yield {"type": "final", "text": text or "The model returned an empty briefing.", "queries": [], "model": s["model"], "followups": fups}


def chat_events(body: ChatBody):
    """A conversational turn: the model may run several read-only queries, then answers in English.
    Events: phase, think, token, step, section (EDA), chart, verify, final, error."""
    try:
        question = body.question.strip()
        if not question:
            raise HTTPException(400, "Type a question first.")
        s = settings_store.load()
        yield {"type": "phase", "text": "Reading your table schemas…"}
        with lock:
            schema = llm.schema_text(ctx, s["sample_rows"])
            tables = list(ctx.tables())
        dd = docs_text(question)
        if dd:
            schema += "\n\n" + dd
        rel = relations_text()
        if rel:
            schema += "\n\n" + rel
        ex = examples_text(question)
        if ex:
            schema += "\n\n" + ex
        glossary = llm.glossary_block(s)
        extras = [question, s.get("glossary", "")] + [t.a for t in body.history[-6:]]
        eda_table = llm.eda_target(question, tables)
        if eda_table:
            yield from eda_events(eda_table, s, glossary, extras)
            return
        dt = dash.dashboard_target(question, tables)
        if dt:
            yield from dash_events(dt["table"], question, s, glossary)
            return
        table = llm.profile_target(question, tables)

        earlier = ""
        if body.history:
            blocks = []
            for t in body.history[-6:]:
                used = "".join(f"\n  query: {q}" for q in t.sqls[-2:])
                blocks.append(f"Q: {t.q}\nA: {t.a[:1200]}{used}")
            earlier = "\n\nCONVERSATION SO FAR (earlier turns, for context only)\n" + "\n---\n".join(blocks)
        mentioned = mentioned_models(question)
        changing = ""
        for mn in mentioned:
            m = MODELS.state()[mn]
            changing += (f'\n\nMODEL "{mn}" ({m["layer"]} layer). Its current definition:\n```sql\n{MODELS.read_sql(m["layer"], mn).strip()}\n```\n'
                         f'If the user wants to change this model, reply with ONE query that is its complete NEW definition: keep every step and column of the current '
                         f'definition, add the requested change, and read from the same source tables the current definition reads. Never read from "{mn}" itself; '
                         f'a {m["layer"]} model reads from the layer below it. Return all of its columns.')
        messages = [{"role": "system", "content": llm.CHAT_SYSTEM + glossary + "\n\nSCHEMA\n" + schema + changing + earlier},
                    {"role": "user", "content": question + (" /no_think" if s.get("no_think") else "")}]

        queries, errors, last_df, last_rid, steps, nudged, frames = [], 0, None, None, 0, False, []
        if table:  # "profile X": compute it exactly, then let the model explain it
            yield {"type": "phase", "text": f'Profiling "{table}"…'}
            with lock:
                prof = profile_df(table)
            res = store_result(prof, f'-- profile of "{table}"', time.perf_counter(), 10)
            steps += 1
            last_df, last_rid = prof, res["result_id"]
            frames.append((f'profile of {table}', prof))
            yield {"type": "step", "n": steps, "label": f'Built-in profile of "{table}"', "sql": None, "result": res}
            messages += [{"role": "assistant", "content": f'I profiled the table "{table}" with the built-in profiler.'},
                         {"role": "user", "content": llm.result_text(prof, 60) + "\nNow summarise this for the user in plain English: size, "
                          "completeness (null rates), key columns, notable ranges or oddities. No SQL needed."}]

        for _ in range(llm.MAX_QUERIES + 4):
            yield {"type": "phase", "text": f"Waiting for {s['model'] or 'the model'}…" if steps == 0 else "Reading the result…", "reset": True}
            parts, cut = [], False
            for kind, piece in llm.chat_stream(s, messages):
                if kind == "token":
                    parts.append(piece)
                elif kind == "truncated":
                    cut = True
                yield {"type": kind, "text": piece}
            reply = llm.strip_thinking("".join(parts))
            sql, _ = llm.extract_sql(reply)
            if sql and not llm.looks_like_sql(sql):   # a prose/markdown answer the model fenced as sql: it is the answer, not a query
                reply, sql = llm.unfence(reply), None
            if sql and len(queries) < llm.MAX_QUERIES and errors < 3:
                yield {"type": "phase", "text": "Running the query…"}
                try:
                    llm.check_read_only(sql)
                    res = execute_sql(sql, 10)
                    steps += 1
                    queries.append(sql)
                    last_df, last_rid = results[res["result_id"]]["df"], res["result_id"]
                    frames.append((f"query {len(queries)}", last_df))
                    yield {"type": "step", "n": steps, "sql": sql, "result": res}
                    messages += [{"role": "assistant", "content": reply},
                                 {"role": "user", "content": llm.result_text(last_df) + "\nContinue: run another query if you still need to, otherwise answer in plain English."}]
                except HTTPException as e:
                    errors += 1
                    steps += 1
                    yield {"type": "step", "n": steps, "sql": sql, "error": str(e.detail)}
                    messages += [{"role": "assistant", "content": reply},
                                 {"role": "user", "content": f"ERROR running that query: {e.detail}\nFix it and return a corrected ```sql block, or answer without a query."}]
                continue
            if sql:  # budget used up but the model still wants to query
                messages += [{"role": "assistant", "content": reply},
                             {"role": "user", "content": "No more queries are allowed. Answer now in plain English from the results you already have."}]
                continue
            text, spec = llm.split_chart(reply)
            text, fups = llm.split_followups(text)
            if cut:
                text += llm.CUT_OFF_NOTE
            if not queries and not nudged and not table and not cut and re.search(r"\d", text):
                # numbers with no query behind them: ask once for evidence instead of trusting them
                nudged = True
                messages += [{"role": "assistant", "content": reply},
                             {"role": "user", "content": "You have not run any query for this question yet. If your answer depends on the data, "
                              "run a ```sql query now and answer only from its result. If it truly needs no data, repeat your answer."}]
                continue
            if spec and last_df is not None:
                try:
                    yield {"type": "chart", **chart_payload(last_df, spec), "result_id": last_rid, "sql": queries[-1] if queries else None}
                except HTTPException:
                    pass   # the model's chart did not fit the result: the text answer stands on its own
            yield {"type": "verify", **safe_verify(text, frames, extras)}
            save = None
            if queries and last_df is not None and last_df.height and last_df.width:
                save = {"sql": queries[-1], "name": suggest_name(queries[-1]), "ask": bool(TRANSFORM_WORDS.search(question)),
                        "rows": last_df.height, "cols": last_df.width, "tests": models.suggest_tests(last_df), "extends": None}
                with lock:   # the query names a model (or reads its output) and keeps all its columns: a change to that model
                    st = MODELS.state()
                    for d in dict.fromkeys(mentioned + models.deps_of(queries[-1], set(st))):
                        try:
                            have = list(ctx.execute(f'SELECT * FROM "{d}" LIMIT 0').collect().columns)
                        except Exception:
                            continue
                        if set(have) <= set(last_df.columns) and (last_df.width > len(have) or d in mentioned):
                            save.update(extends=d, name=d, layer=st[d]["layer"])
                            break
                    # "create a Gold model named X": a request for a model in another layer is a new model there, never an update of the one it reads
                    want_layer, want_name = requested_model(question)
                    if want_layer:
                        if want_name:
                            if save["extends"] != want_name or st.get(want_name, {}).get("layer") != want_layer:
                                save["extends"] = None
                            save.update(name=want_name, layer=want_layer)
                        elif save["extends"] and st[save["extends"]]["layer"] != want_layer:
                            save.update(extends=None, name=suggest_name(queries[-1], want_layer), layer=want_layer)
                        else:
                            save["layer"] = want_layer
            yield {"type": "final", "text": text or "The model returned an empty answer.", "queries": queries, "model": s["model"],
                   "followups": fups or eda.suggest_followups(last_df), "save": save}
            return
        yield {"type": "error", "message": "The model kept asking for queries without answering. Try rephrasing, or use a larger model."}
    except HTTPException as e:
        yield {"type": "error", "message": str(e.detail)}
    except Exception as e:
        yield {"type": "error", "message": f"Unexpected error: {e}"}


@app.post("/api/chat/stream")
def chat_stream(body: ChatBody):
    def lines():
        t0, logs, sqls, fin, err, fails = time.time(), [execlog.stamp(f"Question: {body.question.strip()[:300]}")], [], None, None, 0
        try:
            for e in chat_events(body):
                t = e.get("type")
                if t == "step":
                    if e.get("error"):
                        fails += 1
                        logs.append(execlog.stamp(f"query {e.get('n')} FAILED: {e['error']}"))
                    elif e.get("sql"):
                        sqls.append(e["sql"])
                        logs.append(execlog.stamp(f"query {e.get('n')} ok: {e['result']['total']:,} rows in {e['result']['elapsed_ms']} ms"))
                    else:
                        logs.append(execlog.stamp(str(e.get("label") or "step")))
                elif t == "section":
                    logs.append(execlog.stamp("analysis section: " + str(e.get("title") or "")))
                elif t == "tile":
                    logs.append(execlog.stamp("dashboard chart: " + str((e.get("tile") or {}).get("title") or "")))
                elif t == "final":
                    fin = e
                    sqls = sqls or list(e.get("queries") or [])
                elif t == "error":
                    err = e.get("message")
                    logs.append(execlog.stamp("ERROR: " + str(err)))
                yield json.dumps(e, default=str) + "\n"
        finally:
            status = "failed" if err else "completed" if fin else "cancelled"
            if fin:
                logs.append(execlog.stamp(f"answered with {fin.get('model') or 'the model'} in {time.time() - t0:.1f}s"))
            EXECS.add(kind="assistant", name=body.question.strip()[:200], label="Assistant", status=status, trigger="assistant", started=t0,
                      records=len(sqls), error=err or (f"{fails} quer{'y' if fails == 1 else 'ies'} failed along the way" if fails and not fin else None),
                      logs=logs, code="\n\n".join(q.strip().rstrip(";") + ";" for q in sqls), answer=(fin or {}).get("text") or "",
                      extra={"llm": (fin or {}).get("model"), "failed_queries": fails})
    return StreamingResponse(lines(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache"})


@app.get("/logo.svg")
def logo_svg():
    return FileResponse(BASE / "static" / "logo.svg", media_type="image/svg+xml")


@app.get("/charts.js")
def charts_js():
    return FileResponse(BASE / "static" / "charts.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/")
def index():
    # the chart script is requested as /charts.js?v=<its modification time>, so a browser can never keep an old copy of it
    f = BASE / "static" / "index.html"
    ver = int((BASE / "static" / "charts.js").stat().st_mtime)
    page = f.read_text(encoding="utf-8").replace('src="/charts.js"', f'src="/charts.js?v={ver}"')
    return Response(page, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


if __name__ == "__main__":
    if "--pick" in sys.argv:                  # the packaged app has no `python -c`, so it opens the file dialog itself
        exec(PICK_SCRIPT)
        sys.exit(0)
    print(f"Lakeside ({ENGINE}, polars {pl.__version__}) on http://{HOST}:{PORT}")
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
