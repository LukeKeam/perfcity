"""CLI routing: what a bare invocation does, and what --terminal does.

The browser view is the product; bare ``perfcity`` (or ``python -m perfcity``)
must serve it. Any explicit flag keeps its historical meaning.
"""

from __future__ import annotations

import perfcity.cli as cli
import perfcity.config as cfgmod


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(cfgmod, "_config_path", lambda: tmp_path / "absent.toml")
    monkeypatch.setenv("PERFCITY_ENV", str(tmp_path / "absent.env"))


def test_bare_invocation_serves_the_browser(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    calls: dict = {}

    class _Tel:
        util: dict = {}

    class _Collector:
        devices: list = []

        def sample(self):
            return _Tel()

    class _Store:
        @staticmethod
        def get_meta(key, default=None):
            return default

    class FakeSession:
        seed = 1
        collector = _Collector()
        store = _Store()
        states: dict = {}
        plan = None

        def __init__(self, cfg, seed=None, **kwargs):
            pass

        def close(self):
            pass

    monkeypatch.setattr(cli, "Session", FakeSession)
    monkeypatch.setattr("perfcity.webapp.serve",
                        lambda session, host, port: calls.update(port=port) or 0)

    assert cli.main([]) == 0
    assert calls.get("port") == 9999, "bare invocation did not serve on the default port"


def test_terminal_flag_runs_the_terminal_view(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    calls: dict = {}
    monkeypatch.setattr(cli, "run_live",
                        lambda cfg, seed, duration: calls.update(duration=duration) or 0)

    assert cli.main(["--terminal"]) == 0
    assert calls == {"duration": 0.0}, "--terminal did not route to the live terminal loop"


def test_explicit_serve_flag_still_wins(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    calls: dict = {}

    class _Tel:
        util: dict = {}

    class _Collector:
        devices: list = []

        def sample(self):
            return _Tel()

    class _Store:
        @staticmethod
        def get_meta(key, default=None):
            return default

    class FakeSession:
        seed = 1
        collector = _Collector()
        store = _Store()
        states: dict = {}
        plan = None

        def __init__(self, cfg, seed=None, **kwargs):
            pass

        def close(self):
            pass

    monkeypatch.setattr(cli, "Session", FakeSession)
    monkeypatch.setattr("perfcity.webapp.serve",
                        lambda session, host, port: calls.update(port=port) or 0)

    assert cli.main(["--serve", "8123"]) == 0
    assert calls.get("port") == 8123


def test_explicit_flags_keep_their_meaning(monkeypatch, tmp_path):
    """--once etc. must not be hijacked by the new serve-by-default."""
    _isolate(monkeypatch, tmp_path)
    calls: dict = {}
    monkeypatch.setattr(cli, "run_once", lambda cfg, **kw: calls.update(kw) or "frame")
    monkeypatch.setattr("perfcity.webapp.serve",
                        lambda session, host, port: calls.update(port=port) or 0)

    assert cli.main(["--once"]) == 0
    assert "port" not in calls, "--once started a server"
    assert calls, "--once did not route to run_once"


def test_package_main_module_exists():
    """`python -m perfcity` must work, not just `python -m perfcity.cli`."""
    import perfcity.__main__ as m
    assert callable(m.main)
