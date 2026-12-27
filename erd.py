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


def detect(ctx, cols: dict[str, dict[str, str]], skip: set[frozenset]) -> tuple[list[dict], dict[str, dict]]:
    """Relationships guessed from key-like columns that share a name, and per table: row count and primary-key columns.
    `skip` holds table pairs that are not relations (a model and the tables it is built from)."""
    uniq: dict[tuple[str, str], bool] = {}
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
    return rels, info


def key(r: dict) -> str:
    return f'{r["from"]}.{r["fcol"]}>{r["to"]}.{r["tcol"]}'


class Store:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        return {"pos": d.get("pos") or {}, "rels": d.get("rels") or [], "hidden": d.get("hidden") or []}

    def save(self, d: dict) -> dict:
        clean = {"pos": {str(k): [float(v[0]), float(v[1])] for k, v in (d.get("pos") or {}).items() if isinstance(v, (list, tuple)) and len(v) == 2},
                 "rels": [{k: str(r[k]) for k in ("from", "fcol", "to", "tcol", "card")} | {"auto": False} for r in (d.get("rels") or []) if all(k in r for k in ("from", "fcol", "to", "tcol", "card"))],
                 "hidden": [str(h) for h in (d.get("hidden") or [])]}
        self.path.write_text(json.dumps(clean, indent=1), encoding="utf-8")
        return clean
