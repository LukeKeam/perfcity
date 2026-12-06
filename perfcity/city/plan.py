"""The city model: districts of buildings, not a tile grid.

A city is a pure function of ``(seed, devices)``. The seed picks the skyline
archetype, the palette, each building's family, width and height, and a per-device
growth bias — so the same seed rebuilds the identical city and a new seed is a
genuinely different one.

One building can own several devices: SMT siblings share a factory (two logical
cores, one physical core), which stops 16 threads from becoming 16 shacks.

Bias is normalised to mean 1.0, so every city fills in the same span while
the *order* in which it fills differs.
"""

from __future__ import annotations

import colorsys
import random
from dataclasses import dataclass, field, replace

from ..collect.types import CORE, DISK, GPU, MEMORY, NETWORK, Device

DISTRICTS = (CORE, MEMORY, GPU, DISK, NETWORK)

DISTRICT_LABEL = {CORE: "CPU", MEMORY: "RAM", GPU: "GPU", DISK: "STORAGE", NETWORK: "NET"}

# Skyline character. Traffic and pacing are identical; only the silhouette changes.
ARCHETYPES = ("spires", "sprawl", "twin", "terraced", "industrial")

_ADJECTIVES = ("Ferrous", "Cobalt", "Hollow", "Amber", "Quiet", "Rusted", "Neon",
               "Grey", "Salt", "Upper", "Lower", "Copper", "Static", "Pale",
               "Distant", "Fogged")
_NOUNS = ("Reach", "Harbour", "Junction", "Basin", "Yard", "Terrace", "Crossing",
          "Works", "Flats", "Ridge", "Quarter", "Landing", "Field", "Hollow",
          "Exchange", "Wharf")

# Base hue per district; the palette shifts these.
ACCENT = {
    CORE: (206, 122, 62),
    MEMORY: (74, 146, 168),
    GPU: (146, 96, 198),
    DISK: (116, 148, 92),
    NETWORK: (198, 84, 138),
}

# A building catalogue: the silhouette should tell you what the machine is
# doing. Factories get chimneys and sawtooth roofs, memory gets residential
# blocks, GPUs get reactors and masts, storage gets sheds and water towers.
STYLES_BY_KIND = {
    CORE: ("chimney", "sawtooth", "setback", "watertower", "stockyard"),
    MEMORY: ("tower", "gable", "twin", "helipad", "terrace"),
    GPU: ("spire", "dome", "reactor", "antenna", "sign"),
    DISK: ("warehouse", "sawtooth", "watertower", "gantry", "terrace"),
    NETWORK: ("antenna", "mast", "dish", "relay", "tower"),
}
FILLER_STYLES = ("tower", "setback", "twin", "sawtooth", "watertower",
                 "helipad", "sign", "stockyard")
# A 1x1 lot cannot carry massing, so it must be a house or a shop, exactly like
# low-density residential and commercial tiles.
LOW_RISE = ("house", "shop", "shed", "house", "shop")
LANDMARK_STYLES = ("pyramid", "arcology", "spire")

FAMILIES = {
    CORE: ("stack", "chimney", "stepped"),
    MEMORY: ("block", "terrace", "twin"),
    GPU: ("reactor", "spire", "datacentre"),
    DISK: ("warehouse", "silo", "gantry"),
    NETWORK: ("mast", "dish", "relay"),
}


@dataclass(frozen=True)
class Palette:
    name: str
    sky_top: tuple[int, int, int]
    sky_low: tuple[int, int, int]
    night_top: tuple[int, int, int]
    night_low: tuple[int, int, int]
    ground: tuple[int, int, int]
    pipe: tuple[int, int, int]
    hue_shift: float
    sat: float
    val: float
    hud_fg: tuple[int, int, int]
    hud_bg: tuple[int, int, int]


PALETTES = (
    Palette("foundry", (22, 28, 42), (86, 78, 76), (7, 9, 16), (24, 22, 30),
            (46, 44, 42), (96, 92, 84), 0.00, 1.00, 1.00,
            (208, 202, 188), (15, 15, 19)),
    Palette("dusk", (42, 20, 40), (118, 60, 58), (11, 7, 18), (38, 16, 32),
            (52, 38, 42), (120, 84, 78), 0.10, 1.05, 0.94,
            (234, 208, 192), (21, 11, 19)),
    Palette("cold", (14, 28, 34), (72, 98, 106), (5, 11, 15), (20, 34, 42),
            (40, 48, 52), (84, 104, 110), -0.14, 0.88, 1.06,
            (200, 218, 222), (9, 17, 21)),
    Palette("bleached", (56, 60, 68), (148, 138, 118), (13, 15, 21), (44, 42, 38),
            (66, 60, 52), (128, 118, 100), 0.22, 0.80, 1.10,
            (228, 222, 202), (27, 25, 21)),
    Palette("violet", (25, 17, 42), (90, 56, 94), (9, 7, 20), (34, 18, 46),
            (48, 40, 54), (110, 88, 120), 0.26, 1.10, 0.96,
            (226, 206, 238), (15, 11, 25)),
)


@dataclass(frozen=True)
class Building:
    kind: str
    device_ids: tuple[str, ...]
    label: str
    family: str
    weight: int              # relative width: 1 narrow tower .. 3 wide block
    height_scale: float
    seed: int
    landmark: bool = False
    gx: int = 0              # position on the isometric grid
    gy: int = 0
    foot: int = 1            # lot size in tiles: 1x1, 2x2 or 3x3
    shape: str = "tower"     # tower | setback | spire | slab | warehouse | house
    suburb: bool = False     # low-rise fringe around the downtown
    lm_kind: str = ""        # landmark icon: eiffel | opera | bridge | ...

    @property
    def is_filler(self) -> bool:
        return not self.device_ids


@dataclass
class CityPlan:
    seed: int
    name: str
    archetype: str
    palette: Palette
    districts: dict[str, list[Building]] = field(default_factory=dict)
    bias: dict[str, float] = field(default_factory=dict)
    grid_n: int = 6
    roads: set[tuple[int, int]] = field(default_factory=set)
    parks: set[tuple[int, int]] = field(default_factory=set)
    water: set[tuple[int, int]] = field(default_factory=set)
    rail: set[tuple[int, int]] = field(default_factory=set)
    forest: set[tuple[int, int]] = field(default_factory=set)
    style: str = "generic"

    def all_buildings(self):
        for buildings in self.districts.values():
            yield from buildings


def _tag(device: Device) -> str:
    """Short building tag. C3, RAM, RTX3060, D0, ETH2 — fits a 7-cell roof."""
    digits = "".join(ch for ch in device.label if ch.isdigit())
    if device.kind == CORE:
        return f"C{device.group}"
    if device.kind == MEMORY:
        return "RAM"
    if device.kind == GPU:
        return _short(device, 7).replace(" ", "")
    if device.kind == DISK:
        return f"D{digits or 0}"
    return f"E{digits}" if digits else "ETH"


def _short(device: Device, limit: int) -> str:
    text = (device.label.replace("NVIDIA ", "").replace("GeForce ", "")
            .replace("Intel(R) ", "").replace("(TM)", "").replace(" Graphics", "")
            .replace("Pro ", ""))
    return text[:limit] or "?"


def _group_units(devices: list[Device]) -> dict[str, list[tuple[str, list[Device]]]]:
    """Group devices into buildings; SMT siblings share a factory."""
    out: dict[str, list[tuple[str, list[Device]]]] = {kind: [] for kind in DISTRICTS}
    cores: dict[int, list[Device]] = {}
    for device in devices:
        if device.kind == CORE:
            cores.setdefault(device.group, []).append(device)
        elif device.kind == MEMORY:
            out[MEMORY].append(("RAM", [device]))
        elif device.kind in (GPU, DISK, NETWORK):
            out[device.kind].append((_tag(device), [device]))
    for group, siblings in sorted(cores.items()):
        out[CORE].append((f"C{group}", sorted(siblings, key=lambda d: d.id)))
    for kind in out:
        out[kind].sort(key=lambda unit: unit[0])
    return out


GRID_N = 24
HUD_ROWS = 3


def fit_grid(width: int, height: int) -> int:
    """How many tiles across this terminal can carry.

    Ground rows are (N-1)*2*HH and a 2:1 isometric tile needs HH=2, so the grid
    that fits is bounded by both axes: by width at a preferred 16-character tile,
    and by height once the sky (MAX_H) and HUD are reserved. Returns N only; the
    renderer derives tile size from N and the canvas.
    """
    hh, max_h, preferred_tile = 2, 12, 16
    by_width = (width - 34) // preferred_tile + 1
    by_height = (height - HUD_ROWS - max_h - 2) // (2 * hh) + 1
    return max(4, min(20, by_width, by_height))

# District quarters on the isometric grid. The seed jitters each anchor by one
# tile, which is enough to make every city's layout read differently.
_ANCHORS = {
    CORE: (8, 8), NETWORK: (16, 9), MEMORY: (12, 12), GPU: (9, 16), DISK: (17, 17),
}


def _anchors(rng: random.Random, grid_n: int) -> dict[str, tuple[int, int]]:
    anchors, used = {}, set()
    for kind, (ax, ay) in _ANCHORS.items():
        for _ in range(12):
            gx = min(grid_n - 1, max(0, ax + rng.choice((-1, 0, 1))))
            gy = min(grid_n - 1, max(0, ay + rng.choice((-1, 0, 1))))
            if (gx, gy) not in used:
                break
        used.add((gx, gy))
        anchors[kind] = (gx, gy)
    return anchors


def _block_free(gx: int, gy: int, foot: int, taken, grid_n: int) -> bool:
    if gx < 0 or gy < 0 or gx + foot > grid_n or gy + foot > grid_n:
        return False
    return all((gx + dx, gy + dy) not in taken
               for dx in range(foot) for dy in range(foot))


def _near_block(anchor, foot: int, taken, grid_n: int):
    """Nearest free foot x foot block. Lots are 1x1, 2x2 or 3x3."""
    for radius in range(grid_n + 2):
        for dx in range(-radius, radius + 1):
            for dy in range(-radius, radius + 1):
                if max(abs(dx), abs(dy)) != radius:
                    continue
                gx, gy = anchor[0] + dx, anchor[1] + dy
                if _block_free(gx, gy, foot, taken, grid_n):
                    return gx, gy
    return None


def _near(anchor, taken, grid_n):
    """Nearest free tile, searched in expanding rings."""
    for radius in range(grid_n + 2):
        for dx in range(-radius, radius + 1):
            for dy in range(-radius, radius + 1):
                if max(abs(dx), abs(dy)) != radius:
                    continue
                gx, gy = anchor[0] + dx, anchor[1] + dy
                if 0 <= gx < grid_n and 0 <= gy < grid_n and (gx, gy) not in taken:
                    return gx, gy
    return None


def _shape(rng: random.Random, archetype: str) -> tuple[int, float]:
    if archetype == "spires":
        return rng.choice((1, 1, 2)), rng.uniform(1.05, 1.55)
    if archetype == "sprawl":
        return rng.choice((2, 3, 3)), rng.uniform(0.40, 0.72)
    if archetype == "twin":
        return rng.choice((1, 2)), rng.uniform(0.85, 1.30)
    if archetype == "terraced":
        return rng.choice((2, 3)), rng.uniform(0.55, 0.95)
    return rng.choice((2, 3, 3)), rng.uniform(0.50, 0.90)   # industrial


def generate(seed: int, devices: list[Device], grid_n: int = GRID_N,
             style: str = "generic") -> CityPlan:
    """Build a city on a ``grid_n`` x ``grid_n`` isometric plane."""
    rng = random.Random(seed)
    archetype = rng.choice(ARCHETYPES)
    palette = rng.choice(PALETTES)
    name = f"{rng.choice(_ADJECTIVES)} {rng.choice(_NOUNS)}"

    units = _group_units(devices)
    bias_raw: dict[str, float] = {}
    districts: dict[str, list[Building]] = {}

    for kind in DISTRICTS:
        buildings: list[Building] = []
        for label, group in units.get(kind, []):
            weight, scale = _shape(rng, archetype)
            buildings.append(Building(
                kind=kind,
                device_ids=tuple(d.id for d in group),
                label=label,
                family=rng.choice(FAMILIES[kind]),
                weight=weight,
                height_scale=scale,
                seed=rng.randrange(1 << 30),
            ))
            for device in group:
                bias_raw[device.id] = rng.uniform(0.85, 1.15)

        # Decorative neighbours so a district reads as a quarter, not an outpost.
        # Density scales with the plane: 36 tiles wants a dense plaza, 256 wants
        # a city. Device buildings are fixed, so filler carries the difference.
        fillers = max(2, round(grid_n * grid_n * 0.055))
        for _ in range(fillers):
            buildings.append(Building(
                kind=kind, device_ids=(), label="",
                family=rng.choice(FAMILIES[kind]),
                weight=rng.choice((1, 2, 2, 3)),
                height_scale=rng.uniform(0.30, 1.05),
                seed=rng.randrange(1 << 30),
            ))
        rng.shuffle(buildings)
        districts[kind] = buildings

    # One landmark, in a seeded district, taller than everything around it.
    pool_kinds = [k for k in DISTRICTS if districts.get(k)]
    if pool_kinds:
        kind = rng.choice(pool_kinds)
        landmark = Building(kind=kind, device_ids=(), label="", family="landmark",
                            weight=1, height_scale=rng.uniform(1.6, 2.2),
                            seed=rng.randrange(1 << 30), landmark=True)
        # Never truncate: capping this list silently deleted device buildings
        # (2 of 8 core factories) when the landmark was added.
        districts[kind] = [landmark] + districts[kind]

    if bias_raw:
        mean = sum(bias_raw.values()) / len(bias_raw)
        bias = {k: v / mean for k, v in bias_raw.items()}
    else:
        bias = {}

    # Lay the buildings out on the isometric grid, district by district.
    # Authored on a 6x6 plaza, then scaled to the real plane and pulled 35% toward
    # the centre: reference cities are one contiguous downtown, not separate islands.
    centre = (grid_n - 1) / 2
    scale = 1.0 if grid_n == GRID_N else (grid_n - 1) / (GRID_N - 1)
    anchors = {}
    for k, (x, y) in _anchors(rng, GRID_N).items():
        ax = centre + (x * scale - centre) * 0.42
        ay = centre + (y * scale - centre) * 0.42
        anchors[k] = (min(grid_n - 1, max(0, round(ax))), min(grid_n - 1, max(0, round(ay))))
    taken: set[tuple[int, int]] = set()
    # Roads follow a regular plan and buildings fill the blocks
    # between them. Deriving roads from "whatever tiles are still free" instead
    # punches a hole in every street a building happens to sit on.
    road_tiles = {(gx, gy) for gx in range(grid_n) for gy in range(grid_n)
                  if gx % 5 == 0 or gy % 5 == 0}
    taken |= road_tiles

    # Water before anything is placed: a lake plus a stream feeding it. Water
    # belongs in the plan; scattering it afterwards leaves buildings standing
    # in it.
    from .styles import get as get_style
    city_style = get_style(style)
    # Water needs room: a lake centred in [2, grid_n-3] with radius >= 2 only
    # fits on planes of 8+ tiles. Tiny terminals floor at grid_n = 4 via
    # fit_grid(), and randint(2, grid_n - 3) is an empty range there — skip
    # water entirely instead of crashing. RNG order for grid_n >= 8 is
    # unchanged, so existing seeds rebuild identical cities.
    lake: set[tuple[int, int]] = set()
    stream: set[tuple[int, int]] = set()
    if grid_n >= 8:
        lake_cx, lake_cy = rng.randint(2, grid_n - 3), rng.randint(2, grid_n - 3)
        lake_r = max(2, grid_n // 6)
        lake = {(x, y) for x in range(grid_n) for y in range(grid_n)
                if (x - lake_cx) ** 2 * 0.75 + (y - lake_cy) ** 2 <= lake_r * lake_r}
        sx = 0 if lake_cx > grid_n // 2 else grid_n - 1
        sy = lake_cy
        guard = 0
        while (sx, sy) not in lake and guard < grid_n * 3:
            guard += 1
            stream.add((sx, sy))
            stream.add((sx, min(grid_n - 1, sy + 1)))
            if sx != lake_cx and (sy == lake_cy or rng.random() < 0.45):
                sx += 1 if lake_cx > sx else -1
            else:
                sy += 1 if lake_cy > sy else -1
    if city_style.water == "coast":
        water_tiles = {(x, y) for x in range(max(2, grid_n // 6)) for y in range(grid_n)}
    elif city_style.water == "river":
        width = max(1, grid_n // 14)
        water_tiles = {(x, y) for x in range(grid_n) for y in range(grid_n)
                       if abs(y - (grid_n * 0.62 - x * 0.34)) < width + 1}
    elif city_style.water == "harbour":
        water_tiles = {(x, y) for x in range(grid_n) for y in range(grid_n)
                       if (x < grid_n * 0.34 and y > grid_n * 0.5) or x < grid_n * 0.2}
    elif city_style.water == "canals":
        water_tiles = {(x, y) for x in range(grid_n) for y in range(grid_n)
                       if (x * 3 + y * 5) % 11 == 0}
    else:
        water_tiles = lake | stream
    water_tiles = water_tiles - road_tiles
    taken |= water_tiles

    # Landmarks claim their lots before anything else. Placing them last means
    # the centre is already full and a 3x3 monument finds nowhere to stand.
    ring = [(0.42, 0.42), (0.58, 0.42), (0.5, 0.56), (0.4, 0.6),
            (0.6, 0.6), (0.5, 0.36), (0.33, 0.5), (0.67, 0.5)]
    lm_slots: list[tuple[str, tuple[int, int], int]] = []
    for i, lm_kind in enumerate(city_style.landmarks):
        fx, fy = ring[i % len(ring)]
        anchor = (int(grid_n * fx), int(grid_n * fy))
        spot, size = None, 3
        for want in (3, 2, 1):
            spot = _near_block(anchor, want, taken, grid_n)
            if spot is not None:
                size = want
                break
        if spot is None:
            continue
        taken.update((spot[0] + dx, spot[1] + dy) for dx in range(size) for dy in range(size))
        lm_slots.append((lm_kind, spot, size))

    # Green space is reserved before any building: _near_block searches the whole
    # grid for a free lot, so a placement pass that runs until nothing fits paves
    # the entire plane and leaves no forest at all.
    green = {(x, y) for x in range(grid_n) for y in range(grid_n)
             if (x, y) not in taken and rng.random() < 0.22}
    taken |= green
    placed: dict[str, list[Building]] = {}
    queues = {k: list(districts.get(k, [])) for k in DISTRICTS}
    interleaved = []
    while any(queues.values()):
        for k in DISTRICTS:
            if queues[k]:
                interleaved.append((k, queues[k].pop(0)))

    # Bigger hardware gets a bigger lot, which is what gives the city its scale
    # variety: a few 3x3 landmarks, 2x2 plant, 1x1 infill.
    BASE_FOOT = {CORE: 2, GPU: 2, MEMORY: 2, DISK: 1, NETWORK: 1}

    placed_raw: dict[str, list] = {k: [] for k in DISTRICTS}
    for kind, building in interleaved:
            if building.landmark:
                foot = 3
            elif building.is_filler:
                foot = rng.choice((1, 1, 1, 2))
            else:
                foot = BASE_FOOT.get(kind, 1)
            spot = _near_block(anchors[kind], foot, taken, grid_n)
            if spot is None:
                spot = _near_block(anchors[kind], 1, taken, grid_n)
                foot = 1
            if spot is None and not building.is_filler:
                # Reserved greenery must yield to real hardware: every device has
                # to own a building, or the skyline stops describing the machine.
                for tile in sorted(green, key=lambda t: abs(t[0] - anchors[kind][0])
                                   + abs(t[1] - anchors[kind][1])):
                    green.discard(tile)
                    taken.discard(tile)
                    spot = _near_block(anchors[kind], 1, taken, grid_n)
                    if spot is not None:
                        foot = 1
                        break
            if spot is None:
                continue
            taken.add(spot)
            taken.update((spot[0] + dx, spot[1] + dy)
                         for dx in range(foot) for dy in range(foot))
            mid_x = spot[0] + (foot - 1) / 2
            mid_y = spot[1] + (foot - 1) / 2
            centre_d = abs(mid_x - (grid_n - 1) / 2) + abs(mid_y - (grid_n - 1) / 2)
            fringe = centre_d > (grid_n - 1) * 0.42
            placed_raw[kind].append(replace(
                building, gx=spot[0], gy=spot[1], foot=foot,
                shape=(LANDMARK_STYLES[rng.randrange(len(LANDMARK_STYLES))]
                       if building.landmark
                       else (LOW_RISE[rng.randrange(len(LOW_RISE))] if foot <= 1
                             else (FILLER_STYLES[rng.randrange(len(FILLER_STYLES))]
                                   if building.is_filler
                                   else STYLES_BY_KIND[kind][rng.randrange(5)]))),
                # Only decorative buildings go low-rise: a district's real hardware
                # must stay a landmark, or the skyline stops describing the machine.
                suburb=fringe and building.is_filler))
    # Fill every remaining buildable tile. A city that stops at the district
    # anchors leaves the frame half empty; the reference is built edge to edge.
    free_tiles = [(x, y) for y in range(grid_n) for x in range(grid_n)
                  if (x, y) not in taken]
    for (fx, fy) in free_tiles:
        if (fx, fy) in taken or rng.random() > 0.82:
            continue
        foot_f = 2 if rng.random() < 0.22 else 1
        if not _block_free(fx, fy, foot_f, taken, grid_n):
            foot_f = 1
            if not _block_free(fx, fy, 1, taken, grid_n):
                continue
        kind_f = DISTRICTS[rng.randrange(len(DISTRICTS))]
        taken.update((fx + dx, fy + dy)
                     for dx in range(foot_f) for dy in range(foot_f))
        centre_f = abs(fx - (grid_n - 1) / 2) + abs(fy - (grid_n - 1) / 2)
        placed_raw[kind_f].append(Building(
            kind=kind_f, device_ids=(), label="", family="filler",
            weight=1, height_scale=round(0.55 + rng.random() * 0.7, 2),
            seed=rng.randrange(1 << 30), foot=foot_f, gx=fx, gy=fy,
            shape=(LOW_RISE[rng.randrange(len(LOW_RISE))] if foot_f <= 1
                   else FILLER_STYLES[rng.randrange(len(FILLER_STYLES))]),
            suburb=centre_f > (grid_n - 1) * 0.55))

    for k in DISTRICTS:
        placed[k] = placed_raw[k]

    for i, (lm_kind, spot, size) in enumerate(lm_slots):
        kind_lm = DISTRICTS[i % len(DISTRICTS)]
        placed_raw[kind_lm].append(Building(
            kind=kind_lm, device_ids=(), label=lm_kind, family="landmark",
            weight=size, height_scale=1.0, seed=rng.randrange(1 << 30),
            landmark=True, gx=spot[0], gy=spot[1], foot=size,
            shape="landmark", lm_kind=lm_kind))

    # Roads follow a *regular* grid and are drawn nearly as wide as the
    # buildings are big, leaving blocks between them. Organic scatter never reads
    # as a planned city.
    roads = set(road_tiles)
    water = set(water_tiles)
    # A rail line along one row, so the city has something other than roads.
    rail_y = max(1, grid_n // 3)
    rail = {(gx, rail_y) for gx in range(grid_n)
            if (gx, rail_y) not in taken and (gx, rail_y) not in water}
    # The reserved plots split into open park and forest.
    parks = {t for t in green if (t[0] * 7 + t[1] * 3) % 5 == 0}
    forest = {t for t in green if t not in parks}
    roads -= water

    if city_style.key != "generic":
        name = city_style.name
    if city_style.archetype:
        archetype = city_style.archetype
    if city_style.palette:
        for _p in PALETTES:
            if _p.name == city_style.palette:
                palette = _p
                break

    return CityPlan(seed=seed, name=name, archetype=archetype, palette=palette,
                    districts=placed, bias=bias, grid_n=grid_n,
                    roads=roads, parks=parks, water=water, rail=rail,
                    forest=forest, style=city_style.key)


def accent(palette: Palette, kind: str) -> tuple[int, int, int]:
    """District colour after the palette's hue/saturation shift."""
    r, g, b = ACCENT[kind]
    h, s, v = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    h = (h + palette.hue_shift) % 1.0
    s = min(1.0, s * palette.sat)
    v = min(1.0, v * palette.val)
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    return (int(r * 255), int(g * 255), int(b * 255))
