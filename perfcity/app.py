"""Application loop: sample, grow, render.

Growth accrues **only** from real samples taken while this process runs. That is
the anti-backfill rule: ``dt`` is measured between consecutive samples, never
between process launches, so a month with the app closed buys nothing.
"""

from __future__ import annotations

import json
import shutil
import sys
from collections import deque
import time

from .city import growth
from .city.plan import DISTRICTS, GRID_N, fit_grid, generate
from .collect import Collector
from .collect.types import DeviceState
from .render import (CITY, DISTRICT, CityRenderer, HIDE_CURSOR, SHOW_CURSOR,
                     to_ansi, to_html, to_text)
from .store import InstanceLock, Store

ALT_SCREEN_ON = "\x1b[?1049h"
ALT_SCREEN_OFF = "\x1b[?1049l"
CLEAR = "\x1b[2J"

# Save cadence. An abrupt kill loses at most this much growth; at ladder
# speed a few seconds is invisible in the city.
RECENT_SAMPLES = 1800       # 30 minutes at one sample a second
SAVE_SECONDS = 60.0        # database flush cadence: one averaged write a minute


class Session:
    """Everything the running city needs, assembled once."""

    def __init__(self, cfg, new_seed: int | None = None, db_path=None,
                 size: tuple[int, int] | None = None) -> None:
        self.cfg = cfg
        self.store = Store(db_path or cfg.db_path)
        self.seed = self.store.city_seed(new_seed)
        self.collector = Collector()
        self.store.register_devices(self.collector.devices)
        # The city's size follows the terminal: a maximised window on a big
        # monitor gets a far larger plane (more tiles, more streets, denser
        # skyline) than a 120x40 window.
        self.grid_n = fit_grid(*size) if size else GRID_N
        self.style = self.store.get_meta("city_style", "generic")
        self.plan = generate(self.seed, self.collector.devices, self.grid_n, self.style)
        self.states = self.store.load_growth()
        for device in self.collector.devices:
            self.states.setdefault(device.id, DeviceState(device.id))
        self.last_sample = time.monotonic()
        self.tel = None
        # Last half hour of samples, kept in memory for the live meters. The
        # database holds hourly means, which cannot draw a 30-minute curve.
        self.recent: dict[str, deque] = {}
        # (device_id, hour) -> [util_sum, n]; flushed to SQLite in one batch
        self._pending: dict[tuple[str, int], list[float]] = {}
        self._last_flush = time.monotonic()
        # Camera: (zoom, district). Zoom is CITY or DISTRICT.
        first = next((k for k in DISTRICTS if self.plan.districts.get(k)), None)
        self.camera = [CITY, first]

    def levels(self) -> dict[str, int]:
        return {k: growth.level_of(v.dp) for k, v in self.states.items()}

    @property
    def detail(self) -> dict[str, str]:
        return self.tel.detail if self.tel else {}

    @property
    def util(self) -> dict[str, float]:
        return self.tel.util if self.tel else {}

    def totals(self) -> dict[str, float]:
        return {k: v.dp for k, v in self.states.items()}

    def advance(self, tel) -> list[str]:
        """Apply one real sample. Returns any level-up messages."""
        self.tel = tel
        now = time.monotonic()
        dt_hours = max(0.0, (now - self.last_sample)) / 3600.0
        self.last_sample = now
        messages = []
        if dt_hours <= 0:
            return messages
        for device in self.collector.devices:
            state = self.states[device.id]
            before = growth.level_of(state.dp)
            util = tel.util.get(device.id, 0.0)
            state.dp = growth.gain(state.dp, util, dt_hours, self.plan.bias.get(device.id, 1.0))
            state.sampled_hours += dt_hours
            state.level = growth.level_of(state.dp)
            if state.level > before:
                messages.append(f"{device.label} reached level {state.level}")
            self.recent.setdefault(device.id, deque(maxlen=RECENT_SAMPLES)).append(util)
            bucket = (device.id, int(tel.ts // 60))
            row = self._pending.setdefault(bucket, [0.0, 0])
            row[0] += util
            row[1] += 1
        if messages:
            for text in messages:
                self.store.add_event("level", text)
            self.store.save_growth(self.states)     # a level-up is an event, not a tick
        return messages

    def archive(self, name: str | None = None) -> dict:
        """Record the current city so it survives being replaced."""
        stats = {
            "levels": sum(self.levels().values()),
            "dp": sum(st.dp for st in self.states.values()),
            # Wall-clock hours, not device-hours: every device accrues the same
            # dt, so summing 24 of them reports 24x the age of the city.
            "hours": max((st.sampled_hours for st in self.states.values()), default=0.0),
        }
        label = name or f"{self.plan.name} #{self.seed % 10000:04d}"
        # per-device progress, so this save can be loaded back, not just listed
        payload = json.dumps({k: [round(v.dp, 4), round(v.sampled_hours, 4)]
                              for k, v in self.states.items()})
        row_id = self.store.save_city(label, self.seed, stats, payload)
        return {"id": row_id, "name": label, **stats}

    def load_city(self, save_id: int) -> bool:
        """Restore an archived city: same seed, same layout, same progress."""
        from .city.plan import generate

        row = self.store.get_save(save_id)
        if not row:
            return False
        self.archive()                       # don't lose what is running now
        self.seed = self.store.city_seed(int(row["seed"]))
        self.store.set_meta("city_name", "" if row["name"].count("#") else row["name"])
        self.plan = generate(self.seed, self.collector.devices, self.plan.grid_n)
        progress = {}
        if row.get("state"):
            try:
                raw = json.loads(row["state"])
                progress = {k: (v[0], v[1]) for k, v in raw.items()}
            except (ValueError, TypeError, IndexError):
                progress = {}
        self.store.restore_growth(progress)
        self.states = self.store.load_growth()
        for device in self.collector.devices:
            self.states.setdefault(device.id, DeviceState(device.id))
        self._pending.clear()
        self.last_sample = time.monotonic()
        return True

    def new_city(self, name: str | None = None) -> int:
        """Archive the current city, wipe progress and generate a fresh one.

        Each city is a pure function of its seed, so a new random seed is the
        whole of the "make it different" behaviour: different archetype,
        palette, district layout, water and forest.
        """
        import os

        from .city.plan import generate

        self.archive(name)
        self.store.set_meta("city_name", "")      # a new city gets its own name
        seed = int.from_bytes(os.urandom(4), "big")
        self.seed = self.store.city_seed(seed)
        self.grid_n = self.plan.grid_n
        self.plan = generate(self.seed, self.collector.devices, self.grid_n, self.style)
        self.store.clear_growth()
        self.states = {d.id: DeviceState(d.id) for d in self.collector.devices}
        self.store.save_growth(self.states)
        self._pending.clear()
        self.last_sample = time.monotonic()
        return self.seed

    def spark(self, device_ids, points: int = 60) -> list[float]:
        """Mean series across the given devices, downsampled to `points`."""
        series = [self.recent.get(i) for i in device_ids]
        series = [d for d in series if d]
        if not series:
            return []
        length = min(len(d) for d in series)
        if length == 0:
            return []
        step = max(1, length // points)
        out = []
        for start in range(0, length, step):
            window = range(start, min(start + step, length))
            total = 0.0
            for d in series:
                for k in window:
                    total += d[len(d) - length + k]
            out.append(total / (len(window) * len(series)))
        return out

    def flush(self) -> None:
        """Persist the accumulated minute in one transaction."""
        hours_touched: set[int] = set()
        for (device_id, minute), (util_sum, n) in list(self._pending.items()):
            self.store.add_minute_bulk(device_id, int(minute), float(util_sum), int(n))
            hours_touched.add(int(minute) // 60)
        self._pending.clear()
        if hours_touched:
            self.store.rollup_hours(hours_touched)
        self.store.prune_minutes(30)
        self.store.save_growth(self.states)
        self._last_flush = time.monotonic()

    def renderer(self, width: int, height: int) -> CityRenderer:
        return CityRenderer(self.plan, width, height)

    def frame(self, renderer: CityRenderer, now: float):
        tel = self.tel
        detail = tel.detail if tel else {}
        util = tel.util if tel else {}
        return renderer.render(self.levels(), self.totals(), detail, util,
                               tuple(self.camera), now)

    def zoom(self, key: str) -> bool:
        """Apply a camera key. Returns True when the view changed."""
        zoom, focus = self.camera
        districts = [k for k in DISTRICTS if self.plan.districts.get(k)]
        if key in ("+", "="):
            if zoom == CITY:
                self.camera = [DISTRICT, focus or (districts[0] if districts else None)]
            return True
        if key == "-":
            self.camera = [CITY, focus]
            return True
        if key == "\t":
            if not districts:
                return False
            index = districts.index(focus) if focus in districts else -1
            self.camera = [DISTRICT, districts[(index + 1) % len(districts)]]
            return True
        if key and key in "12345":
            index = int(key) - 1
            if index < len(districts):
                self.camera = [DISTRICT, districts[index]]
                return True
        return False

    def close(self) -> None:
        self.collector.close()
        self.store.close()


def _keys():
    """Non-blocking key read. q quits, n rerolls, +- zoom, tab cycles districts."""
    if sys.platform == "win32":
        import msvcrt

        if msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\x03", "\x1b"):
                return "q"
            return ch.lower()
        return ""
    import select

    if select.select([sys.stdin], [], [], 0)[0]:
        return sys.stdin.read(1).lower()
    return ""


def run_live(cfg, new_seed: int | None = None, duration: float = 0.0) -> int:
    lock = InstanceLock(cfg.db_path.with_suffix(".lock"))
    try:
        lock.acquire()
    except RuntimeError as exc:
        print(f"perfcity: {exc}", file=sys.stderr)
        return 1

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    size = shutil.get_terminal_size(fallback=(120, 40))
    width = cfg.width or size.columns
    height = cfg.height or size.lines
    session = Session(cfg, new_seed, size=(width, height))
    renderer = session.renderer(width, height)

    out = sys.stdout
    out.write(ALT_SCREEN_ON + HIDE_CURSOR + CLEAR)
    out.flush()
    next_sample = time.monotonic()
    next_frame = 0.0
    next_save = time.monotonic() + SAVE_SECONDS
    deadline = time.monotonic() + duration if duration > 0 else None
    try:
        while True:
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                break
            if now >= next_sample:
                tel = session.collector.sample()
                session.advance(tel)
                next_sample = now + cfg.sample_seconds

            if now >= next_frame:
                cells = session.frame(renderer, time.time())
                out.write(to_ansi(cells, truecolor=cfg.truecolor))
                out.flush()
                next_frame = now + 1.0 / max(1.0, cfg.fps)

            if time.monotonic() >= next_save:
                session.flush()
                next_save = time.monotonic() + SAVE_SECONDS

            key = _keys()
            if key == "q":
                break
            if session.zoom(key):
                out.write(CLEAR)
                out.flush()
                continue
            if key == "n":
                session.store.save_growth(session.states)
                session.close()
                seed = int.from_bytes(__import__("os").urandom(4), "big")
                session = Session(cfg, seed, size=(width, height))
                renderer = session.renderer(width, height)
                out.write(CLEAR)
                out.flush()

            time.sleep(1.0 / max(cfg.fps, 1.0) / 2.0)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            session.flush()
            session.store.save_growth(session.states)
        finally:
            out.write(SHOW_CURSOR + ALT_SCREEN_OFF)
            out.flush()
            session.close()
            lock.release()
    return 0


def run_once(cfg, *, simulate_hours: float = 0.0, dump_html: str | None = None,
             dump_txt: str | None = None, width: int = 0, height: int = 0,
             new_seed: int | None = None) -> str:
    """Render a single frame without the loop. Used for previews and tests."""
    width = width or cfg.width or 120
    height = height or cfg.height or 40
    session = Session(cfg, new_seed, size=(width, height))
    try:
        tel = session.collector.sample()
        time.sleep(max(0.2, cfg.sample_seconds))
        tel = session.collector.sample()
        session.tel = tel        # the renderer reads detail/util off the last sample
        mean_util = sum(tel.util.values()) / max(1, len(tel.util)) if tel.util else 0.0
        if simulate_hours > 0:
            # Fast-forward the *ladder* against measured utilisation. Nothing is
            # written to the database, so a preview never becomes the real city.
            for device in session.collector.devices:
                state = session.states[device.id]
                util = tel.util.get(device.id, mean_util)
                state.dp = growth.gain(state.dp, util, simulate_hours,
                                       session.plan.bias.get(device.id, 1.0))
                state.level = growth.level_of(state.dp)
                state.sampled_hours += simulate_hours
        renderer = session.renderer(width, height)
        cells = session.frame(renderer, time.time())
        if dump_html:
            with open(dump_html, "w", encoding="utf-8") as fh:
                fh.write(to_html(cells, session.plan.name))
        text = to_text(cells)
        if dump_txt:
            with open(dump_txt, "w", encoding="utf-8") as fh:
                fh.write(text)
        return text
    finally:
        session.close()
