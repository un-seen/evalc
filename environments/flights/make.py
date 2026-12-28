"""Airline flights from adsb.lol, https://github.com/adsblol/globe_history_2026, Open Database License 1.0.

  python make.py            downloads 200 MB from the middle of three days (600 MB) and makes the cases
  python make.py FOLDER     uses DAY.part files already in FOLDER

A case is up to four hours of one airliner, one report every 90 seconds. The answers come from the full record, which has a report every few seconds
and the aircraft's own "on the ground" switch. A report sent from the ground carries no altitude, so where one is received the program can tell. In most cases some reports are taken out:
  low     nothing is heard below a certain height, as with a distant receiver, so a landing is never seen
  gaps    nothing at all is heard for 5 to 25 minutes, once or twice, wherever the aircraft is
Each set has its own day and its own aircraft. Only aircraft with an airline flight number are used, and no case says which aircraft or flight it is."""
import gzip, hashlib, json, math, os, random, re, sys, tarfile, tempfile, urllib.request
URL = "https://github.com/adsblol/globe_history_2026/releases/download/v2026.{0}-planes-readsb-prod-0/v2026.{0}-planes-readsb-prod-0.tar.aa"
SETS = {"search": ("12.13", 220), "gate": ("12.20", 100), "sealed": ("12.27", 200)}
EVERY, MOST = 90, 160
def tracks(path):
    f = open(path, "rb"); block = f.read(512)
    while block[257:262] != b"ustar": block = f.read(512)      # the slice starts in the middle of a file too
    f.seek(-512, 1)
    try:
        with tarfile.open(fileobj=f, mode="r|") as t:
            for m in t:
                if m.isfile() and "trace_full" in m.name:
                    b = t.extractfile(m).read(); yield json.loads(gzip.decompress(b) if b[:2] == b"\x1f\x8b" else b)
    except (tarfile.ReadError, EOFError): return      # the slice ends in the middle of a file
def miles(a, b):
    p, q = math.radians(a[1]), math.radians(b[1]); x = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(b[2] - a[2]) / 2) ** 2
    return 3440 * 2 * math.asin(math.sqrt(x))
def stretches(points):
    """Cuts a day where the record cannot say whether the aircraft landed."""
    out = [[]]
    for p in points:
        if out[-1]:
            q = out[-1][-1]; gap, far = p[0] - q[0], miles(p, q)
            if q[3] == p[3] == "ground": sure = far < 3
            elif "ground" in (q[3], p[3]): sure = gap < 120
            else: sure = gap < 120 or (min(q[3], p[3]) > 10000 and far / (gap / 3600) > 300)
            if not sure: out.append([])
        out[-1].append(p)
    return out
def segments(s):
    """[(on the ground?, first index, last index)]"""
    out = []
    for i, p in enumerate(s):
        g = p[3] == "ground"
        if out and out[-1][0] == g: out[-1][2] = i
        else: out.append([g, i, i])
    return out
def phase(s, i):
    """What the aircraft did from one minute before this report to one minute after it. None when the record is too thin, or the change too small, to say."""
    if s[i][3] == "ground": return "ground"
    a = b = i
    while a and s[a - 1][3] != "ground" and s[a - 1][0] >= s[i][0] - 60: a -= 1
    while b < len(s) - 1 and s[b + 1][3] != "ground" and s[b + 1][0] <= s[i][0] + 60: b += 1
    if s[b][0] - s[a][0] < 60: return None
    feet = s[b][3] - s[a][3]; return "climb" if feet >= 500 else "descend" if feet <= -500 else "level" if abs(feet) <= 200 else None
def case(s, rnd):
    seg = segments(s)
    if len(seg) < 2 or any(s[j][0] - s[i][0] < 60 for _, i, j in seg[1:-1]): return None      # a switch that flickers
    down = [i for g, i, _ in seg[1:] if g]; turns = [(s[i][0], s[i][3] if s[i][3] != "ground" else s[i - 1][3]) for _, i, _ in seg[1:]]
    kind = rnd.choice(["whole", "low", "low", "gaps", "low+gaps"]); floor = rnd.randrange(1000, 6001, 500) if "low" in kind else None
    t0 = rnd.uniform(s[0][0], max(s[0][0], s[-1][0] - EVERY * MOST)); t1 = t0 + EVERY * MOST; quiet = []
    if "gaps" in kind: quiet = [(g, g + rnd.uniform(300, 1500)) for g in (rnd.uniform(t0, t1) for _ in range(rnd.choice([1, 2])))]
    events, states, last, first_landings = [], [], -1e9, None
    for i, p in enumerate(s):
        if not t0 <= p[0] <= t1 or p[0] - last < EVERY or any(a <= p[0] <= b for a, b in quiet): continue
        if floor:
            if p[3] == "ground": continue
            t, field = min(turns, key=lambda x: abs(x[0] - p[0]))
            if abs(t - p[0]) < 1800 and p[3] - field < floor: continue
        if p[4] is None: continue
        landed = sum(j <= i for j in down)
        if first_landings is None: first_landings, start = landed, p[0]
        last = p[0]; w = phase(s, i)
        events.append({"seconds": round(p[0] - start), "lat": round(p[1], 3), "lon": round(p[2], 3), "altitude_ft": None if p[3] == "ground" else p[3],
                       "speed_knots": round(p[4]), "climb_rate_fpm": None if p[3] == "ground" else p[7]})
        states.append({**({"phase": w} if w else {}), "landings": landed - first_landings})
    if len(events) < 40: return None
    return events, states, kind
def main(folder):
    for name, (day, want) in SETS.items():
        path, out, kinds = os.path.join(folder, day + ".part"), [], {}
        if not os.path.exists(path):
            print("downloading", day); r = urllib.request.Request(URL.format(day), headers={"Range": "bytes=1024000000-1223999999", "User-Agent": "evalc"})
            with urllib.request.urlopen(r) as a, open(path, "wb") as f:
                while b := a.read(1 << 20): f.write(b)
        for a in tracks(path):
            if ["search", "gate", "sealed"][int(hashlib.sha256(a["icao"].encode()).hexdigest(), 16) % 3] != name: continue
            if not any(re.fullmatch(r"[A-Z]{3}\d[A-Z0-9]{0,4}", ((x[8] or {}).get("flight") or "").strip()) for x in a["trace"]): continue
            pts = [x for x in a["trace"] if str(x[9]).startswith("adsb_icao") and x[3] is not None and not x[6] & 1]
            rnd = random.Random(day + a["icao"]); s = max(stretches(pts), key=len)
            c = case(s, rnd) if len(s) > 200 else None
            if c: out.append(c)
        # half the cases have a landing in them, and half do not
        rnd = random.Random(day); rnd.shuffle(out); yes = [c for c in out if c[1][-1]["landings"]]; no = [c for c in out if not c[1][-1]["landings"]]
        pick = yes[:want // 2] + no[:want // 2]; rnd.shuffle(pick)
        for c in pick: kinds[c[2]] = kinds.get(c[2], 0) + 1
        open(name + ".jsonl", "w").write("".join(json.dumps({"id": f"{name}-{i}", "events": e, "states": z}, separators=(",", ":")) + "\n" for i, (e, z, _) in enumerate(pick, 1)))
        print(name, len(pick), "cases from", len(out), "possible,", len(yes), "with a landing;", sum(len(c[0]) for c in pick), "reports;", kinds)
if __name__ == "__main__":
    if len(sys.argv) > 1: main(sys.argv[1])
    else:
        with tempfile.TemporaryDirectory() as d: main(d)
