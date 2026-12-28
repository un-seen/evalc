"""Follow one airliner from its position reports: flight phase and landings so far.

Phase is the altitude change from a minute before the report to a minute after it.
The minute before is rebuilt from the last report; the minute after is not visible, so
it is projected from the climb rate, and calls near the threshold, or level calls where
a change of level is common, are held.
Landings are counted when a flying aircraft is next heard on the ground, or when a
silent gap leaves far more time than the distance needs.
"""
from math import atan2, cos, degrees, hypot, radians

MOVE = 500          # ft over the two minutes that separates level from climb or descend
SURE_MOVE = 750     # accept climb or descend at or beyond this
SURE_LEVEL = 230    # accept level at or below this
CRUISE_FT = 16000   # below this a level stretch is usually a short step
STEPPED_FT = 700    # this far below the top of the flight, the descent has begun
STIR_KNOTS = 10     # a speed change like this between reports often comes with a new level
STIR_DEGREES = 5    # and so does a turn
STIR_RATE = 120     # and a climb rate that is not quite zero
FRESH_GAP = 200     # s; a longer gap says nothing about the minute before


def num(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def distance_km(a, b):
    if None in (a["lat"], a["lon"], b["lat"], b["lon"]):
        return None
    dlon = (b["lon"] - a["lon"] + 180) % 360 - 180
    x = radians(dlon) * cos(radians((a["lat"] + b["lat"]) / 2))
    return 6371 * hypot(x, radians(b["lat"] - a["lat"]))


def bearing(a, b):
    km = distance_km(a, b)
    if km is None or km < 3:
        return None
    dlon = (b["lon"] - a["lon"] + 180) % 360 - 180
    return degrees(atan2(dlon * cos(radians((a["lat"] + b["lat"]) / 2)), b["lat"] - a["lat"]))


def stirring(p, e, mem):
    """True when a level aircraft shows signs that it is about to change level."""
    if (mem.get("top") or e["alt"]) - e["alt"] > STEPPED_FT or abs(e["rate"]) >= STIR_RATE:
        return True
    if p is None or p["alt"] is None or e["t"] - p["t"] > FRESH_GAP:
        return False
    if p["speed"] is not None and e["speed"] is not None and abs(e["speed"] - p["speed"]) >= STIR_KNOTS:
        return True
    a, b = mem.get("bearing"), bearing(p, e)
    return a is not None and b is not None and abs((b - a + 180) % 360 - 180) >= STIR_DEGREES


def past_minute(p, e):
    """Estimates of the altitude change over the last minute, by two paths between the reports."""
    dt = (e["t"] - p["t"]) / 60
    d = e["alt"] - p["alt"]
    if dt <= 1:
        return [d / dt if dt > 0.3 else e["rate"] or 0]
    r0, r1 = p["rate"], e["rate"]
    if r0 is None or r1 is None:
        return [d / dt]
    s, m0, m1 = 1 - 1 / dt, r0 * dt, r1 * dt
    smooth = e["alt"] - ((2*s**3 - 3*s*s + 1) * p["alt"] + (s**3 - 2*s*s + s) * m0
                         + (3*s*s - 2*s**3) * e["alt"] + (s**3 - s*s) * m1)
    kink = d / dt                       # keeps the old rate, then switches to the new one
    if r0 != r1:
        t = (d - r1 * dt) / (r0 - r1)
        if 0 <= t <= dt:
            now = min(1, dt - t)
            kink = r1 * now + r0 * (1 - now)
    return [smooth, kink]


def phase(p, e, mem):
    """(phase, accept) for a report from the air."""
    rate, alt = e["rate"], e["alt"]
    fresh = p is not None and p["alt"] is not None and 0 < e["t"] - p["t"] <= FRESH_GAP
    if rate is None:
        if not fresh:
            return "level", False
        rate = past_minute(p, e)[0]
        x = 2 * rate
        return ("climb" if x > MOVE else "descend" if x < -MOVE else "level"), abs(x) > 2000
    past = past_minute(p, e) if fresh else [rate]
    totals = [v + rate for v in past]
    x = sum(totals) / len(totals)
    name = "climb" if x >= MOVE else "descend" if x <= -MOVE else "level"
    if name != "level":
        sure = all(abs(v) >= SURE_MOVE and v * x > 0 for v in totals)
        if not fresh:
            sure = abs(rate) >= 500
        elif (alt - p["alt"]) * rate <= 0 and abs(rate) > 250:
            sure = False                # the climb rate disagrees with the altitudes
        return name, sure
    sure = all(abs(v) <= SURE_LEVEL for v in totals) and abs(rate) <= 250 and alt >= CRUISE_FT
    if p is not None and p["alt"] is not None and not fresh and abs(alt - p["alt"]) > 100:
        sure = False                    # levelled off somewhere in the gap
    return name, sure and not stirring(p, e, mem)


def landed(p, e):
    """(landings between two reports, sure)."""
    dt, km = e["t"] - p["t"], distance_km(p, e)
    was_ground, ground = p["alt"] is None, e["alt"] is None
    if km is None:
        return (1 if ground and not was_ground else 0), dt < 900
    slack = dt - km / 0.23              # s left over after flying straight at 450 kt
    if was_ground and ground:
        return (1, slack < 7200) if km > 40 else (0, dt < 14400)
    if ground:
        low = p["alt"] < 10000 and (p["rate"] or 0) < 0
        return (2, False) if low and km > 200 else (1, slack < 14400)
    if was_ground:
        if km > 200 and slack > 2400 and (e["rate"] or 0) > 300 and e["alt"] < 15000:
            return 1, False             # took off, landed elsewhere, took off again
        return 0, km < 200 or slack < 3600
    if slack < 1200:
        return 0, True
    down = p["alt"] < 15000 and (p["rate"] or 0) <= 300
    up = e["alt"] < 20000 and (e["rate"] or 0) >= 300
    if down and up:
        return (1, slack > 1800) if km < 150 else (2, False)
    pace = km / 1.852 / (dt / 3600)     # kt
    if pace > 280:
        return 0, True
    if slack < 2400:
        return 0, False
    return 1, False


def step(state, event):
    mem = (state or {}).get("memory") or {}
    p = mem.get("last")
    e = {"t": num(event.get("seconds")) or 0, "lat": num(event.get("lat")), "lon": num(event.get("lon")),
         "alt": num(event.get("altitude_ft")), "rate": num(event.get("climb_rate_fpm")),
         "speed": num(event.get("speed_knots"))}
    n, sure = mem.get("landings", 0), mem.get("sure", True)
    if p is not None:
        more, ok = landed(p, e)
        n, sure = n + more, sure and ok     # a doubtful count stays doubtful
    if e["alt"] is None:
        name, accept, top, way = "ground", True, None, None
    else:
        name, accept = phase(p, e, mem)
        top = max(e["alt"], mem.get("top") or 0) if n == mem.get("landings", 0) else e["alt"]
        way = bearing(p, e) if p and e["t"] - p["t"] <= FRESH_GAP else None
    return {"phase": {"value": name, "accept": accept}, "landings": {"value": n, "accept": sure},
            "memory": {"last": e, "landings": n, "sure": sure, "top": top, "bearing": way}}
