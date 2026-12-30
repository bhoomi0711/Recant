"""Airports, and great-circle distances worked out from their positions."""

from __future__ import annotations

from math import asin, cos, radians, sin, sqrt

AIRPORTS: dict[str, tuple[str, float, float]] = {
    "DUB": ("Dublin", 53.421, -6.270), "SNN": ("Shannon", 52.702, -8.925), "ORK": ("Cork", 51.841, -8.491),
    "LHR": ("London", 51.471, -0.454), "AMS": ("Amsterdam", 52.309, 4.764), "CDG": ("Paris", 49.010, 2.548),
    "FRA": ("Frankfurt", 50.033, 8.571), "GVA": ("Geneva", 46.238, 6.109), "BCN": ("Barcelona", 41.297, 2.078),
    "MAD": ("Madrid", 40.472, -3.561), "FCO": ("Rome", 41.800, 12.239), "LIS": ("Lisbon", 38.774, -9.134),
    "VIE": ("Vienna", 48.110, 16.570), "WAW": ("Warsaw", 52.166, 20.967), "ATH": ("Athens", 37.936, 23.944),
    "AGP": ("Malaga", 36.675, -4.499), "JFK": ("New York", 40.640, -73.779), "BOS": ("Boston", 42.364, -71.005),
    "ORD": ("Chicago", 41.979, -87.904), "YYZ": ("Toronto", 43.677, -79.631), "DXB": ("Dubai", 25.253, 55.364),
}
SHORT = ("LHR", "AMS", "CDG", "FRA", "GVA", "BCN", "MAD")
MEDIUM = ("FCO", "LIS", "VIE", "WAW", "ATH", "AGP")
LONG = ("JFK", "BOS", "ORD", "YYZ", "DXB")


def city(code: str) -> str:
    return AIRPORTS[code][0]


def distance_km(a: str, b: str) -> int:
    (_, lat1, lon1), (_, lat2, lon2) = AIRPORTS[a], AIRPORTS[b]
    p1, p2 = radians(lat1), radians(lat2)
    h = sin((p2 - p1) / 2) ** 2 + cos(p1) * cos(p2) * sin(radians(lon2 - lon1) / 2) ** 2
    return round(2 * 6371 * asin(sqrt(h)))
