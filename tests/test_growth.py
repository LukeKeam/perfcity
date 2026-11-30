"""Growth pacing: the 3-month ladder and the no-backfill rule."""

from __future__ import annotations

import pytest

from perfcity import app
from perfcity.city import growth
from perfcity.collect.types import CORE, Device, Telemetry


def test_ladder_fills_in_three_months_at_reference_util():
    assert growth.days_to_full(growth.REFERENCE_UTIL) == pytest.approx(30.0, abs=0.5)


def test_ladder_is_monotonic_and_geometric():
    thresholds = growth.THRESHOLDS
    assert len(thresholds) == growth.LEVELS + 1
    steps = [b - a for a, b in zip(thresholds, thresholds[1:])]
    assert all(step > 0 for step in steps)
    ratios = [b / a for a, b in zip(steps, steps[1:])]
    assert all(r == pytest.approx(growth.RATIO, rel=1e-6) for r in ratios)


def test_idle_machine_still_grows_but_more_slowly():
    assert growth.speed(0.0) == pytest.approx(growth.IDLE_FLOOR)
    assert growth.speed(1.0) == pytest.approx(1.0)
    assert growth.days_to_full(0.0) > growth.days_to_full(1.0) * 3


def test_level_and_progress_bounds():
    assert growth.level_of(0) == 0
    assert growth.level_of(growth.FULL_DP * 2) == growth.LEVELS
    assert growth.progress_of(0) == 0.0
    assert growth.progress_of(growth.FULL_DP) == 1.0


def test_zero_elapsed_time_earns_nothing():
    assert growth.gain(50.0, 1.0, 0.0) == 50.0


class FakeCollector:
    """Stand-in for the hardware layer so the session can be tested hermetically."""

    def __init__(self) -> None:
        self.devices = [Device("core:0", CORE, "Core 0")]

    def sample(self) -> Telemetry:
        return Telemetry(ts=0.0, util={"core:0": 1.0})

    def close(self) -> None:
        pass


def test_closing_the_app_earns_no_progress(monkeypatch, tmp_path):
    """The anti-backfill rule: a 30-day gap must not advance the city at all."""
    from perfcity import config

    monkeypatch.setattr(app, "Collector", FakeCollector)
    cfg = config.Config(db_path=tmp_path / "city.db")

    clock = [1_000.0]
    monkeypatch.setattr(app.time, "monotonic", lambda: clock[0])

    session = app.Session(cfg, 42)
    session.last_sample = clock[0]
    telemetry = session.collector.sample()
    clock[0] += 1.0
    session.advance(telemetry)
    earned = session.states["core:0"].dp
    assert earned > 0

    session.store.save_growth(session.states)
    session.close()

    # Reopen 30 days later: nothing is granted for the time spent closed.
    clock[0] += 30 * 86_400
    reopened = app.Session(cfg)
    try:
        assert reopened.states["core:0"].dp == pytest.approx(earned)
        assert opened_hours(reopened) == pytest.approx(1.0 / 3600.0, rel=0.01)
    finally:
        reopened.close()


def opened_hours(session) -> float:
    return sum(s.sampled_hours for s in session.states.values())


def test_an_hour_of_real_sampling_advances_one_hour(monkeypatch, tmp_path):
    from perfcity import config

    monkeypatch.setattr(app, "Collector", FakeCollector)
    cfg = config.Config(db_path=tmp_path / "city.db")
    clock = [5_000.0]
    monkeypatch.setattr(app.time, "monotonic", lambda: clock[0])

    session = app.Session(cfg, 7)
    session.last_sample = clock[0]
    clock[0] += 3_600.0
    session.advance(session.collector.sample())
    try:
        state = session.states["core:0"]
        expected = growth.speed(1.0, session.plan.bias["core:0"]) * 1.0
        assert state.dp == pytest.approx(expected, rel=1e-6)
        assert state.sampled_hours == pytest.approx(1.0)
    finally:
        session.close()
