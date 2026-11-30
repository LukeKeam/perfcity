"""Per-process activity for the stats page.

CPU, memory and disk are read from psutil with delta bookkeeping, because
``Process.cpu_percent()`` returns 0.0 on a freshly constructed object — you have
to hold the previous counters yourself.

GPU comes from the Window PDH engine counters, whose instance names embed a PID.
Network per process is *not* collected: Windows does not expose it through psutil,
and getting it needs an ETW session. The column is shown as unavailable rather
than reported as zero, which would be a lie.
"""

from __future__ import annotations

import time

import psutil


class ProcessMonitor:
    """Keeps the previous counters so the second call onwards reports rates."""

    def __init__(self) -> None:
        self._prev: dict[int, tuple[float, float | None, float]] = {}
        self._t = time.monotonic()
        self._cpus = psutil.cpu_count() or 1

    def sample(self, gpu_by_pid: dict[int, float] | None = None,
               limit: int = 60) -> list[dict]:
        gpu_by_pid = gpu_by_pid or {}
        now = time.monotonic()
        dt = max(0.05, now - self._t)
        self._t = now
        rows: list[dict] = []

        for proc in psutil.process_iter(["pid", "name", "memory_info", "cpu_times"]):
            try:
                info = proc.info
                pid = int(info["pid"])
                if pid in (0, 4):
                    continue                 # System Idle Process / System
                times = info.get("cpu_times")
                cpu_s = float(times.user + times.system) if times else 0.0
                try:
                    io = proc.io_counters()
                    io_b: float | None = float(io.read_bytes + io.write_bytes)
                except (psutil.AccessDenied, AttributeError, OSError):
                    io_b = None
                mem = info.get("memory_info")
                mem_mb = float(getattr(mem, "rss", 0)) / (1024 * 1024)

                prev = self._prev.get(pid)
                cpu_pct = disk_bps = 0.0
                if prev:
                    cpu_pct = max(0.0, cpu_s - prev[0]) / dt * 100.0 / self._cpus
                    if io_b is not None and prev[1] is not None:
                        disk_bps = max(0.0, io_b - prev[1]) / dt
                self._prev[pid] = (cpu_s, io_b, now)

                rows.append({
                    "pid": pid,
                    "name": (info.get("name") or "?")[:26],
                    "cpu": round(cpu_pct, 1),
                    "ram": round(mem_mb, 1),
                    "disk": disk_bps,
                    "gpu": gpu_by_pid.get(pid),
                })
            except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
                continue

        live = {r["pid"] for r in rows}
        for gone in [p for p in self._prev if p not in live]:
            self._prev.pop(gone, None)

        rows.sort(key=lambda r: r["cpu"], reverse=True)
        return rows[:limit]


MONITOR = ProcessMonitor()

SORTS = {
    "pid": ("pid", False),
    "cpu": ("cpu", True),
    "ram": ("ram", True),
    "disk": ("disk", True),
    "gpu": ("gpu", True),
    "name": ("name", False),
}


def sort_rows(rows: list[dict], key: str) -> list[dict]:
    field, desc = SORTS.get(key, SORTS["cpu"])
    if field in ("name", "pid"):
        return sorted(rows, key=lambda r: r["name"].lower() if field == "name" else r["pid"])
    # "has a value" first, so rows with no reading sink to the bottom whether the
    # sort is ascending or descending (reverse=True would otherwise float them).
    return sorted(rows, key=lambda r: (r[field] is not None, r[field] or 0.0),
                  reverse=desc)
