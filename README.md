# PerfCity

![PerfCity — the live city view](docs/perfcity-city.gif)

A system monitor whose output is a city. Each hardware component owns a
district; sustained real usage raises buildings, floor by floor, over about a
month. Close the app and nothing decays — but nothing grows either.

Unlike live visualisers such as [metropolis](https://github.com/5c0/metropolis)
or [isotop](https://github.com/tfpickard/isotop) — whose skyline only exists
while you watch — PerfCity is a *record*: districts grow with accumulated
core-hours of real usage over weeks, persist in a local SQLite database, and
can be saved and reloaded. Nothing is ever backfilled.

![PerfCity — the stats & graphs page](docs/perfcity-stats.gif)

**You need a browser to see it.** The city renders on a `<canvas>` — the
terminal views are an honest bonus, not the point. That also means it does not
have to run where you look at it: start it on any machine with Python 3.11+
(a headless server or a Pi is fine) and open it from another machine's browser
with `--bind 0.0.0.0` (or `PC_BIND=0.0.0.0`).

Three views. The terminal cannot draw the city you actually want — at full screen a
single tower is about 5x7 character cells — so there is a pixel view too:

* **Browser view** (`--serve`) — the city on a `<canvas>`: real polygons, gradients,
  bloom, fog, lit windows, suburbs, a river, a rail line and traffic. This is the
  one that looks like a game. Python still owns the model; the canvas only draws.
* **City view** (terminal) — isometric overhead in glyphs: blocks on a tilted ground
  plane, streets between them, district clusters in their own colours, traffic on the
  roads. Reads as coloured blocks — the honest ceiling of a character grid.
* **District view** (terminal, `+`) — the focused district drawn as tall architectural
  elevations with window grids, floor lines, rooftop plant and labelled pipelines
  carrying live throughput.

## Run it

```bash
perfcity
```

or `python -m perfcity` (also `python -m perfcity.cli`). With no arguments it
serves the **browser view** on `http://127.0.0.1:9999` — open that in a browser.
After `pip install -e .`, the `perfcity` command is on your PATH.

| Command | What you get |
| --- | --- |
| `perfcity` | browser view (default) — the city on a `<canvas>` |
| `perfcity --terminal` | the glyph city view in this terminal |
| `perfcity --serve [PORT]` | browser view on an explicit port |
| `perfcity --stats` | print city statistics and exit |

The key table below applies to the **terminal** views (`--terminal`).

| Key | Action |
| --- | --- |
| `+` / `=` | zoom into the focused district |
| `-` | back out to the city |
| `tab` | cycle districts while zoomed |
| `1`–`5` | jump to a district |
| `n` | abandon this city, roll a new seed |
| `q` | quit (progress is saved) |

The city lives in `%LOCALAPPDATA%\perfcity\city.db` — deliberately **not**
inside the project folder, which sits in a sync root. A SQLite database written
every second inside a sync root is a corruption and lock hazard; `db_path` in
the config can override it.

## Useful flags

| Flag | Meaning |
| --- | --- |
| `--new-city` | start over with a fresh seed |
| `--seed N` | rebuild an exact city |
| `--once` | render one frame and exit |
| `--simulate-hours H` | preview the ladder fast-forwarded H hours; with `--serve`/`--page`, a mature city. **Never saved** |
| `--html FILE` / `--txt FILE` | dump the frame to a styled page / plain text |
| `--duration S` | run for S seconds then exit cleanly (testing) |
| `--page FILE` | write a self-contained browser page (no server needed) |
| `--serve [PORT]` | serve the live city in a browser (default 9999) |
| `--bind HOST` | interface for `--serve`: `127.0.0.1` default, `0.0.0.0` to view from another machine |
| `--stats` | print the city's development table |
| `--write-config` | write a default `config.toml` and exit |

```bash
# explore a finished city live (pan/zoom), without touching your save
python -m perfcity.cli --serve --simulate-hours 2160

# your actual city, as it really is right now
python -m perfcity.cli --serve

# a standalone page you can open or share
python -m perfcity.cli --page city.html --simulate-hours 2160
```

## How growth works

Only real samples count. Development points accrue from measured utilisation at the
moment of sampling, so a month with the app closed buys exactly nothing — there is
no backfill and no catch-up. `tests/test_growth.py::test_closing_the_app_earns_no_progress`
enforces this.

* Each building has **12 levels**. The ladder is geometric (each floor costs 1.35x
  the last), which gives diminishing returns: the first floors appear within hours,
  the last ones are earned.
* A full ladder is ~470 development points. At the reference utilisation of 0.5
  that is 0.65 dp/hour, so **≈ 30 days of continuous running** fills the city.
* Idle machines still grow, at 30% speed — a fully idle city takes ~65 days.
* This machine, measured at 42% mean all-core utilisation, fills in ~33 days.
* Each device gets a seeded growth bias (0.85–1.15) normalised to mean 1.0, so
  every city takes the same time but fills in a *different order*.

Component activity is deliberately generous per device — a drive that only reaches
5 MB/s should still develop at a human pace, so quiet components are amplified
rather than ignored.

## Every city is different

The city is a pure function of `(seed, devices)`. The seed chooses:

* **skyline archetype** — `spires`, `sprawl`, `twin`, `terraced`, `industrial`
* **palette** — five, each shifting every district's hue independently
* **layout** — district anchors on the isometric grid, which buildings go where,
  which tiles become streets and which become parks
* **architecture** — each building's family (mast, chimney, reactor, warehouse,
  silo…), width, height scale and window pattern
* **growth order** — the per-device bias above

Only the seed is stored, never the layout, so the same seed always rebuilds the
identical city and a new seed is genuinely a new city rather than a reshuffle.

One building can own several devices: SMT siblings share a factory, so 16 threads
on 8 physical cores become 8 factories rather than 16 shacks.

## Architecture

```
perfcity/
  collect/           the only code that touches the OS
    __init__.py      device discovery + sampling -> Telemetry (flat 0..1 per device)
    gpu_windows.py   DXGI adapters (LUID, VRAM) + PDH GPU counters, stdlib ctypes
    types.py         Device, Telemetry, DeviceState
  city/
    plan.py          seeded generation: archetypes, palettes, buildings, grid
    growth.py        the ladder and its calibration (all pacing constants here)
  iso.py             isometric overhead city view (glyphs, for the terminal)
  webapp.py          JSON state + canvas renderer, served by stdlib http.server
  report.py          HTML pages: dashboard, stats & graphs, settings, about
  screenkeep.py      TV mode: SetThreadExecutionState so the display stays awake
  render.py          glyph canvas, elevation drawing, district view, ANSI/HTML output
  store.py           SQLite persistence + single-instance lock
  app.py             the loop: sample -> grow -> render
  cli.py             argument parsing
```

Rules that keep it testable: collectors never know about the city, no renderer
samples hardware, and growth is a pure function of `(dp, util, dt)`.

The browser view keeps the same split: `GET /state` returns the model as JSON and
the canvas is a dumb painter. Nothing about the city lives in JavaScript, so the
terminal and the browser always show the same city.

## A note on resolution

The maths is unforgiving: an isometric grid of N tiles spans `(N-1) * 2 * HH` rows
of ground. At 120x40 that caps a wide city at very short buildings, and a tall
skyline at a narrow one — the reference pixel art has both because it has a million
pixels and we have ~4,800 cells.

The resolution chosen here is a **6x6 plaza**: 16-wide tiles, 26 buildings packed
into a downtown mass, towers up to 12 rows (roughly 2:1, close to real skyscraper
proportion), with a few street gaps. That fills the frame and keeps the silhouette
readable. The ground plane starts `MAX_H` rows down so a tower in the back row is
never guillotined by the top edge.

The zoomed district is where fine detail lives: one district's buildings drawn 17
characters wide with floor lines, window grids, rooftop plant and labelled
pipelines carrying live throughput.

## Hardware notes (Windows)

Everything is stdlib + psutil; there is no vendor SDK anywhere.

* **CPU / RAM** — `psutil`. `psutil.cpu_times()` is already summed across all cores;
  multiplying by core count is off by 16x on a 16-thread machine.
* **Disks** — `psutil.disk_io_counters(perdisk=True)`, keyed `PhysicalDriveN`. Load
  comes from bytes/second, because `read_time`/`write_time` are unusable on Windows
  (4 ms reported for 182 MB).
* **Network** — real NICs only; WSL, Hyper-V, loopback, Bluetooth and pseudo
  interfaces are filtered out or traffic is double-counted.
* **GPUs** — `\GPU Engine(*)\Utilization Percentage` covers NVIDIA and Intel Arc
  alike. Utilisation is the busiest engine type (3D, compute or copy), matching Task
  Manager — the Arc here shows 66% on a copy engine while 3D idles, and excluding
  copy would hide exactly that. Adapters are identified by `VEN/DEV/VRAM` from
  DXGI, which is stable across reboots because the LUID is not.
* **No temperatures.** `psutil.sensors_temperatures` does not exist on Windows and
  there is no LibreHardwareMonitor on this machine, so there is no thermal or power
  district. Adding one means depending on LHM's WMI namespace, elevated.

## Tests

```bash
python -m pytest -q
```

Tests cover the ladder calibration, the no-backfill rule, seed determinism and
variety, device grouping (SMT siblings share a factory), both views' geometry
(including the regression where iso tiles with a 1-row half-height collapsed into a
lattice instead of diamonds), ANSI buffering and the storage round-trip.

`tools/textrender.py` renders either view to a PNG using a real monospace font —
the only honest way to review glyph art (needs Pillow, dev-only; the package
itself is stdlib + psutil). `tools/shot.py` is a cruder block preview.

## Configuration

`--write-config` creates `%APPDATA%\perfcity\config.toml`:

```toml
[app]
sample_seconds = 1.0
fps = 12.0
width = 0        # 0 = fit the terminal
height = 0
target_days = 30.0
keep_screen_on = false   # TV mode: hold the display awake while --serve runs
truecolor = true
```

Changing `target_days` rebuilds the ladder so a full city still takes that long.

## Troubleshooting

* **`another city is already running against city.lock`** — a second instance was
  started, or a previous one was killed hard. The lock is an OS file lock and is
  released when the process dies; if a zombie survives, find it with
  `Get-CimInstance Win32_Process` and stop it.
* **Garbled output / crawling city** — the terminal is on a legacy code page. The
  renderer forces UTF-8 on stdout, but Windows Terminal (not `cmd.exe` with CP437)
  is the supported target.
* **No GPU districts** — DXGI or PDH is unavailable; the rest of the city still
  runs. Check with
  `python -c "from perfcity.collect.gpu_windows import enumerate_adapters; print(enumerate_adapters())"`.

## Browser view

`--serve` runs the same model as the terminal, but it also starts a **sampler
thread**: every `sample_seconds` it reads the real sensors and advances growth
from the elapsed `dt`. Without that thread the browser view is a still image — it
rebuilt state on request but never sampled.

**Database writes are batched to one flush a minute.** Samples accumulate in
memory as `(hour, util_sum, n)` per device, and `Session.flush()` writes them as a
single averaged upsert per device, then saves growth. Writing every sample meant
~24 row-upserts a second for no benefit, since the row is a mean anyway. Ctrl-C
flushes cleanly; a hard kill on Windows cannot be caught and can lose up to the
last minute (negligible against a ~30-day build).

The store's SQLite connection is opened with `check_same_thread=False` because
the writer lives on the sampler thread.

**TV mode** (`keep_screen_on`, or the KEEP SCREEN ON box on the Settings page)
holds the display awake while the city runs — the same
`SetThreadExecutionState(ES_CONTINUOUS | ES_DISPLAY_REQUIRED)` call a video
player makes, so Windows won't dim or switch off the screen. It is
display-only (the machine can still sleep), it applies live from the Settings
page without a restart, and it releases automatically when the server stops —
the flag lives in the process, so even a hard kill lets Windows take back over.

Undeveloped plots render as **construction sites** (graded ground, footing and a
crane), so a brand-new city reads as a city being built rather than empty grass.
Population is `sum(levels) * 60,417`, so it starts at 0 and rises with growth.


## City layout, water and live meters

Layout is generated in a fixed order, because each pass starves the next:

1. **Roads** (`gx % 5 == 0 or gy % 5 == 0`) — reserved first.
2. **Water** — a lake plus a stream walked from the map edge into it; buildings
   and roads avoid it.
3. **Green space** (~22% of what is left) — reserved *before* buildings, because
   `_near_block` searches the whole grid for a free lot and will otherwise pave
   every tile. Real hardware displaces greenery if it has nowhere else to go.
4. **Buildings** — device buildings, then an infill pass that fills the frame.
5. **Parks / forest** — the reserved green, split by position.

The bottom bars carry two readings per district: `done` (how far it has been
built, dim) and `live` (current hardware utilisation, bright). The `LEVELS` panel
row is the sum of every district's development level.

## Port and environment

`--serve` defaults to **port 9999**. Change it without touching code:

```bash
python -m perfcity.cli --serve          # 9999, or PC_PORT
python -m perfcity.cli --serve 8123     # explicit
```

Configuration precedence, lowest to highest:

1. built-in defaults
2. `config.toml` (written by the Settings page)
3. `.env` (copy `.env.example`)
4. real environment variables

`.env` is parsed by a small stdlib reader — no python-dotenv. Keys:

| key | meaning |
|---|---|
| `PC_PORT` | browser view port |
| `PC_BIND` | interface for the browser view (`127.0.0.1` default; `0.0.0.0` = LAN) |
| `PC_SAMPLE_SECONDS` | sensor read cadence |
| `PC_FLUSH_SECONDS` | database write cadence |
| `PC_FPS` | terminal render rate |
| `PC_TARGET_DAYS` | days to a full city |
| `PC_TRUE_COLOR` | terminal truecolour |
| `PC_LAT` / `PC_LON` | optional, real sunrise/sunset |
| `PC_DAYLIGHT` | `auto` (default), `day` or `night` — force the sky |
| `PC_KEEP_SCREEN_ON` | TV mode: keep the Windows display awake while the browser view runs |
| `PC_DB_PATH` | database location |

Pre-rename `HM_*` keys are still honoured as a fallback for their `PC_*`
counterparts, so an existing `.env` keeps working unchanged.

`PERFCITY_ENV=/path/to/.env` points at a different file, which is how
the tests stay isolated from a developer's own `.env`.

## Stats page

`/stats?sort=cpu|ram|disk|gpu|pid` sorts the process table server-side (click the
column headers). Per-process network is not available on Windows without an ETW
session, so that column is omitted rather than reported as zero.
