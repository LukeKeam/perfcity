"""Isometric overhead view: the city seen from above on a tilted ground plane.

Ground tiles are filled diamonds; every building is an extruded diamond — a
hexagonal silhouette split into a lit right face and a shaded left face with a
lighter roof — which is what gives the classic isometric read at character
resolution. Streets run along the grid, traffic moves along them, and district
clusters are labelled.
"""

from __future__ import annotations

import random

from .city.plan import HUD_ROWS, DISTRICTS, DISTRICT_LABEL, Building, CityPlan
from .render import mix, shade

class IsoCity:
    """Draws the whole city as an isometric block of towers."""

    def __init__(self, plan: CityPlan, width: int, height: int, accent: dict) -> None:
        self.plan = plan
        self.accent = accent
        self.width = width
        self.height = height
        # Tile size follows the plane: a 6x6 plaza gets 16-character lots, a
        # 16x16 city on a 1440p terminal gets the same lots but many more of them.
        n = max(2, plan.grid_n)
        self.hw = max(4, min(10, (width - 30) // max(1, 2 * (n - 1))))
        self.hh = 2
        self.max_h = max(4, min(12, height - HUD_ROWS - (n - 1) * 2 * self.hh - 3))
        span_x = (plan.grid_n - 1) * 2 * self.hw
        # Centre the plane, biased right so the stats panel clears the city.
        self.ox = max(span_x // 2 + 4, width // 2 + 8)
        # Leave self.max_h rows of sky above the back row: a tower there grows upward
        # from oy, so any less and the skyline is guillotined by the frame edge.
        self.oy = self.max_h + 1
        rng = random.Random(plan.seed ^ 0xA11CE)
        self.cars = [(rng.random(), rng.random() * 6.283) for _ in range(18)]
        self.stars = [(rng.randrange(width), rng.randrange(max(1, height // 2)), rng.random())
                      for _ in range(width // 4)]

    # -- geometry ----------------------------------------------------------- #
    def height_of(self, level: int, scale: float) -> int:
        return max(1, min(self.max_h, int(1 + level * 0.95 * scale)))

    def project(self, gx: int, gy: int) -> tuple[int, int]:
        return self.ox + (gx - gy) * self.hw, self.oy + (gx + gy) * self.hh

    def diamond(self, canvas, cx, cy, hw, hh, colour, ch=" ") -> None:
        for dy in range(-hh, hh + 1):
            span = int(round(hw * (1 - abs(dy) / hh))) if hh else hw
            canvas.hline(cx - span, cx + span, cy + dy, ch, colour, colour)

    # -- scenery ------------------------------------------------------------ #
    def sky(self, canvas, daylight: float) -> None:
        p = self.plan.palette
        top = mix(p.sky_top, p.night_top, 1.0 - daylight)
        low = mix(p.sky_low, p.night_low, 1.0 - daylight)
        for y in range(canvas.h):
            colour = mix(top, low, min(1.0, y / max(1, canvas.h * 0.8)))
            canvas.band(y, " ", colour, colour)
        if daylight < 0.55:
            for x, y, bright in self.stars:
                if bright > 0.5:
                    canvas.put(x, y, ".", shade(p.hud_fg, 0.65))
        # moon, like the reference art
        mx, my = canvas.w - 14, 3
        canvas.put(mx, my, "(", shade(p.hud_fg, 0.9))
        canvas.put(mx + 1, my + 1, ")", shade(p.hud_fg, 0.75))

    def ground(self, canvas) -> None:
        p = self.plan.palette
        soil = shade(p.ground, 1.15)
        road = shade(p.ground, 0.75)
        park = mix(shade(p.ground, 1.1), (60, 110, 60), 0.55)
        for gy in range(self.plan.grid_n):
            for gx in range(self.plan.grid_n):
                cx, cy = self.project(gx, gy)
                if (gx, gy) in self.plan.parks:
                    self.diamond(canvas, cx, cy, self.hw, self.hh, park)
                    if (gx + gy) % 3 == 0:
                        canvas.put(cx, cy, "\u00b7", shade(park, 1.7), park)
                elif (gx, gy) in self.plan.roads:
                    self.diamond(canvas, cx, cy, self.hw, self.hh, road)
                else:
                    self.diamond(canvas, cx, cy, self.hw, self.hh, soil)

    def traffic(self, canvas, phase: float) -> None:
        lamps = shade((255, 226, 150), 0.85)
        for i, (speed, offset) in enumerate(self.cars):
            t = (phase * 0.12 * (0.4 + speed) + offset) % 6.283
            gx = int((t / 6.283) * self.plan.grid_n) % self.plan.grid_n
            gy = (i * 3) % self.plan.grid_n
            if (gx, gy) not in self.plan.roads:
                continue
            cx, cy = self.project(gx, gy)
            canvas.put(cx, cy + self.hh - 1, "\u25aa", lamps, None)

    # -- buildings ---------------------------------------------------------- #
    def building(self, canvas, building: Building, level: int, night: float,
                 phase: float, mean_level: float) -> tuple[int, int]:
        colour = self.accent[building.kind]
        cx, cy = self.project(building.gx, building.gy)
        hw = self.hw // 2 + 1
        height = self.height_of(level, building.height_scale)
        if building.landmark:
            hw += 1
            height = min(self.max_h + 1, height + 2)

        top_y = cy - height
        left = shade(colour, 0.45)
        right = shade(colour, 0.72)
        rim = shade(colour, 1.5)
        roof = shade(colour, 1.15)

        # Hexagonal silhouette: vertical sides down to the tile centre, then a
        # short two-row taper to the front vertex. Tapering from the top instead
        # turned every tower into a cone that appeared to drip onto the ground.
        for y in range(top_y, cy + self.hh + 1):
            k = y - cy
            half = hw if k <= 0 else max(0, int(round(hw * (1 - k / (self.hh + 1)))))
            if half <= 0:
                continue
            canvas.hline(cx - half, cx - 1, y, " ", left, left)
            canvas.hline(cx, cx + half, y, " ", right, right)
            canvas.put(cx - half, y, "\u2502", rim, left)
            canvas.put(cx + half, y, "\u2502", rim, right)

        # roof plane
        self.diamond(canvas, cx, top_y, hw, self.hh, roof)
        for i in range(-hw, hw + 1):
            edge = top_y - self.hh + int(round(self.hh * (1 - abs(i) / hw)))
            canvas.put(cx + i, edge, "\u2502", rim, None)

        # lit windows, clipped to the silhouette
        rng = random.Random(building.seed)
        density = 0.04 + 0.16 * (level / 12) + (0.10 if night > 0.45 else 0.0)
        warm = mix((255, 214, 140), colour, 0.15)
        for y in range(top_y + 1, cy + 1):
            span = hw - 1
            for x in range(cx - span, cx + span + 1):
                if abs(x - cx) > span:
                    continue
                if rng.random() < density:
                    face = left if x < cx else right
                    canvas.put(x, y, "\u00b7", warm, face)

        # rooftop plant on the tall ones
        if level >= 7:
            style = building.family
            if style in ("mast", "relay", "spire"):
                for k in range(1, 3):
                    canvas.put(cx, top_y - self.hh - k, "\u2502", roof)
                canvas.put(cx, top_y - self.hh - 3, "^", rim)
            elif style == "chimney":
                canvas.put(cx - 2, top_y - self.hh - 1, "H", roof)
            elif style in ("reactor", "dish"):
                canvas.put(cx, top_y - self.hh - 1, "o", roof)
            else:
                canvas.put(cx - 2, top_y - self.hh - 1, "_", roof)
                canvas.put(cx + 2, top_y - self.hh - 1, "_", roof)
        return cx, top_y

    # -- panel -------------------------------------------------------------- #
    def panel(self, canvas, levels, totals, detail, util) -> None:
        p = self.plan.palette
        fg, bg = p.hud_fg, p.hud_bg
        border = shade(p.pipe, 1.2)
        rows = [
            ("POPULATION", f"{len(levels) * 41:,}"),
            ("CPU", detail.get("core:0", "--")),
            ("MEMORY", detail.get("mem:0", "--")),
            ("GPU", next((detail[k] for k in detail if k.startswith("gpu:")), "--")),
            ("ZONING", self.plan.archetype.upper()),
        ]
        width = 23
        canvas.hline(0, width, 0, "\u2550", border, bg)
        canvas.put(1, 0, "\u2554", border, bg)
        canvas.put(width, 0, "\u2557", border, bg)
        for i, (label, value) in enumerate(rows):
            y = 1 + i
            canvas.hline(0, width, y, " ", fg, bg)
            canvas.put(0, y, "\u2551", border, bg)
            canvas.put(width, y, "\u2551", border, bg)
            canvas.text(2, y, label, shade(fg, 0.8), bg)
            canvas.text(width - 1 - len(value), y, value, fg, bg)
        canvas.hline(0, width, 1 + len(rows), "\u2550", border, bg)
        canvas.put(0, 1 + len(rows), "\u255a", border, bg)
        canvas.put(width, 1 + len(rows), "\u255d", border, bg)

    # -- entry point -------------------------------------------------------- #
    def draw(self, canvas, levels, totals, detail, util, now: float,
             daylight: float) -> None:
        self.sky(canvas, daylight)
        self.ground(canvas)
        self.traffic(canvas, now)

        by_kind: dict[str, list[int]] = {}
        for b in self.plan.all_buildings():
            if b.device_ids:
                by_kind.setdefault(b.kind, []).extend(levels.get(d, 0) for d in b.device_ids)
        mean_level = {k: (sum(v) / len(v)) for k, v in by_kind.items()}

        spots = []
        for kind in DISTRICTS:
            for b in self.plan.districts.get(kind, []):
                level = (int(round(sum(levels.get(d, 0) for d in b.device_ids)
                                  / len(b.device_ids))) if b.device_ids
                         else max(0, int(mean_level.get(kind, 0) - 2.5)))
                spots.append((b.gx + b.gy, b.gx, b, level))

        # painter's algorithm: far tiles first, so near towers occlude them
        for _depth, _gx, building, level in sorted(spots, key=lambda s: (s[0], s[1])):
            self.building(canvas, building, level, 1.0 - daylight, now,
                          mean_level.get(building.kind, 0))

        # district tags above each cluster, clear of its tallest roof
        for kind in DISTRICTS:
            group = self.plan.districts.get(kind, [])
            if not group:
                continue
            tops = [self.project(b.gx, b.gy)[1] - self.height_of(
                max([levels.get(d, 0) for d in b.device_ids] or [0]), b.height_scale)
                for b in group]
            cx, _cy = self.project(group[0].gx, group[0].gy)
            row = max(1, min(tops) - 3) if tops else 1
            if row >= canvas.h - 3:
                continue
            if all(canvas.rows[row][x][0] == " " for x in range(max(0, cx - 4),
                                                               min(canvas.w, cx + 5))):
                canvas.text(cx - 4, row, DISTRICT_LABEL[kind], self.accent[kind], None)

        self.panel(canvas, levels, totals, detail, util)
