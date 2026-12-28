"""Airport weather reports (METAR) and what the US National Weather Service decoded from them. Public domain.

  python make.py            writes search, gate and sealed cases from three separate groups of airports
  python make.py --everywhere
                            writes everywhere.jsonl: the latest report of every airport, without answers, for evalc rules
  python make.py --after 2026-12-28T10:18
                            writes sealed-fresh.jsonl from reports issued after that time (UTC). Give the time a program
                            was finished, and no one can have seen them when they wrote it.
"""
import calendar, csv, gzip, io, json, sys, time, urllib.request
GROUPS = {
 "search": "KJFK KORD KATL KDEN KSEA KMIA KBOS KPHX KMSP KDFW EGLL LFPG EDDF LEMD LIRF EHAM ESSA EFHK UUEE LTFM VIDP VABB WSSS RJTT RKSI ZBAA VHHH YSSY NZAA FACT HKJK DNMM SBGR SAEZ SCEL MMMX CYYZ CYVR PANC PHNL",
 "gate": "KSFO KLAX KIAH KDTW KSLC EIDW EGCC LSZH LOWW EPWA ENGM BIKF VOBL VECC WMKK VTBS RJBB ZSPD YMML FAOR HECA SKBO CYUL PAFA",
 "sealed": "KBWI KMCO KCLT KBUF KABQ KPDX KMSY KOMA EGPH LFMN EDDM LEBL LIMC EKCH ENBR EFRO LKPR LHBP LGAV UKBB OMDB OTHH OPKC VOMM VCBI VVTS RPLL WIII RCTP RJCC ZGGG YBBN YPPH NZWN FALE GMMN DGAA SBBR SPJC MPTO CYYC CYHZ PABR PGUM"}
def fetch(ids, hours):
    u = f"https://aviationweather.gov/api/data/metar?ids={','.join(ids)}&format=json&hours={hours}"
    with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "evalc"}), timeout=60) as r: return json.load(r)
def case(m):
    num = lambda k: None if m.get(k) is None else m[k]
    v = m.get("visib"); d = m.get("wdir")
    return {"id": f"{m['icaoId']}-{m['obsTime']}", "input": {"report": m["rawOb"]}, "answer": {
        "wind_from": None if d is None else str(d), "wind_knots": num("wspd"), "gust_knots": num("wgst"),
        "visibility_miles": None if v in (None, "") else str(v), "temperature_c": num("temp"), "dewpoint_c": num("dewp"),
        "pressure_hpa": num("altim")}}
def write(name, group, hours, every, after=0):
    ids, seen, out = GROUPS[group].split(), set(), []
    for i in range(0, len(ids), 12):
        by = {}
        for m in fetch(ids[i:i+12], hours):
            if m.get("rawOb") and m["obsTime"] > after: by.setdefault(m["icaoId"], []).append(m)
        for ms in by.values():
            for m in ms[::every]:
                c = case(m)
                if c["id"] not in seen: seen.add(c["id"]); out.append(c)
        time.sleep(1)
    out.sort(key=lambda c: c["id"]); open(f"{name}.jsonl", "w").write("".join(json.dumps(c) + "\n" for c in out)); print(name, len(out))
if __name__ == "__main__":
    if "--everywhere" in sys.argv:
        r = urllib.request.Request("https://aviationweather.gov/data/cache/metars.cache.csv.gz", headers={"User-Agent": "evalc"})
        rows = csv.DictReader(io.StringIO(gzip.decompress(urllib.request.urlopen(r, timeout=60).read()).decode()))
        out = [json.dumps({"id": x["station_id"], "input": {"report": x["raw_text"].strip()}}) for x in rows]
        open("everywhere.jsonl", "w").write("\n".join(out) + "\n"); print("everywhere", len(out)); sys.exit()
    if "--after" in sys.argv:
        t = calendar.timegm(time.strptime(sys.argv[-1], "%Y-%m-%dT%H:%M")); write("sealed-fresh", "sealed", min(120, int((time.time() - t) / 3600) + 2), 1, t)
    else:
        for g in GROUPS: write(g, g, 120, 6)
