"""Deterministic check of the numbers in an answer against the query results behind it (no model involved).

Every number the answer states is looked up in an "evidence" set built from the result tables of this turn:
the cell values, column totals / averages / min / max / counts, shares of a column total (per row and for the
top-k rows combined), running sums of the top rows, ratios between columns, and the numbers that appear in the
question, the glossary and earlier answers. A number with no match is flagged. A match shows WHAT it matched
(e.g. "top 2 combined share of Total Sales"), so a number that is right for the wrong measure stands out.
"""
from __future__ import annotations

import math
import re

import polars as pl

CLAIM = re.compile(
    r"(?<![\w.\/])(?<!\w-)(?P<approx>[~≈]|about\s|around\s|roughly\s|approximately\s)?(?P<cur>[$€£])?"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?P<suf>\s?(?:%|percent\b|million\b|billion\b|thousand\b|bn\b|[KMBkmb]\b))?",
    re.I,
)
MULT = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9}
PLAIN_NUM = re.compile(r"-?\d[\d,]*\.?\d*")
MAX_EVIDENCE = 400_000


class Evidence:
    def __init__(self) -> None:
        self.vals: list[float] = []
        self.labels: list[str] = []
        self.numeric_cols: set[str] = set()

    def add(self, v, label: str) -> None:
        if v is None or len(self.vals) >= MAX_EVIDENCE:
            return
        try:
            f = float(v)
        except (TypeError, ValueError):
            return
        if math.isfinite(f):
            self.vals.append(f)
            self.labels.append(label)

    def add_text(self, text: str, label: str) -> None:
        for m in PLAIN_NUM.finditer(text or ""):
            try:
                self.add(float(m.group(0).replace(",", "").rstrip(".")), label)
            except ValueError:
                pass

    def add_df(self, df: pl.DataFrame, name: str = "") -> None:
        if df is None:
            return
        self.add(df.height, "number of rows")
        self.add(df.width, "number of columns")
        key_col = next((c for c, t in df.schema.items() if not t.is_numeric() and not t.is_nested()), None)
        keys = df[key_col].head(3000).cast(pl.String, strict=False).to_list() if key_col else None
        nums = [c for c, t in df.schema.items() if t.is_numeric()]
        self.numeric_cols.update(nums)
        sums: dict[str, float] = {}
        rowvals: dict[str, list] = {}
        for c in nums:
            s = df[c]
            v = s.drop_nulls()
            if v.len() == 0:
                continue
            self.add(v.len(), f"non-null count of {c}")
            self.add(s.null_count(), f"null count of {c}")
            self.add(v.n_unique(), f"distinct values of {c}")
            for val, what in ((v.sum(), "sum"), (v.mean(), "average"), (v.min(), "min"), (v.max(), "max"),
                              (v.median(), "median"), (v.std(), "std dev")):
                self.add(val, f"{what} of {c}")
            tot = float(v.sum())
            sums[c] = tot
            head = s.head(300).to_list()
            rowvals[c] = head
            for i, x in enumerate(head):
                where = f" ({keys[i]})" if keys and i < len(keys) and keys[i] is not None else ""
                self.add(x, f"{c}{where}")
                if x is not None and tot and v.min() >= 0:
                    self.add(x / tot * 100, f"share of {c}{where}")
            if tot and v.min() >= 0:
                cum = 0.0
                for k, x in enumerate(v.sort(descending=True).head(15).to_list(), 1):
                    cum += x
                    if k > 1:
                        self.add(cum, f"top {k} combined {c}")
                        self.add(cum / tot * 100, f"top {k} combined share of {c}")
        cols = list(sums)[:8]
        for a in cols:
            for b in cols:
                if a != b and sums[b]:
                    self.add(sums[a] / sums[b], f"{a} ÷ {b} (totals)")
                    self.add(sums[a] / sums[b] * 100, f"{a} as % of {b} (totals)")
        small = list(rowvals)[:6]
        for a in small:
            for b in small:
                if a == b:
                    continue
                for i, (x, y) in enumerate(zip(rowvals[a][:200], rowvals[b][:200])):
                    if x is not None and y:
                        where = f" ({keys[i]})" if keys and i < len(keys) and keys[i] is not None else ""
                        self.add(x / y, f"{a} ÷ {b}{where}")
                        self.add(x / y * 100, f"{a} as % of {b}{where}")
        for c, t in df.schema.items():
            if t.is_numeric() or t.is_nested():
                continue
            try:
                self.add(df[c].n_unique(), f"distinct values of {c}")
                if t == pl.String:
                    for cell in df[c].drop_nulls().head(1500).to_list():
                        self.add_text(cell, f"number inside {c}")
                else:
                    self.add_text(str(df[c].min()), f"{c}")
                    self.add_text(str(df[c].max()), f"{c}")
            except Exception:
                pass


GENERIC = {"total", "sum", "count", "amount", "number", "avg", "average", "value", "mean", "num", "qty"}


def _stems(name: str) -> set[str]:
    """Distinctive lower-case word stems of a column name ('Total Sales' -> {'sale'}, 'OrderQuantity' -> {'order','quantity'})."""
    words = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", re.sub(r"[_\s]+", " ", name))
    return {w.lower().rstrip("s") for w in words if len(w) > 3 and w.lower() not in GENERIC}


def _mentioned(after: str, cols: set[str]) -> set[str]:
    words = {w.rstrip("s") for w in re.findall(r"[a-z]+", after)}
    return {c for c in cols if _stems(c) & words}


def claims(text: str) -> list[dict]:
    seen, out = set(), []
    for m in CLAIM.finditer(text or ""):
        numtxt = m.group("num")
        v = float(numtxt.replace(",", ""))
        suf = (m.group("suf") or "").strip().lower()
        pct = suf in ("%", "percent")
        mult = MULT.get(suf, 1.0)
        dec = len(numtxt.split(".")[1]) if "." in numtxt else 0
        neg = m.start("num") > 0 and text[m.start("num") - 1] == "-"
        shown = text[m.start():m.end()].strip()
        context = pct or mult != 1 or m.group("cur") or "," in numtxt or dec > 0
        ignored = not context and v == int(v) and (v <= 12 or 1900 <= v <= 2100)
        key = (shown, ignored)
        if key in seen:
            continue
        seen.add(key)
        out.append({"text": shown, "value": (-v if neg else v) * mult, "pct": pct, "tol": (10 ** -dec) * mult,
                    "approx": bool(m.group("approx")), "ignored": ignored,
                    "after": re.split(r"[.;,:\n(]| with | and | but | while | vs | versus | compared ", text[m.end():m.end() + 60].lower())[0]})
    return out


def check(answer: str, frames: list[tuple[str, pl.DataFrame]], extras: list[str] | None = None, mentions: bool = True) -> dict:
    ev = Evidence()
    for name, df in frames:
        try:
            ev.add_df(df, name)
        except Exception:
            continue
    for t in extras or []:
        ev.add_text(t, "your question / glossary / earlier answer")
    items, ok, bad, warn, ignored = [], 0, 0, 0, 0
    for c in claims(answer):
        if c["ignored"]:
            ignored += 1
            continue
        # one unit of the last written digit, a 0.1-ppm slack for big sums the model re-added from rounded cells, and 1.5% after "~"
        tol = max(c["tol"], abs(c["value"]) * 1e-7) + (abs(c["value"]) * 0.015 if c["approx"] else 0)
        hits: list[tuple[float, str]] = []
        for f, label in zip(ev.vals, ev.labels):
            err = abs(f - c["value"])
            if err <= tol + 1e-9:
                hits.append((err, label))
        if hits:
            hits.sort(key=lambda h: (h[0], 0 if "(" not in h[1] else 1))
            labels = []
            for _, lab in hits:
                if lab not in labels:
                    labels.append(lab)
                if len(labels) == 3:
                    break
            said = _mentioned(c["after"], ev.numeric_cols) if mentions else set()
            if said and not any(any(col.lower() in lab.lower() for col in said) for _, lab in hits):
                warn += 1
                items.append({"text": c["text"], "status": "check", "sources": labels,
                              "note": f'The text says "{", ".join(sorted(said))}" but this number matches {labels[0]}.'})
                continue
            ok += 1
            items.append({"text": c["text"], "status": "ok", "sources": labels})
        else:
            bad += 1
            items.append({"text": c["text"], "status": "unsupported", "sources": []})
    return {"checked": ok + bad + warn, "ok": ok, "unsupported": bad, "mismatch": warn, "ignored": ignored, "items": items}
