"""SQLite persistence: city identity, growth, hourly history.

Only the *city's* state lives here. Because nothing is backfilled, telemetry is
never replayed — we keep the seed, each building's development points, and hourly
rollups for the in-app history panel.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path

from .collect.types import DeviceState

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (
    id         TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,
    label      TEXT NOT NULL,
    capacity   REAL DEFAULT 0,
    first_seen REAL
);
CREATE TABLE IF NOT EXISTS growth (
    device_id     TEXT PRIMARY KEY,
    dp            REAL NOT NULL DEFAULT 0,
    sampled_hours REAL NOT NULL DEFAULT 0,
    updated       REAL
);
CREATE TABLE IF NOT EXISTS hours (
    device_id TEXT NOT NULL,
    hour      INTEGER NOT NULL,
    util_sum  REAL NOT NULL DEFAULT 0,
    n         INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (device_id, hour)
);
CREATE TABLE IF NOT EXISTS saves (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT    NOT NULL,
    seed    INTEGER NOT NULL,
    created REAL    NOT NULL,
    levels  INTEGER NOT NULL DEFAULT 0,
    dp      REAL    NOT NULL DEFAULT 0,
    hours   REAL    NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS minutes (
    device_id TEXT    NOT NULL,
    minute    INTEGER NOT NULL,
    util_sum  REAL    NOT NULL DEFAULT 0,
    n         INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (device_id, minute)
);
CREATE TABLE IF NOT EXISTS events (
    ts   REAL NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL
);
"""


class InstanceLock:
    """One renderer per database: two would interleave frames and race growth."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+")
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.handle.close()
            self.handle = None
            raise RuntimeError(
                f"another city is already running against {self.path.name}"
            ) from exc

    def release(self) -> None:
        if self.handle is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            self.handle.close()
            self.handle = None


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        # The browser view samples on a background thread, so the connection must
        # not be bound to the thread that opened it. Safe because there is a
        # single writer: the sampler thread starts only after startup writes.
        self.conn = sqlite3.connect(str(path), timeout=5.0, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # -- meta --------------------------------------------------------------- #
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        self.conn.commit()

    def city_seed(self, new_seed: int | None = None) -> int:
        if new_seed is not None:
            self.set_meta("seed", str(new_seed))
            return new_seed
        stored = self.get_meta("seed")
        if stored is None:
            seed = int.from_bytes(os.urandom(4), "big")
            self.set_meta("seed", str(seed))
            self.set_meta("created", str(time.time()))
            return seed
        return int(stored)

    # -- saves -------------------------------------------------------------- #
    def _ensure_column(self, table: str, column: str, decl: str) -> None:
        cols = [r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")]
        if column not in cols:
            self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            self.conn.commit()

    def save_city(self, name: str, seed: int, stats: dict,
                  state: str | None = None) -> int:
        self._ensure_column("saves", "state", "TEXT")
        cur = self.conn.execute(
            "INSERT INTO saves(name, seed, created, levels, dp, hours, state) "
            "VALUES(?,?,?,?,?,?,?)",
            (name, int(seed), time.time(), int(stats.get("levels", 0)),
             float(stats.get("dp", 0.0)), float(stats.get("hours", 0.0)), state))
        self.conn.commit()
        return int(cur.lastrowid)

    def get_save(self, save_id: int) -> dict | None:
        row = self.conn.execute(
            "SELECT id, name, seed, created, levels, dp, hours, state FROM saves "
            "WHERE id = ?", (int(save_id),)).fetchone()
        if not row:
            return None
        keys = ("id", "name", "seed", "created", "levels", "dp", "hours", "state")
        return dict(zip(keys, row))

    def restore_growth(self, progress: dict) -> None:
        """Write per-device development points back, replacing current growth."""
        self.conn.execute("DELETE FROM growth")
        for device_id, (dp, hours) in progress.items():
            self.conn.execute(
                "INSERT INTO growth(device_id, dp, sampled_hours, updated) VALUES(?,?,?,?)",
                (device_id, float(dp), float(hours), time.time()))
        self.conn.commit()

    def list_saves(self) -> list[dict]:
        # The state column is added lazily on the first save_city; a fresh
        # database with zero saves would otherwise 500 the settings page.
        self._ensure_column("saves", "state", "TEXT")
        rows = self.conn.execute(
            "SELECT id, name, seed, created, levels, dp, hours, state FROM saves "
            "ORDER BY id DESC").fetchall()
        keys = ("id", "name", "seed", "created", "levels", "dp", "hours", "state")
        out = []
        for r in rows:
            row = dict(zip(keys, r))
            row["restorable"] = bool(row.get("state"))
            row.pop("state", None)
            out.append(row)
        return out

    def clear_growth(self) -> None:
        """Wipe the current city's progress when a fresh city is started.

        `hours` is deliberately kept: utilisation is a property of the machine,
        not of the city, and wiping it every time someone presses NEW CITY would
        erase the only long-term record the app has.
        """
        self.conn.execute("DELETE FROM growth")
        self.conn.execute("DELETE FROM events")
        self.conn.commit()

    def sampled_hours(self) -> float:
        row = self.conn.execute("SELECT COALESCE(SUM(sampled_hours), 0) FROM growth").fetchone()
        return float(row[0] or 0.0)

    # -- devices & growth --------------------------------------------------- #
    def register_devices(self, devices) -> None:
        self.conn.executemany(
            "INSERT INTO devices(id, kind, label, capacity, first_seen) VALUES(?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET label = excluded.label, capacity = excluded.capacity",
            [(d.id, d.kind, d.label, d.capacity, time.time()) for d in devices])
        for device in devices:
            self.conn.execute(
                "INSERT OR IGNORE INTO growth(device_id, dp, sampled_hours, updated) "
                "VALUES(?, 0, 0, ?)", (device.id, time.time()))
        self.conn.commit()

    def load_growth(self) -> dict[str, DeviceState]:
        rows = self.conn.execute("SELECT device_id, dp, sampled_hours FROM growth").fetchall()
        return {r[0]: DeviceState(device_id=r[0], dp=r[1], sampled_hours=r[2]) for r in rows}

    def save_growth(self, states: dict[str, DeviceState]) -> None:
        now = time.time()
        self.conn.executemany(
            "INSERT INTO growth(device_id, dp, sampled_hours, updated) VALUES(?,?,?,?) "
            "ON CONFLICT(device_id) DO UPDATE SET dp = excluded.dp, "
            "sampled_hours = excluded.sampled_hours, updated = excluded.updated",
            [(s.device_id, s.dp, s.sampled_hours, now) for s in states.values()])
        self.conn.commit()

    def add_hour(self, device_id: str, util: float, when: float) -> None:
        hour = int(when // 3600)
        self.conn.execute(
            "INSERT INTO hours(device_id, hour, util_sum, n) VALUES(?,?,?,1) "
            "ON CONFLICT(device_id, hour) DO UPDATE SET util_sum = util_sum + ?, n = n + 1",
            (device_id, hour, util, util))

    def add_minute_bulk(self, device_id: str, minute: int, util_sum: float, n: int) -> None:
        """One averaged row per device per minute — the finest grain kept."""
        if n <= 0:
            return
        self.conn.execute(
            "INSERT INTO minutes(device_id, minute, util_sum, n) VALUES(?,?,?,?) "
            "ON CONFLICT(device_id, minute) DO UPDATE SET "
            "util_sum = util_sum + ?, n = n + ?",
            (device_id, minute, util_sum, n, util_sum, n))

    def rollup_hours(self, hours: set[int]) -> None:
        """Recompute whole hours from the minute rows that feed them.

        Deterministic rather than incremental: summing minutes into the hour row
        can be re-run after a crash or a late flush without double counting.
        """
        for hour in hours:
            lo, hi = hour * 60, (hour + 1) * 60
            self.conn.execute(
                "INSERT INTO hours(device_id, hour, util_sum, n) "
                "SELECT device_id, minute / 60, SUM(util_sum), SUM(n) "
                "FROM minutes WHERE minute >= ? AND minute < ? GROUP BY device_id "
                "ON CONFLICT(device_id, hour) DO UPDATE SET "
                "util_sum = excluded.util_sum, n = excluded.n", (lo, hi))

    def prune_minutes(self, keep_days: int = 30) -> int:
        """Minute rows are the expensive ones; hours are kept forever."""
        cutoff = int(time.time() // 60) - keep_days * 1440
        cur = self.conn.execute("DELETE FROM minutes WHERE minute < ?", (cutoff,))
        return cur.rowcount

    def add_hour_bulk(self, device_id: str, hour: int, util_sum: float, n: int) -> None:
        """One write per device per flush instead of one per sample.

        The sampler runs at ~1 Hz; writing every sample means ~24 row-upserts a
        second for no gain, since the row is an average anyway. The caller
        accumulates (sum, n) in memory and hands over the batch every minute.
        """
        if n <= 0:
            return
        self.conn.execute(
            "INSERT INTO hours(device_id, hour, util_sum, n) VALUES(?,?,?,?) "
            "ON CONFLICT(device_id, hour) DO UPDATE SET "
            "util_sum = util_sum + ?, n = n + ?",
            (device_id, hour, util_sum, n, util_sum, n))

    def recent_history(self, device_id: str, limit: int = 24) -> list[float]:
        rows = self.conn.execute(
            "SELECT util_sum / MAX(n, 1) FROM hours WHERE device_id = ? "
            "ORDER BY hour DESC LIMIT ?", (device_id, limit)).fetchall()
        return [r[0] for r in reversed(rows)]

    # -- events ------------------------------------------------------------- #
    def add_event(self, kind: str, text: str) -> None:
        self.conn.execute("INSERT INTO events(ts, kind, text) VALUES(?,?,?)",
                          (time.time(), kind, text))
        self.conn.commit()

    def stats(self) -> dict:
        devices = self.conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
        total = self.conn.execute("SELECT COALESCE(SUM(dp),0) FROM growth").fetchone()[0]
        hours = self.conn.execute("SELECT COALESCE(SUM(sampled_hours),0) FROM growth").fetchone()[0]
        created = self.get_meta("created")
        return {
            "db": str(self.path),
            "seed": self.get_meta("seed"),
            "devices": devices,
            "total_dp": round(total, 1),
            "sampled_hours": round(hours, 1),
            "age_days": round((time.time() - float(created)) / 86400, 2) if created else 0.0,
        }

    def export_devices(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT d.id, d.kind, d.label, d.capacity, g.dp, g.sampled_hours "
            "FROM devices d LEFT JOIN growth g ON g.device_id = d.id "
            "ORDER BY d.kind, d.id").fetchall()
        return [dict(zip(("id", "kind", "label", "capacity", "dp", "hours"), r)) for r in rows]
