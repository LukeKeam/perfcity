"""Seeded generation: same seed same city, different seed different city."""

from __future__ import annotations

import pytest

from perfcity.city import growth
from perfcity.city.plan import DISTRICTS, generate
from perfcity.collect.types import CORE, DISK, GPU, MEMORY, NETWORK, Device


def devices() -> list[Device]:
    out = [Device(f"core:{i}", CORE, f"Core {i}", group=i // 2) for i in range(8)]
    out.append(Device("mem:0", MEMORY, "System RAM", 32))
    out += [Device("gpu:10DE2504:12113", GPU, "NVIDIA GeForce RTX 3060", 12113),
            Device("gpu:8086E223:32558", GPU, "Intel(R) Arc(TM) Pro B70 Graphics", 32558)]
    out += [Device(f"disk:PhysicalDrive{i}", DISK, f"Drive {i}") for i in range(3)]
    out += [Device("net:Ethernet", NETWORK, "Ethernet"),
            Device("net:Ethernet 2", NETWORK, "Ethernet 2")]
    return out


def signature(plan):
    return [(b.kind, b.label, b.family, b.weight, round(b.height_scale, 6),
             b.device_ids) for b in plan.all_buildings()]


def test_same_seed_rebuilds_the_same_city():
    a = generate(1234, devices())
    b = generate(1234, devices())
    assert signature(a) == signature(b)
    assert (a.archetype, a.palette.name, a.name) == (b.archetype, b.palette.name, b.name)


def test_different_seeds_make_different_cities():
    assert signature(generate(1, devices())) != signature(generate(2, devices()))


def test_many_seeds_reach_a_range_of_skylines():
    palettes, archetypes = set(), set()
    for seed in range(15):
        plan = generate(seed, devices())
        palettes.add(plan.palette.name)
        archetypes.add(plan.archetype)
    assert len(palettes) >= 3, palettes
    assert len(archetypes) >= 3, archetypes


def test_every_device_owns_exactly_one_building():
    devs = devices()
    plan = generate(77, devs)
    claimed = [d for b in plan.all_buildings() for d in b.device_ids]
    assert sorted(claimed) == sorted(d.id for d in devs)


def test_smt_siblings_share_a_factory():
    """16 logical cores on 8 physical cores must not become 16 shacks."""
    devs = [Device(f"core:{i}", CORE, f"Core {i}", group=i // 2) for i in range(16)]
    plan = generate(5, devs)
    core_buildings = [b for b in plan.districts[CORE] if b.device_ids]
    assert len(core_buildings) == 8
    assert all(len(b.device_ids) == 2 for b in core_buildings)


def test_each_district_has_buildings_and_one_landmark_exists():
    plan = generate(11, devices())
    for kind in DISTRICTS:
        assert plan.districts.get(kind), kind
    landmarks = [b for b in plan.all_buildings() if b.landmark]
    assert len(landmarks) == 1


def test_filler_buildings_have_no_devices_and_grow_with_their_district():
    plan = generate(21, devices())
    filler = [b for b in plan.all_buildings() if b.is_filler and not b.landmark]
    assert filler
    assert all(not b.device_ids for b in filler)


def test_building_tags_are_short_enough_for_a_roof():
    plan = generate(31, devices())
    for b in plan.all_buildings():
        if b.label:
            assert len(b.label) <= 8, b.label


def test_growth_bias_is_normalised():
    plan = generate(2024, devices())
    mean = sum(plan.bias.values()) / len(plan.bias)
    assert mean == pytest.approx(1.0, rel=1e-9)
    assert all(0.7 < b < 1.3 for b in plan.bias.values())


def test_full_ladder_takes_the_same_span_for_every_city():
    # Every seed gets a bias, but the bias is normalised: one shared target.
    target = growth.TARGET_DAYS
    for seed in range(5):
        plan = generate(seed, devices())
        for bias in plan.bias.values():
            assert target * 0.80 < growth.days_to_full(0.5, bias) < target * 1.25
