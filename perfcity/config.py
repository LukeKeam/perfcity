"""Configuration: TOML file (stdlib tomllib) layered over sane defaults."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

APP = "perfcity"
LEGACY_APP = "hardware_metropolis"


def _migrate_legacy_paths() -> None:
    """One-time move of the city + config from the pre-rename location.

    Runs on every load(); cheap (two exists() checks) and a no-op once the
    new directories exist. A locked/in-use directory is left alone rather
    than failing startup — the user can move it by hand."""
    bases = {
        "LOCALAPPDATA": os.path.expanduser("~/.local/share"),
        "APPDATA": os.path.expanduser("~/.config"),
    }
    for env_name, fallback in bases.items():
        base = os.environ.get(env_name) or fallback
        old, new = Path(base) / LEGACY_APP, Path(base) / APP
        if old.exists() and not new.exists():
            try:
                old.rename(new)
            except OSError:
                pass


def _state_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.local/share")
    return Path(base) / APP


def _config_path() -> Path:
    base = os.environ.get("APPDATA") or os.path.expanduser("~/.config")
    return Path(base) / APP / "config.toml"


@dataclass
class Config:
    """Runtime knobs. The city's own identity (seed) lives in the database."""

    db_path: Path = field(default_factory=lambda: _state_dir() / "city.db")
    sample_seconds: float = 5.0
    flush_seconds: float = 60.0   # database write cadence (averaged batch)
    refresh_seconds: float = 5.0  # how often the page re-reads /state
    fps: float = 24.0
    width: int = 0          # 0 = detect from the terminal
    height: int = 0
    target_days: float = 30.0
    truecolor: bool = True  # false = 256-colour fallback
    port: int = 9999              # browser view
    bind: str = "127.0.0.1"       # 0.0.0.0 = viewable from other machines on the LAN
    daylight: str = "auto"        # auto | day | night
    lat: float | None = None      # optional: enables real sunrise/sunset
    lon: float | None = None
    keep_screen_on: bool = False  # TV mode: hold the display awake while served

    def city_seed_hint(self) -> int:
        """Seed used by previews before a live session exists."""
        return 3999545284


ENV_KEYS = {
    "PC_PORT": ("port", int),
    "PC_BIND": ("bind", str),
    "PC_SAMPLE_SECONDS": ("sample_seconds", float),
    "PC_FLUSH_SECONDS": ("flush_seconds", float),
    "PC_REFRESH_SECONDS": ("refresh_seconds", float),
    "PC_FPS": ("fps", float),
    "PC_TARGET_DAYS": ("target_days", float),
    "PC_TRUE_COLOR": ("truecolor", lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "PC_DAYLIGHT": ("daylight", str),
    "PC_LAT": ("lat", float),
    "PC_LON": ("lon", float),
    "PC_KEEP_SCREEN_ON": ("keep_screen_on",
                          lambda v: v.strip().lower() in {"1", "true", "yes", "on"}),
    "PC_DB_PATH": ("db_path", lambda v: Path(os.path.expandvars(v.strip())).expanduser()),
}


def env_path() -> Path:
    """Locate the .env file: explicit override, else next to the package, else cwd."""
    override = os.environ.get("PERFCITY_ENV") or os.environ.get("HARDWARE_METROPOLIS_ENV")
    if override:
        return Path(override).expanduser()
    here = Path(__file__).resolve().parent.parent / ".env"
    return here if here.exists() else Path.cwd() / ".env"


def read_env(path: Path | None = None) -> dict[str, str]:
    """Minimal KEY=VALUE parser: no dependency, tolerant of quotes and comments."""
    path = path or env_path()
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        value = value.split(" #")[0].strip().strip('"').strip("'")
        if key:
            out[key] = value
    return out


def _legacy_key(key: str) -> str:
    """PC_PORT -> HM_PORT: pre-rename environment variables keep working."""
    return "HM_" + key[3:]


def apply_env(cfg: Config, values: dict[str, str] | None = None) -> Config:
    """.env sets defaults; a real environment variable always wins.

    Pre-rename HM_* keys are still honoured as a fallback for their PC_*
    counterparts, so existing .env files keep working unchanged."""
    values = values if values is not None else read_env()
    for key, (attr, cast) in ENV_KEYS.items():
        # Real environment first (new name, then legacy), then .env the same
        # way. Checking only `values` here would drop any real variable whose
        # key is absent from the .env file — e.g. PC_DB_PATH in a container.
        raw = (os.environ.get(key) or os.environ.get(_legacy_key(key))
               or values.get(key) or values.get(_legacy_key(key)))
        if raw is None or raw == "":
            continue
        try:
            setattr(cfg, attr, cast(raw))
        except (ValueError, OSError):
            continue
    return cfg


def load() -> Config:
    _migrate_legacy_paths()
    cfg = Config()
    path = _config_path()
    if path.exists():
        with path.open("rb") as fh:
            data = tomllib.load(fh)
        table = data.get("app", data)
        for key, value in table.items():
            if not hasattr(cfg, key):
                continue
            current = getattr(cfg, key)
            if isinstance(current, Path):
                value = Path(os.path.expandvars(str(value))).expanduser()
            elif isinstance(current, bool):
                # bool before int: bool is an int subclass, so the int branch would
                # win and load() would hand back 0/1 instead of True/False.
                value = bool(value)
            elif isinstance(current, float):
                value = float(value)
            elif isinstance(current, int):
                value = int(value)
            setattr(cfg, key, value)
    # Precedence: built-in defaults < config.toml < .env < real environment.
    # apply_env must run even when config.toml does not exist yet (fresh
    # install, container): an early return here silently dropped every env var.
    return apply_env(cfg)


DEFAULT_TOML = """\
# PerfCity configuration
# City identity (seed), level and history live in the database, not here.

[app]
# Where the city is stored. Keep this OFF cloud-synced folders (OneDrive et al.):
# a database written every second inside a sync root is a corruption risk.
# db_path = "C:/Users/you/AppData/Local/perfcity/city.db"

sample_seconds = 5.0     # hardware sampling cadence
flush_seconds = 60.0     # database write cadence (one averaged batch)
refresh_seconds = 5.0    # how often the browser view re-reads live state
fps = 24.0               # render cadence
width = 0                # 0 = fit the terminal
height = 0
target_days = 30.0       # days of continuous running to a full city
port = 9999               # browser view
# bind = "0.0.0.0"       # set to reach the city from another machine (LAN)
truecolor = true         # false = 256-colour fallback
daylight = "auto"        # auto = follow the clock | day | night
keep_screen_on = false   # TV mode: keep the display awake while the browser view runs
# lat = -27.47            # optional: real sunrise/sunset instead of 07:00-19:00
# lon = 153.03
"""


def write_default_config(force: bool = False) -> Path:
    path = _config_path()
    if force or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DEFAULT_TOML, encoding="utf-8")
    return path


def save(cfg: Config) -> Path:
    """Write the live config back to config.toml (only the knobs the page edits)."""
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (
        "# PerfCity configuration\n"
        "# City identity (seed), level and history live in the database, not here.\n\n"
        "[app]\n"
        f"sample_seconds = {float(cfg.sample_seconds)}\n"
        f"flush_seconds = {float(cfg.flush_seconds)}\n"
        f"refresh_seconds = {float(getattr(cfg, 'refresh_seconds', 5.0))}\n"
        f"fps = {float(cfg.fps)}\n"
        f"width = {int(cfg.width)}\n"
        f"height = {int(cfg.height)}\n"
        f"target_days = {float(cfg.target_days)}\n"
        f"daylight = \"{getattr(cfg, 'daylight', 'auto')}\"\n"
        f"keep_screen_on = {'true' if cfg.keep_screen_on else 'false'}\n"
        f"truecolor = {'true' if cfg.truecolor else 'false'}\n"
        f"port = {int(cfg.port)}\n"
        + (f"lat = {float(cfg.lat)}\nlon = {float(cfg.lon)}\n"
           if cfg.lat is not None and cfg.lon is not None else "")
    )
    path.write_text(text, encoding="utf-8")
    return path
