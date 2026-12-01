"""Step 0b: download the per-state road layers (run once, after the curl downloads in the README).

  data/raw/prisecroads/tl_2024_{FIPS}_prisecroads.zip  - Census TIGER 2024 primary + secondary roads
      (secondary, MTFCC S1200 = US / state highways -> the 45 mph tier)
  data/raw/osm_trunk/{ST}.json  - OpenStreetMap highway=trunk ways via the Overpass API
      (divided trunk = expressways -> freeway-equivalent 60 mph; undivided trunk -> 45 mph)

Skips files that already exist, so it can be re-run after an interruption.
"""
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import geopandas as gpd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
TIGER = "https://www2.census.gov/geo/tiger/TIGER2024/PRISECROADS/tl_2024_{}_prisecroads.zip"
OVERPASS = ["https://overpass-api.de/api/interpreter",  # tried in turn when one is busy
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]
UA = {"User-Agent": "zip-to-zip-travel-difficulty (github research script)"}
QUERY = ('[out:json][timeout:600];area["ISO3166-2"="US-{}"]["admin_level"="4"]->.a;'
         'way["highway"="trunk"](area.a);out tags geom;')


def get(urls, data=None, tries=8):
    urls = [urls] if isinstance(urls, str) else urls
    for k in range(tries):
        url = urls[k % len(urls)]
        try:
            req = urllib.request.Request(url, data=data, headers=UA)
            with urllib.request.urlopen(req, timeout=400) as r:
                return r.read()
        except Exception as e:  # rate limits / gateway timeouts: back off and retry
            wait = 10 * (k + 1)
            print(f"    {url.split('/')[2]}: {type(e).__name__}: {e}; retrying in {wait}s", flush=True)
            time.sleep(wait)
    raise RuntimeError(f"failed: {urls[0]}")


def main():
    st = gpd.read_file(RAW / "states.zip").cx[-125:-66.8, 24.3:49.5]
    states = sorted(zip(st.STATEFP, st.STUSPS))
    print(f"{len(states)} states (lower 48 + DC)")

    tdir = RAW / "prisecroads"
    tdir.mkdir(exist_ok=True)
    for fips, abbr in states:
        f = tdir / f"tl_2024_{fips}_prisecroads.zip"
        if not f.exists():
            f.write_bytes(get(TIGER.format(fips)))
    print("TIGER primary/secondary roads: done")

    odir = RAW / "osm_trunk"
    odir.mkdir(exist_ok=True)
    # --reverse: walk states backwards (run a second copy alongside the first to halve the wait)
    for fips, abbr in (states[::-1] if "--reverse" in sys.argv else states):
        f = odir / f"{abbr}.json"
        if f.exists():
            continue
        t = time.time()
        for attempt in range(6):
            servers = OVERPASS[attempt % len(OVERPASS):] + OVERPASS[:attempt % len(OVERPASS)]
            body = get(servers, urllib.parse.urlencode({"data": QUERY.format(abbr)}).encode())
            try:
                d = json.loads(body)
            except ValueError:
                d = {"remark": "error: response was not JSON"}
            if "error" not in d.get("remark", "").lower():
                break
            print(f"    {abbr}: {d['remark'][:120]}; retrying", flush=True)  # don't save partial data
            time.sleep(20)
        else:
            raise RuntimeError(f"{abbr}: Overpass kept failing")
        els = d["elements"]
        keep = [{"tags": {k: w["tags"][k] for k in ("highway", "oneway", "lanes", "ref", "maxspeed", "name")
                          if k in w["tags"]},
                 "geom": [[round(p["lat"], 6), round(p["lon"], 6)] for p in w["geometry"]]}
                for w in els if w.get("type") == "way" and "geometry" in w]
        f.write_text(json.dumps(keep))
        print(f"  OSM trunk {abbr}: {len(keep):,} ways ({time.time() - t:.0f}s)", flush=True)
        time.sleep(5)  # be polite to the public Overpass server
    print("OSM trunk roads: done")


if __name__ == "__main__":
    main()
