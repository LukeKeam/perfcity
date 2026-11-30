"""Shared data types: devices, telemetry, growth state."""

from __future__ import annotations

from dataclasses import dataclass, field

CORE, MEMORY, GPU, DISK, NETWORK = "core", "memory", "gpu", "disk", "network"
KINDS = (CORE, MEMORY, GPU, DISK, NETWORK)


@dataclass(frozen=True)
class Device:
    """One hardware component that gets a place in the city.

    ``id`` must be stable across reboots — persistence keys off it.
    """

    id: str
    kind: str
    label: str
    capacity: float = 0.0     # GB (memory/disk), MB (vram); 0 when meaningless
    group: int = 0            # physical core index for SMT siblings, else 0


@dataclass
class Telemetry:
    """One sample. ``util`` maps device id -> 0..1 normalised load."""

    ts: float
    util: dict[str, float] = field(default_factory=dict)
    core_util: list[float] = field(default_factory=list)
    mem_frac: float = 0.0
    mem_used_gb: float = 0.0
    mem_total_gb: float = 0.0
    counters: dict[str, float] = field(default_factory=dict)
    # Human-readable per-device figures for the city's readouts: "62%",
    # "48/64GB", "1,140 MB/s". Rendering text is the collector's job, not the
    # renderer's, so the decimals are formatted where the units are known.
    detail: dict[str, str] = field(default_factory=dict)


@dataclass
class DeviceState:
    """Persisted growth for one device."""

    device_id: str
    dp: float = 0.0           # development points accrued
    level: int = 0
    sampled_hours: float = 0.0
