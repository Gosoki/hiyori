"""When an earthquake's waves arrive: P and S travel times for the EEW screen.

A 緊急地震速報 is worth having for the seconds before the shaking starts, so the
screen counts them down for the tablet's own city and draws both wave fronts. The
times come from 気象庁's JMA2001 travel-time table (sea level), thinned to the grid
below: within ~0.1 s of the full table on average, 0.9 s at worst — far less than the
uncertainty of an early hypocentre.
"""
import bisect
import datetime
import math

JST = datetime.timezone(datetime.timedelta(hours=9))

DEPTHS = (0, 10, 20, 30, 40, 60, 80, 100, 150, 200, 300, 400, 500, 700)   # km
KM = (0, 20, 40, 60, 80, 100, 150, 200, 250, 300, 400, 500, 600, 700, 850, 1000)   # epicentral distance
P_TIMES = (                       # seconds; one row per depth, one column per distance
    (0, 4, 7.5, 10.9, 14.3, 17.7, 25.7, 32.7, 39.3, 45.8, 58.6, 71.3, 84, 96.5, 115.4, 134.1),
    (1.8, 3.9, 7.2, 10.5, 13.8, 17, 24.7, 31.6, 38.1, 44.6, 57.4, 70.1, 82.7, 95.3, 114.1, 132.8),
    (3.4, 4.8, 7.5, 10.5, 13.6, 16.7, 23.9, 30.7, 37.2, 43.6, 56.4, 69.1, 81.7, 94.3, 113.1, 131.8),
    (4.9, 5.8, 8.1, 10.7, 13.6, 16.4, 23.3, 30, 36.4, 42.9, 55.6, 68.3, 80.9, 93.5, 112.3, 131),
    (6.3, 7, 8.8, 11.1, 13.7, 16.4, 23, 29.5, 36, 42.4, 55.1, 67.8, 80.4, 92.9, 111.7, 130.4),
    (8.9, 9.3, 10.6, 12.4, 14.6, 16.9, 23, 29.3, 35.7, 42, 54.6, 67.2, 79.8, 92.4, 111.1, 129.6),
    (11.4, 11.7, 12.7, 14.2, 16, 18, 23.7, 29.7, 35.8, 42.1, 54.6, 67.1, 79.6, 92, 110.6, 129.1),
    (13.9, 14.2, 15, 16.2, 17.7, 19.5, 24.7, 30.4, 36.3, 42.4, 54.7, 67, 79.4, 91.8, 110.2, 128.5),
    (20.2, 20.3, 20.8, 21.7, 22.7, 24.1, 28.2, 33.1, 38.4, 44, 55.6, 67.4, 79.4, 91.5, 109.5, 127.5),
    (26.3, 26.4, 26.8, 27.4, 28.2, 29.2, 32.6, 36.7, 41.4, 46.4, 57.2, 68.5, 80, 91.7, 109.2, 126.8),
    (38.1, 38.2, 38.5, 38.9, 39.4, 40.1, 42.4, 45.4, 49, 53.1, 62.2, 72.1, 82.5, 93.3, 109.8, 126.4),
    (49.6, 49.6, 49.8, 50.1, 50.5, 51, 52.7, 55, 57.8, 61.1, 68.7, 77.3, 86.6, 96.3, 111.5, 127.1),
    (60.4, 60.4, 60.6, 60.8, 61.1, 61.5, 62.8, 64.6, 66.9, 69.5, 75.9, 83.2, 91.4, 100.1, 113.8, 128.1),
    (80, 80, 80.1, 80.3, 80.4, 80.7, 81.6, 82.8, 84.3, 86.1, 90.6, 96, 102.1, 108.9, 119.8, 131.5),
)
S_TIMES = (
    (0, 6.7, 12.7, 18.5, 24.3, 30, 43.9, 56.3, 68, 79.4, 102, 124.5, 147, 169.5, 203.1, 236.7),
    (3, 6.7, 12.2, 17.9, 23.5, 29.1, 42.4, 54.5, 66, 77.4, 100, 122.6, 145, 167.5, 201.1, 234.7),
    (5.8, 8.1, 12.8, 18, 23.3, 28.5, 41.2, 53.1, 64.5, 75.9, 98.5, 121, 143.5, 165.9, 199.5, 233.1),
    (8.3, 10, 13.8, 18.4, 23.3, 28.2, 40.3, 51.9, 63.3, 74.7, 97.3, 119.8, 142.2, 164.7, 198.3, 231.9),
    (10.7, 12, 15.1, 19.1, 23.6, 28.2, 39.8, 51.2, 62.6, 73.9, 96.5, 118.9, 141.4, 163.8, 197.4, 231),
    (15.3, 16.1, 18.3, 21.5, 25.2, 29.3, 40, 51.1, 62.3, 73.5, 96, 118.4, 140.8, 163.2, 196.8, 230.3),
    (19.8, 20.4, 22.1, 24.7, 27.8, 31.4, 41.3, 52, 62.9, 73.9, 96.1, 118.4, 140.7, 163.1, 196.4, 229.6),
    (24.3, 24.8, 26.2, 28.3, 31, 34.1, 43.2, 53.3, 63.9, 74.6, 96.5, 118.6, 140.7, 162.8, 196, 228.9),
    (35.5, 35.8, 36.7, 38.1, 40.1, 42.4, 49.7, 58.3, 67.8, 77.7, 98.4, 119.6, 141.1, 162.6, 195, 227.3),
    (46.5, 46.7, 47.3, 48.4, 49.9, 51.7, 57.6, 65, 73.3, 82.3, 101.5, 121.7, 142.4, 163.3, 194.8, 226.3),
    (67.8, 68, 68.4, 69.1, 70.1, 71.3, 75.4, 80.8, 87.2, 94.5, 110.7, 128.5, 147.3, 166.6, 196.2, 226.1),
    (88.4, 88.5, 88.9, 89.4, 90.1, 91, 94, 98.2, 103.2, 109.1, 122.7, 138.1, 154.8, 172.4, 199.7, 227.7),
    (108, 108.1, 108.3, 108.7, 109.2, 109.9, 112.3, 115.6, 119.6, 124.4, 135.8, 149, 163.6, 179.3, 204, 229.7),
    (143.4, 143.4, 143.6, 143.8, 144.2, 144.6, 146.2, 148.4, 151.1, 154.4, 162.4, 172.1, 183.2, 195.3, 215.1, 236.2),
)
DEFAULT_DEPTH = 10       # km, while JMA has not fixed one


def _row(table, depth):
    """The table's row for `depth` (interpolated): seconds at each distance in KM."""
    d = min(max(depth, DEPTHS[0]), DEPTHS[-1])
    i = min(bisect.bisect_right(DEPTHS, d), len(DEPTHS) - 1) - 1
    f = (d - DEPTHS[i]) / (DEPTHS[i + 1] - DEPTHS[i])
    return [round(a + (b - a) * f, 1) for a, b in zip(table[i], table[i + 1])]


def _at(row, km):
    """Seconds at `km` from a _row(), or None beyond the table."""
    if km > KM[-1]:
        return None
    j = min(bisect.bisect_right(KM, km), len(KM) - 1) - 1
    f = (km - KM[j]) / (KM[j + 1] - KM[j])
    return row[j] + (row[j + 1] - row[j]) * f


def distance_km(lat1, lon1, lat2, lon2):
    a, b = math.radians(lat1), math.radians(lat2)
    h = math.sin((b - a) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(h))


def _reaches(magnitude, depth, km):
    """Could anyone feel it there at all? Decides only whether a countdown is worth
    showing (M4 in Kumamoto must not count down to nothing in Tokyo), never what the
    screen says about strength. The attenuation 気象庁's EEW uses (司・翠川 1999, on
    average ground), with a margin; an unknown magnitude counts as yes."""
    if not isinstance(magnitude, (int, float)) or magnitude < 0:
        return True
    mw = magnitude - 0.171
    x = max(math.hypot(km, depth) - 10 ** (0.5 * mw - 1.85) / 2, 3)
    pgv = 10 ** (0.58 * mw + 0.0038 * depth - 1.29 - math.log10(x + 0.0028 * 10 ** (0.5 * mw)) - 0.002 * x)
    return 2.68 + 1.72 * math.log10(pgv * 0.9 * 1.4) >= 0.0


def wave(event, cities):
    """What the EEW screen needs to follow the waves, or None when the report has no
    usable hypocentre (仮定震源要素, no coordinates, no time):

      origin   epoch seconds of the quake
      km, p, s seconds after the origin at which each front reaches each distance
      arrive   {city id: seconds after the origin until the S wave} where it may be felt
    """
    h = event.get("hypocenter") or {}
    lat, lon, depth, magnitude = (h.get(k) for k in ("latitude", "longitude", "depth", "magnitude"))
    if event.get("assumed") or not all(isinstance(v, (int, float)) for v in (lat, lon)) \
            or not (-90 < lat < 90 and -180 < lon <= 180):
        return None
    try:
        origin = datetime.datetime.strptime(event.get("originTime") or "", "%Y/%m/%d %H:%M:%S")
    except ValueError:
        return None
    if not isinstance(depth, (int, float)) or depth < 0:
        depth = DEFAULT_DEPTH
    p, s = _row(P_TIMES, depth), _row(S_TIMES, depth)
    arrive = {}
    for c in cities:
        km = distance_km(lat, lon, c["lat"], c["lon"])
        t = _at(s, km)
        if t is not None and _reaches(magnitude, depth, km):
            arrive[c["id"]] = round(t, 1)
    return {"origin": origin.replace(tzinfo=JST).timestamp(), "km": list(KM), "p": p, "s": s, "arrive": arrive}
