"""Famous-city presets: terrain plus the landmarks that identify the place.

Modelled on the landmark rewards of classic city builders — the game placed real monuments
(Eiffel Tower, Statue of Liberty, Empire State, Golden Gate, Sydney Opera House,
Tokyo Tower, Big Ben, Leaning Tower of Pisa, Pyramid) rather than inventing
generic towers. Each preset here pairs a terrain style with a handful of those
landmarks, so a city is recognisable from its silhouette and its water.

`water` styles:
    lake     inland water body plus a stream (the default)
    river    a wide river crossing the plane
    coast    open water along one full edge
    harbour  water on one side with an inlet reaching inland
    canals   a grid of canals (Venice)

`landmarks` are placed as 3x3 lots, in order, along a ring near the centre.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CityStyle:
    key: str
    name: str
    water: str = "lake"
    archetype: str | None = None      # None = let the seed decide
    palette: str | None = None
    landmarks: tuple[str, ...] = ()
    note: str = ""


# Landmark kinds the renderer knows how to draw.
LANDMARKS = {
    "eiffel":        "Eiffel Tower",
    "tokyo_tower":   "Tokyo Tower",
    "opera":         "Opera House",
    "bridge":        "Harbour Bridge",
    "liberty":       "Statue of Liberty",
    "empire":        "Empire State",
    "big_ben":       "Big Ben",
    "pisa":          "Leaning Tower",
    "pyramid":       "Pyramid",
    "colosseum":     "Colosseum",
    "arcology":      "Arcology",
    "marina":        "Marina",
}

CITY_STYLES: tuple[CityStyle, ...] = (
    CityStyle("generic", "Anywhere", "lake", None, None, (), "procedural city"),
    CityStyle("sydney", "Sydney", "harbour", "spires", "cold",
              ("opera", "bridge"), "harbour city with the Opera House and the bridge"),
    CityStyle("paris", "Paris", "river", "radial", "foundry",
              ("eiffel",), "river city built around the tower"),
    CityStyle("newyork", "New York", "coast", "spires", "foundry",
              ("empire", "liberty"), "dense grid on the water"),
    CityStyle("london", "London", "river", "banded", "foundry",
              ("big_ben",), "river city with the clock tower"),
    CityStyle("tokyo", "Tokyo", "harbour", "spires", "dusk",
              ("tokyo_tower",), "harbour megacity"),
    CityStyle("rome", "Rome", "river", "terraced", "foundry",
              ("colosseum",), "low city of stone around the arena"),
    CityStyle("pisa", "Pisa", "river", "radial", "foundry",
              ("pisa",), "small city, one leaning tower"),
    CityStyle("cairo", "Cairo", "river", "terraced", "cold",
              ("pyramid",), "river city beside the pyramids"),
    CityStyle("sanfrancisco", "San Francisco", "harbour", "terraced", "cold",
              ("bridge",), "harbour city on hills, with the bridge"),
    CityStyle("venice", "Venice", "canals", "radial", "foundry",
              ("marina",), "canals instead of streets"),
    CityStyle("rio", "Rio de Janeiro", "coast", "terraced", "cold",
              ("liberty",), "coastline beneath the statue"),
    CityStyle("dubai", "Dubai", "coast", "spires", "cold",
              ("arcology",), "coastline of very tall towers"),
)

BY_KEY = {s.key: s for s in CITY_STYLES}


def get(key: str | None) -> CityStyle:
    return BY_KEY.get(key or "generic", BY_KEY["generic"])
