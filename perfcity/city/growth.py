"""Growth ladder and pacing.

Product constraints this encodes:

* **No backfill.** Development points accrue only from real samples, so time
  spent with the app closed is simply lost — closing it never pays.
* **~1 month of continuous running to a full city.** With a geometric ladder
  the whole ladder costs ~470 dp; at the reference utilisation of 0.5 the rate
  is 0.65 dp/h, so 470 / 0.65 = 723 hours = 30 days.
* **Diminishing returns.** Each level costs 35% more than the previous one, so
  early gains are visible and the last floors are earned.
* **Idle machines still grow**, at 30% speed, so the city is never stuck.

Calibration knobs live here and nowhere else. Changing ``TARGET_DAYS`` rebuilds
the ladder so that a full city still takes that long at ``REFERENCE_UTIL``.
"""

from __future__ import annotations

from bisect import bisect_right

LEVELS = 12                 # floors per building, 0 = empty plot
RATIO = 1.35                # each level costs 35% more than the last
REFERENCE_UTIL = 0.50       # utilisation the TARGET_DAYS figure is quoted at
TARGET_DAYS = 30.0
IDLE_FLOOR = 0.30           # fraction of full speed when the machine is idle


def _ladder(target_days: float = TARGET_DAYS) -> list[float]:
    """Cumulative dp thresholds for levels 0..LEVELS."""
    # cost of level 1 chosen so the whole ladder fills in target_days at
    # REFERENCE_UTIL, with the geometric ramp already applied.
    speed = IDLE_FLOOR + (1.0 - IDLE_FLOOR) * REFERENCE_UTIL
    full = target_days * 24.0 * speed
    geometric = sum(RATIO ** i for i in range(LEVELS))
    first = full / geometric
    thresholds, total = [0.0], 0.0
    for i in range(LEVELS):
        total += first * (RATIO ** i)
        thresholds.append(total)
    return thresholds


THRESHOLDS = _ladder()
FULL_DP = THRESHOLDS[-1]


def configure(target_days: float) -> None:
    """Rebuild the ladder for a different target.

    Without this the `target_days` setting was inert: THRESHOLDS was computed
    once at import, so changing the value in Settings did nothing at all.
    Existing development points keep their value and are re-mapped onto the new
    ladder, so shortening the target immediately promotes districts.
    """
    global TARGET_DAYS, THRESHOLDS, FULL_DP
    TARGET_DAYS = float(target_days)
    THRESHOLDS = _ladder(TARGET_DAYS)
    FULL_DP = THRESHOLDS[-1]


def level_of(dp: float) -> int:
    return min(LEVELS, bisect_right(THRESHOLDS, max(0.0, dp)) - 1)


def progress_of(dp: float) -> float:
    return min(1.0, max(0.0, dp) / FULL_DP)


def speed(util: float, bias: float = 1.0) -> float:
    """Development points per hour at a given utilisation (0..1)."""
    u = min(1.0, max(0.0, util))
    return (IDLE_FLOOR + (1.0 - IDLE_FLOOR) * u) * bias


def gain(dp: float, util: float, dt_hours: float, bias: float = 1.0) -> float:
    """Advance one building. Call only from a real sample: this is the anti-backfill rule."""
    return dp + speed(util, bias) * max(0.0, dt_hours)


def days_to_full(util: float, bias: float = 1.0) -> float:
    rate = speed(util, bias) * 24.0
    return FULL_DP / rate if rate > 0 else float("inf")
