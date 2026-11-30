"""The browser view must accrue growth exactly like the terminal view.

Regression cover for the bug where the served city was a still image: the HTTP
handler rebuilt state but nothing ever sampled, and once a sampler thread was
added its SQLite writes failed across threads ("SQLite objects created in a
thread can only be used in that same thread") and were swallowed.
"""

from __future__ import annotations

import threading
import time

from perfcity.app import Session
from perfcity.config import Config
from perfcity.webapp import _sample_loop, build_state


def _session(tmp_path) -> Session:
    cfg = Config(db_path=tmp_path / "city.db", sample_seconds=0.02)
    return Session(cfg, 1234567)


def test_sampler_thread_accrues_growth(tmp_path):
    session = _session(tmp_path)
    try:
        before = sum(state.dp for state in session.states.values())
        stop = threading.Event()
        worker = threading.Thread(
            target=_sample_loop, args=(session, 0.05, stop, 0.0), daemon=True)
        worker.start()
        time.sleep(0.45)
        stop.set()
        worker.join(timeout=3.0)
        after = sum(state.dp for state in session.states.values())
        assert after > before, "server-side sampler never advanced the city"
    finally:
        session.close()


def test_sampled_hours_survive_a_reload(tmp_path):
    session = _session(tmp_path)
    try:
        stop = threading.Event()
        worker = threading.Thread(
            target=_sample_loop, args=(session, 0.05, stop, 0.0), daemon=True)
        worker.start()
        time.sleep(0.35)
        stop.set()
        worker.join(timeout=3.0)
        session.store.save_growth(session.states)

        hours = {k: v.sampled_hours for k, v in session.store.load_growth().items()}
        assert sum(hours.values()) > 0.0, "sampled hours were never persisted"
    finally:
        session.close()


def test_state_reflects_real_telemetry(tmp_path):
    session = _session(tmp_path)
    try:
        session.advance(session.collector.sample())
        state = build_state(session)
        labels = [row[0] for row in state["panel"]]
        # the panel is city state only; live hardware lives in the metres column
        assert labels == ["ZONING", "POPULATION", "LEVELS"], labels
        assert state["meters"], "no live metres"
        assert state["meters"][0]["label"] == "CPU"
        assert state["meters"][0]["value"] >= 0
        assert state["buildings"], "city has no buildings"
        assert state["roads"], "street grid is empty"
    finally:
        session.close()


def test_samples_are_batched_until_flush(tmp_path):
    """One DB write a minute, not one a second: advance() must only buffer."""
    session = _session(tmp_path)
    try:
        for _ in range(5):
            session.advance(session.collector.sample())
        rows = session.store.conn.execute("SELECT COUNT(*) FROM hours").fetchone()[0]
        assert rows == 0, "advance() wrote to SQLite instead of buffering"

        session.flush()
        rows = session.store.conn.execute(
            "SELECT COUNT(*), SUM(n) FROM hours").fetchone()
        assert rows[0] > 0, "flush wrote nothing"
        assert rows[1] >= 5 * len(session.collector.devices) * 0.9
    finally:
        session.close()


def test_hour_average_is_a_true_mean(tmp_path):
    """The stored value must be the mean of the buffered samples, not the last."""
    session = _session(tmp_path)
    try:
        tel = session.collector.sample()
        first = dict(tel.util)
        session.advance(tel)
        session.advance(tel)          # same reading twice -> mean equals it
        session.flush()
        for device_id, util in first.items():
            row = session.store.conn.execute(
                "SELECT util_sum / n FROM hours WHERE device_id = ?",
                (device_id,)).fetchone()
            if row is not None:
                assert abs(row[0] - util) < 0.02, (device_id, row[0], util)
                break
    finally:
        session.close()


def test_new_city_archives_the_old_one_and_reseeds(tmp_path):
    session = _session(tmp_path)
    try:
        session.advance(session.collector.sample())
        session.flush()
        old_seed, old_plan = session.seed, session.plan

        session.new_city()

        assert session.seed != old_seed, "new city kept the old seed"
        assert sum(st.dp for st in session.states.values()) < 1e-6, "growth carried over"
        saves = session.store.list_saves()
        assert len(saves) == 1, saves
        assert saves[0]["seed"] == old_seed
        assert saves[0]["name"].startswith(old_plan.name)
    finally:
        session.close()


def test_distinct_seeds_produce_distinct_cities(tmp_path):
    """The whole 'different every time' promise: seeds must vary the archetype."""
    from perfcity.city.plan import generate

    session = _session(tmp_path)
    try:
        devices = list(session.collector.devices)
        seen = {(generate(seed, devices, 17).archetype,
                 generate(seed, devices, 17).name) for seed in range(40)}
        assert len(seen) >= 8, f"only {len(seen)} distinct cities from 40 seeds"
    finally:
        session.close()


def test_history_page_renders_twentyfour_hour_series(tmp_path):
    import time as _t

    from perfcity.report import render

    session = _session(tmp_path)
    try:
        hour = int(_t.time() // 3600)
        for device in session.collector.devices:
            for back in range(24):
                session.store.add_hour_bulk(device.id, hour - back, 0.5, 1)
        page = render(session.store, session,
                      {k: "#888888" for k in ("core", "memory", "gpu", "disk", "network")})
        assert "<svg" in page, "no chart rendered"
        assert "24h avg" in page and "30d avg" in page
        assert "CPU" in page
        assert "50%" in page, "hourly mean of 0.5 should read as 50%"
    finally:
        session.close()


def test_settings_page_renders_and_lists_saves(tmp_path):
    from perfcity.report import render_settings

    session = _session(tmp_path)
    try:
        session.archive("Test City")
        page = render_settings(session, session.store.list_saves(), "settings saved")
        assert 'name="sample_seconds"' in page
        assert 'name="flush_seconds"' in page
        assert "Test City" in page, "saved cities missing from the page"
        assert "settings saved" in page
    finally:
        session.close()


def test_config_roundtrips_through_save(tmp_path, monkeypatch):
    import perfcity.config as cfgmod

    monkeypatch.setattr(cfgmod, "_config_path", lambda: tmp_path / "config.toml")
    # isolate from the developer's own .env, which now outranks config.toml
    monkeypatch.setenv("PERFCITY_ENV", str(tmp_path / "absent.env"))
    cfg = cfgmod.Config(db_path=tmp_path / "c.db", sample_seconds=2.5, flush_seconds=30.0)
    cfgmod.save(cfg)

    loaded = cfgmod.load()
    assert loaded.sample_seconds == 2.5
    assert loaded.flush_seconds == 30.0


def test_real_env_var_applies_without_dotenv(tmp_path, monkeypatch):
    """A real environment variable must work even when no .env file exists."""
    import perfcity.config as cfgmod

    # pin both optional files to absent paths: the fresh-install / container case
    monkeypatch.setattr(cfgmod, "_config_path", lambda: tmp_path / "absent.toml")
    monkeypatch.setenv("PERFCITY_ENV", str(tmp_path / "absent.env"))
    monkeypatch.setenv("PC_PORT", "8123")
    assert cfgmod.load().port == 8123


def test_env_precedence_real_beats_dotenv_and_legacy(tmp_path, monkeypatch):
    """Precedence: real PC_* > real HM_* > .env PC_* > .env HM_*."""
    import perfcity.config as cfgmod

    monkeypatch.setattr(cfgmod, "_config_path", lambda: tmp_path / "absent.toml")
    env_file = tmp_path / "test.env"
    env_file.write_text("HM_PORT=8000\n", encoding="utf-8")
    monkeypatch.setenv("PERFCITY_ENV", str(env_file))
    # .env alone: the legacy HM_ key still applies
    assert cfgmod.load().port == 8000
    # a real environment variable wins over the .env, new name or not
    monkeypatch.setenv("PC_PORT", "9123")
    assert cfgmod.load().port == 9123


def test_about_page_states_real_constants(tmp_path):
    """The explanation must quote the calibration, not a remembered number."""
    from perfcity.city import growth
    from perfcity.report import render_about

    session = _session(tmp_path)
    try:
        page = render_about(session)
        assert f"{growth.TARGET_DAYS:.0f} days" in page
        assert f"{growth.RATIO:.2f}" in page
        assert f"{growth.LEVELS} levels" in page
        assert "Nothing grows while the program is closed" in page
        assert 'href="/stats"' in page
    finally:
        session.close()


def test_minute_rows_are_stored_and_rolled_into_hours(tmp_path):
    """The DB keeps per-minute means; the hourly row is a roll-up of them."""
    session = _session(tmp_path)
    try:
        for _ in range(3):
            session.advance(session.collector.sample())
        session.flush()

        minutes = session.store.conn.execute(
            "SELECT COUNT(*), SUM(n) FROM minutes").fetchone()
        assert minutes[0] > 0, "no minute rows written"
        assert minutes[1] >= 3 * len(session.collector.devices) * 0.9

        # every hour row must equal the sum of its minutes, not a separate tally
        mismatch = session.store.conn.execute(
            "SELECT COUNT(*) FROM hours h JOIN "
            "(SELECT device_id, minute/60 AS hr, SUM(util_sum) us, SUM(n) nn "
            " FROM minutes GROUP BY device_id, minute/60) m "
            "ON m.device_id = h.device_id AND m.hr = h.hour "
            "WHERE ABS(m.us - h.util_sum) > 1e-6 OR m.nn != h.n").fetchone()[0]
        assert mismatch == 0, f"{mismatch} hour rows disagree with their minutes"
    finally:
        session.close()


def test_page_substitutes_every_placeholder(tmp_path):
    """Template tokens must not leak into the served JS.

    `__BUILD__` used to match inside `window.__BUILD__`, producing
    `window.31c1e748 = ...` — a syntax error that killed the whole script while
    the server happily returned 200.
    """
    from perfcity.webapp import page

    session = _session(tmp_path)
    try:
        html = page(build_state(session), 3)
        for token in ("__TITLE__", "__TITLE_UP__", "__SEED__", "__BOOT__",
                      "__POLL__", "__BUILD_TOKEN__", "__REFRESH__"):
            assert token not in html, f"unsubstituted placeholder {token}"
        assert 'window.__BUILD__ = "' in html
        assert "window.__POLL_MS" in html
    finally:
        session.close()


def test_settings_inputs_sit_on_their_step_grid(tmp_path):
    """min= sets the step base: min="0.01" + step="1" made 12.0 invalid, which
    silently blocked every submit and forced the user to retype all fields."""
    import re

    from perfcity.report import render_settings

    session = _session(tmp_path)
    try:
        page = render_settings(session, [], None)
        for tag in re.findall(r"<input[^>]*type=\"number\"[^>]*>", page):
            if "required" not in tag:
                continue
            step = re.search(r'step="([\d.]+)"', tag)
            mini = re.search(r'min="([\d.]+)"', tag)
            value = re.search(r'value="([\d.]+)"', tag)
            if not (step and mini and value):
                continue
            s_, m_, v_ = float(step.group(1)), float(mini.group(1)), float(value.group(1))
            # value must be on the grid the browser will validate against
            assert abs(((v_ - m_) / s_) - round((v_ - m_) / s_)) < 1e-6, (tag, "off step grid")
    finally:
        session.close()


def test_target_days_rebuilds_the_ladder(tmp_path):
    """The setting was inert: the ladder was built once at import."""
    from perfcity.city import growth as g

    original = g.TARGET_DAYS
    try:
        g.configure(90.0)
        full_90 = g.FULL_DP
        g.configure(7.0)
        assert g.FULL_DP < full_90
        assert abs(g.days_to_full(0.5) - 7.0) < 0.05
        # a full city in a week means level 1 arrives within a couple of hours
        assert g.THRESHOLDS[1] < 2.0
    finally:
        g.configure(original)


def test_no_duplicate_render_functions_in_page():
    """A later duplicate silently overrides the one you just edited.

    This bit twice: a stale drawBuilding/roofDetail kept drawing flat triangle
    roofs and floating sign bars after the rewrite was already in the file.
    """
    import re

    from perfcity.webapp import PAGE

    names = re.findall(r"^function ([A-Za-z_$][\w$]*)\(", PAGE, re.M)
    dupes = {n for n in names if names.count(n) > 1}
    assert not dupes, f"duplicate function definitions: {sorted(dupes)}"


def test_custom_city_name_overrides_the_seed_name(tmp_path):
    from perfcity.webapp import build_state

    session = _session(tmp_path)
    try:
        generated = build_state(session)["name"]
        assert generated, "no generated name"

        session.store.set_meta("city_name", "New Corby")
        assert build_state(session)["name"] == "New Corby"

        session.store.set_meta("city_name", "")       # blank = back to generated
        assert build_state(session)["name"] == generated
    finally:
        session.close()


def test_apply_settings_toggles_keep_screen_on(monkeypatch, tmp_path):
    """The settings POST flips keep_screen_on and talks to screenkeep."""
    import tomllib

    from perfcity import config as cfgmod
    from perfcity import screenkeep
    from perfcity import webapp

    calls = []
    monkeypatch.setattr(screenkeep, "apply", lambda on: calls.append(on) or True)
    monkeypatch.setattr(cfgmod, "_config_path", lambda: tmp_path / "config.toml")

    session = _session(tmp_path)
    try:
        # checkbox present -> on, and persisted to config.toml
        webapp.apply_settings(session, {"keep_screen_on": ["on"], "daylight": ["night"]})
        assert session.cfg.keep_screen_on is True
        assert calls[-1] is True
        written = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
        assert written["app"]["keep_screen_on"] is True

        # checkbox absent -> off (browsers omit unchecked boxes)
        webapp.apply_settings(session, {"daylight": ["auto"]})
        assert session.cfg.keep_screen_on is False
        assert calls[-1] is False
    finally:
        session.close()


def test_settings_checkbox_reflects_state(tmp_path):
    """The settings page shows the keep-screen-on box checked only when it's on."""
    from perfcity.report import render_settings

    session = _session(tmp_path)
    try:
        session.cfg.keep_screen_on = True
        page = render_settings(session, session.store.list_saves(), "settings saved")
        assert 'name="keep_screen_on" value="on" checked' in page

        session.cfg.keep_screen_on = False
        page = render_settings(session, session.store.list_saves())
        assert 'value="on" checked' not in page
    finally:
        session.close()
