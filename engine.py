"""SQL engines. The app talks to one small interface; two implementations sit behind it.

    tables()               -> names of every table and view
    execute(sql)           -> a lazy result with .collect() -> pl.DataFrame, .collect_schema(), .head(n), .select(exprs)
    add_file(name, src)    -> make a file (csv / parquet / json / ndjson / excel sheet) queryable as `name`
    add_view(name, sql)    -> save a query as `name`
    unregister(name)

PolarsEngine wraps pl.SQLContext (the original behaviour). DuckEngine runs the same SQL in DuckDB and hands every
result back as a Polars DataFrame (`.pl()`), so charts, EDA, the verifier and the dashboards do not care which one ran.
Both are used under the app's single lock.
"""
from __future__ import annotations

import re
from pathlib import Path

import polars as pl


def sniff_separator(path: Path) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        head = "".join(f.readline() for _ in range(5))
    counts = {s: head.count(s) for s in [",", "\t", "|", ";"]}
    best = max(counts, key=counts.get)
    return best if counts[best] else ","


def make_frame(src: dict) -> pl.LazyFrame:
    path, kind = src["path"], src["kind"]
    if kind == "csv":
        return pl.scan_csv(path, separator=sniff_separator(Path(path)), infer_schema_length=10000,
                           try_parse_dates=True, ignore_errors=False, truncate_ragged_lines=True)
    if kind == "parquet":
        return pl.scan_parquet(path)
    if kind == "ndjson":
        return pl.scan_ndjson(path)
    if kind == "json":
        return pl.read_json(path).lazy()
    if kind == "excel":
        return pl.read_excel(path, sheet_name=src["sheet"]).lazy()
    raise ValueError(f"unsupported kind {kind}")


# --------------------------------------------------------------------------- schema-qualified names
# Tables live in the bronze / silver / gold layers. `silver.sales` and `silver."sales"` are accepted everywhere; they are
# rewritten to the plain table name before the engine sees the query. Only a real table in that layer is rewritten.
LAYERS = ("bronze", "silver", "gold")
_QUAL = re.compile(r"""('(?:[^']|'')*')|(?<![\w."])(?:"(bronze|silver|gold)"|\b(bronze|silver|gold))\s*\.\s*("(?:[^"]|"")+"|[A-Za-z_]\w*)|("(?:[^"]|"")*")""", re.I)


class Layers:
    """Maps table name -> layer; set by the app. `qualify` is applied to every query."""
    lookup = staticmethod(lambda name: None)

    @classmethod
    def qualify(cls, sql: str) -> str:
        if not re.search(r"\b(bronze|silver|gold)\b", sql, flags=re.I):
            return sql

        def fix(m):
            layer = (m.group(2) or m.group(3) or "").lower()
            if not layer:
                return m.group(0)
            raw = m.group(4)
            name = raw[1:-1].replace('""', '"') if raw.startswith('"') else raw
            have = cls.lookup(name)
            if have is None:
                return m.group(0)                                       # not a table: a column or alias called silver, say
            if have != layer:
                raise ValueError(f'"{name}" is in the {have} layer, not {layer}. Use {have}.{name} or just {name}.')
            return '"' + name.replace('"', '""') + '"'
        return _QUAL.sub(fix, sql)


# --------------------------------------------------------------------------- Polars
class PolarsEngine:
    name = "polars"
    label = "Polars SQL"

    def __init__(self) -> None:
        self.sql = pl.SQLContext(eager=False)

    def tables(self) -> list[str]:
        return list(self.sql.tables())

    def execute(self, sql: str):
        return self.sql.execute(Layers.qualify(sql))   # a pl.LazyFrame

    def add_file(self, name: str, src: dict) -> None:
        frame = make_frame(src)
        frame.collect_schema()                 # fail early on unreadable files
        self.sql.register(name, frame)

    def add_view(self, name: str, sql: str) -> None:
        frame = self.sql.execute(Layers.qualify(sql))
        frame.collect_schema()
        self.sql.register(name, frame)

    def unregister(self, name: str) -> None:
        self.sql.unregister(name)


# --------------------------------------------------------------------------- DuckDB
def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _lit(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


class DuckResult:
    """A query that has not run yet; mirrors the few LazyFrame methods the app uses."""

    def __init__(self, eng: "DuckEngine", sql: str) -> None:
        self.eng, self.sql = eng, sql.strip().rstrip(";")

    def collect(self) -> pl.DataFrame:
        return self.eng.run(self.sql)

    def collect_schema(self) -> pl.Schema:
        return self.eng.run(f"SELECT * FROM ({self.sql}) AS _q LIMIT 0").schema

    def head(self, n: int) -> "DuckResult":
        return DuckResult(self.eng, f"SELECT * FROM ({self.sql}) AS _q LIMIT {int(n)}")

    limit = head

    def select(self, exprs):                   # profiling: Polars expressions over the materialised result
        return self.collect().lazy().select(exprs)


class DuckEngine:
    name = "duckdb"
    label = "DuckDB"

    def __init__(self) -> None:
        import duckdb
        self.con = duckdb.connect(":memory:")
        self.order: list[str] = []             # registration order, so the table list stays stable

    def run(self, sql: str) -> pl.DataFrame:
        rel = self.con.sql(sql)
        if rel is None:                        # SET / CREATE / DROP ...: nothing to show
            return pl.DataFrame()
        df = pl.from_arrow(rel.to_arrow_table())
        fix = []
        for c, t in df.schema.items():
            if isinstance(t, pl.Decimal):      # DuckDB sums integers into 128-bit decimals: whole numbers stay integers
                fix.append(pl.col(c).cast(pl.Int64 if not t.scale else pl.Float64))
        return df.with_columns(fix) if fix else df

    def tables(self) -> list[str]:
        have = {r[0] for r in self.con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'").fetchall()}
        return [n for n in self.order if n in have] + sorted(have - set(self.order))

    def execute(self, sql: str) -> DuckResult:
        return DuckResult(self, Layers.qualify(sql))

    def _drop(self, name: str) -> None:
        for stmt in (f"DROP VIEW IF EXISTS {_q(name)}", f"DROP TABLE IF EXISTS {_q(name)}"):
            try:
                self.con.execute(stmt)
            except Exception:
                pass
        try:
            self.con.unregister(name)
        except Exception:
            pass

    def _create(self, name: str, body: str) -> None:
        self._drop(name)
        try:
            self.con.execute(f"CREATE VIEW {_q(name)} AS {body}")
            self.con.execute(f"SELECT * FROM {_q(name)} LIMIT 0")      # bind now, so an unreadable file fails here
        except Exception:
            self._drop(name)
            raise
        if name not in self.order:
            self.order.append(name)

    def add_file(self, name: str, src: dict) -> None:
        path, kind = src["path"], src["kind"]
        if kind == "csv":
            self._create(name, f"SELECT * FROM read_csv({_lit(path)}, sample_size=100000)")
        elif kind == "parquet":
            self._create(name, f"SELECT * FROM read_parquet({_lit(path)})")
        elif kind in ("json", "ndjson"):
            self._create(name, f"SELECT * FROM read_json_auto({_lit(path)})")
        elif kind == "excel":                  # sheets are read with Polars (fastexcel) and handed over as an Arrow table
            df = pl.read_excel(path, sheet_name=src["sheet"])
            self._drop(name)
            self.con.register(name, df.to_arrow())
            if name not in self.order:
                self.order.append(name)
        else:
            raise ValueError(f"unsupported kind {kind}")

    def add_view(self, name: str, sql: str) -> None:
        self._create(name, Layers.qualify(sql).strip().rstrip(";"))

    def unregister(self, name: str) -> None:
        self._drop(name)
        if name in self.order:
            self.order.remove(name)


def make(name: str):
    if name == "duckdb":
        return DuckEngine()
    return PolarsEngine()
