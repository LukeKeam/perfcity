"""Device discovery and periodic sampling.

The collector is the only module that touches the operating system. It hands the
simulation a flat ``Telemetry`` of normalised 0..1 loads keyed by stable device id.
"""

from __future__ import annotations

import math
import sys
import time

import psutil

from .types import CORE, DISK, GPU, MEMORY, NETWORK, Device, Telemetry

# Throughput at which a network link counts as "fully loaded" for the city's
# visual purposes. Saturating curve, so no absolute link speed is needed.
NIC_REFERENCE_BPS = 12_500_000.0

# Throughput at which a drive counts as fully loaded. psutil's read_time/
# write_time are unusable on Windows, so load comes from bytes/second.
DISK_REFERENCE_BPS = 100_000_000.0

# Interfaces that would double-count traffic or are not real hardware.
_NIC_SKIP = ("loopback", "vethernet", "bluetooth", "teredo", "isatap",
             "pseudo", "wsl", "hyper-v", "virtual")


def _is_real_nic(name: str, stats) -> bool:
    lowered = name.lower()
    if any(token in lowered for token in _NIC_SKIP):
        return False
    return bool(stats and stats.isup)


class Collector:
    """Discover the machine once, then sample it cheaply."""

    def __init__(self) -> None:
        self.devices: list[Device] = []
        self._gpu = None
        self._discover()
        self._prev_ts = time.monotonic()
        self._prev_disk = psutil.disk_io_counters(perdisk=True) or {}
        self._prev_net = psutil.net_io_counters(pernic=True) or {}
        psutil.cpu_percent(percpu=True)      # prime the non-blocking counters

    # -- discovery ---------------------------------------------------------- #
    def _discover(self) -> None:
        logical = psutil.cpu_count() or 1
        physical = psutil.cpu_count(logical=False) or logical
        for index in range(logical):
            sibling = index // max(1, logical // physical)
            self.devices.append(
                Device(f"core:{index}", CORE, f"Core {index}", group=sibling))

        mem = psutil.virtual_memory()
        self.devices.append(Device("mem:0", MEMORY, "System RAM", mem.total / 1024 ** 3))

        for name in sorted((psutil.disk_io_counters(perdisk=True) or {}).keys()):
            self.devices.append(Device(f"disk:{name}", DISK, name.replace("PhysicalDrive", "Drive ")))

        stats = psutil.net_if_stats()
        for name in sorted(stats.keys()):
            if _is_real_nic(name, stats.get(name)):
                self.devices.append(Device(f"net:{name}", NETWORK, name))

        if sys.platform == "win32":
            try:
                from .gpu_windows import GpuSampler

                self._gpu = GpuSampler()
                for adapter in self._gpu.adapters:
                    self.devices.append(
                        Device(adapter.key, GPU, adapter.label, adapter.vram_mb)
                    )
            except Exception:
                self._gpu = None

    # -- sampling ----------------------------------------------------------- #
    def sample(self) -> Telemetry:
        now = time.monotonic()
        elapsed = max(1e-3, now - self._prev_ts)
        tel = Telemetry(ts=time.time())

        cores = psutil.cpu_percent(percpu=True)
        tel.core_util = [c / 100.0 for c in cores]
        for index, load in enumerate(tel.core_util):
            tel.util[f"core:{index}"] = load
            tel.detail[f"core:{index}"] = f"{load * 100:.0f}%"
        tel.util["core:*"] = sum(tel.core_util) / len(tel.core_util) if tel.core_util else 0.0

        mem = psutil.virtual_memory()
        tel.mem_frac = mem.percent / 100.0
        tel.mem_used_gb = mem.used / 1024 ** 3
        tel.mem_total_gb = mem.total / 1024 ** 3
        tel.util["mem:0"] = tel.mem_frac
        tel.detail["mem:0"] = f"{tel.mem_used_gb:.0f}/{tel.mem_total_gb:.0f} GB"

        disk_now = psutil.disk_io_counters(perdisk=True) or {}
        for name, counters in disk_now.items():
            prev = self._prev_disk.get(name)
            key = f"disk:{name}"
            if prev is None:
                tel.util[key] = 0.0
                continue
            bps = ((counters.read_bytes - prev.read_bytes)
                   + (counters.write_bytes - prev.write_bytes)) / elapsed
            tel.util[key] = 1.0 - math.exp(-bps / DISK_REFERENCE_BPS)
            tel.detail[key] = f"{bps / 1e6:,.0f} MB/s"
            tel.counters[f"{key}:r"] = float(counters.read_bytes)
            tel.counters[f"{key}:w"] = float(counters.write_bytes)

        net_now = psutil.net_io_counters(pernic=True) or {}
        for name, counters in net_now.items():
            key = f"net:{name}"
            if key not in {d.id for d in self.devices}:
                continue
            prev = self._prev_net.get(name)
            if prev is None:
                tel.util[key] = 0.0
                continue
            bps = ((counters.bytes_sent - prev.bytes_sent)
                   + (counters.bytes_recv - prev.bytes_recv)) / elapsed
            tel.util[key] = 1.0 - math.exp(-bps / NIC_REFERENCE_BPS)
            tel.detail[key] = f"{bps / 1e6:.1f} MB/s"
            tel.counters[f"{key}:b"] = float(counters.bytes_sent + counters.bytes_recv)

        if self._gpu is not None:
            util, vram = self._gpu.sample()
            for key, load in util.items():
                tel.util[key] = load
            for device in self.devices:
                if device.kind != GPU:
                    continue
                used = vram.get(device.id)
                if used is None:
                    tel.detail[device.id] = f"{tel.util.get(device.id, 0) * 100:.0f}%"
                else:
                    tel.detail[device.id] = f"{used / 1024:.1f}/{device.capacity / 1024:.0f} GB"

        cpu_times = psutil.cpu_times()
        # On Windows and Linux this is already summed across all cores: do not
        # multiply by cpu_count. Used only for the history panel.
        tel.counters["cpu:total"] = float(sum(cpu_times))
        tel.counters["cpu:idle"] = float(cpu_times.idle)

        self._prev_ts, self._prev_disk, self._prev_net = now, disk_now, net_now
        return tel

    def close(self) -> None:
        if self._gpu is not None:
            self._gpu._pdh.close()

    def gpu_per_process(self) -> dict[int, float]:
        """GPU utilisation by PID where the platform provider can supply it."""
        provider = getattr(self, "_gpu", None)
        fn = getattr(provider, "per_process", None)
        if fn is None:
            return {}
        try:
            return fn()
        except Exception:
            return {}
