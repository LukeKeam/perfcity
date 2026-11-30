"""Dev tool: render a frame to PNG so colours can be judged without a terminal.

Each character cell becomes a block: background fill, plus a small fg-coloured
mark for non-space glyphs. That preserves both the palette and the glyph density.
"""
import pathlib
import struct
import sys
import time
import zlib

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from perfcity.city import growth
from perfcity.city.plan import generate
from perfcity.collect.types import Device
from perfcity.render import CITY, CityRenderer


def write_png(path, width_px, height_px, rows):
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))
    raw = b"".join(b"\x00" + bytes(r) for r in rows)
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width_px, height_px, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6))
           + chunk(b"IEND", b""))
    pathlib.Path(path).write_bytes(png)


def devices():
    out = [Device(f"core:{i}", "core", f"Core {i}", group=i // 2) for i in range(16)]
    out.append(Device("mem:0", "memory", "System RAM", 64))
    out += [Device("gpu:10DE2504:12113", "gpu", "NVIDIA GeForce RTX 3060", 12113),
            Device("gpu:8086E223:32558", "gpu", "Intel(R) Arc(TM) Pro B70 Graphics", 32558)]
    out += [Device(f"disk:PhysicalDrive{i}", "disk", f"Drive {i}") for i in range(3)]
    out += [Device("net:Ethernet", "network", "Ethernet"),
            Device("net:Ethernet 2", "network", "Ethernet 2")]
    return out


def main(seed=3999545284, hours=2160.0, out="city.png", zoom=CITY, kind="core",
         width=116, height=38, cell=(5, 10)):
    devs = devices()
    plan = generate(seed, devs)
    levels, totals, detail, util = {}, {}, {}, {}
    for d in devs:
        base = 0.62 if d.kind == "core" else 0.78 if d.kind == "memory" else 0.45
        dp = growth.gain(0.0, base, hours, plan.bias.get(d.id, 1.0))
        levels[d.id] = growth.level_of(dp)
        totals[d.id] = dp
        util[d.id] = base
        detail[d.id] = {"core": "62%", "memory": "48/64 GB", "disk": "412 MB/s",
                        "network": "8.4 MB/s"}.get(d.kind, "7.2/12 GB")

    r = CityRenderer(plan, width, height)
    cells = r.render(levels, totals, detail, util, (zoom, kind), time.time())

    cw, ch = cell
    rows = []
    for row in cells:
        for _sub in range(ch):
            line = bytearray()
            for glyph, fg, bg in row:
                line += bytes(bg) * cw
                if glyph.strip() and _sub in (2, 3, 4, 5, 6):
                    mid = cw // 2
                    for x in range(max(0, mid - 1), min(cw, mid + 2)):
                        off = x * 3
                        line[off:off + 3] = bytes(fg)
            rows.append(line)
    write_png(out, width * cw, height * ch, rows)
    print(f"{out}: {plan.name} {plan.archetype}/{plan.palette.name} seed={seed} "
          f"devices={len(devs)} hours={hours} zoom={'city' if zoom == CITY else kind}")


if __name__ == "__main__":
    main()
