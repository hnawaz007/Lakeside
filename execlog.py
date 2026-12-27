"""Execution log: one entry per model build and per Ask (assistant) turn, kept in workspace/executions.json."""
from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path


class ExecLog:
    def __init__(self, path: Path, cap: int = 500):
        self.path, self.cap, self._lock = path, cap, threading.Lock()

    def _read(self) -> list[dict]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return []

    def add(self, *, kind: str, name: str, status: str, trigger: str, started: float, records: int | None = None,
            label: str = "", error: str | None = None, logs: list[str] | None = None, code: str = "", answer: str = "",
            extra: dict | None = None) -> str:
        """kind: 'model' | 'assistant'. status: completed | failed | cancelled."""
        eid = "ex_" + uuid.uuid4().hex[:10]
        entry = {"id": eid, "kind": kind, "name": name, "label": label, "status": status, "trigger": trigger,
                 "started": datetime.fromtimestamp(started).isoformat(timespec="seconds"),
                 "duration_ms": int((time.time() - started) * 1000), "records": records, "error": error,
                 "logs": logs or [], "code": code, "answer": answer[:2000], **(extra or {})}
        with self._lock:
            items = self._read()
            items.append(entry)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(items[-self.cap:], indent=0), encoding="utf-8")
        return eid

    def list(self) -> list[dict]:
        """Newest first, without the bulky fields."""
        return [{k: v for k, v in e.items() if k not in ("logs", "code", "answer")} for e in reversed(self._read())]

    def get(self, eid: str) -> dict | None:
        return next((e for e in self._read() if e["id"] == eid), None)

    def clear(self) -> None:
        with self._lock:
            self.path.write_text("[]", encoding="utf-8")


def stamp(msg: str) -> str:
    return f"{datetime.now().strftime('%H:%M:%S')}  {msg}"
