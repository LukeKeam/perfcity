"""Vendor-neutral GPU telemetry on Windows, stdlib only.

Two mechanisms, both dependency-free:

* **DXGI** (ctypes COM) enumerates real adapters and gives each one's LUID,
  description and dedicated VRAM — the stable identity the city keys buildings on.
* **PDH** ``\\GPU Engine(*)\\Utilization Percentage`` reports utilisation per
  adapter for NVIDIA, Intel and AMD alike, so an Intel Arc needs no vendor SDK.
  ``\\GPU Adapter Memory(*)\\Dedicated Usage`` supplies live VRAM.

Pitfalls encoded here:
* ``PDH_FMT_COUNTERVALUE`` is a 16-byte struct, not a double.
* PDH entry points return ULONG32 — reading them as signed int turns
  PDH_MORE_DATA (0x800007D2) into a negative number.
* ``CreateDXGIFactory1`` rejects IID_IDXGIFactory1 with E_NOINTERFACE here, so we
  create a plain ``IDXGIFactory`` and QueryInterface each adapter up to
  ``IDXGIAdapter1``, the only interface exposing the LUID.
* ``Win32_VideoController.AdapterRAM`` is a 32-bit value that reports 4 GiB for
  every card; never use it. VRAM comes from PDH/DXGI instead.
* Task Manager semantics: per engine *type* utilisation is the sum across that
  type's engines clamped to 100, and the adapter's headline figure is the
  busiest type — not a sum of every engine.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import re
import time
import uuid
from dataclasses import dataclass
from collections import defaultdict

HRESULT_OK = 0
DXGI_ERROR_NOT_FOUND = 0x887A0002
DXGI_ADAPTER_FLAG_SOFTWARE = 0x2

PDH_OK = 0
PDH_MORE_DATA = 0x800007D2
PDH_FMT_DOUBLE = 0x00000200

UTIL_COUNTER = r"\GPU Engine(*)\Utilization Percentage"
VRAM_COUNTER = r"\GPU Adapter Memory(*)\Dedicated Usage"
LUID_RE = re.compile(r"luid_(0x[0-9a-fA-F]+)_(0x[0-9a-fA-F]+)", re.I)
ENGTYPE_RE = re.compile(r"engtype_(\w+)", re.I)
PID_RE = re.compile(r"pid_(\d+)_", re.I)


# --------------------------------------------------------------------------- #
# DXGI
# --------------------------------------------------------------------------- #
class LUID(ctypes.Structure):
    _fields_ = [("LowPart", w.DWORD), ("HighPart", w.LONG)]


class DXGI_ADAPTER_DESC1(ctypes.Structure):
    _fields_ = [
        ("Description", w.WCHAR * 128),
        ("VendorId", w.UINT),
        ("DeviceId", w.UINT),
        ("SubSysId", w.UINT),
        ("Revision", w.UINT),
        ("DedicatedVideoMemory", ctypes.c_size_t),
        ("DedicatedSystemMemory", ctypes.c_size_t),
        ("SharedSystemMemory", ctypes.c_size_t),
        ("AdapterLuid", LUID),
        ("Flags", w.UINT),
    ]


IID_IDXGIFACTORY = "7b7166ec-21c7-44ae-b21a-c9ae321ae369"
IID_IDXGIADAPTER1 = "29038f61-3839-4626-91fd-086879011a05"

# IDXGIFactory: EnumAdapters = 7 (3 IUnknown + 4 IDXGIObject).
# IDXGIAdapter1: GetDesc1 = 10.   IUnknown: QueryInterface = 0, Release = 2.
VT_QUERY_INTERFACE, VT_RELEASE = 0, 2
VT_ENUM_ADAPTERS, VT_GET_DESC1 = 7, 10


def _iid(text: str) -> ctypes.Array:
    """Canonical little-endian GUID bytes. Caller keeps the array alive."""
    return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


@dataclass(frozen=True)
class GpuAdapter:
    key: str            # stable id, safe to persist
    label: str
    vendor: int
    device: int
    vram_mb: float
    luid: str           # "HIGH:LOW" uppercase hex, matches PDH instance names


def _vcall(ptr, index, restype, argtypes, *args):
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    fn = proto(ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[index])
    return fn(ptr, *args)


def enumerate_adapters() -> list[GpuAdapter]:
    """Real (non-software) display adapters, with LUID and VRAM."""
    try:
        dxgi = ctypes.WinDLL("dxgi")
    except OSError:
        return []
    dxgi.CreateDXGIFactory.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    dxgi.CreateDXGIFactory.restype = ctypes.c_uint32

    factory_iid = _iid(IID_IDXGIFACTORY)
    factory = ctypes.c_void_p()
    rc = dxgi.CreateDXGIFactory(ctypes.cast(factory_iid, ctypes.c_void_p), ctypes.byref(factory))
    if rc != HRESULT_OK or not factory.value:
        return []

    adapter1_iid = _iid(IID_IDXGIADAPTER1)
    found: list[GpuAdapter] = []
    try:
        index = 0
        while True:
            adapter = ctypes.c_void_p()
            rc = _vcall(factory, VT_ENUM_ADAPTERS, ctypes.c_uint32,
                        (w.UINT, ctypes.POINTER(ctypes.c_void_p)), index, ctypes.byref(adapter))
            if rc != HRESULT_OK or not adapter.value:
                break
            modern = ctypes.c_void_p()
            try:
                rc = _vcall(adapter, VT_QUERY_INTERFACE, ctypes.c_uint32,
                            (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)),
                            ctypes.cast(adapter1_iid, ctypes.c_void_p), ctypes.byref(modern))
                if rc == HRESULT_OK and modern.value:
                    desc = DXGI_ADAPTER_DESC1()
                    ok = _vcall(modern, VT_GET_DESC1, ctypes.c_uint32,
                                (ctypes.POINTER(DXGI_ADAPTER_DESC1),), ctypes.byref(desc))
                    if ok == HRESULT_OK and not desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE:
                        vram_mb = round(desc.DedicatedVideoMemory / (1024 * 1024))
                        luid = (f"{desc.AdapterLuid.HighPart & 0xFFFFFFFF:08X}:"
                                f"{desc.AdapterLuid.LowPart:08X}")
                        found.append(GpuAdapter(
                            key=f"gpu:{desc.VendorId:04X}{desc.DeviceId:04X}:{vram_mb}",
                            label=desc.Description.strip(),
                            vendor=desc.VendorId,
                            device=desc.DeviceId,
                            vram_mb=float(vram_mb),
                            luid=luid,
                        ))
            finally:
                if modern.value:
                    _vcall(modern, VT_RELEASE, w.ULONG, ())
                _vcall(adapter, VT_RELEASE, w.ULONG, ())
            index += 1
    finally:
        _vcall(factory, VT_RELEASE, w.ULONG, ())
    return found


# --------------------------------------------------------------------------- #
# PDH
# --------------------------------------------------------------------------- #
class _FmtValue(ctypes.Structure):
    _fields_ = [("CStatus", w.DWORD), ("doubleValue", ctypes.c_double)]


class _Pdh:
    def __init__(self) -> None:
        self.dll = ctypes.WinDLL("pdh")
        self.dll.PdhOpenQueryW.argtypes = [w.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        self.dll.PdhExpandWildCardPathW.argtypes = [
            w.LPCWSTR, w.LPCWSTR, w.LPWSTR, ctypes.POINTER(w.DWORD), w.DWORD
        ]
        self.dll.PdhAddEnglishCounterW.argtypes = [
            ctypes.c_void_p, w.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)
        ]
        self.dll.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        self.dll.PdhGetFormattedCounterValue.argtypes = [
            ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.POINTER(_FmtValue)
        ]
        self.dll.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        for name in ("PdhOpenQueryW", "PdhExpandWildCardPathW", "PdhAddEnglishCounterW",
                     "PdhCollectQueryData", "PdhGetFormattedCounterValue", "PdhCloseQuery"):
            getattr(self.dll, name).restype = ctypes.c_uint32
        self.query = ctypes.c_void_p()
        self.counters: list[tuple[str, ctypes.c_void_p]] = []

    def expand(self, wildcard: str) -> list[str]:
        size = w.DWORD(0)
        rc = self.dll.PdhExpandWildCardPathW(None, wildcard, None, ctypes.byref(size), 0)
        if rc not in (PDH_OK, PDH_MORE_DATA):
            return []
        buf = ctypes.create_unicode_buffer(max(size.value, 2))
        if self.dll.PdhExpandWildCardPathW(None, wildcard, buf, ctypes.byref(size), 0) != PDH_OK:
            return []
        return [p for p in buf[: size.value].split("\0") if p]

    def open(self) -> None:
        self.close()
        if self.dll.PdhOpenQueryW(None, 0, ctypes.byref(self.query)) != PDH_OK:
            return
        paths = [p for p in self.expand(UTIL_COUNTER) if ENGTYPE_RE.search(p)]
        paths += self.expand(VRAM_COUNTER)
        for path in paths:
            counter = ctypes.c_void_p()
            if self.dll.PdhAddEnglishCounterW(self.query, path, 0, ctypes.byref(counter)) == PDH_OK:
                self.counters.append((path, counter))
        self.dll.PdhCollectQueryData(self.query)      # prime rate counters

    def read(self) -> list[tuple[str, float | None]]:
        if not self.query.value:
            return []
        self.dll.PdhCollectQueryData(self.query)
        out = []
        for path, counter in self.counters:
            kind, value = w.DWORD(), _FmtValue()
            rc = self.dll.PdhGetFormattedCounterValue(
                counter, PDH_FMT_DOUBLE, ctypes.byref(kind), ctypes.byref(value)
            )
            out.append((path, value.doubleValue if rc == PDH_OK else None))
        return out

    def close(self) -> None:
        if getattr(self, "query", None) and self.query.value:
            self.dll.PdhCloseQuery(self.query)
        self.query = ctypes.c_void_p()
        self.counters = []


# --------------------------------------------------------------------------- #
# Sampler
# --------------------------------------------------------------------------- #
class GpuSampler:
    """Per-adapter utilisation and VRAM usage, refreshed from one PDH query."""

    REFRESH_SECONDS = 120.0

    def __init__(self, adapters: list[GpuAdapter] | None = None) -> None:
        self.adapters = enumerate_adapters() if adapters is None else adapters
        self._by_luid = {a.luid: a for a in self.adapters}
        self._pdh = _Pdh()
        self._opened_at = 0.0
        self._open()

    def _open(self) -> None:
        self._pdh.open()
        self._opened_at = time.monotonic()

    def sample(self) -> tuple[dict[str, float], dict[str, float]]:
        """Return (utilisation by adapter key, VRAM MiB by adapter key)."""
        if time.monotonic() - self._opened_at > self.REFRESH_SECONDS:
            self._open()                     # pick up engines that appeared since
        per_type: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        vram: dict[str, float] = {}
        for path, value in self._pdh.read():
            if value is None:
                continue
            m = LUID_RE.search(path)
            if not m:
                continue
            adapter = self._by_luid.get(f"{int(m.group(1), 16):08X}:{int(m.group(2), 16):08X}")
            if adapter is None:
                continue
            if VRAM_COUNTER.split("(")[0].lower() in path.lower():
                vram[adapter.key] = value / (1024 * 1024)
                continue
            eng = ENGTYPE_RE.search(path)
            # Task Manager's headline GPU% is the busiest engine type, and copy engines
            # are real work (the Arc here shows 66% on a copy engine while 3D idles).
            if eng and eng.group(1).lower() in ("3d", "compute", "copy"):
                per_type[adapter.key][eng.group(1).lower()] += value

        util = {
            key: min(1.0, max(by_type.values()) / 100.0)
            for key, by_type in per_type.items()
            if by_type
        }
        return util, vram

    def per_process(self) -> dict[int, float]:
        """GPU utilisation by PID, from the engine instances' pid_ prefix.

        Windows names each engine counter `pid_1234_luid_..._engtype_3D`, so the
        same query that gives per-adapter totals also gives per-process work.
        """
        by_pid: dict[int, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for path, value in self._pdh.read():
            if value is None:
                continue
            m = PID_RE.search(path)
            if not m:
                continue
            eng = ENGTYPE_RE.search(path)
            if not eng or eng.group(1).lower() not in ("3d", "compute", "copy"):
                continue
            by_pid[int(m.group(1))][eng.group(1).lower()] += value
        return {pid: min(1.0, max(by.values()) / 100.0) for pid, by in by_pid.items()}

    def close(self) -> None:
        self._pdh.close()
