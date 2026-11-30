"""Sunrise and sunset, so the city is lit by the clock rather than a timer.

NOAA's solar position equations (the same ones behind most sunrise tables), in
the standard library only — no dependency, no network, no table of dates.

Without a location the city still runs a day/night cycle: a fixed 07:00-19:00
day is honest about the fact that the machine has no idea where it is, and is
right to within an hour or two for most of the populated world in summer.
"""

from __future__ import annotations

import datetime as _dt
import math


def sun_times(lat: float, lon: float, when: _dt.datetime | None = None,
              tz_hours: float | None = None) -> tuple[float, float]:
    """Return (sunrise, sunset) as minutes after local midnight."""
    when = when or _dt.datetime.now()
    if tz_hours is None:
        offset = when.astimezone().utcoffset()
        tz_hours = (offset.total_seconds() / 3600.0) if offset else 0.0

    n = when.timetuple().tm_yday
    gamma = 2.0 * math.pi / 365.0 * (n - 1)

    eqtime = 229.18 * (0.000075
                       + 0.001868 * math.cos(gamma) - 0.032077 * math.sin(gamma)
                       - 0.014615 * math.cos(2 * gamma) - 0.040849 * math.sin(2 * gamma))
    decl = (0.006918
            - 0.399912 * math.cos(gamma) + 0.070257 * math.sin(gamma)
            - 0.006758 * math.cos(2 * gamma) + 0.000907 * math.sin(2 * gamma)
            - 0.002697 * math.cos(3 * gamma) + 0.001480 * math.sin(3 * gamma))

    lat_r = math.radians(max(-89.0, min(89.0, lat)))
    cos_ha = (math.cos(math.radians(90.833)) / (math.cos(lat_r) * math.cos(decl))
              - math.tan(lat_r) * math.tan(decl))
    cos_ha = max(-1.0, min(1.0, cos_ha))
    ha = math.degrees(math.acos(cos_ha))

    rise = 720.0 - 4.0 * (lon + ha) - eqtime + tz_hours * 60.0
    set_ = 720.0 - 4.0 * (lon - ha) - eqtime + tz_hours * 60.0
    return rise, set_


def day_bounds(lat: float | None, lon: float | None,
               when: _dt.datetime | None = None) -> dict:
    """Sunrise/sunset as unix timestamps for the local day containing *when*."""
    when = when or _dt.datetime.now()
    midnight = when.replace(hour=0, minute=0, second=0, microsecond=0)
    if lat is None or lon is None:
        rise_min, set_min = 7 * 60.0, 19 * 60.0
        source = "clock"
    else:
        rise_min, set_min = sun_times(lat, lon, when)
        source = "solar"

    base = midnight.timestamp()
    return {
        "rise": base + rise_min * 60.0,
        "set": base + set_min * 60.0,
        "source": source,
        "lat": lat,
        "lon": lon,
    }
