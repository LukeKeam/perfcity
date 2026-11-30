"""Renderer geometry and storage round-trip."""

from __future__ import annotations

import time

import pytest

from perfcity.city.plan import DISTRICTS, generate
from perfcity.collect.types import (CORE, DISK, GPU, MEMORY, NETWORK, Device)
from perfcity.render import CITY, DISTRICT, CityRenderer, to_ansi, to_html, to_text
from perfcity.store import Store


def devices() -> list[Device]:
    out = [Device(f"core:{i}", CORE, f"Core {i}", group=i // 2) for i in range(8)]
    out.append(Device("mem:0", MEMORY, "RAM", 32))
    out.append(Device("gpu:10DE2504:12113", GPU, "NVIDIA GeForce RTX 3060", 12113))
    out += [Device(f"disk:PhysicalDrive{i}", DISK, f"Drive {i}") for i in range(2)]
    out.append(Device("net:Ethernet", NETWORK, "Ethernet"))
    return out


@pytest.fixture()
def scene():
    plan = generate(4242, devices())
    renderer = CityRenderer(plan, 120, 40)
    levels = {d.id: 6 for d in devices()}
    totals = {d.id: 700.0 for d in devices()}
    detail = {d.id: "62%" for d in devices()}
    util = {d.id: 0.62 for d in devices()}
    return plan, renderer, levels, totals, detail, util


def frame(renderer, levels, totals, detail, util, camera=(CITY, None)):
    return renderer.render(levels, totals, detail, util, camera, time.time())


def test_frame_matches_terminal_geometry(scene):
    _, renderer, levels, totals, detail, util = scene
    cells = frame(renderer, levels, totals, detail, util)
    assert len(cells) == 40
    assert all(len(row) == 120 for row in cells)
    assert all(len(cell) == 3 for cell in cells[0])


def test_city_view_and_district_view_differ(scene):
    plan, renderer, levels, totals, detail, util = scene
    city = to_text(frame(renderer, levels, totals, detail, util, (CITY, None)))
    district = to_text(frame(renderer, levels, totals, detail, util, (DISTRICT, CORE)))
    assert city != district
    assert "district" in district.splitlines()[0]


def test_every_district_renders(scene):
    _, renderer, levels, totals, detail, util = scene
    for kind in DISTRICTS:
        text = to_text(frame(renderer, levels, totals, detail, util, (DISTRICT, kind)))
        assert text.strip()


def test_city_view_is_an_isometric_block_city(scene):
    _, renderer, levels, totals, detail, util = scene
    text = to_text(frame(renderer, levels, totals, detail, util))
    # vertical block edges plus the diamond roof strokes of the iso projection
    assert "\u2502" in text
    assert "/" in text
    # stats panel from the reference art
    assert "POPULATION" in text and "ZONING" in text


def test_labels_and_pipelines_appear(scene):
    plan, renderer, levels, totals, detail, util = scene
    text = to_text(frame(renderer, levels, totals, detail, util))
    assert plan.name in text
    assert "CPU" in text and "GPU" in text


def test_district_view_has_elevations_and_pipelines(scene):
    _, renderer, levels, totals, detail, util = scene
    text = to_text(frame(renderer, levels, totals, detail, util, (DISTRICT, CORE)))
    assert "\u25ba" in text or "\u25c4" in text      # labelled pipelines
    assert "\u2567" in text                            # ground sockets
    assert "\u250c" in text                            # building tops


def test_ansi_output_is_homed_once_with_truecolour(scene):
    _, renderer, levels, totals, detail, util = scene
    ansi = to_ansi(frame(renderer, levels, totals, detail, util))
    assert ansi.count("\x1b[H") == 1
    assert "\x1b[38;2;" in ansi
    assert ansi.endswith("\x1b[0m")


def test_zoom_changes_the_silhouette(scene):
    _, renderer, levels, totals, detail, util = scene
    young = to_text(renderer.render({}, totals, detail, util, (CITY, None), time.time()))
    grown = to_text(renderer.render({d.id: 12 for d in devices()}, totals, detail, util,
                                    (CITY, None), time.time()))
    assert young != grown


def test_tiny_terminal_does_not_crash():
    plan = generate(1, devices())
    renderer = CityRenderer(plan, 40, 14)
    cells = renderer.render({}, {}, {}, {}, (CITY, None), time.time())
    assert len(cells) == 14


def test_html_export_is_self_contained(scene):
    _, renderer, levels, totals, detail, util = scene
    html = to_html(frame(renderer, levels, totals, detail, util), "test")
    assert html.startswith("<!doctype html>")
    assert html.count("<span") > 10


# -- storage --------------------------------------------------------------- #
def test_growth_round_trip(tmp_path):
    store = Store(tmp_path / "city.db")
    try:
        store.register_devices(devices())
        states = store.load_growth()
        assert set(states) == {d.id for d in devices()}
        states["core:0"].dp = 123.5
        states["core:0"].sampled_hours = 4.25
        store.save_growth(states)
        again = store.load_growth()
        assert again["core:0"].dp == pytest.approx(123.5)
        assert again["core:0"].sampled_hours == pytest.approx(4.25)
    finally:
        store.close()


def test_seed_persists_and_can_be_replaced(tmp_path):
    store = Store(tmp_path / "city.db")
    try:
        first = store.city_seed()
        assert store.city_seed() == first
        assert store.city_seed(999) == 999
        assert store.city_seed() == 999
    finally:
        store.close()


def test_hourly_rollup_averages(tmp_path):
    store = Store(tmp_path / "city.db")
    try:
        store.register_devices(devices())
        now = time.time()
        for value in (0.2, 0.4, 0.6):
            store.add_hour("core:0", value, now)
        history = store.recent_history("core:0", 4)
        assert history and history[-1] == pytest.approx(0.4)
    finally:
        store.close()
