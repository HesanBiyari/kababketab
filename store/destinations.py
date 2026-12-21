import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def cities_by_province():
    with (Path(__file__).parent / "data" / "iran-cities.json").open(encoding="utf-8") as file:
        return json.load(file)


def location_key(value):
    return "".join(value.translate(str.maketrans("يكى", "یکی")).replace("\u200c", "").split())


def canonical_name(value, choices, prefix):
    key = location_key(value.removeprefix(prefix))
    return next((name for name in choices if location_key(name) == key), value)
