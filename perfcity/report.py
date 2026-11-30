"""History page: what the machine has actually been doing.

The city view answers "what does this computer look like"; this answers "what has
it been doing". Everything is derived from the `hours` table, which stores a mean
utilisation per device per clock hour — so a 24 h view is 24 buckets and a 30 day
view is 30 daily means, with no extra sampling cost.

Rendered server-side as HTML with inline SVG. No JavaScript, no chart library.
"""

from __future__ import annotations

import html
import os
import time

from .city import growth

KIND_ORDER = ("core", "memory", "gpu", "disk", "network")
LABEL = {"core": "CPU", "memory": "RAM", "gpu": "GPU",
         "disk": "STORAGE", "network": "NETWORK"}


# label, minutes of history, bucket size in minutes, source table
SPANS: dict[str, tuple[str, int, int, str]] = {
    "1h":  ("1 hour",    60,     5, "min"),
    "4h":  ("4 hours",   240,   15, "min"),
    "12h": ("12 hours",  720,   30, "min"),
    "24h": ("24 hours",  1440,  30, "min"),
    "7d":  ("7 days",    10080, 360, "hour"),
    "30d": ("30 days",   43200, 1440, "hour"),
}
DEFAULT_SPAN = "24h"


def _rows(store, since_hour: int) -> list[tuple[str, int, float]]:
    cur = store.conn.execute(
        "SELECT device_id, hour, util_sum / MAX(n, 1) FROM hours "
        "WHERE hour >= ? ORDER BY hour", (since_hour,))
    return [(r[0], int(r[1]), float(r[2] or 0.0)) for r in cur.fetchall()]


def _minute_rows(store, since_minute: int) -> list[tuple[str, int, float]]:
    cur = store.conn.execute(
        "SELECT device_id, minute, util_sum / MAX(n, 1) FROM minutes "
        "WHERE minute >= ? ORDER BY minute", (since_minute,))
    return [(r[0], int(r[1]), float(r[2] or 0.0)) for r in cur.fetchall()]


def _kind_of(devices: list[dict]) -> dict[str, str]:
    return {d["id"]: d["kind"] for d in devices}


def _series(rows, kind_of, buckets: list[int], key) -> dict[str, list[float]]:
    """Mean utilisation per kind per bucket, zero-filled where no data exists."""
    acc: dict[tuple[str, int], list[float]] = {}
    for dev, hour, util in rows:
        kind = kind_of.get(dev)
        if kind is None:
            continue
        acc.setdefault((kind, key(hour)), []).append(util)
    out: dict[str, list[float]] = {}
    for kind in KIND_ORDER:
        out[kind] = [sum(acc[(kind, b)]) / len(acc[(kind, b)]) if acc.get((kind, b)) else 0.0
                     for b in buckets]
    return out


def _bars(values: list[float], colour: str, height: int = 46, gap: int = 2) -> str:
    if not values:
        return ""
    width = 240
    slot = (width - gap * (len(values) - 1)) / max(1, len(values))
    parts = [f'<svg viewBox="0 0 {width} {height}" preserveAspectRatio="none" '
             f'style="width:100%;height:{height}px;display:block">']
    for i, v in enumerate(values):
        v = max(0.0, min(1.0, v))
        h = max(1.0, v * (height - 2))
        x = i * (slot + gap)
        parts.append(f'<rect x="{x:.2f}" y="{height - h:.2f}" width="{slot:.2f}" '
                     f'height="{h:.2f}" fill="{colour}" opacity="{0.45 + 0.55 * v:.2f}"/>')
    parts.append("</svg>")
    return "".join(parts)


def _stat(values: list[float]) -> tuple[float, float]:
    real = [v for v in values if v > 0]
    if not real:
        return 0.0, 0.0
    return sum(real) / len(real), max(real)


def __city_name(session) -> str:
    """User-set name if present, else the seed-generated one."""
    plan = getattr(session, "plan", None)
    base = getattr(plan, "name", "city")
    try:
        custom = session.store.get_meta("city_name")
    except Exception:
        custom = None
    return (custom or "").strip() or base




def _city_name(session) -> str:
    """User-set name if present, else the seed-generated one."""
    plan = getattr(session, "plan", None)
    base = getattr(plan, "name", "city")
    try:
        custom = session.store.get_meta("city_name")
    except Exception:
        custom = None
    return (custom or "").strip() or base

# Quiet corner brand on every server-rendered page — option A: lowercase,
# dimmed like the hint line on the city view. One CSS + one div per page
# (each page is its own f-string with its own <style> block).
BRAND_CSS = "  #brand{position:fixed;right:20px;bottom:16px;font-size:13px;opacity:.4;z-index:5}\n"
BRAND_HTML = '<div id="brand">perfcity</div>\n'


def render(store, session, colours: dict[str, str], sort: str = "cpu",
           span: str = DEFAULT_SPAN) -> str:
    now = int(time.time())
    hour_now = now // 3600
    devices = store.export_devices()
    kind_of = _kind_of(devices)

    # The chart window follows ?span. Short spans read the minute table (an
    # hourly one could not show intra-hour shape at all); long spans read the
    # hourly table, because minutes are only kept for recent history.
    span_label, span_minutes, bucket, source = SPANS.get(span, SPANS[DEFAULT_SPAN])
    if source == "min":
        minute_now = int(time.time() // 60)
        rows_sel = _minute_rows(store, minute_now - span_minutes)
        n_buckets = max(2, span_minutes // bucket)
        keys = list(range(minute_now // bucket - n_buckets + 1, minute_now // bucket + 1))
        s_sel = _series(rows_sel, kind_of, keys, lambda m, b=bucket: m // b)
    else:
        step_h = max(1, bucket // 60)
        rows_sel = _rows(store, hour_now - span_minutes // 60)
        n_buckets = max(2, (span_minutes // 60) // step_h)
        keys = list(range(hour_now // step_h - n_buckets + 1, hour_now // step_h + 1))
        s_sel = _series(rows_sel, kind_of, keys, lambda h, st=step_h: h // st)
    bucket_txt = (f"{bucket}-minute buckets" if bucket < 60
                  else f"{bucket // 60}-hour buckets") if bucket != 1440 else "daily means"

    rows_30d = _rows(store, hour_now - 24 * 30)
    days_30 = list(range(hour_now // 24 - 29, hour_now // 24 + 1))
    d30 = _series(rows_30d, kind_of, days_30, lambda h: h // 24)
    live = getattr(session, "util", {}) or {}

    def live_avg(kind: str) -> float:
        vals = [v for dev, v in live.items() if kind_of.get(dev) == kind]
        return sum(vals) / len(vals) if vals else 0.0

    cards = []
    for kind in KIND_ORDER:
        if not any(kind_of.values()) or kind not in kind_of.values():
            continue
        colour = colours.get(kind, "#7f8f86")
        avg_sel, peak_sel = _stat(s_sel[kind])
        avg30, peak30 = _stat(d30[kind])
        n_dev = sum(1 for k in kind_of.values() if k == kind)
        # development (how far the district is built) used to live in the bars
        # under the city; it belongs beside the history instead.
        ids = [d['id'] for d in devices if d['kind'] == kind]
        built = (sum(growth.progress_of(d['dp'] or 0.0) for d in devices
                     if d['kind'] == kind) / len(ids)) if ids else 0.0
        cards.append(f"""
    <section class="card">
      <header>
        <h2 style="color:{colour}">{LABEL[kind]}</h2>
        <div class="now">{live_avg(kind) * 100:.0f}<span>% now</span></div>
      </header>
      <div class="cap">{n_dev} device{'s' if n_dev != 1 else ''} · {built * 100:.0f}% built</div>
      <div class="label">last {span_label} · {bucket_txt}</div>
      {_bars(s_sel[kind], colour)}
      <div class="label">last 30 days</div>
      {_bars(d30[kind], colour, height=34)}
      <div class="stats">
        <div><b>{avg_sel * 100:.0f}%</b><span>{span} avg</span></div>
        <div><b>{peak_sel * 100:.0f}%</b><span>{span} peak</span></div>
        <div><b>{avg30 * 100:.0f}%</b><span>30d avg</span></div>
        <div><b>{peak30 * 100:.0f}%</b><span>30d peak</span></div>
      </div>
    </section>""")

    hours_covered = store.conn.execute(
        "SELECT COUNT(DISTINCT hour) FROM hours").fetchone()[0] or 0
    days_covered = store.conn.execute(
        "SELECT COUNT(DISTINCT hour / 24) FROM hours").fetchone()[0] or 0

    hours_total = max((d["hours"] or 0 for d in devices), default=0.0)
    total_dp = sum((d["dp"] or 0) for d in devices)
    name = getattr(session, "plan", None)
    city = html.escape(getattr(name, "name", "city"))
    seed = getattr(name, "seed", 0)

    table_rows = []
    for d in devices:
        series = None
        for kind in KIND_ORDER:
            if kind == d["kind"]:
                series = s_sel[kind]
        avg, peak = _stat(series or [])
        table_rows.append(
            f"<tr><td>{html.escape(LABEL.get(d['kind'], d['kind']))}</td>"
            f"<td class='mono'>{html.escape(d['id'])}</td>"
            f"<td class='num'>{avg * 100:.0f}%</td>"
            f"<td class='num'>{peak * 100:.0f}%</td>"
            f"<td class='num'>{growth.level_of(d['dp'] or 0.0)}</td>"
            f"<td class='num'>{d['dp'] or 0:.1f}</td></tr>")

    from .procs import MONITOR, sort_rows

    try:
        gpu_map = session.collector.gpu_per_process()
    except Exception:
        gpu_map = {}
    proc_rows = sort_rows(MONITOR.sample(gpu_map), sort)

    def th(key: str, label: str, numeric: bool = True) -> str:
        cls = ("active " if key == sort else "") + ("num" if numeric else "")
        cls = f" class='{cls.strip()}'" if cls.strip() else ""
        return ("<th" + cls + "><a href='/stats?sort=" + key + "&span=" + span +
                "' data-span='" + span + "'>" + label + "</a></th>")

    def fmt_bps(v: float) -> str:
        if not v:
            return "—"
        if v >= (1 << 20):
            return f"{v / (1 << 20):.1f} MB/s"
        if v >= (1 << 10):
            return f"{v / (1 << 10):.1f} KB/s"
        return f"{v:.0f} B/s"

    proc_cells = []
    for r in proc_rows:
        gpu_txt = "—" if r["gpu"] is None else f"{r['gpu'] * 100:.0f}%"
        proc_cells.append(
            f"<tr><td>{html.escape(r['name'])}</td><td class='mono num'>{r['pid']}</td>"
            f"<td class='num'>{r['cpu']:.1f}%</td><td class='num'>{r['ram']:,.0f}</td>"
            f"<td class='num'>{fmt_bps(r['disk'])}</td><td class='num'>{gpu_txt}</td></tr>")
    proc_html = "".join(proc_cells) or "<tr><td colspan='6' class='muted'>No processes readable.</td></tr>"

    if hours_covered < 3:
        empty = (f'<p class="empty">Only {hours_covered} hour(s) of history so far. '
                 'The charts widen as it accumulates — one averaged row per device '
                 'per minute, rolled up hourly, so a full 24-hour curve appears '
                 'after a day.</p>')
    else:
        empty = ""

    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{city} — history</title>
<meta http-equiv="refresh" content="60">
<style>
{BRAND_CSS}
  :root {{ color-scheme: dark; }}
  body {{ margin:0; background:#07060d; color:#cfe3ff;
    font-family:Consolas,'Cascadia Mono',monospace; font-size:13px; }}
  header.top {{ display:flex; justify-content:space-between; align-items:baseline;
    padding:18px 26px; border-bottom:1px solid #1d2333; }}
  header.top h1 {{ margin:0; font-size:16px; letter-spacing:.06em; }}
  header.top .meta {{ color:#7d8ba8; font-size:11.5px; }}
  header.top a {{ color:#9fe8ff; text-decoration:none; border:1px solid #2f6f86;
    border-radius:3px; padding:6px 11px; margin-left:8px; }}
  .grid {{ display:grid; gap:16px; padding:20px 26px 40px;
    grid-template-columns:repeat(auto-fill,minmax(268px,1fr)); }}
  .card {{ background:#0c0f1a; border:1px solid #1d2333; border-radius:5px;
    padding:14px 16px 16px; }}
  .card header {{ display:flex; justify-content:space-between; align-items:baseline; }}
  .card h2 {{ margin:0 0 2px; font-size:13px; letter-spacing:.09em; }}
  .now {{ font-size:26px; font-weight:700; line-height:1; }}
  .now span {{ font-size:10px; color:#7d8ba8; margin-left:3px; }}
  .cap {{ color:#66748f; font-size:10.5px; margin-bottom:10px; }}
  .label {{ color:#66748f; font-size:10px; letter-spacing:.1em; margin:12px 0 4px; }}
  .stats {{ display:grid; grid-template-columns:repeat(4,1fr); gap:6px; margin-top:12px;
    border-top:1px solid #161c2b; padding-top:9px; }}
  .stats b {{ display:block; font-size:13px; color:#dbe8ff; }}
  .stats span {{ font-size:9.5px; color:#66748f; letter-spacing:.05em; }}
  table {{ border-collapse:collapse; width:calc(100% - 52px); margin:0 26px 40px;
    font-size:12px; }}
  th, td {{ text-align:left; padding:6px 10px; border-bottom:1px solid #161c2b; }}
  th {{ color:#7d8ba8; font-weight:600; font-size:10.5px; letter-spacing:.08em; }}
  th a {{ color:inherit; text-decoration:none; border-bottom:1px dotted #33415c; }}
  th a:hover {{ color:#9fe8ff; }}
  th.active a {{ color:#5fe3ff; border-bottom-color:#5fe3ff; }}
  .muted {{ color:#5f6c85; font-size:11px; }}
  #spans {{ display:flex; gap:8px; margin:18px 26px 4px; flex-wrap:wrap; }}
  #spans a {{ color:#8f9db8; text-decoration:none; font-size:11px; letter-spacing:.06em;
    padding:5px 11px; border:1px solid #232c40; border-radius:3px; }}
  #spans a:hover {{ color:#cfe3ff; border-color:#3a5a7a; }}
  #spans a.on {{ color:#06121a; background:#5fe3ff; border-color:#5fe3ff; font-weight:700; }}
  td.num, th.num {{ text-align:right; font-variant-numeric: tabular-nums; }}
  td.mono {{ color:#8f9db8; }}
  .empty {{ margin:0 26px 30px; color:#7d8ba8; }}
  h3.sec {{ margin:26px 26px 8px; font-size:11px; letter-spacing:.12em; color:#7d8ba8; }}
</style></head><body>
<header class="top">
  <div><h1>{city}</h1>
    <div class="meta">seed {seed} · {hours_total:.1f} h sampled ·
      {total_dp:.0f} development points ·
      history {hours_covered} h across {days_covered} d</div></div>
  <div><a href="/">← CITY</a><a href="/stats">REFRESH</a></div>
</header>
{empty}
<div id="spans">
{''.join(f"<a href='?span={k}&sort={sort}' class='{'on' if k == span else ''}'>{SPANS[k][0]}</a>" for k in SPANS)}
</div>
<div class="grid">{''.join(cards)}</div>
<h3 class="sec">PROCESSES · LIVE</h3>
<table class="procs"><tr><th>PROCESS</th>{th("pid", "PID")}{th("cpu", "CPU")}{th("ram", "RAM MB")}{th("disk", "DISK I/O")}{th("gpu", "GPU")}</tr>
{proc_html}</table>
<p class="muted" style="margin:0 26px 30px">Network per process is not shown:
Windows does not expose it through psutil, and reading it needs an ETW session.</p>
<h3 class="sec">PER DEVICE · LAST {span_label.upper()}</h3>
<table><tr><th>DISTRICT</th><th>DEVICE</th><th class="num">AVG</th><th class="num">PEAK</th><th class="num">LVL</th><th class="num">DP</th></tr>
{''.join(table_rows)}</table>
{BRAND_HTML}</body></html>"""


def render_settings(session, saves: list[dict], saved: str | None = None) -> str:
    """Server-rendered settings page. Writes config.toml; no JavaScript."""
    cfg = session.cfg
    plan = getattr(session, "plan", None)
    city = html.escape(_city_name(session))
    seed = getattr(plan, "seed", 0)

    db = getattr(cfg, "db_path", None)
    try:
        size_mb = os.path.getsize(db) / (1024 * 1024) if db else 0.0
    except OSError:
        size_mb = 0.0

    def num(name: str, label: str, value, step: str, hint: str) -> str:
        return (f'<label class="field"><span>{label}</span>'
                # min sets the step BASE, and a coarse step rejects legitimate
                # values (min=.01 + step=1 made 12.0 invalid; step=0.1 rejected
                # sample_seconds=0.02). One fine grid, min=0, keeps every value
                # the server accepts also valid in the browser.
                f'<input type="number" name="{name}" value="{value}" '
                f'step="0.01" min="0" required>'
                f'<em>{hint}</em></label>')

    def card(sv: dict) -> str:
        when = time.strftime("%d %b %Y, %H:%M", time.localtime(sv["created"]))
        restored = ("<a class='btn small' href='/load/%d'>LOAD</a>" % sv["id"]
                    if sv.get("restorable")
                    else "<span class='muted' style='font-size:11px'>map only</span>")
        return (f"<div class='save'>"
                f"<div class='saveTop'><b>{html.escape(sv['name'])}</b>{restored}</div>"
                f"<div class='saveMeta'>seed {sv['seed']} · level {sv['levels']} · "
                f"{sv['hours']:.2f} h · {(sv['dp'] or 0):.0f} dp</div>"
                f"<div class='saveWhen'>{when}</div></div>")

    rows = "".join(card(sv) for sv in saves) or (
        "<p class='muted' style='margin:0 26px'>No saved cities yet — press "
        "RECORD A SNAPSHOT above, or start a new city and this one is archived.</p>")

    from .city.styles import CITY_STYLES

    current_style = getattr(session, "style", "generic")
    city_options = "".join(
        f'<option value="{st.key}"{" selected" if st.key == current_style else ""}>'
        f'{html.escape(st.name)} — {html.escape(st.note)}</option>'
        for st in CITY_STYLES)

    banner = f'<div class="ok">{html.escape(saved)}</div>' if saved else ""
    districts = getattr(plan, "districts", None) or {}
    plot_count = sum(len(v) for v in districts.values())

    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{city} — settings</title>
<style>
{BRAND_CSS}
  :root {{ color-scheme: dark; }}
  body {{ margin:0; background:#07060d; color:#cfe3ff;
    font-family:Consolas,'Cascadia Mono',monospace; font-size:13px; }}
  header.top {{ display:flex; justify-content:space-between; align-items:baseline;
    padding:18px 26px; border-bottom:1px solid #1d2333; }}
  header.top h1 {{ margin:0; font-size:16px; letter-spacing:.06em; }}
  header.top .meta {{ color:#7d8ba8; font-size:11.5px; }}
  header.top a {{ color:#9fe8ff; text-decoration:none; border:1px solid #2f6f86;
    border-radius:3px; padding:6px 11px; margin-left:8px; }}
  .ok {{ margin:16px 26px 0; padding:9px 12px; border-radius:4px; font-size:12px;
    color:#9dffc4; background:rgba(60,200,120,.10); border:1px solid rgba(60,200,120,.35); }}
  .zone {{ margin:0 26px 26px; padding:14px 16px; border-radius:5px;
    background:#150f0a; border:1px solid #4a3320; max-width:820px; }}
  .zone p {{ margin:0 0 10px; color:#c9b6a4; font-size:12px; line-height:1.6; }}
  .btn {{ display:inline-block; text-decoration:none; padding:10px 18px;
    border-radius:4px; font-size:12px; letter-spacing:.06em; font-weight:700;
    background:#3a1c16; color:#ffb3a0; border:1px solid #8d4437; }}
  .btn.danger:hover {{ background:#5a241c; border-color:#ff8b74; }}
  .btn.small {{ padding:6px 12px; font-size:10.5px; background:#12303c;
    color:#bdf3ff; border-color:#2f8ea6; }}
  .saveGrid {{ display:grid; gap:12px; grid-template-columns:repeat(auto-fill,minmax(260px,1fr));
    margin:0 26px 40px; }}
  .save {{ background:#0c0f1a; border:1px solid #232c40; border-radius:5px; padding:12px 14px; }}
  .saveTop {{ display:flex; justify-content:space-between; align-items:center; gap:10px; }}
  .saveTop b {{ font-size:13px; color:#dbe8ff; }}
  .saveMeta {{ margin-top:6px; font-size:11px; color:#8f9db8; }}
  .saveWhen {{ margin-top:3px; font-size:10px; color:#5f6c85; }}
  form {{ display:grid; gap:14px; grid-template-columns:repeat(auto-fill,minmax(240px,1fr));
    padding:22px 26px; max-width:1080px; }}
  .field {{ display:flex; flex-direction:column; gap:5px; }}
  .field span {{ color:#8f9db8; font-size:10.5px; letter-spacing:.09em; }}
  .field em {{ color:#5f6c85; font-size:10px; font-style:normal; }}
  input[type=number] {{ background:#0c0f1a; color:#dbe8ff; border:1px solid #263049;
    border-radius:3px; padding:8px 10px; font-family:inherit; font-size:13px; }}
  input[type=number]:focus, input[type=text]:focus, select:focus {{ outline:0; border-color:#54e0ff; }}
  input[type=text] {{ background:#0c0f1a; color:#dbe8ff; border:1px solid #263049;
    border-radius:3px; padding:8px 10px; font-family:inherit; font-size:13px; }}
  select {{ background:#0c0f1a; color:#dbe8ff; border:1px solid #263049;
    border-radius:3px; padding:8px 10px; font-family:inherit; font-size:12px; }}
  input[type=checkbox] {{ accent-color:#54e0ff; width:15px; height:15px; }}
  .check {{ display:flex; align-items:center; gap:8px; color:#dbe8ff;
    font-size:12.5px; padding-top:6px; cursor:pointer; }}
  button {{ margin:0 26px 26px; background:#123a46; color:#bdf3ff; border:1px solid #2f8ea6;
    border-radius:3px; padding:10px 20px; font-family:inherit; font-size:12px;
    letter-spacing:.08em; cursor:pointer; }}
  button:hover {{ background:#17505f; border-color:#54e0ff; }}
  h3 {{ margin:8px 26px; font-size:11px; letter-spacing:.12em; color:#7d8ba8; }}
  .facts {{ display:flex; flex-wrap:wrap; gap:26px; margin:0 26px 22px; color:#8f9db8;
    font-size:11.5px; }}
  .facts b {{ color:#dbe8ff; font-weight:600; }}
  table {{ border-collapse:collapse; width:calc(100% - 52px); margin:0 26px 40px; font-size:12px; }}
  th, td {{ text-align:left; padding:7px 10px; border-bottom:1px solid #161c2b; }}
  th {{ color:#7d8ba8; font-size:10.5px; letter-spacing:.08em; }}
  td.num, th.num {{ text-align:right; font-variant-numeric: tabular-nums; }} td.mono {{ color:#8f9db8; }}
  .muted {{ color:#5f6c85; }}
</style></head><body>
<header class="top">
  <div><h1>{city}</h1><div class="meta">seed {seed}</div></div>
  <div><a href="/">← CITY</a><a href="/stats">HISTORY</a></div>
</header>
{banner}
<h3>SAMPLING AND PACING</h3>
<form method="post" action="/settings">
  {num("sample_seconds", "SAMPLE SECONDS", cfg.sample_seconds, "0.1",
       "how often the sensors are read")}
  {num("flush_seconds", "FLUSH SECONDS", cfg.flush_seconds, "1",
       "database write cadence (one averaged batch)")}
  {num("fps", "RENDER FPS", cfg.fps, "1", "terminal view only")}
  {num("refresh_seconds", "METRES REFRESH (s)", getattr(cfg, "refresh_seconds", 3.0), "0.5",
       "how often the page re-reads live state")}
  {num("target_days", "TARGET DAYS", cfg.target_days, "1",
       "days of continuous running to a full city")}
  <label class="field"><span>LATITUDE (optional)</span>
    <input type="number" name="lat" step="0.001" placeholder="-27.47"
      value="{'' if cfg.lat is None else f'{cfg.lat}'}">
    <em>blank = fixed 07:00-19:00 day</em></label>
  <label class="field"><span>LONGITUDE (optional)</span>
    <input type="number" name="lon" step="0.001" placeholder="153.03"
      value="{'' if cfg.lon is None else f'{cfg.lon}'}">
    <em>with latitude: real sunrise and sunset</em></label>
  <label class="field"><span>CITY NAME</span>
    <input type="text" name="city_name" maxlength="32"
      value="{html.escape(getattr(session.store, 'get_meta', lambda k: None)('city_name') or '')}"
      placeholder="{html.escape(_city_name(session))}">
    <em>blank = the name generated from the seed</em></label>
  <label class="field"><span>DAY / NIGHT</span>
    <select name="daylight">
      <option value="auto"{' selected' if getattr(cfg, 'daylight', 'auto') == 'auto' else ''}>Follow the clock (timezone)</option>
      <option value="day"{' selected' if getattr(cfg, 'daylight', 'auto') == 'day' else ''}>Always day</option>
      <option value="night"{' selected' if getattr(cfg, 'daylight', 'auto') == 'night' else ''}>Always night</option>
    </select>
    <em>latitude/longitude refines "follow the clock"</em></label>
  <label class="field"><span>CITY STYLE</span>
    <select name="city">{city_options}</select>
    <em>used by the next NEW CITY</em></label>
  <label class="field"><span>KEEP SCREEN ON</span>
    <label class="check"><input type="checkbox" name="keep_screen_on" value="on"{' checked' if getattr(cfg, 'keep_screen_on', False) else ''}> Keep the display awake while the city runs</label>
    <em>like a TV: Windows won't dim or switch off the screen; uncheck to use normal power settings</em></label>
  <div class="field" style="justify-content:flex-end">
    <button type="submit">SAVE SETTINGS</button></div>
</form>
<h3>CURRENT STATE</h3>
<div class="facts">
  <div>database <b>{html.escape(str(db))}</b></div>
  <div>size <b>{size_mb:.2f} MB</b></div>
  <div>devices <b>{len(session.collector.devices)}</b></div>
  <div>plots <b>{plot_count}</b></div>
</div>
<h3>SAVE A SNAPSHOT</h3>
<div class="zone" style="background:#0c1420;border-color:#25364f">
  <p>Progress is written automatically — growth and samples flush to the database
  every minute, and again on shutdown. You never need to press anything to keep
  the city.</p>
  <p>This records a <b>named checkpoint</b> in SAVED CITIES: the current seed,
  levels and hours, so you can look back at what the city was on this date. It is
  optional, and NEW CITY takes one automatically before resetting.</p>
  <a class="btn" style="background:#12303c;color:#bdf3ff;border-color:#2f8ea6"
     href="/save">RECORD A SNAPSHOT</a>
</div>
<h3>NEW CITY</h3>
<div class="zone">
  <p>Starts over. The current city is <b>archived first</b> — its name, seed,
  levels and hours go into SAVED CITIES below, so nothing is lost — then a new one
  is generated from a random seed: different district layout, palette, river or
  harbour, and (if you use a preset) different landmarks.</p>
  <p>What resets: every device's development points and level, so the city returns
  to bare plots. What is kept: the measurement history (the charts on the History
  page are machine data, not city data), your settings, and all archived cities.</p>
  <a class="btn danger" href="/new">ARCHIVE &amp; START A NEW CITY</a>
</div>
<h3>SAVED CITIES</h3>
<div class="saveGrid">{rows}</div>
{BRAND_HTML}</body></html>"""


def render_about(session) -> str:
    """How the thing works, written from the actual constants rather than prose
    that drifts away from the code."""
    from .city import growth
    from .city.styles import CITY_STYLES

    cfg = session.cfg
    city = html.escape(_city_name(session))

    def row(*cells: str) -> str:
        return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"

    districts = "".join(row(f"<b>{a}</b>", b, c) for a, b, c in (
        ("CPU", "industrial", "factories, chimneys, sawtooth roofs"),
        ("RAM", "residential", "homes, terraces, apartment blocks"),
        ("GPU", "commercial", "office towers, domes, roof plant"),
        ("STORAGE", "logistics", "warehouses, gantries, water towers"),
        ("NETWORK", "communications", "masts, dishes, relay towers"),
    ))

    lots = "".join(row(*r) for r in (
        ("1×1", "house, shop or shed", "a single lot cannot carry massing, so it stays low"),
        ("2×2", "mid-rise", "apartments, offices, warehouses"),
        ("3×3", "tower or landmark", "the tallest blocks and any monument"),
    ))

    styles = ", ".join(s.name for s in CITY_STYLES if s.key != "generic")

    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{city} — how it works</title>
<style>
{BRAND_CSS}
  :root {{ color-scheme: dark; }}
  body {{ margin:0; background:#07060d; color:#cfe3ff;
    font-family:Consolas,'Cascadia Mono',monospace; font-size:13px; line-height:1.65; }}
  header.top {{ display:flex; justify-content:space-between; align-items:baseline;
    padding:18px 26px; border-bottom:1px solid #1d2333; }}
  header.top h1 {{ margin:0; font-size:16px; letter-spacing:.06em; }}
  header.top .meta {{ color:#7d8ba8; font-size:11.5px; }}
  header.top a {{ color:#9fe8ff; text-decoration:none; border:1px solid #2f6f86;
    border-radius:3px; padding:6px 11px; margin-left:8px; }}
  main {{ max-width:820px; padding:10px 26px 60px; }}
  h2 {{ font-size:12px; letter-spacing:.14em; color:#7d8ba8; margin:30px 0 10px;
    text-transform:uppercase; }}
  p {{ margin:0 0 12px; color:#bccbe6; }}
  code {{ background:#12172a; color:#9fe8ff; padding:1px 5px; border-radius:3px; }}
  table {{ border-collapse:collapse; width:100%; margin:8px 0 16px; font-size:12px; }}
  th, td {{ text-align:left; padding:6px 10px; border-bottom:1px solid #161c2b; }}
  th {{ color:#7d8ba8; font-size:10.5px; letter-spacing:.08em; }}
  td b {{ color:#dbe8ff; }}
  ol {{ margin:0 0 12px; padding-left:22px; color:#bccbe6; }}
  li {{ margin-bottom:6px; }}
  .card {{ background:#0c0f1a; border:1px solid #1d2333; border-radius:5px;
    padding:14px 16px; margin:14px 0; }}
  .warn {{ border-color:#4a3320; background:#150f0a; }}
  .warn b {{ color:#ffb37a; }}
</style></head><body>
<header class="top">
  <div><h1>How {city} works</h1>
    <div class="meta">a city grown from this computer's hardware activity</div></div>
  <div><a href="/">← CITY</a><a href="/stats">HISTORY</a><a href="/settings">SETTINGS</a></div>
</header>
<main>

<h2>The idea</h2>
<p>Every device in the machine gets a district: CPU cores become factories, memory
becomes housing, GPUs become office and data plant, disks become warehouses and
network adapters become masts. The city is not a picture of the hardware — it is a
record of how hard the hardware has worked.</p>

<h2>The loop</h2>
<ol>
  <li>Every <code>{cfg.sample_seconds:g}s</code> the real sensors are read (CPU, memory, GPU engines, disk and network counters).</li>
  <li>Elapsed time is measured from the previous sample, never from the wall clock between launches.</li>
  <li>Utilisation is converted into <b>development points</b> for that device's district.</li>
  <li>Points raise the district through <b>{growth.LEVELS} levels</b>; buildings gain height and change shape.</li>
  <li>Every <code>{cfg.flush_seconds:g}s</code> the buffered samples are written as one averaged row per device.</li>
</ol>

<div class="card warn">
  <b>Nothing grows while the program is closed.</b> There is no backfill: an hour
  the machine spent running without the city open is an hour that never happened
  here. That is deliberate — the city is a record of time it actually watched.
</div>

<h2>How long it takes</h2>
<p>A full city is calibrated to <b>{growth.TARGET_DAYS:.0f} days</b> of continuous running at
<b>{growth.REFERENCE_UTIL:.0%}</b> utilisation. Each level costs <b>{growth.RATIO:.2f}×</b> the
previous one, so early growth is quick and the last levels are slow. An idle machine
still accrues at <b>{growth.IDLE_FLOOR:.0%}</b> of full speed, so a city left running never stalls
completely — but a machine that is genuinely busy grows far faster.</p>
<p>Growth is monotonic: the city never shrinks because the computer went quiet.</p>
<p><b>The city also grows outward.</b> A district starts as a single building on a
single plot. As its level climbs, more of its plots are developed and the district
spreads across the map — at level 0 you are looking at one factory, one housing
block, one data plant, a warehouse and a mast, not a finished city with the
lights off.</p>

<h2>Districts</h2>
<table><tr><th>DISTRICT</th><th>ZONE</th><th>BUILDINGS</th></tr>{districts}</table>

<h2>Lots and buildings</h2>
<p>Footprint decides the type, so the skyline has a real hierarchy instead of every
plot competing at the same scale:</p>
<table><tr><th>LOT</th><th>TYPE</th><th>NOTE</th></tr>{lots}</table>
<p>Buildings are composed from stacked masses — a wide podium, a narrower shaft set
back on top, then a crown — with a regular window grid drawn in face space. A
single prism always reads as a cube, however it is coloured.</p>

<h2>What is stored</h2>
<p>The database stores <b>one averaged row per device per minute</b>, plus an
hourly roll-up computed from those minutes and kept indefinitely. Individual
one-second samples are not kept — a per-minute mean is what the graphs need.</p>
<p>The 24-hour chart uses those minute rows at 30-minute resolution (48 bars); the
30-day chart aggregates whole hours into daily means. Minute rows are pruned after
30 days; hourly rows are never deleted.</p>

<h2>Starting over</h2>
<p><b>SAVE CITY</b> records the current city (name, seed, levels, hours) without
changing anything. <b>NEW CITY</b> archives it first, then wipes progress and
generates a fresh city from a new random seed — a different archetype, palette,
district layout and water. So a city is reproducible from its seed, and pressing
NEW CITY never destroys the last one.</p>
<p>Optional city presets exist ({styles}); they only change terrain, names and
zoning, not how growth works.</p>

<h2>Traffic</h2>
<p>Vehicles are a second readout of the same measurements. Each road carries up
to six cars, and how many appear — and how fast they move — follows that
district's current utilisation: a district at 0% has empty streets, one at 100% is
full of fast traffic. A car's colour is its district, so the busy parts of the city
look busy.</p>

<h2>Day and night</h2>
<p>The sky follows the clock. With no location set it uses a fixed 07:00–19:00 day.
Setting a latitude and longitude in Settings swaps in real sunrise and sunset,
computed on the machine ({getattr(cfg, "lat", None) is not None and "in use" or "currently off"}).
Appending <code>?at=&lt;unix seconds&gt;</code> to the city URL pins the clock, which is
how day and night can be reviewed without waiting.</p>

<h2>Configuration</h2>
<p>Precedence, lowest to highest: built-in defaults, <code>config.toml</code> (written
by Settings), <code>.env</code>, then real environment variables. The browser view
listens on port <b>{cfg.port}</b> by default; <code>--serve 8123</code> or
<code>PC_PORT</code> changes it.</p>

<h2>Known limits</h2>
<p>Buildings are drawn procedurally, so they read as a city but not as
hand-painted sprites. A hard kill of the process can lose up to one flush
interval of samples; Ctrl-C flushes cleanly. Thermals are not collected on Windows,
because the operating system does not expose them without extra drivers.</p>

{BRAND_HTML}</main></body></html>"""
