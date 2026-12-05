"""SQLite storage: audit log, decisions, snapshots, chat history."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY, ts REAL, actor TEXT, kind TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY, ts REAL, campaign TEXT, action TEXT, from_level REAL,
  to_level REAL, mode TEXT, executed INTEGER, summary TEXT, reasons TEXT, alert TEXT
);
CREATE TABLE IF NOT EXISTS snapshots (
  id INTEGER PRIMARY KEY, ts REAL, dialer TEXT, data TEXT
);
CREATE TABLE IF NOT EXISTS chat (
  id INTEGER PRIMARY KEY, ts REAL, channel TEXT, peer TEXT, role TEXT, text TEXT
);
"""


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)

    def _exec(self, sql: str, args: tuple = ()) -> None:
        with self._lock:
            self._db.execute(sql, args)
            self._db.commit()

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    # audit ---------------------------------------------------------------
    def audit(self, actor: str, kind: str, detail: dict | str) -> None:
        if not isinstance(detail, str):
            detail = json.dumps(detail, default=str)
        self._exec("INSERT INTO audit(ts,actor,kind,detail) VALUES(?,?,?,?)", (time.time(), actor, kind, detail))

    def recent_audit(self, limit: int = 50) -> list[dict]:
        return self._rows("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))

    # decisions -----------------------------------------------------------
    def add_decision(self, campaign: str, d, mode: str, executed: bool) -> None:
        self._exec(
            "INSERT INTO decisions(ts,campaign,action,from_level,to_level,mode,executed,summary,reasons,alert)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (d.ts, campaign, d.action.value, d.from_level, d.to_level, mode, int(executed),
             d.summary(), json.dumps(d.reasons), d.alert),
        )

    def recent_decisions(self, limit: int = 30, interesting_only: bool = False) -> list[dict]:
        where = "WHERE action != 'HOLD' OR alert IS NOT NULL" if interesting_only else ""
        return self._rows(f"SELECT * FROM decisions {where} ORDER BY id DESC LIMIT ?", (limit,))

    # snapshots -----------------------------------------------------------
    def add_snapshot(self, dialer: str, data: dict) -> None:
        self._exec("INSERT INTO snapshots(ts,dialer,data) VALUES(?,?,?)",
                   (time.time(), dialer, json.dumps(data, default=str)))

    def prune(self, keep_days: float = 14) -> None:
        cutoff = time.time() - keep_days * 86400
        self._exec("DELETE FROM snapshots WHERE ts < ?", (cutoff,))

    # chat ----------------------------------------------------------------
    def add_chat(self, channel: str, peer: str, role: str, text: str) -> None:
        self._exec("INSERT INTO chat(ts,channel,peer,role,text) VALUES(?,?,?,?,?)",
                   (time.time(), channel, peer, role, text))

    def chat_history(self, channel: str, peer: str, limit: int = 20) -> list[dict]:
        rows = self._rows("SELECT * FROM chat WHERE channel=? AND peer=? ORDER BY id DESC LIMIT ?",
                          (channel, peer, limit))
        return list(reversed(rows))
