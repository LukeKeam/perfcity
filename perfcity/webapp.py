"""Browser view: Python owns the model, the canvas owns the pixels.

The terminal is a character grid — at full screen a tower is ~5x7 cells, which is
why the glyph renderer reads as blocks. A canvas has no such limit, so this module
serves the same city as JSON and lets a small JS renderer draw it with gradients,
glow, fog and traffic.

Nothing here simulates anything: growth, levels and telemetry all come from the
Python model, so swapping the renderer never changes the city.
"""

from __future__ import annotations

import html
import http.server
import json
import signal
import socketserver
from urllib.parse import parse_qs, urlparse
import sys
import threading
import time

from .city import growth
from .city.plan import ACCENT, DISTRICTS, DISTRICT_LABEL, accent, generate


def _hex(c) -> str:
    return "#%02x%02x%02x" % (int(c[0]), int(c[1]), int(c[2]))


def _shade(c, f: float):
    return tuple(max(0, min(255, int(v * f))) for v in c)


# Reference skyline colours: every tower its own hue, with the district colour
# only as a tint, so districts still read once you look for them.
BUILDING_COLOURS = (
    "#9c6b5a",  # brick
    "#6d7f96",  # glass blue
    "#9aa2ab",  # concrete
    "#c3b699",  # cream
    "#7f8b7a",  # olive
    "#8a7a94",  # mauve
    "#a87f5f",  # tan
    "#5f7f8f",  # slate
    "#b0a688",  # sand
    "#78889a",  # blue-grey
    "#94786a",  # brown
    "#a3a89c",  # pale stone
)




def _blend(a, b, t: float):
    ca, cb = _hex_to_rgb(a), _hex_to_rgb(b)
    return "#%02x%02x%02x" % tuple(
        int(ca[i] + (cb[i] - ca[i]) * t) for i in range(3))


def _hex_to_rgb(h: str):
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def height_px(b, level: int) -> float:
    """World-space height in pixels, decided server-side so the client stays dumb."""
    if b.suburb or b.shape in ("house", "shop", "shed"):
        return min(54.0, 16 + level * 3.0)
    foot = max(1, b.foot)
    # Height is tied to the LOT, not just the level: downtown towers are roughly
    # 1.5:1, and letting them run to 6:1 turns the block into a canyon.
    lot_w = 34 * 0.62 * foot * 2          # full width of the building in px
    h = 22 + level * 9.0 * max(0.55, b.height_scale)
    h = min(h, lot_w * 1.75)
    if b.landmark:
        h = min(lot_w * 2.1, h * 1.2)
    return min(250.0, max(18.0, h))


def build_state(session, now: float | None = None) -> dict:
    plan = session.plan
    levels = session.levels()
    totals = session.totals()
    detail = session.detail

    by_kind: dict[str, list[int]] = {}
    for b in plan.all_buildings():
        if b.device_ids:
            by_kind.setdefault(b.kind, []).extend(levels.get(d, 0) for d in b.device_ids)
    mean_level = {k: (sum(v) / len(v) if v else 0.0) for k, v in by_kind.items()}

    # How much of each district exists yet. A district starts as a single
    # building and fills its remaining plots as its level climbs — otherwise a
    # brand-new city shows 300 empty lots while its population reads zero.
    budget: dict[str, float] = {}
    for kind, blist in plan.districts.items():
        span = max(0, len(blist) - 1)
        budget[kind] = 1.0 + (mean_level.get(kind, 0.0) / max(1, growth.LEVELS)) * span
    shown: dict[str, int] = {}

    buildings = []
    for b in plan.all_buildings():
        if not b.landmark:
            index = shown.get(b.kind, 0)
            shown[b.kind] = index + 1
            if index >= budget.get(b.kind, 1.0):
                continue
        if b.device_ids:
            lvl = int(round(sum(levels.get(d, 0) for d in b.device_ids) / len(b.device_ids)))
        else:
            lag = mean_level.get(b.kind, 0.0) - 2.5
            lvl = int(lag) if lag > 0 else 0
        # Colour *is* the district: a CPU factory, the CPU meter and the traffic
        # flowing past it all share one hue. Lightness varies per building so the
        # skyline is not a flat wash.
        base = accent(plan.palette, b.kind)
        tint = _hex(_shade(base, 0.86 + 0.30 * ((b.seed % 89) / 89.0)))
        buildings.append({
            "col": tint,
            "gx": b.gx, "gy": b.gy, "foot": max(1, b.foot),
            "kind": b.kind, "shape": b.shape,
            "sub": 1 if b.suburb else 0,
            "site": 1 if lvl <= 0 else 0,
            "lm": getattr(b, "lm_kind", "") or "",
            "seed": b.seed, "lvl": lvl, "h": round(height_px(b, lvl), 1),
            "label": b.label, "size": round(b.height_scale, 2),
        })

    # Roads are laid as the city reaches them. Showing the full grid around six
    # buildings reads as motorways through farmland.
    developed: set[tuple[int, int]] = set()
    for entry in buildings:
        for dx in range(entry["foot"]):
            for dy in range(entry["foot"]):
                developed.add((entry["gx"] + dx, entry["gy"] + dy))
    near: set[tuple[int, int]] = set()
    for (x, y) in developed:
        for dx in range(-2, 3):
            for dy in range(-2, 3):
                near.add((x + dx, y + dy))
    revealed_roads = [r for r in plan.roads if tuple(r) in near]

    breakdown = []
    for kind, blist in plan.districts.items():
        ids = sorted({d for b in blist for d in b.device_ids})
        if not ids:
            continue
        lv = [levels.get(i, 0) for i in ids]
        breakdown.append({
            "kind": kind,
            "label": DISTRICT_LABEL[kind],
            "level": round(sum(lv) / len(lv), 2),   # mean: the district as a whole
            "top": max(lv),                          # the leading device
            "n": len(ids),
            "colour": _hex(accent(plan.palette, kind)),
        })

    usage = getattr(session, "util", {}) or {}
    devs = getattr(getattr(session, "collector", None), "devices", [])

    def mean_of(ids):
        vals = [usage.get(i, 0.0) for i in ids]
        return sum(vals) / len(vals) if vals else 0.0

    meters = []

    def meter(label, sub, ids, colour):
        series = session.spark(ids) if hasattr(session, "spark") else []
        meters.append({
            "label": label, "sub": sub, "colour": colour,
            "value": round(mean_of(ids) * 100),
            "series": [round(v, 3) for v in series],
        })

    cores = [d.id for d in devs if d.kind == "core"]
    if cores:
        meter("CPU", f"{len(cores)} cores", cores, _hex(accent(plan.palette, "core")))
    mems = [d.id for d in devs if d.kind == "memory"]
    if mems:
        meter("Memory", detail.get(mems[0], ""), mems, _hex(accent(plan.palette, "memory")))
    gpus = [d for d in devs if d.kind == "gpu"]
    for i, d in enumerate(gpus):
        meter(f"GPU {i}", (d.label or "")[:26],
              [d.id], _hex(accent(plan.palette, "gpu")))
    for i, d in enumerate([x for x in devs if x.kind == "disk"]):
        meter(f"Disk {i}", (d.label or "")[:26],
              [d.id], _hex(accent(plan.palette, "disk")))
    for d in [x for x in devs if x.kind == "network"]:
        meter("Network", (d.label or "")[:26],
              [d.id], _hex(accent(plan.palette, "network")))

    bars = []
    for kind in DISTRICTS:
        ids = [d for b in plan.districts.get(kind, []) for d in b.device_ids]
        if not ids:
            continue
        done = sum(growth.progress_of(totals.get(i, 0.0)) for i in ids) / len(ids)
        # "done" is how far the district has been built; "live" is what the
        # hardware is doing right now. The old bar only showed the former, which
        # is 0.0 for a new city and reads as a frozen display.
        live = sum(usage.get(i, 0.0) for i in ids) / len(ids)
        bars.append({"label": DISTRICT_LABEL[kind], "done": round(done, 3),
                     "live": round(min(1.0, live), 3),
                     "colour": _hex(accent(plan.palette, kind))})

    levels_total = sum(levels.values())
    # Overall completion: mean of every district's progress toward its final
    # level, so 0% is bare ground and 100% is the fully built city.
    complete = (sum(growth.progress_of(v) for v in totals.values()) / len(totals)
                if totals else 0.0)

    # Live hardware numbers live in the metres column on the right; the panel is
    # city state only, so the same reading is not shown twice.
    panel = [
        ["ZONING", plan.archetype.upper()],
        # Population tracks development, not the number of installed devices:
        # a city of bare construction plots has no residents yet.
        ["POPULATION", f"{sum(levels.values()) * 60417:,}"],
        ["LEVELS", f"{levels_total}"],
    ]

    p = plan.palette
    return {
        "name": city_name(session), "generated_name": plan.name,
        "seed": plan.seed, "grid": plan.grid_n,
        "hw": 34, "hh": 17,
        "accent": {k: _hex(accent(p, k)) for k in ACCENT},
        "ground": _hex(_shade(p.ground, 1.15)),
        "sky": [_hex((38, 20, 62)), _hex((150, 70, 120))],
        "roads": sorted(revealed_roads), "parks": sorted(plan.parks),
        "water": sorted(plan.water), "rail": sorted(plan.rail),
        "sun": _sun_bounds(session),
        "daylight": getattr(getattr(session, "cfg", None), "daylight", "auto"),
        "forest": sorted(getattr(plan, "forest", ())),
        "buildings": buildings, "bars": bars, "panel": panel, "meters": meters,
        "levels": levels_total, "complete": round(complete, 6), "build": BUILD_ID,
        "breakdown": breakdown,
        "now": now if now is not None else time.time(),
    }


def city_name(session) -> str:
    """User-set name if there is one, otherwise the name generated from the seed."""
    plan = getattr(session, "plan", None)
    generated = getattr(plan, "name", "city")
    try:
        custom = session.store.get_meta("city_name")
    except Exception:
        custom = None
    return (custom or "").strip() or generated


def _sun_bounds(session) -> dict:
    """Sunrise/sunset for the renderer, from the configured location if any."""
    from .sundial import day_bounds

    cfg = getattr(session, "cfg", None)
    return day_bounds(getattr(cfg, "lat", None), getattr(cfg, "lon", None))


PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<title>__TITLE__</title>
<style>
  html,body{margin:0;height:100%;background:#07060d;overflow:hidden;
    font-family:Consolas,'Cascadia Mono',monospace;color:#cfe3ff}
  #stage{position:fixed;inset:0}
  canvas{display:block;width:100%;height:100%}
  #panel{position:fixed;left:22px;top:20px;background:rgba(8,10,22,.78);
    border:1.5px solid #54e0ff;border-radius:3px;padding:10px 14px;min-width:232px;
    box-shadow:0 0 22px rgba(84,224,255,.25)}
  #panel h1{margin:0 0 8px;font-size:12px;letter-spacing:3px;color:#9ff3ff;
    font-weight:400;opacity:.9}
  .row{display:flex;justify-content:space-between;font-size:12.5px;line-height:1.55}
  .row span:first-child{color:#7f8fb0}
  .row span:last-child{color:#eaf6ff}
  #bars{position:fixed;left:22px;bottom:18px;display:flex;gap:26px;font-size:11.5px}
  #prog{margin-top:9px;padding-top:8px;border-top:1px solid #1b2334}
  #prog span{font-size:9.5px;letter-spacing:.1em;color:#7d8ba8}
  #prog b{float:right;font-size:11.5px;color:#9fe8ff}
  #prog .tr{margin-top:5px;height:6px;background:#141a28;border-radius:3px;
    overflow:hidden;border:1px solid #1f2a3d}
  #pfill{height:100%;width:0%;border-radius:2px;
    background:linear-gradient(90deg,#3fd0ff,#7cffb2);
    box-shadow:0 0 8px rgba(95,227,255,.6);transition:width .6s ease}
  #lvls{margin-top:8px;border-top:1px solid #1b2334;padding-top:7px;display:grid;gap:3px}
  .lrow{display:flex;align-items:center;gap:7px;font-size:10.5px}
  .lrow .sw{width:7px;height:7px;border-radius:2px;flex:0 0 7px}
  .lrow .nm{color:#93a2bd;flex:1;letter-spacing:.06em}
  .lrow .v{color:#dbe8ff;font-weight:700}
  .lrow .v i{font-style:normal;color:#5f6c85;font-weight:400}
  .mhead{display:flex;justify-content:space-between;align-items:baseline;
    padding:2px 4px 4px;font-size:10px;letter-spacing:.1em;color:#7d8ba8}
  .mhead b{font-size:10px;font-weight:600;color:#9fe8ff;letter-spacing:.04em}
  #meters{position:fixed;right:22px;top:74px;width:236px;display:flex;
    flex-direction:column;gap:6px;z-index:15}
  .mt{display:flex;align-items:center;gap:9px;background:rgba(9,13,24,.82);
    border:1px solid #1c2434;border-radius:4px;padding:6px 8px}
  .mt svg{flex:0 0 62px;height:38px;display:block;background:rgba(4,8,16,.85);
    border:1px solid #172033;border-radius:2px}
  .mt .tx{min-width:0;line-height:1.25}
  .mt b{display:block;font-size:11.5px;color:#dbe8ff;font-weight:600;
    white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .mt i{font-style:normal;font-size:10px;color:#8290a8;display:block;
    white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .mt u{text-decoration:none;font-size:12px;color:#eaf4ff;margin-left:auto;
    font-weight:700}
  #ctl{position:fixed;right:22px;top:20px;display:flex;flex-wrap:wrap;
    justify-content:flex-end;gap:9px;max-width:min(70vw,720px);z-index:20}
  #ctl a{color:#d6f6ff;border:1px solid #3b8fa8;border-radius:4px;
    padding:9px 15px;text-decoration:none;background:rgba(10,16,30,.94);
    font-size:12.5px;font-weight:700;letter-spacing:.09em;
    box-shadow:0 0 14px rgba(84,224,255,.13)}
  #ctl a:hover{background:rgba(84,224,255,.22);border-color:#7ceaff;color:#fff}
  #ctl a.primary{color:#08131c;background:#5fe3ff;border-color:#8cf1ff;
    box-shadow:0 0 18px rgba(95,227,255,.55)}
  #ctl a.danger{color:#ffb3a0;border-color:#8d4437;background:rgba(30,14,12,.94)}
  .bar{width:110px}
  .bar b{font-weight:400;display:block;margin-bottom:4px}
  .track{height:7px;background:#161a29;border-radius:3px;overflow:hidden}
  .fill{height:100%;border-radius:3px}
  #hint{position:fixed;right:20px;bottom:16px;font-size:11px;opacity:.35}
  #brand{position:fixed;right:20px;bottom:34px;font-size:13px;opacity:.4}
</style></head>
<body>
<canvas id="stage"></canvas>
<div id="panel"><h1>__TITLE_UP__</h1><div id="rows"></div>
  <div id="prog"><span>CITY COMPLETE</span><b id="ppct">0%</b>
    <div class="tr"><div id="pfill"></div></div>
  </div>
  <div id="lvls"></div></div>
<div id="meters"></div>
<div id="ctl"><a class="primary" href="/stats">STATS &amp; GRAPHS</a><a href="/about">ABOUT</a><a href="/settings">SETTINGS</a></div>
<div id="hint">scroll to zoom · drag to pan · seed __SEED__</div>
<div id="brand">perfcity</div>
<script>
window.addEventListener('error', e => { window.__e = e.message + ' @' + e.lineno; });
window.__POLL_MS = __POLL__;
window.__BUILD__ = "__BUILD_TOKEN__";
__BOOT__
const S = Object.assign({}, window.__CITY_STATE__ || {});
const cv = document.getElementById('stage'), ctx = cv.getContext('2d');
const glowCv = document.createElement('canvas'), gctx = glowCv.getContext('2d');

// Street lights are drawn straight onto the main canvas, not into the glow
// buffer. The buffer is composited last, so a headlight behind a building used
// to shine through its roof.
function makeGlow(r, g, b){
  const c = document.createElement('canvas'); c.width = c.height = 32;
  const x = c.getContext('2d');
  const gr = x.createRadialGradient(16, 16, 0, 16, 16, 16);
  gr.addColorStop(0,   `rgba(${r},${g},${b},.90)`);
  gr.addColorStop(.40, `rgba(${r},${g},${b},.28)`);
  gr.addColorStop(1,   `rgba(${r},${g},${b},0)`);
  x.fillStyle = gr; x.fillRect(0, 0, 32, 32);
  return c;
}
const GLOW_WARM  = makeGlow(255, 230, 170),
      GLOW_GREEN = makeGlow(120, 255, 160),
      GLOW_RED   = makeGlow(255, 110, 100);
function glowAt(sprite, x, y, r){
  ctx.save(); ctx.globalCompositeOperation = 'lighter';
  ctx.drawImage(sprite, x - r, y - r, r * 2, r * 2);
  ctx.restore();
}
let cam = {x:0, y:0, z:1}, W=0, H=0;

function fit(){
  W = innerWidth; H = innerHeight;
  const dpr = Math.min(2, devicePixelRatio || 1);
  for (const c of [cv, glowCv]) { c.width = W*dpr; c.height = H*dpr; }
  // The glow buffer renders at half resolution and is drawn back scaled up — the
  // interpolation IS the blur, and it costs nothing per frame.
  glowCv.width = Math.max(1, Math.round(W*dpr*0.5));
  glowCv.height = Math.max(1, Math.round(H*dpr*0.5));
  cv.style.width = W+'px'; cv.style.height = H+'px';
  ctx.setTransform(dpr,0,0,dpr,0,0);
  gctx.setTransform(dpr*0.5,0,0,dpr*0.5,0,0);
  // Frame the built-up area, not the whole plane. A six-building town on a
  // 33-tile map would otherwise occupy a few percent of the screen and read as
  // empty space; the city fills the frame and grows into it as levels rise.
  let n = S.grid || 17;
  if ((S.buildings || []).length) {
    const xs = S.buildings.map(b => b.gx), ys = S.buildings.map(b => b.gy);
    const span = Math.max(Math.max(...xs) - Math.min(...xs),
                          Math.max(...ys) - Math.min(...ys));
    n = Math.max(10, span + 7);
  }
  // Bounds must include the skyline, not just the ground plane: centring on the
  // plane alone guillotines the tallest towers at the top edge.
  // Show the ground as well as the skyline: roads, parks and river are what make
  // it read as a city. Cropping until the edges vanish trades all of that away.
  // The plane is deliberately bigger than the viewport: its edges fall outside
  // the frame, so the city reads as part of a larger world instead of a diorama.
  // Fit on the axis that needs MORE zoom, not less. Fitting the width alone
  // leaves two large empty triangles above and below the diamond, which reads as
  // a small city marooned in space. Slight over-zoom pushes the plane's corners
  // outside the frame so the city continues past the edge.
  const z_w = W / ((n-1) * 2 * S.hw);
  const z_h = H / ((n-1) * 2 * S.hh);
  // Zoom so the plane is ~1.55x the viewport in both axes: every pixel is then
  // city, and the map's edges never enter the frame.
  cam.z = Math.max(0.45, Math.min(3.4, Math.max(1.55 * z_w, 1.42 * z_h)));

  // Centre on the built-up area, not the plane's middle: zooming without
  // recentring leaves the camera staring at empty forest.
  const pts = S.buildings || [];
  let mx = (S.grid - 1) / 2, my = (S.grid - 1) / 2;
  if (pts.length) {
    mx = pts.reduce((a, b) => a + b.gx, 0) / pts.length;
    my = pts.reduce((a, b) => a + b.gy, 0) / pts.length;
  }
  const [wx0, wy0] = proj(mx, my);
  cam.x = wx0;
  cam.y = wy0 - 4;          // a little headroom for towers
}
addEventListener('resize', fit);

let drag=null;
cv.addEventListener('mousedown', e => drag={x:e.clientX,y:e.clientY,cx:cam.x,cy:cam.y});
addEventListener('mouseup', () => drag=null);
addEventListener('mousemove', e => { if(!drag) return;
  cam.x = drag.cx - (e.clientX-drag.x)/cam.z; cam.y = drag.cy - (e.clientY-drag.y)/cam.z; });
cv.addEventListener('wheel', e => { e.preventDefault();
  cam.z = Math.max(0.3, Math.min(4, cam.z*Math.exp(-e.deltaY*0.0012))); }, {passive:false});

const px = (wx,wy) => [ (wx-cam.x)*cam.z + W/2, (wy-cam.y)*cam.z + H/2 ];
const proj = (gx,gy) => [ (gx-gy)*S.hw, (gx+gy)*S.hh ];
const fog = t => 1 - 0.42*Math.pow(1-t, 1.6);
const mixc = (c,f) => c.map(v => Math.max(0, Math.min(255, Math.round(v*f))));
const rgb = c => `rgb(${c[0]},${c[1]},${c[2]})`;
const hx = h => { h=h.replace('#',''); return [parseInt(h.slice(0,2),16),parseInt(h.slice(2,4),16),parseInt(h.slice(4,6),16)]; };

function diamond(wx,wy,hw,hh){
  const a=px(wx,wy-hh), b=px(wx+hw,wy), c=px(wx,wy+hh), d=px(wx-hw,wy);
  ctx.beginPath(); ctx.moveTo(...a); ctx.lineTo(...b); ctx.lineTo(...c); ctx.lineTo(...d); ctx.closePath();
}
function drawSky(){
  const g = ctx.createLinearGradient(0,0,0,H);
  g.addColorStop(0,S.sky[0]); g.addColorStop(.55,S.sky[1]); g.addColorStop(1,'#0a0713');
  ctx.fillStyle=g; ctx.fillRect(0,0,W,H);
  let s=12345; const rnd=()=>(s=(s*1664525+1013904223)>>>0)/4294967296;
  ctx.fillStyle='#dfe6ff';
  for(let i=0;i<170;i++){ ctx.globalAlpha=.1+rnd()*.5; ctx.fillRect(rnd()*W, rnd()*H*.55, 1.3,1.3); }
  ctx.globalAlpha=1;
  ctx.fillStyle='#e8e4ff'; ctx.beginPath(); ctx.arc(W-110,84,20,0,6.3); ctx.fill();
  ctx.fillStyle=S.sky[1]; ctx.beginPath(); ctx.arc(W-101,77,17,0,6.3); ctx.fill();
}
function drawGround(){
  // Draw ground beyond the city's own grid. A diamond plane with visible edges
  // reads as a diorama; the reference is a city inside a world that continues
  // past the frame, so the outermost rings are plain terrain.
  const n=S.grid, hw=S.hw, hh=S.hh, PAD=9, kind=new Map();
  S.water.forEach(([g,q])=>kind.set(g+','+q,'w'));
  S.parks.forEach(([g,q])=>kind.set(g+','+q,'p'));
  S.roads.forEach(([g,q])=>kind.set(g+','+q,'r'));
  S.rail.forEach(([g,q])=>kind.set(g+','+q,'t'));
  (S.forest||[]).forEach(([g,q])=>{ if(!kind.get(g+','+q)) kind.set(g+','+q,'f'); });
  const base0 = hx(S.ground);
  // Cull to the viewport. The plane is ~2,600 tiles but at city zoom only a few
  // hundred are on screen; drawing the rest was most of the frame cost.
  const spanX = (hw + S.hw) * cam.z * 1.6, spanY = (hh + S.hh) * cam.z * 1.6;
  for(let q=-PAD;q<n+PAD;q++) for(let g=-PAD;g<n+PAD;g++){
    const [wx,wy]=proj(g,q);
    const sx=(wx-cam.x)*cam.z + W/2, sy=(wy-cam.y)*cam.z + H/2;
    if(sx < -spanX || sx > W + spanX || sy < -spanY || sy > H + spanY) continue;
    const t=Math.max(0, Math.min(1, (g+q)/(2*(n-1))));
    const k=kind.get(g+','+q);
    let base=base0;
    if(k==='w') base=[18,48,78]; if(k==='p') base=[28,72,44];
    if(k==='r') base=[46,78,50];   // verge either side of the carriageway
    if(k==='t') base=[58,52,46];
    if(k==='f') base=[26,58,36];
    if(!k){
      // open terrain: grass with the odd darker patch, so roads read against it
      base = ((g*5+q*7) % 11 === 0) ? [44,74,48] : [52,84,54];
    }
    diamond(wx,wy,hw,hh); ctx.fillStyle=rgb(mixc(base,fog(t))); ctx.fill();
    // 'r' tiles only get their verge here; the carriageway is drawn once
    // per road RUN in drawRoads(), so there are no per-tile edges to seam.
    if(k==='p'){
      // a few canopies per park tile, not one lonely dot
      for(let n=0;n<3;n++){
        const a=px(wx-8+n*8, wy-3+(n%2)*5);
        const r=Math.max(2.5,cam.z*5.5);
        ctx.fillStyle='#25502c';
        ctx.beginPath(); ctx.arc(a[0],a[1]+r*0.3,r,0,6.3); ctx.fill();
        ctx.fillStyle='#3c7a44';
        ctx.beginPath(); ctx.arc(a[0]-r*0.25,a[1]-r*0.1,r*0.68,0,6.3); ctx.fill();
      }
    }
  }
}
function drawRoads(){
  if(!S.roads || !S.roads.length) return;
  const rows = new Map(), cols = new Map();
  for(const [g,q] of S.roads){
    if(!rows.has(g)) rows.set(g, []);
    rows.get(g).push(q);
    if(!cols.has(q)) cols.set(q, []);
    cols.get(q).push(g);
  }
  const runs = [];
  const collect = (map, isRow) => {
    for(const [fixed, list] of map){
      list.sort((a, b) => a - b);
      let from = list[0], prev = list[0];
      for(let i = 1; i <= list.length; i++){
        const v = list[i];
        if(v === prev + 1){ prev = v; continue; }
        // A gap of exactly one tile is a road that has not been unlocked yet,
        // not the end of the street: bridging it stops a road breaking in two
        // with a grass wedge between the halves.
        if(v === prev + 2){ prev = v; continue; }
        if(prev > from) runs.push({fixed, from, to: prev, isRow});
        from = v; prev = v;
      }
    }
  };
  collect(rows, true); collect(cols, false);

  // one run per street, in screen space, ending half a tile past the last tile
  const half = Math.max(2, S.hh * cam.z * 0.58);
  const ext  = S.hw * cam.z * 0.5;
  const segs = [];
  for(const r of runs){
    const A = r.isRow ? proj(r.fixed, r.from) : proj(r.from, r.fixed);
    const B = r.isRow ? proj(r.fixed, r.to)   : proj(r.to,   r.fixed);
    const [ax, ay] = px(A[0], A[1]), [bx, by] = px(B[0], B[1]);
    let dx = bx - ax, dy = by - ay;
    const len = Math.hypot(dx, dy) || 1;
    const ux = dx / len, uy = dy / len;      // along the street
    const nx = -uy, ny = ux;                 // across it
    segs.push({
      a: [ax - ux*ext, ay - uy*ext], b: [bx + ux*ext, by + uy*ext],
      n: [nx, ny],
      p1: [ax - ux*ext + nx*half, ay - uy*ext + ny*half],
      p2: [ax - ux*ext - nx*half, ay - uy*ext - ny*half],
      p3: [bx + ux*ext - nx*half, by + uy*ext - ny*half],
      p4: [bx + ux*ext + nx*half, by + uy*ext + ny*half],
    });
  }

  // Kerbs first, then asphalt over them: a kerb can never cross an intersection
  // because the crossing street's surface is painted on top of it.
  ctx.strokeStyle = 'rgba(198,204,216,.42)';
  ctx.lineWidth = Math.max(.6, cam.z * .8);
  for(const g of segs){
    ctx.beginPath();
    ctx.moveTo(...g.p1); ctx.lineTo(...g.p4);
    ctx.moveTo(...g.p2); ctx.lineTo(...g.p3);
    ctx.stroke();
  }
  ctx.fillStyle = '#70707a';
  for(const g of segs){
    poly([g.p1, g.p2, g.p3, g.p4]); ctx.fill();
  }
  // Ends: a cul-de-sac is closed with a kerb across it. Without this a street
  // that stops simply looks cut off.
  ctx.strokeStyle = 'rgba(198,204,216,.42)';
  ctx.lineWidth = Math.max(.6, cam.z * .8);
  for(const g of segs){
    ctx.beginPath();
    ctx.moveTo(...g.p1); ctx.lineTo(...g.p2);
    ctx.moveTo(...g.p3); ctx.lineTo(...g.p4);
    ctx.stroke();
  }
  const junctions = [];
  for(const [g, q] of S.roads){
    const r = rows.get(g) || [], c = cols.get(q) || [];
    if(r.length > 1 && c.length > 1) junctions.push([g, q]);
  }
  const n1 = Math.hypot(S.hw, S.hh) || 1;
  const d1 = [S.hw/n1, S.hh/n1], d2 = [-S.hw/n1, S.hh/n1];   // along each street
  const p1 = [-d1[1], d1[0]], p2 = [-d2[1], d2[0]];           // across each street
  const band = (cx, cy, d, n, L) => [
    [cx + n[0]*half + d[0]*L, cy + n[1]*half + d[1]*L],
    [cx + n[0]*half - d[0]*L, cy + n[1]*half - d[1]*L],
    [cx - n[0]*half - d[0]*L, cy - n[1]*half - d[1]*L],
    [cx - n[0]*half + d[0]*L, cy - n[1]*half + d[1]*L],
  ];
  const bandLen = half * 3;
  // Clip to one carriageway and paint the other: only the true overlap of the
  // two roads is paved, so nothing spills onto the straight sections.
  for(const [g, q] of junctions){
    const [cx, cy] = px(...proj(g, q));
    ctx.save();
    poly(band(cx, cy, d1, p1, bandLen)); ctx.clip();
    poly(band(cx, cy, d2, p2, bandLen)); ctx.clip();
    poly(band(cx, cy, d1, p1, bandLen));
    ctx.fillStyle = '#70707a'; ctx.fill();
    ctx.restore();
  }

  // Centre line runs the full length of every street, both ways, so a junction
  // carries lines in both directions where they cross.
  ctx.save();
  ctx.setLineDash([Math.max(3, cam.z*7), Math.max(4, cam.z*9)]);
  ctx.strokeStyle = 'rgba(246,236,180,.85)';
  ctx.lineWidth = Math.max(.6, cam.z*.9);
  for(const g of segs){
    ctx.beginPath();
    ctx.moveTo(...g.a); ctx.lineTo(...g.b);
    ctx.stroke();
  }
  ctx.restore();
}

function poly(pts){ ctx.beginPath(); ctx.moveTo(...pts[0]); for(let i=1;i<pts.length;i++) ctx.lineTo(...pts[i]); ctx.closePath(); }

function gradPoly(pts, cTop, cBot){
  const ys = pts.map(p => p[1]);
  const g = ctx.createLinearGradient(0, Math.min(...ys), 0, Math.max(...ys));
  g.addColorStop(0, rgb(cTop)); g.addColorStop(1, rgb(cBot));
  poly(pts); ctx.fillStyle = g; ctx.fill();
}

function facePoint(cx,cy,w,hh,u,v,side){
  // map (u along the face, v up the face) onto the sheared iso face
  // Left face runs W(cx-w, cy) -> S(cx, cy+hh); right face runs S -> E(cx+w, cy).
  // Starting the left face at cy-hh displaced every left-face window upward by
  // hh, which is why they floated outside the building.
  return side > 0
    ? [cx + u*w, cy + hh - u*hh - v]           // right face: S -> E
    : [cx - w + u*w, cy + u*hh - v];           // left face: W -> S
}

function facade(cx,cy,w,hh,H,colour,seed,level,t){
  let sd = seed>>>0; const rnd=()=>(sd=(sd*1664525+1013904223)>>>0)/4294967296;
  // The window grid must live INSIDE the mass. With (H-12) the top row went
  // negative on short podiums and its windows were painted above the roof — the
  // floating "string of lights" across the seam.
  const span   = Math.max(1, H - 10);
  const floors = Math.min(14, Math.max(2, Math.round(H/15)));
  const cols   = Math.max(2, Math.round(w/9));
  const rowH   = span / floors;
  // Windows come on at night: the lit fraction climbs as the sky darkens.
  const lit    = Math.min(0.95, (0.22 + 0.40*(level/12)) * (1 + 0.85*NIGHT));
  const warm=[255,214,138], cool=[150,215,255], pink=[255,170,220];
  for(let side of [-1,1]){
    if(H < 12) break;                       // too short for a window grid
    for(let f=0; f<floors; f++){
      const v0 = 5 + f*rowH;
      const v1 = Math.min(H - 2, v0 + rowH*0.52);
      for(let c=0; c<cols; c++){
        const u0 = (c+0.22)/cols, u1 = (c+0.78)/cols;
        const p = [facePoint(cx,cy,w,hh,u0,v0,side), facePoint(cx,cy,w,hh,u1,v0,side),
                   facePoint(cx,cy,w,hh,u1,v1,side), facePoint(cx,cy,w,hh,u0,v1,side)];
        const on = rnd() < lit;
        if(on){
          const col = rnd()<.72 ? warm : (rnd()<.55 ? cool : pink);
          ctx.fillStyle = rgb(col);
          poly([px(...p[0]),px(...p[1]),px(...p[2]),px(...p[3])]); ctx.fill();
          gctx.fillStyle = rgb(col);
          gctx.globalAlpha = 0.22 + 0.30*Math.abs(Math.sin(t*.002+f+c));
          poly([px(...p[0]),px(...p[1]),px(...p[2]),px(...p[3])]); gctx.fill();
          gctx.globalAlpha = 1;
        } else {
          ctx.fillStyle = rgb(mixc(colour, 0.34));
          poly([px(...p[0]),px(...p[1]),px(...p[2]),px(...p[3])]); ctx.fill();
        }
      }
      // floor band, one line per face: joining the two faces in a single path
      // dragged a diagonal scratch right across the facade.
      ctx.strokeStyle = rgb(mixc(colour, 0.52)); ctx.lineWidth = Math.max(.5, cam.z*.7);
      for(const side of [-1, 1]){
        ctx.beginPath();
        ctx.moveTo(...px(...facePoint(cx,cy,w,hh,0,v0-3,side)));
        ctx.lineTo(...px(...facePoint(cx,cy,w,hh,1,v0-3,side)));
        ctx.stroke();
      }
    }
  }
}

function box(cx,cy,w,hh,H,colour,level,seed,t,noWin){
  const f = fog(0.85);
  const W_=[cx-w,cy], S_=[cx,cy+hh], E_=[cx+w,cy], N_=[cx,cy-hh];
  const W2=[cx-w,cy-H], S2=[cx,cy+hh-H], E2=[cx+w,cy-H], N2=[cx,cy-hh-H];
  gradPoly([px(...W_),px(...S_),px(...S2),px(...W2)], mixc(colour,1.02*f), mixc(colour,0.50*f));
  gradPoly([px(...S_),px(...E_),px(...E2),px(...S2)], mixc(colour,0.66*f), mixc(colour,0.30*f));
  gradPoly([px(...N2),px(...E2),px(...S2),px(...W2)], mixc(colour,1.34*f), mixc(colour,1.04*f));
  if(!noWin) facade(cx,cy,w,hh,H,colour,seed,level,t);
  ctx.strokeStyle=rgb(mixc(colour,0.26)); ctx.lineWidth=Math.max(0.8,cam.z*1.15);
  poly([px(...N2),px(...E2),px(...E_),px(...S_),px(...S2),px(...W2)]); ctx.stroke();
  // cornice: a bright lip at the roofline, which stops the top edge looking cut
  ctx.strokeStyle=rgb(mixc(colour,1.10*f)); ctx.lineWidth=Math.max(.7,cam.z*0.9);
  poly([px(...N2),px(...E2),px(...S2),px(...W2)]); ctx.stroke();
  return { rx: cx, ry: cy-hh-H, w, hh, H };
}

// Massing: a building is a stack of masses, never one prism.
function massing(shape, w, bh, H){
  switch(shape){
    case 'setback': return [
      {w:1.24, h:0.42, t:-0.14, o:0}, {w:0.96, h:0.34, t:0.00, o:0}, {w:0.66, h:0.24, t:0.10, o:0}];
    case 'pyramid': return [
      {w:1.30, h:0.30, t:-0.16, o:0}, {w:1.02, h:0.26, t:-0.06, o:0},
      {w:0.76, h:0.24, t:0.06, o:0}, {w:0.48, h:0.20, t:0.14, o:0}];
    case 'tower': return [
      {w:1.18, h:0.22, t:-0.12, o:0}, {w:1.00, h:0.60, t:0.00, o:0}, {w:0.80, h:0.18, t:0.08, o:0}];
    case 'arcology': return [
      {w:1.30, h:0.26, t:-0.10, o:0}, {w:1.05, h:0.44, t:0.00, o:0}, {w:0.74, h:0.30, t:0.10, o:0}];
    case 'house': return [
      {w:1.06, h:0.58, t:-0.08, o:0}, {w:0.92, h:0.42, t:0.02, o:0}];
    case 'shop': return [
      {w:1.14, h:0.52, t:-0.10, o:0}, {w:1.00, h:0.48, t:0.00, o:0}];
    case 'shed': return [
      {w:1.18, h:1.00, t:0.00, o:0}];
    case 'gable': return [
      {w:1.10, h:0.30, t:-0.08, o:0}, {w:0.92, h:0.70, t:0.00, o:0}];
    case 'sawtooth': return [
      {w:1.20, h:0.28, t:-0.10, o:0}, {w:1.00, h:0.72, t:0.00, o:0}];
    case 'warehouse': return [
      {w:1.22, h:0.34, t:-0.12, o:0}, {w:1.00, h:0.66, t:0.00, o:0}];
    case 'stockyard': return [
      {w:1.26, h:0.45, t:-0.14, o:0}, {w:0.88, h:0.55, t:0.04, o:0}];
    default: return [
      {w:1.14, h:0.24, t:-0.10, o:0}, {w:1.00, h:0.58, t:0.00, o:0}, {w:0.84, h:0.18, t:0.06, o:0}];
  }
}

function drawLandmark(kind, cx, cy, w, hh, colour, t){
  // Monuments keep a minimum on-screen size: at full-city zoom a 58 m tower
  // scales to a few pixels and collapses into a line.
  const s = Math.max(cam.z * 1.3, 2.4), [x, y] = px(cx, cy);
  const body = rgb(mixc(colour, 0.92)), dark = rgb(mixc(colour, 0.42));
  const lite = rgb(mixc(colour, 1.35)), pale = rgb(mixc(colour, 1.7));
  const H = (m) => m * s;                      // metres -> pixels

  if (kind === 'eiffel' || kind === 'tokyo_tower') {
    const red = kind === 'tokyo_tower';
    const col = red ? '#d8452f' : rgb(mixc(colour, 0.95));
    const top = y - H(58), base = w * 1.15, midW = base * 0.34, topW = base * 0.12;
    ctx.strokeStyle = col; ctx.lineWidth = Math.max(1.1, s * 1.9);
    // four legs curving in, drawn as two outer curves plus cross-bracing
    ctx.beginPath(); ctx.moveTo(x - base, y); ctx.quadraticCurveTo(x - base * 0.42, y - (y - top) * 0.55, x - topW, top); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(x + base, y); ctx.quadraticCurveTo(x + base * 0.42, y - (y - top) * 0.55, x + topW, top); ctx.stroke();
    for (let i = 1; i < 5; i++) {
      const f = i / 5, yy = y - (y - top) * f;
      const ww = base + (topW - base) * Math.pow(f, 1.7);
      ctx.beginPath(); ctx.moveTo(x - ww, yy); ctx.lineTo(x + ww, yy - hh * 0.2); ctx.stroke();
    }
    // two decks
    ctx.fillStyle = col;
    ctx.fillRect(x - midW * 1.5, y - (y - top) * 0.42, midW * 3, Math.max(1, s));
    ctx.fillRect(x - topW * 2.6, y - (y - top) * 0.78, topW * 5.2, Math.max(1, s));
    // antenna
    ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, top - H(9)); ctx.stroke();
    const bl = (Math.sin(t * 0.004) + 1) / 2;
    gctx.fillStyle = `rgba(255,80,80,${0.35 + 0.55 * bl})`;
    gctx.beginPath(); gctx.arc(x, top - H(9), Math.max(2, s * 5), 0, 6.3); gctx.fill();
    return;
  }

  if (kind === 'opera') {
    // shells: three overlapping sails, tallest at the left
    for (let i = 0; i < 3; i++) {
      const sw = w * (1.02 - i * 0.22), hgt = H(15 - i * 3.4);
      const ox = x - w * 0.42 + i * w * 0.5;
      ctx.fillStyle = i === 1 ? pale : rgb(mixc(colour, 1.42));
      ctx.beginPath();
      ctx.moveTo(ox - sw, y);
      ctx.quadraticCurveTo(ox - sw * 0.2, y - hgt * 1.5, ox + sw, y - hgt * 0.35);
      ctx.quadraticCurveTo(ox + sw * 0.1, y - hgt * 0.5, ox - sw * 0.15, y);
      ctx.closePath(); ctx.fill();
      ctx.strokeStyle = dark; ctx.lineWidth = Math.max(0.6, s * 0.7); ctx.stroke();
    }
    // podium
    ctx.fillStyle = rgb(mixc(colour, 0.7));
    ctx.fillRect(x - w * 1.05, y - H(2.4), w * 2.1, H(2.4));
    return;
  }

  if (kind === 'bridge') {
    // steel arch spanning the lot, deck underneath
    const span = w * 1.9, rise = H(26);
    ctx.strokeStyle = '#9aa6b4'; ctx.lineWidth = Math.max(1.4, s * 2.4);
    ctx.beginPath(); ctx.moveTo(x - span, y - H(4));
    ctx.quadraticCurveTo(x, y - H(4) - rise * 1.3, x + span, y - H(4)); ctx.stroke();
    ctx.fillStyle = '#7d8896';
    ctx.fillRect(x - span, y - H(5.6), span * 2, H(2.0));
    ctx.strokeStyle = '#7d8896'; ctx.lineWidth = Math.max(0.7, s);
    for (let i = -5; i <= 5; i++) {
      const f = i / 5, px2 = x + f * span * 0.94;
      const arch = y - H(4) - rise * 1.3 * (1 - f * f);
      ctx.beginPath(); ctx.moveTo(px2, arch); ctx.lineTo(px2, y - H(5.6)); ctx.stroke();
    }
    // pylons
    ctx.fillStyle = '#8d97a4';
    for (const dx of [-span * 0.62, span * 0.62]) ctx.fillRect(x + dx - s * 2, y - H(30), s * 4, H(30));
    return;
  }

  if (kind === 'liberty') {
    ctx.fillStyle = rgb(mixc(colour, 0.75));
    ctx.fillRect(x - w * 0.5, y - H(13), w, H(13));          // pedestal
    ctx.fillStyle = '#8fbf8a';                                // verdigris
    ctx.fillRect(x - w * 0.2, y - H(24), w * 0.4, H(11));     // figure
    ctx.beginPath(); ctx.arc(x, y - H(25.5), w * 0.19, 0, 6.3); ctx.fill();   // head
    ctx.strokeStyle = '#8fbf8a'; ctx.lineWidth = Math.max(1, s * 1.2);
    ctx.beginPath(); ctx.moveTo(x + w * 0.16, y - H(23)); ctx.lineTo(x + w * 0.3, y - H(31)); ctx.stroke();  // arm
    ctx.fillStyle = '#ffd489';
    ctx.beginPath(); ctx.arc(x + w * 0.3, y - H(32), Math.max(1.6, s * 2.6), 0, 6.3); ctx.fill();           // torch
    gctx.fillStyle = 'rgba(255,212,137,.5)';
    gctx.beginPath(); gctx.arc(x + w * 0.3, y - H(32), Math.max(3, s * 7), 0, 6.3); gctx.fill();
    return;
  }

  if (kind === 'empire') {
    const tiers = [[1.0, 0.42], [0.72, 0.26], [0.5, 0.2], [0.34, 0.12]];
    let yy = y, acc = 0;
    const total = H(62);
    for (const [tw, th] of tiers) {
      const hgt = total * th;
      ctx.fillStyle = rgb(mixc(colour, 1.0 - acc * 0.12));
      ctx.fillRect(x - w * tw, yy - hgt, w * tw * 2, hgt);
      ctx.fillStyle = rgb(mixc(colour, 1.2));
      ctx.fillRect(x - w * tw, yy - hgt, w * tw * 2, Math.max(0.8, s));
      yy -= hgt; acc++;
    }
    ctx.strokeStyle = pale; ctx.lineWidth = Math.max(1.2, s * 1.6);
    ctx.beginPath(); ctx.moveTo(x, yy); ctx.lineTo(x, yy - H(11)); ctx.stroke();
    return;
  }

  if (kind === 'big_ben') {
    ctx.fillStyle = rgb(mixc(colour, 0.88));
    ctx.fillRect(x - w * 0.42, y - H(34), w * 0.84, H(34));
    ctx.fillStyle = '#f4efd8';
    ctx.beginPath(); ctx.arc(x, y - H(37), w * 0.33, 0, 6.3); ctx.fill();
    ctx.strokeStyle = '#3a3f52'; ctx.lineWidth = Math.max(0.7, s);
    ctx.beginPath(); ctx.moveTo(x, y - H(37)); ctx.lineTo(x, y - H(39)); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(x, y - H(37)); ctx.lineTo(x + w * 0.16, y - H(36)); ctx.stroke();
    ctx.fillStyle = rgb(mixc(colour, 0.6));
    ctx.beginPath(); ctx.moveTo(x - w * 0.42, y - H(40)); ctx.lineTo(x, y - H(50));
    ctx.lineTo(x + w * 0.42, y - H(40)); ctx.closePath(); ctx.fill();
    ctx.strokeStyle = pale; ctx.lineWidth = Math.max(1, s * 1.2);
    ctx.beginPath(); ctx.moveTo(x, y - H(50)); ctx.lineTo(x, y - H(56)); ctx.stroke();
    return;
  }

  if (kind === 'pisa') {
    const lean = w * 0.42;
    for (let i = 0; i < 7; i++) {
      const f = i / 7, yy = y - H(6 + i * 5.2);
      ctx.fillStyle = i % 2 ? rgb(mixc(colour, 1.3)) : rgb(mixc(colour, 0.95));
      const ox = x + lean * f;
      ctx.fillRect(ox - w * 0.35, yy - H(5), w * 0.7, H(5));
    }
    return;
  }

  if (kind === 'pyramid') {
    ctx.fillStyle = rgb(mixc(colour, 1.05));
    ctx.beginPath(); ctx.moveTo(x - w * 1.5, y);
    ctx.lineTo(x, y - H(34)); ctx.lineTo(x + w * 1.5, y); ctx.closePath(); ctx.fill();
    ctx.fillStyle = 'rgba(0,0,0,.18)';
    ctx.beginPath(); ctx.moveTo(x, y - H(34)); ctx.lineTo(x + w * 1.5, y);
    ctx.lineTo(x, y + hh * 0.4); ctx.closePath(); ctx.fill();
    return;
  }

  if (kind === 'colosseum') {
    ctx.fillStyle = rgb(mixc(colour, 0.9));
    ctx.beginPath(); ctx.ellipse(x, y - H(12), w * 1.5, H(12) * 0.55, 0, Math.PI, 0); ctx.fill();
    ctx.fillRect(x - w * 1.5, y - H(12), w * 3, H(12));
    ctx.fillStyle = 'rgba(20,18,16,.55)';
    for (let i = -4; i <= 4; i++) {
      ctx.beginPath();
      ctx.arc(x + i * w * 0.33, y - H(6), Math.max(1, w * 0.11), Math.PI, 0);
      ctx.fill();
    }
    return;
  }

  if (kind === 'arcology') {
    ctx.fillStyle = rgb(mixc(colour, 1.0));
    ctx.fillRect(x - w * 0.9, y - H(30), w * 1.8, H(30));
    ctx.fillStyle = rgb(mixc(colour, 1.3));
    ctx.beginPath(); ctx.ellipse(x, y - H(30), w * 0.9, H(12), 0, Math.PI, 0); ctx.fill();
    gctx.fillStyle = 'rgba(140,220,255,.25)';
    gctx.beginPath(); gctx.ellipse(x, y - H(30), w * 1.1, H(14), 0, Math.PI, 0); gctx.fill();
    return;
  }

  // marina / default: piers with moored boats
  ctx.fillStyle = '#6f6046';
  for (let i = -1; i <= 1; i++) ctx.fillRect(x + i * w * 0.7 - w * 0.08, y - H(1.6), w * 0.16, H(9));
  ctx.fillStyle = pale;
  for (let i = -2; i <= 2; i++) {
    ctx.beginPath();
    ctx.moveTo(x + i * w * 0.45, y - H(2));
    ctx.lineTo(x + i * w * 0.45 + w * 0.2, y - H(4.4));
    ctx.lineTo(x + i * w * 0.45 + w * 0.2, y - H(1.4));
    ctx.closePath(); ctx.fill();
  }
}

function drawBuilding(b,t){
  const f = b.foot || 1;
  const [cx0, cy0] = proj(b.gx, b.gy), hw=S.hw, hh=S.hh;
  const cx = cx0, cy = cy0 + (f-1)*hh;
  const w  = b.sub ? hw*.44 : hw*.80*f;
  const bh = b.sub ? hh*.44 : hh*.80*f;
  const colour = hx(b.col || S.accent[b.kind] || '#888888');
  const H = b.h, level = b.lvl, seed = b.seed, st = b.shape || 'tower';

  if(b.lm){
    // Monuments are drawn at 1.7x a lot so they read as landmarks rather than
    // as another office block.
    drawLandmark(b.lm, cx, cy, w * 1.7, bh * 1.7, colour, t);
    return;
  }
  if(b.site){
    // undeveloped plot: graded ground, a crane, and the outline of a footing
    diamond(cx, cy+bh*0.1, w*1.1, bh*0.9); ctx.fillStyle='rgba(150,132,96,.55)'; ctx.fill();
    // A graded pad alone reads as paving; every lot gets a low stub so an
    // undeveloped city still looks like a city being built. No dark inner
    // diamond: at close zoom it made the lot look like an empty pit.
    // Height scales with the lot: a 3x3 plot with a 1x1 stub is a flat slab.
    // An undeveloped lot is a foundation, not a building: keep it one lot's size
    // whatever the plot measures, or a 3x3 site reads as a shipping container.
    const sw = S.hw*0.72, sb = S.hh*0.72;
    box(cx, cy, sw, sb, 10 + (b.seed % 7), mixc(colour, 0.6), level, seed, t, true);
    // No mast or flag: one per plot turned the city into a field of markers on
    // sticks. The low stub alone reads as "not built yet".
    return;
  }
  ctx.fillStyle='rgba(0,0,0,.34)';
  diamond(cx, cy+bh*0.35, w*1.2, bh*0.95); ctx.fill();

  const parts = (st==='twin')
    ? [{w:0.44,h:1.0,t:0,o:-0.5},{w:0.40,h:0.92,t:0.06,o:0.52}]
    : massing(st, w, bh, H);

  let top = null, yOff = 0;
  for(const p of parts){
    const pw = w*p.w, pbh = bh*p.w, ph = Math.max(6, H*p.h);
    const pcx = cx + (p.o||0)*w, pcy = cy - yOff;
    top = box(pcx, pcy, pw, pbh, ph, mixc(colour, 1+p.t), level, seed+yOff, t);
    yOff += ph;
  }
  // roof detail sits on the topmost mass
  if(top){
    const st2 = (st==='twin') ? 'antenna' : st;
    roofDetail(st2, top, colour, t, level);
  }
  if(st==='twin'){
    const a=px(cx-w*0.06, cy-H*0.62), c2=px(cx+w*0.06, cy-H*0.62);
    ctx.strokeStyle=rgb(mixc(colour,0.8)); ctx.lineWidth=Math.max(1.2,cam.z*2);
    ctx.beginPath(); ctx.moveTo(...a); ctx.lineTo(...c2); ctx.stroke();
  }
}

function roofDetail(kind, r, colour, t, level){
  // Roof decoration is disabled: every variant read as a small rectangle or
  // mast floating above the apex at normal zoom, which looks like a glitch
  // rather than plant on a surface. Flat roofs, cleanly outlined.
  return;
}

function junctionAt(v){ return Math.round(v/5)*5; }
function axisGreen(t, axis){
  const c = ((t*0.00018) % 1 + 1) % 1;          // 5.5s cycle
  return axis === 'x' ? (c < 0.45) : (c >= 0.5 && c < 0.95);
}

function drawSignals(t){
  const n = S.grid;
  // Only signal junctions where a road has actually been built: otherwise the
  // unbuilt map is covered in floating red lights.
  const built = roadSet();
  for(let gy=0; gy<=n; gy+=5) for(let gx=0; gx<=n; gx+=5){
    if(!(gy%5===0 && gx%5===0)) continue;
    if(!built.has(gx+','+gy)) continue;
    const [wx,wy] = proj(gx,gy);
    const [sx,sy] = px(wx, wy - S.hh*0.55);
    // Cap the size: at close zoom an uncapped signal becomes a floating ball.
    const s = Math.min(6.5, Math.max(1.4, cam.z*2.3));
    // pole
    ctx.strokeStyle='rgba(40,44,54,.9)'; ctx.lineWidth=Math.max(1, s*0.5);
    ctx.beginPath(); ctx.moveTo(sx,sy); ctx.lineTo(sx,sy-s*3.4); ctx.stroke();
    // dark head so the lenses read as a signal rather than floating dots
    ctx.fillStyle='rgba(26,30,40,.92)';
    ctx.fillRect(sx-s*0.85, sy-s*3.9, s*1.7, s*2.5);
    // head with red + green lenses
    const gx2 = axisGreen(t,'x'), gy2 = axisGreen(t,'y');
    const red = !gx2, grn = gx2;
    ctx.fillStyle = red ? '#ff4d4d' : 'rgba(90,30,30,.85)';
    ctx.beginPath(); ctx.arc(sx, sy-s*3.0, s*0.5, 0, 6.3); ctx.fill();
    ctx.fillStyle = grn ? '#57ff8a' : 'rgba(30,80,45,.85)';
    ctx.beginPath(); ctx.arc(sx, sy-s*2.0, s*0.5, 0, 6.3); ctx.fill();
    if(red || grn){
      glowAt(grn ? GLOW_GREEN : GLOW_RED, sx, sy-(grn?s*2.0:s*3.0), Math.min(s*0.9, 2.6));
    }
  }
}

let CARS = null;

// S.roads is rebuilt by every /state poll, so the tile set is cached against a
// cheap signature. Rebuilding it per frame was 60k string keys a second and the
// real cause of the page getting heavier the longer it was open.
let ROAD_SET = null, ROAD_SIG = '';
function roadSet(){
  const roads = S.roads || [];
  const sig = roads.length + ':' + S.grid;
  if(ROAD_SET && ROAD_SIG === sig) return ROAD_SET;
  ROAD_SET = new Set(roads.map(([g, q]) => g + ',' + q));
  ROAD_SIG = sig;
  return ROAD_SET;
}
const CAR_MAX_PER_LINE = 6;          // at 100% utilisation
function carUtil(){
  // Map the live metres onto districts: CPU, Memory, GPU (any adapter),
  // Disk(s), Network. Mean where a district has several devices.
  const acc = {}, cnt = {};
  for(const m of (S.meters || [])){
    const lab = (m.label || '').toLowerCase();
    const kind = lab.startsWith('cpu') ? 'core'
               : lab.startsWith('memory') ? 'memory'
               : lab.startsWith('gpu') ? 'gpu'
               : lab.startsWith('disk') ? 'disk'
               : lab.startsWith('network') ? 'network' : null;
    if(!kind) continue;
    acc[kind] = (acc[kind] || 0) + (m.value || 0);
    cnt[kind] = (cnt[kind] || 0) + 1;
  }
  const out = {};
  for(const k in acc) out[k] = acc[k] / cnt[k] / 100;
  return out;
}

function buildCars(){
  const n = S.grid; let sd = (S.seed>>>0) ^ 0x9211;
  const rnd = () => (sd = (sd*1664525+1013904223)>>>0) / 4294967296;
  // Cars are painted in the colour of the district they run through, so traffic
  // on the CPU side matches the CPU meter rather than being random confetti.
  const nearKind = (gx, gy) => {
    let best = null, bd = 1e9;
    for(const b of (S.buildings || [])){
      const d = Math.abs(b.gx - gx) + Math.abs(b.gy - gy);
      if(d < bd){ bd = d; best = b.kind; }
    }
    return best || 'core';
  };
  CARS = [];
  for(let line=0; line<=n; line+=5){
    for(let i=0;i<CAR_MAX_PER_LINE;i++) CARS.push({axis:'x', line, p:rnd(), dir:i%2?1:-1,
      spd:0.6+rnd()*0.4, rank:i, kind:nearKind(0, line)});
    for(let i=0;i<CAR_MAX_PER_LINE;i++) CARS.push({axis:'y', line, p:rnd(), dir:i%2?1:-1,
      spd:0.6+rnd()*0.4, rank:i, kind:nearKind(line, 0)});
  }
}

// Cars are collected first and drawn in the building pass, so a car on a road
// behind a block is hidden by it instead of sliding over the roof.
const CARQ = [];
let CARN = 0;
function collectCars(t){
  if(!CARS) buildCars();
  const n = S.grid, built = roadSet();
  const util = carUtil(), stats = {};
  let k = 0;
  for(const c of CARS){
    // Traffic is a readout: a district at 0% has empty roads, at 100% they are
    // full of fast-moving vehicles.
    const u = util[c.kind] ?? 0;
    // floor, not ceil: a district at 5% was still showing one car per line, so
    // an idle machine never looked idle. 0-16% now reads as empty roads.
    if(c.rank >= Math.floor(u * CAR_MAX_PER_LINE)) continue;
    stats[c.kind] = (stats[c.kind] || 0) + 1;
    const pace = c.spd * (0.45 + 1.15*u);
    let p = ((c.p + t*0.000040*pace*c.dir) % 1 + 1) % 1;
    let v = p*(n-1);

    // hold at the stop line when the cross traffic has the green
    const j = Math.round(v/5)*5;
    const dist = (j - v)*c.dir;
    if(axisGreen(t, c.axis==='x' ? 'y':'x') && dist > 0 && dist < 0.9){ v = j - 0.35*c.dir; }

    // Keep-right lane offset in GRID space, not screen space.
    let gx, gy;
    if(c.axis==='x'){ gx = v;        gy = c.line + 0.26*c.dir; }
    else            { gx = c.line - 0.26*c.dir; gy = v; }

    const tx = Math.round(c.axis==='x' ? v : c.line);
    const ty = Math.round(c.axis==='x' ? c.line : v);
    if(built.size && !built.has(tx + ',' + ty)) continue;

    const [wx, wy] = proj(gx, gy);
    const [sx, sy] = px(wx, wy);
    const [dx, dy] = c.axis==='x' ? [S.hw, S.hh] : [-S.hw, S.hh];
    const len = Math.hypot(dx, dy) || 1;
    const ux = dx/len*c.dir, uy = dy/len*c.dir;

    const o = CARQ[k] || (CARQ[k] = {});
    o.d = gx + gy; o.sx = sx; o.sy = sy;
    o.ux = ux; o.uy = uy; o.nx = -uy; o.ny = ux;
    o.L = Math.min(26, Math.max(3.0, cam.z*6.5));
    o.W = Math.min(6, Math.max(1.8, cam.z*3.2));
    o.kind = c.kind;
    k++;
  }
  CARN = k;
  window.__carStats = stats;
  window.__carUtil = util;
  return CARQ;
}

function drawCar(o){
  const quad = (f, w) => [o.sx + o.ux*o.L*f + o.nx*o.W*w, o.sy + o.uy*o.L*f + o.ny*o.W*w];
  ctx.fillStyle = S.accent[o.kind] || '#d8d2c0';
  poly([quad(0.5,0.5), quad(0.5,-0.5), quad(-0.5,-0.5), quad(-0.5,0.5)]);
  ctx.fill();
  const head = quad(0.62, 0), tail = quad(-0.58, 0);
  ctx.fillStyle = '#fff6c8';
  ctx.beginPath(); ctx.arc(head[0], head[1], Math.max(1.1, cam.z*1.7), 0, 6.3); ctx.fill();
  ctx.fillStyle = '#ff6a5a';
  ctx.beginPath(); ctx.arc(tail[0], tail[1], Math.max(0.9, cam.z*1.3), 0, 6.3); ctx.fill();
  glowAt(GLOW_WARM, head[0], head[1], Math.min(6, Math.max(2, cam.z*1.8)));
}

let NIGHT = 0;
function sunLook(){
  // Pinned modes win over the clock: "day" and "night" are for people who want a
  // fixed look, "auto" follows the timezone (and the sun, if a location is set).
  if(S.daylight === 'day')   return {l:1.0, w:0};
  if(S.daylight === 'night') return {l:0.42, w:0};
  const st = S.sun;
  const now = (window.__at || Date.now()/1000);
  if(!st) return {l:1, w:0};
  const k = 2700;                       // 45 minute twilight
  if(now < st.rise - k || now > st.set + k) return {l:0.42, w:0};
  if(now < st.rise){ const f=(now-(st.rise-k))/k; return {l:0.42+0.58*f, w:1-f}; }
  if(now < st.rise + k*0.5){ const f=(now-st.rise)/(k*0.5); return {l:1, w:0.7*(1-f)}; }
  if(now > st.set){ const f=Math.min(1,(now-st.set)/k); return {l:1-0.58*f, w:f}; }
  return {l:1, w:0};
}
function applyLight(){
  const {l, w} = sunLook();
  NIGHT = 1 - l;
  if(l > 0.995 && w < 0.02) return;
  const r = Math.round(14 + 241*w), g = Math.round(22 + 120*w), b = Math.round(58 + 12*w);
  ctx.fillStyle = `rgba(${r},${g},${b},${((1-l)*0.62 + w*0.18).toFixed(3)})`;
  ctx.fillRect(0, 0, W, H);
}

function drawLamps(){
  for(const [g,q] of S.roads){
    if((g*3+q*5)%4) continue;
    const [wx,wy]=proj(g,q), [sx,sy]=px(wx,wy-S.hh*.9);
    // Capped: uncapped halos became big pale discs floating over the pavement.
    const r = Math.min(4.5, Math.max(1.3, cam.z*1.6));
    ctx.strokeStyle='rgba(40,44,54,.85)'; ctx.lineWidth=Math.max(0.8, r*0.32);
    ctx.beginPath(); ctx.moveTo(sx, sy + r*2.2); ctx.lineTo(sx, sy); ctx.stroke();
    ctx.fillStyle='rgba(255,232,170,.95)';
    ctx.beginPath(); ctx.arc(sx, sy, r*0.7, 0, 6.3); ctx.fill();
    glowAt(GLOW_WARM, sx, sy, Math.min(r*2.0, 8));
  }
}
function frame(t){
  window.__frames = (window.__frames || 0) + 1;   // liveness probe for verification
  ctx.clearRect(0,0,W,H); gctx.clearRect(0,0,W,H);
  drawSky(); drawGround(); drawRoads();
  drawLamps(); drawSignals(t);
  const order=S.buildings.slice().sort((a,b)=>(a.gx+a.gy)-(b.gx+b.gy)||a.gx-b.gx);
  const cars = collectCars(t).slice(0, CARN).sort((a,b)=>a.d-b.d);
  // One pass in depth order: a car behind a building is drawn before it, so the
  // building paints over it. Cars are no longer a layer on top of the city.
  let ci = 0;
  for(const b of order){
    const bd = b.gx + b.gy;
    while(ci < cars.length && cars[ci].d < bd) drawCar(cars[ci++]);
    drawBuilding(b,t);
  }
  while(ci < cars.length) drawCar(cars[ci++]);
  applyLight();
  // No ctx.filter blur here: a full-canvas 6px blur costs ~45 ms a frame. The
  // half-resolution glow buffer already blurs as it is scaled up.
  ctx.save(); ctx.globalCompositeOperation='lighter';
  ctx.drawImage(glowCv,0,0,W,H); ctx.restore();
  const haze=ctx.createLinearGradient(0,H*.26,0,H*.64);
  haze.addColorStop(0,'rgba(120,70,120,.18)'); haze.addColorStop(1,'rgba(120,70,120,0)');
  ctx.fillStyle=haze; ctx.fillRect(0,0,W,H);
  // No requestAnimationFrame here: the loop that calls frame() owns the
  // scheduling. Scheduling from both ends started an extra permanent callback
  // chain on every tick, so the work per displayed frame grew without bound —
  // smooth on load, then slower and slower.
}

function ui(){
  const mt = document.getElementById('meters');
  if(mt) mt.innerHTML = `<div class="mhead"><span>LIVE</span><b>updates every ${window.__POLL_MS || 5}s</b></div>`
    + (S.meters||[]).map(m=>{
    const ser = m.series && m.series.length ? m.series : [0];
    const hi = Math.max(0.05, ...ser);
    const pts = ser.map((v,i)=>{
      const x = (i/(ser.length-1||1))*60 + 1;
      const y = 36 - (v/hi)*33;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    }).join(' ');
    return `<div class="mt"><svg viewBox="0 0 62 38">`
      + `<polyline points="${pts}" fill="none" stroke="${m.colour}" stroke-width="1.4"/>`
      + `<line x1="1" y1="${(36-(m.value/100)*33).toFixed(1)}" x2="61" y2="${(36-(m.value/100)*33).toFixed(1)}"`
      + ` stroke="${m.colour}" stroke-width="0.5" opacity="0.45"/></svg>`
      + `<div class="tx"><b>${m.label}</b><i>${m.sub||''}</i></div>`
      + `<u style="color:${m.colour}">${m.value}%</u></div>`;
  }).join('');
  const pct = (S.complete || 0) * 100;
  if(document.getElementById('ppct')){
    // Two decimals early on: at 0.04% a single decimal reads "0.0%", which looks
    // like the bar is broken rather than barely started.
    // Three decimals under 1%: at this scale the interesting digits are the
    // small ones, and "0.0%" hides whether anything is happening at all.
    document.getElementById('ppct').textContent =
      (pct < 1 ? pct.toFixed(3) : pct.toFixed(1)) + '%';
    document.getElementById('pfill').style.width = Math.max(pct, pct > 0 ? 1.2 : 0) + '%';
  }
  const lv = document.getElementById('lvls');
  if(lv && S.breakdown){
    lv.innerHTML = S.breakdown.map(d=>
      `<div class="lrow"><span class="sw" style="background:${d.colour}"></span>`
      + `<span class="nm">${d.label}</span>`
      + `<span class="v">${d.level.toFixed(2)}<i>/12</i></span></div>`).join('');
  }
  document.getElementById('rows').innerHTML = S.panel.map(
    r=>`<div class="row"><span>${r[0]}</span><span>${r[1]}</span></div>`).join('');
}

(async () => {
  // ?at=<unix seconds> pins the clock, so day and night can be reviewed without
  // waiting for the sun.
  const q = new URLSearchParams(location.search);
  if(q.get('at')) window.__at = Number(q.get('at'));
  if(!window.__CITY_STATE__) window.__CITY_STATE__ = await (await fetch('/state')).json();
  Object.assign(S, window.__CITY_STATE__);
  fit(); ui();
  // Wrap the loop: an exception inside frame() used to stop the animation dead,
  // leaving a still image that still answered the 3s state poll.
  const loop = (t) => {
    try { frame(t); } catch (e) { window.__e = (e && e.message) || String(e); }
    requestAnimationFrame(loop);
  };
  requestAnimationFrame(loop);

  // Poll only the state — never reload the page, or the city repaints from
  // scratch and the camera jumps. This is what actually refreshes the metres.
  const every = Math.max(1, window.__POLL_MS || 3) * 1000;
  setInterval(async () => {
    try {
      const next = await (await fetch('/state', {cache:'no-store'})).json();
      if(next.build && next.build !== window.__BUILD__){ location.reload(); return; }
      Object.assign(S, next);
      ui();
    } catch (e) { /* a missed poll is not worth breaking the view over */ }
  }, every);
})();
</script></body></html>"""


import hashlib

BUILD_ID = hashlib.sha1(PAGE.encode("utf-8")).hexdigest()[:8]


def page(state: dict, refresh: int = 0, embed: bool = False) -> str:
    doc = (PAGE
           .replace("__TITLE__", html.escape(state["name"]))
           .replace("__TITLE_UP__", html.escape(state["name"].upper()))
           .replace("__SEED__", str(state["seed"]))
           .replace("__POLL__", str(int(max(1, refresh or 3))))
           .replace("__BUILD_TOKEN__", BUILD_ID)
           .replace("__BOOT__", (f"window.__CITY_STATE__ = "
                                 f"{json.dumps(state, separators=(',', ':'))};")
                    if embed else ""))
    return doc


def apply_settings(session, form: dict) -> None:
    """Fold a settings POST (already parse_qs'd) into cfg + store.

    Side effects live here too — target_days rebuilds the growth ladder and
    keep_screen_on talks to the OS — so the handler and the tests share one path.
    """
    from .config import save as save_cfg

    for key in ("sample_seconds", "flush_seconds", "fps", "target_days",
                "refresh_seconds"):
        if key in form:
            try:
                val = float(form[key][0])
            except ValueError:
                continue
            if 0 < val:
                setattr(session.cfg, key, val)
    for key in ("lat", "lon"):
        if key in form:
            raw = form[key][0].strip()
            if raw == "":
                setattr(session.cfg, key, None)
            else:
                try:
                    setattr(session.cfg, key, float(raw))
                except ValueError:
                    pass
    if "daylight" in form:
        mode = form["daylight"][0]
        if mode in ("auto", "day", "night"):
            session.cfg.daylight = mode
    if "city_name" in form:
        chosen = form["city_name"][0].strip()[:32]
        session.store.set_meta("city_name", chosen)
    if "city" in form:
        session.store.set_meta("city_style", form["city"][0])
        session.style = form["city"][0]
    # A checkbox only appears in the form while checked, so absence means off.
    session.cfg.keep_screen_on = (form.get("keep_screen_on", [""])[0]
                                  in ("on", "1", "true", "yes"))
    from . import screenkeep

    screenkeep.apply(session.cfg.keep_screen_on)
    save_cfg(session.cfg)
    if "target_days" in form:
        from .city import growth as _growth
        _growth.configure(session.cfg.target_days)


def make_handler(session, refresh: int = 4):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _go_home(self):
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            if self.path.startswith("/new"):
                session.new_city()
                self._go_home()
                return
            if self.path.startswith("/load/"):
                try:
                    save_id = int(self.path.split("/load/")[1].split("?")[0])
                except ValueError:
                    save_id = -1
                ok = session.load_city(save_id) if save_id > 0 else False
                self.send_response(303)
                self.send_header("Location",
                                 "/settings?loaded=1" if ok else "/settings?loadfail=1")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path.startswith("/save"):
                session.archive()
                # stay in Settings, which is where the action now lives
                self.send_response(303)
                self.send_header("Location", "/settings?snapshot=1")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path.startswith("/settings"):
                from .report import render_settings

                saved = ("settings saved" if "saved=1" in self.path
                         else "snapshot recorded" if "snapshot=1" in self.path
                         else "city loaded" if "loaded=1" in self.path
                         else "could not load that city" if "loadfail=1" in self.path
                         else None)
                if self.command == "POST":
                    length = int(self.headers.get("Content-Length") or 0)
                    # keep_blank_values: an empty field means "clear this"; parse_qs
                    # drops blanks by default, which made the name and lat/lon
                    # impossible to reset.
                    form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"),
                                    keep_blank_values=True)
                    apply_settings(session, form)
                    self.send_response(303)
                    self.send_header("Location", "/settings?saved=1")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = render_settings(session, session.store.list_saves(), saved).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.startswith("/about"):
                from .report import render_about

                body = render_about(session).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.startswith("/stats"):
                from .report import render as render_report

                colours = {k: _hex(accent(session.plan.palette, k)) for k in ACCENT}
                query = parse_qs(urlparse(self.path).query)
                sort_key = (query.get("sort") or ["cpu"])[0]
                span_key = (query.get("span") or ["24h"])[0]
                body = render_report(session.store, session, colours, sort_key,
                                     span_key).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.startswith("/state"):
                body, ctype = json.dumps(build_state(session)).encode(), "application/json"
            else:
                body, ctype = (page(build_state(session), refresh).encode(),
                               "text/html; charset=utf-8")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

    # The settings form posts to the same route the page is served from, so the
    # handler must answer POST as well as GET.
    Handler.do_POST = Handler.do_GET
    return Handler


def _sample_loop(session, interval: float, stop: threading.Event, save_every: float) -> None:
    """Server-side sampler: the browser view must accrue growth exactly like the
    terminal view, otherwise the "live" city is a still image."""
    last_save = time.monotonic()
    while not stop.wait(max(0.2, float(getattr(session.cfg, "sample_seconds", interval) or interval))):
        try:
            tel = session.collector.sample()
            session.advance(tel)
            now = time.monotonic()
            if now - last_save >= float(getattr(session.cfg, "flush_seconds", save_every) or save_every):
                session.flush()
                last_save = now
        except Exception as exc:          # a bad sensor read must not kill the view
            print(f"sampler: {exc}", file=sys.stderr)
    try:
        session.flush()                  # don't lose the partial minute on exit
    except Exception:
        pass


def serve(session, host: str = "127.0.0.1", port: int = 9999, refresh: int = 4,
          ready: threading.Event | None = None) -> None:
    socketserver.TCPServer.allow_reuse_address = True
    stop = threading.Event()
    # A kill/SIGTERM must still persist the minute in flight, or the last 60s of
    # sampling vanish every time the process is stopped.
    def _on_term(_signum, _frame):
        stop.set()
        raise SystemExit(0)
    for _name in ("SIGTERM", "SIGBREAK", "SIGINT"):
        _sig = getattr(signal, _name, None)
        if _sig is not None:
            try:
                signal.signal(_sig, _on_term)
            except (ValueError, OSError):
                pass
    interval = float(getattr(session.cfg, "sample_seconds", 5.0) or 5.0)
    refresh = int(getattr(session.cfg, "refresh_seconds", refresh) or refresh)
    # TV mode: hold the display awake for as long as the city is served and
    # release it on the way out so Windows power settings take back over. The
    # flag lives in this process, so a hard kill releases it automatically.
    from . import screenkeep

    if getattr(session.cfg, "keep_screen_on", False):
        screenkeep.apply(True)
    worker = threading.Thread(target=_sample_loop, args=(session, interval, stop, 60.0),
                              name="sampler", daemon=True)
    worker.start()
    # Prime the process monitor: rate-based columns need a previous reading, or
    # the first visit to /stats shows every process at 0.0%.
    try:
        from .procs import MONITOR
        MONITOR.sample()
    except Exception:
        pass
    try:
        with socketserver.TCPServer((host, port), make_handler(session, refresh)) as httpd:
            if ready is not None:
                ready.set()
            print(f"http://{host}:{port}/  (Ctrl-C to stop)")
            try:
                httpd.serve_forever()
            except KeyboardInterrupt:
                pass
    finally:
        stop.set()
        worker.join(timeout=2.0)
        try:
            session.flush()
        except Exception as exc:
            print(f"final flush failed: {exc}", file=sys.stderr)
        try:
            screenkeep.apply(False)      # hand the display back to Windows
        except Exception:
            pass


def snapshot(path: str, seed: int, hours: float, grid_n: int = 17,
             style: str = "generic") -> None:
    """Write a self-contained page with the state inlined; no server needed."""
    from .collect import Collector

    collector = Collector()
    try:
        devices = list(collector.devices)
    finally:
        collector.close()
    plan = generate(seed, devices, grid_n, style)
    levels, totals, detail = {}, {}, {}
    for d in devices:
        base = {"core": 0.62, "memory": 0.78}.get(d.kind, 0.45)
        dp = growth.gain(0.0, base, hours, plan.bias.get(d.id, 1.0))
        levels[d.id] = growth.level_of(dp)
        totals[d.id] = dp
        detail[d.id] = {"core": "76%", "memory": "52/64 GB", "disk": "412 MB/s",
                        "network": "8.4 MB/s"}.get(d.kind, "9.3/12 GB")

    class _Stub:
        pass

    stub = _Stub()
    stub.plan = plan
    stub.levels = lambda: levels
    stub.totals = lambda: totals
    stub.detail = detail
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(page(build_state(stub), embed=True))
