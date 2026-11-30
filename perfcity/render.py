"""Skyline renderer: front elevations, not a pixel map.

Each building is a front elevation with a staircase depth strip down its right
side, window texture inside, and a roof that follows its family: a spire, a
chimney with drifting smoke, a mast with guy wires, an inset upper storey, a
sawtooth shed or a domed cap. Ground level carries labelled pipelines with moving
markers whose speed follows real throughput.

Two zoom levels: the whole city as a skyline of districts, and one district
filling the screen with its buildings drawn wide enough for floor lines, window
grids and live readouts.
"""

from __future__ import annotations

import math
import time

from .city.growth import LEVELS, progress_of
from .city.plan import (ACCENT, DISTRICT_LABEL, DISTRICTS, Building, CityPlan, accent)

Cell = tuple[str, tuple[int, int, int], tuple[int, int, int]]

RESET = "\x1b[0m"
HIDE_CURSOR = "\x1b[?25l"
SHOW_CURSOR = "\x1b[?25h"
HOME = "\x1b[H"

CITY, DISTRICT = 0, 1
MAX_CITY_BUILDINGS = 3
MAX_DISTRICT_BUILDINGS = 6


def mix(a, b, t: float):
    t = max(0.0, min(1.0, t))
    return (int(a[0] + (b[0] - a[0]) * t),
            int(a[1] + (b[1] - a[1]) * t),
            int(a[2] + (b[2] - a[2]) * t))


def shade(c, factor: float):
    return (max(0, min(255, int(c[0] * factor))),
            max(0, min(255, int(c[1] * factor))),
            max(0, min(255, int(c[2] * factor))))


def daylight_at(now: float) -> float:
    stamp = time.localtime(now)
    hour = stamp.tm_hour + stamp.tm_min / 60.0
    return 0.5 + 0.5 * math.cos((hour - 14.0) / 24.0 * math.tau)


class Canvas:
    """Glyph grid. put() with bg=None keeps whatever background was behind."""

    def __init__(self, width: int, height: int, bg=(0, 0, 0)) -> None:
        self.w = width
        self.h = height
        self.rows = [[(" ", bg, bg) for _ in range(width)] for _ in range(height)]

    def put(self, x: int, y: int, ch: str, fg, bg=None) -> None:
        if 0 <= x < self.w and 0 <= y < self.h:
            old = self.rows[y][x]
            self.rows[y][x] = (ch, fg, old[2] if bg is None else bg)

    def text(self, x: int, y: int, s: str, fg, bg=None) -> None:
        for i, ch in enumerate(s):
            self.put(x + i, y, ch, fg, bg)

    def hline(self, x0: int, x1: int, y: int, ch: str, fg, bg=None) -> None:
        for x in range(x0, x1 + 1):
            self.put(x, y, ch, fg, bg)

    def vline(self, x: int, y0: int, y1: int, ch: str, fg, bg=None) -> None:
        for y in range(y0, y1 + 1):
            self.put(x, y, ch, fg, bg)

    def band(self, y: int, ch: str, fg, bg) -> None:
        if 0 <= y < self.h:
            self.rows[y] = [(ch, fg, bg) for _ in range(self.w)]


class CityRenderer:
    def __init__(self, plan: CityPlan, width: int, height: int) -> None:
        self.plan = plan
        self.width = max(40, width)
        self.height = max(14, height)
        self.accent = {kind: accent(plan.palette, kind) for kind in ACCENT}
        self.tag = {d: b.label for b in plan.all_buildings() for d in b.device_ids if b.label}
        self._stars = self._make_stars()

    # -- scenery ------------------------------------------------------------ #
    def _make_stars(self):
        import random

        rng = random.Random(self.plan.seed ^ 0x5EED)
        return [(rng.randrange(self.width), rng.randrange(max(1, self.height - 8)),
                 rng.random()) for _ in range(self.width // 3)]

    def _sky(self, canvas: Canvas, daylight: float) -> None:
        p = self.plan.palette
        top = mix(p.sky_top, p.night_top, 1.0 - daylight)
        low = mix(p.sky_low, p.night_low, 1.0 - daylight)
        span = max(1, canvas.h - 1)
        for y in range(canvas.h):
            colour = mix(top, low, y / span)
            canvas.band(y, " ", colour, colour)
        if daylight < 0.5:
            star = shade(p.hud_fg, 0.7)
            for x, y, bright in self._stars:
                if bright > 0.6:
                    canvas.put(x, y, ".", star)

    def _building_height(self, level: int, scale: float, room: int) -> int:
        return max(2, min(room, int(2 + level * 1.45 * scale)))

    def _level_of(self, building: Building, levels: dict[str, int],
                  fallback: float) -> int:
        if building.device_ids:
            vals = [levels.get(d, 0) for d in building.device_ids]
            return int(round(sum(vals) / len(vals)))
        lagged = fallback - 2.5
        return int(lagged) if lagged > 0 else 0

    # -- one building ------------------------------------------------------- #
    def _draw_building(self, canvas: Canvas, x: int, base_y: int, w: int, h: int,
                       building: Building, level: int, night: float, phase: float) -> int:
        if h < 2 or w < 4:
            return base_y - 1
        colour = self.accent[building.kind]
        edge = shade(colour, 1.35)
        wall = shade(colour, 0.55)
        face_bg = shade(colour, 0.16)
        depth_fg = shade(colour, 0.85)
        top = base_y - h + 1

        # body
        for y in range(top + 1, base_y):
            canvas.put(x, y, "\u2502", edge, face_bg)
            canvas.put(x + w - 1, y, "\u2502", edge, face_bg)
            for xx in range(x + 1, x + w - 1):
                canvas.put(xx, y, " ", wall, face_bg)
        canvas.put(x, top, "\u250c", edge, face_bg)
        canvas.put(x + w - 1, top, "\u2510", edge, face_bg)
        for xx in range(x + 1, x + w - 1):
            canvas.put(xx, top, "\u2500", edge, face_bg)
        canvas.put(x, base_y, "\u2514", edge, face_bg)
        canvas.put(x + w - 1, base_y, "\u2518", edge, face_bg)
        for xx in range(x + 1, x + w - 1):
            canvas.put(xx, base_y, "\u2500", edge, face_bg)

        # staircase depth strip
        canvas.put(x + w, top + 1, "\\", edge, face_bg)
        canvas.put(x + w + 1, top + 2, "\\", edge, face_bg)
        for y in range(top + 2, base_y + 1):
            canvas.put(x + w, y, "\u2593", depth_fg, face_bg)
        for y in range(top + 3, base_y + 2):
            canvas.put(x + w + 1, y, "\u2502", edge, face_bg)

        # Window texture. Each building draws its own pattern: the seed picks the
        # row pitch, the glyph and the density, so a skyline is not a wall of clones.
        seed = building.seed
        lit_chance = (0.12 + 0.55 * (level / LEVELS)) * (0.7 + ((seed >> 5) % 60) / 100.0)
        warm = mix((255, 210, 140), colour, 0.25)
        glyph_lit = "\u2593" if (seed >> 3) & 1 else "\u2592"
        if night > 0.45:
            glyph_lit = "\u2588" if (seed >> 7) & 1 else "\u2593"
        row_step = 2 if seed & 1 else 3
        col_step = 1 if (seed >> 9) % 4 == 0 else 2
        for yy in range(top + 2, base_y - 1, row_step):
            for xx in range(x + 2, x + w - 2, col_step):
                seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
                if (seed % 100) / 100.0 < lit_chance:
                    canvas.put(xx, yy, glyph_lit, warm)
                else:
                    canvas.put(xx, yy, "\u00b7", shade(colour, 0.40), face_bg)
        floor_step = 3 if (building.seed >> 11) & 1 else 4
        for yy in range(top + floor_step + 1, base_y - 1, floor_step):
            for xx in range(x + 1, x + w - 1):
                if canvas.rows[yy][xx][0] in (" ", "\u00b7"):
                    canvas.put(xx, yy, "\u2500", shade(colour, 0.45), face_bg)

        return self._roof(canvas, x, top, w, building, edge, warm, night, phase)

    def _roof(self, canvas: Canvas, x: int, top: int, w: int, building: Building,
              edge, warm, night: float, phase: float) -> int:
        """Draw the roof. Returns the topmost row it touched, so labels clear it."""
        family = building.family
        mid = x + w // 2
        highest = top - 1
        if family in ("spire", "landmark"):
            canvas.put(mid, top - 1, "\u25b2", edge)
            canvas.put(mid, top - 2, "\u2502", edge)
            highest = top - 2
            if family == "landmark" and int(phase * 2) % 2 == 0:
                canvas.put(mid, top - 3, "\u00b7", (255, 90, 90))
                highest = top - 3
        elif family in ("mast", "relay"):
            for k in range(1, 5):
                canvas.put(mid, top - k, "\u2551", edge)
            canvas.put(mid, top - 5, "\u25b2", edge)
            canvas.put(mid - 2, top - 3, "/", shade(edge, 0.7))
            canvas.put(mid + 2, top - 3, "\\", shade(edge, 0.7))
            highest = top - 5
        elif family == "chimney":
            for xx in (x + 1, x + w - 2):
                for k in range(1, 4):
                    canvas.put(xx, top - k, "\u2551", edge)
            puff = int(phase * 3) % 2
            for k, xx in enumerate((x + 1, x + w - 2)):
                drift = (puff + k) % 2
                canvas.put(xx + drift, top - 4 - drift, "~", shade(edge, 0.55))
            highest = top - 5
        elif family in ("reactor", "dish", "silo"):
            canvas.put(x + 1, top - 1, "\u256d", edge)
            canvas.put(x + w - 2, top - 1, "\u256e", edge)
            for xx in range(x + 2, x + w - 2):
                canvas.put(xx, top - 1, "\u2500", edge)
            highest = top - 1
        elif family == "warehouse":
            for xx in range(x + 1, x + w - 1):
                canvas.put(xx, top - 1, "\u2571" if xx % 2 else "\u2572", edge)
            highest = top - 1
        elif family in ("stack", "datacentre", "block", "terrace", "twin") and w >= 7:
            # inset upper storey: the layered skyline look
            canvas.put(x + 1, top - 2, "\u250c", edge)
            canvas.put(x + w - 2, top - 2, "\u2510", edge)
            for xx in range(x + 2, x + w - 2):
                canvas.put(xx, top - 2, "\u2500", edge)
            canvas.put(x + 1, top - 1, "\u2502", edge)
            canvas.put(x + w - 2, top - 1, "\u2502", edge)
            for xx in range(x + 2, x + w - 2):
                canvas.put(xx, top - 1, "\u2592", shade(edge, 0.9))
            highest = top - 2
        else:
            canvas.put(x + 1, top - 1, "\u2581", edge)
            canvas.put(x + w - 2, top - 1, "\u2581", edge)
            if 3 <= w <= 12:
                canvas.put(mid, top - 1, "\u2565", edge)
        if night > 0.4 and int(phase) % 7 < 3:
            canvas.put(x + w - 2, top + 1, "\u00b7", warm)
        return highest

    def _ground(self, canvas: Canvas, y: int, centres: list[int]) -> None:
        p = self.plan.palette
        canvas.hline(0, canvas.w - 1, y, "\u2550", p.pipe, shade(p.ground, 0.8))
        for x in centres:
            canvas.put(x, y, "\u2567", shade(p.pipe, 1.3), shade(p.ground, 0.8))

    def _flow(self, canvas: Canvas, y: int, x0: int, x1: int, label: str,
              forward: bool, phase: float, fg, bg) -> None:
        if x1 - x0 < 12:
            return
        canvas.hline(x0, x1, y, "\u2550", fg, bg)
        tag = f" {label} "
        start = x0 + max(1, (x1 - x0 + 1 - len(tag)) // 2)
        tag = tag[: max(0, x1 - start - 1)]
        canvas.text(start, y, tag, bg, bg)              # clear the line behind
        canvas.text(start, y, tag, fg, bg)
        canvas.put(x1 if forward else x0, y, "\u25ba" if forward else "\u25c4", fg, bg)
        canvas.put(x1 if not forward else x0, y, "\u2550", fg, bg)
        span = max(1, x1 - x0 - 2)
        marker = x0 + 1 + int((phase * 11) % span)
        if not start <= marker < start + len(tag):
            canvas.put(marker, y, "\u25aa", shade(fg, 1.4), bg)

    def _district_bars(self, canvas: Canvas, y: int, totals: dict[str, float]) -> None:
        p = self.plan.palette
        canvas.band(y, " ", p.hud_fg, p.hud_bg)
        x = 0
        for kind in DISTRICTS:
            ids = [d for b in self.plan.districts.get(kind, []) for d in b.device_ids]
            if not ids:
                continue
            done = sum(progress_of(totals.get(i, 0.0)) for i in ids) / len(ids)
            filled = int(round(done * 8))
            canvas.text(x, y, f"{DISTRICT_LABEL[kind]:<3}", self.accent[kind], p.hud_bg)
            canvas.text(x + 4, y, "\u2588" * filled + "\u00b7" * (8 - filled),
                        self.accent[kind], p.hud_bg)
            x += 18
            if x > canvas.w - 18:
                break

    # -- views -------------------------------------------------------------- #
    def render(self, levels: dict[str, int], totals: dict[str, float],
               detail: dict[str, str], util: dict[str, float],
               camera, now: float) -> list[list[Cell]]:
        zoom, focus = camera
        canvas = Canvas(self.width, self.height, self.plan.palette.hud_bg)
        daylight = daylight_at(now)
        self._sky(canvas, daylight)
        if zoom == DISTRICT and focus in DISTRICTS:
            self._render_district(canvas, focus, levels, totals, detail, util, daylight, now)
        else:
            self._render_city(canvas, levels, totals, detail, util, daylight, now)
        return [list(row) for row in canvas.rows]

    def _render_city(self, canvas, levels, totals, detail, util, daylight, now):
        """City zoom is the isometric overhead scene; district zoom is the elevation."""
        from .iso import IsoCity

        scene = getattr(self, "_iso", None)
        if scene is None or (scene.width, scene.height) != (canvas.w, canvas.h):
            scene = IsoCity(self.plan, canvas.w, canvas.h, self.accent)
            self._iso = scene
        scene.draw(canvas, levels, totals, detail, util, now, daylight)

        p = self.plan.palette
        self._district_bars(canvas, canvas.h - 2, totals)
        canvas.band(canvas.h - 1, " ", p.hud_fg, p.hud_bg)
        head = (f"{self.plan.name} | {self.plan.archetype}/{p.name} | seed {self.plan.seed}"
                f" | city view | +/- district | q quit")
        canvas.text(1, canvas.h - 1, head[: canvas.w - 2], p.hud_fg, p.hud_bg)

    def _render_district(self, canvas, kind, levels, totals, detail, util, daylight, now):
        p = self.plan.palette
        buildings = self.plan.districts.get(kind, [])
        ids = [d for b in buildings for d in b.device_ids]
        mean_level = (sum(levels.get(i, 0) for i in ids) / len(ids)) if ids else 0.0
        progress = (sum(progress_of(totals.get(i, 0.0)) for i in ids) / len(ids)
                    if ids else 0.0)
        colour = self.accent[kind]

        head = (f"{self.plan.name}  |  {DISTRICT_LABEL[kind]} district  |  "
                f"{progress * 100:3.0f}%  |  {len(ids)} device(s)  |  "
                f"- city  |  tab cycle  |  q quit")
        canvas.band(0, " ", p.hud_fg, p.hud_bg)
        canvas.text(1, 0, head[: canvas.w - 2], colour, p.hud_bg)

        ground_y = canvas.h - 4
        chosen = sorted(buildings,
                        key=lambda b: (b.is_filler, not b.landmark, -b.weight))[:MAX_DISTRICT_BUILDINGS]
        if not chosen:
            return
        total_weight = sum(b.weight for b in chosen) or 1
        avail = canvas.w - (len(chosen) - 1)
        widths = [max(9, int(avail * b.weight / total_weight)) for b in chosen]
        while sum(widths) + len(widths) - 1 > canvas.w:
            widths[widths.index(max(widths))] -= 1
        cursor = 0
        centres = []
        for b, w in zip(chosen, widths):
            if cursor + w >= canvas.w:
                break
            level = self._level_of(b, levels, mean_level)
            h = self._building_height(level, b.height_scale, ground_y - 6)
            roof_top = self._draw_building(canvas, cursor, ground_y - 1, w, h, b, level,
                                           1.0 - daylight, now)
            if b.label and roof_top >= 1:
                text = b.label[: w - 2]
                row = roof_top - 1
                echo = range(cursor + 1, min(canvas.w, cursor + 1 + len(text)))
                if all(canvas.rows[row][xx][0] == " " for xx in echo):
                    canvas.text(cursor + 1, row, text, shade(colour, 1.6), None)
            centres.append(cursor + w // 2)
            cursor += w + 1

        self._ground(canvas, ground_y, centres)

        ranked = sorted(ids, key=lambda i: -util.get(i, 0.0))[:2]
        for index, device_id in enumerate(ranked):
            tag = self.tag.get(device_id, device_id.split(":")[0].upper())
            label = f"{tag} {detail.get(device_id, '')}".strip()
            self._flow(canvas, ground_y + 1 + index, 0, canvas.w - 1, label,
                       index % 2 == 0, now + index * 0.5, p.pipe, p.hud_bg)

        canvas.band(canvas.h - 1, " ", p.hud_fg, p.hud_bg)
        parts = []
        for building in buildings[:8]:
            if not building.device_ids:
                continue
            level = int(round(sum(levels.get(d, 0) for d in building.device_ids)
                              / len(building.device_ids)))
            parts.append(f"{building.label or '?'} L{level}")
        canvas.text(1, canvas.h - 1, "   ".join(parts)[: canvas.w - 2], colour, p.hud_bg)


# --------------------------------------------------------------------------- #
# serialisation
# --------------------------------------------------------------------------- #
def _sgr(fg, bg, truecolor: bool) -> str:
    if truecolor:
        return f"\x1b[38;2;{fg[0]};{fg[1]};{fg[2]}m\x1b[48;2;{bg[0]};{bg[1]};{bg[2]}m"
    def c256(c):
        return 16 + (c[0] // 51) * 36 + (c[1] // 51) * 6 + (c[2] // 51)
    return f"\x1b[38;5;{c256(fg)}m\x1b[48;5;{c256(bg)}m"


def to_ansi(cells: list[list[Cell]], truecolor: bool = True) -> str:
    out = [HOME]
    for row in cells:
        parts, run, fg, bg = [], [], None, None
        for ch, f, b in row:
            if (f, b) != (fg, bg):
                if run:
                    parts.append(_sgr(fg, bg, truecolor) + "".join(run))
                run, fg, bg = [ch], f, b
            else:
                run.append(ch)
        if run:
            parts.append(_sgr(fg, bg, truecolor) + "".join(run))
        out.append("".join(parts) + RESET)
    return "\n".join(out) + RESET


def to_text(cells: list[list[Cell]]) -> str:
    return "\n".join("".join(ch for ch, _f, _b in row) for row in cells)


def to_html(cells: list[list[Cell]], title: str = "city") -> str:
    body = []
    for row in cells:
        parts, run, fg, bg = [], [], None, None
        for ch, f, b in row:
            if (f, b) != (fg, bg):
                if run:
                    parts.append(f'<span style="color:rgb{fg};background:rgb{bg}">'
                                 + "".join(run).replace("<", "&lt;") + "</span>")
                run, fg, bg = [ch], f, b
            else:
                run.append(ch)
        if run:
            parts.append(f'<span style="color:rgb{fg};background:rgb{bg}">'
                         + "".join(run).replace("<", "&lt;") + "</span>")
        body.append("".join(parts))
    return (f"<!doctype html><meta charset='utf-8'><title>{title}</title>"
            "<style>body{margin:0;background:#000}pre{margin:0;font:14px/1.06 "
            "'Cascadia Mono','Consolas',monospace;white-space:pre}</style>"
            f"<pre>{chr(10).join(body)}</pre>")
