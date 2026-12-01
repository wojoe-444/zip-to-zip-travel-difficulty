"""Step 1: build the H3 travel grid for the lower 48 and snap ZCTAs onto it.

Every node is a hex of one kind: 0 land, 1 freeway, 2 water, 3 blocked wilderness.
Speeds: freeway hexes 60 mph (TIGER primary roads + OSM divided trunk roads, i.e. expressways),
highway hexes 45 mph (TIGER secondary roads = US/state highways + other OSM trunk), other land 20 mph.
Outputs (grid/, committed to the repo so nobody else needs the raw downloads):
  cells_r{RES}.parquet    - the hex table, one row per node: cell, lat, lon, kind, speed_mph,
                            is_highway (= freeway), in_wilderness, component, component_size
  zips_r{RES}.parquet     - zip, lat, lon, cell_idx (row in the hex table), snap_miles
  grid_meta_r{RES}.json   - counts and speeds
The routing graphs are derived from the hex table by grid_graph.py (cached in data/).
"""
import json
import re
import sys
import zipfile
from pathlib import Path

import geopandas as gpd
import h3
import numpy as np
import pandas as pd
import shapely
from scipy import sparse
from shapely.geometry import box, mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))  # sibling module (python -I skips this)
from grid_graph import build_graphs  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
OUT = ROOT / "grid"

RES = int(sys.argv[1]) if len(sys.argv) > 1 else 6
HWY_MPH = 60.0  # freeways + expressways
MID_MPH = 45.0  # other US / state highways
LAND_MPH = 20.0  # everything else
LOWER48 = box(-125.0, 24.3, -66.8, 49.5)
EARTH_R_MI = 3958.8


def log(*a):
    print(*a, flush=True)


def cells_from_geom(geom, contain="center"):
    """Cells inside geom. contain='center' (cell center inside) or 'full' (whole cell inside)."""
    out = set()
    geoms = getattr(geom, "geoms", [geom])
    for g in geoms:
        if g.is_empty:
            continue
        out.update(h3.h3shape_to_cells_experimental(h3.geo_to_h3shape(mapping(g)), RES, contain))
    return out


def line_cells(geoms):
    """Every cell a set of lines passes through (lines densified to ~0.3-0.5 km)."""
    coords = shapely.get_coordinates(shapely.segmentize(np.asarray(geoms), 0.005))
    return {h3.latlng_to_cell(lat, lon, RES) for lon, lat in coords}


def osm_trunk():
    """OSM highway=trunk lines split into (divided, undivided). Divided = one-way carriageway or 4+ lanes."""
    div, other = [], []
    for f in sorted((RAW / "osm_trunk").glob("*.json")):
        for w in json.loads(f.read_text()):
            if len(w["geom"]) < 2:
                continue
            t = w["tags"]
            lanes = re.match(r"\d+", t.get("lanes", ""))
            divided = t.get("oneway") in ("yes", "-1", "true", "1") or (lanes and int(lanes.group()) >= 4)
            (div if divided else other).append(shapely.LineString([(lon, lat) for lat, lon in w["geom"]]))
    return div, other


def hav_miles(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R_MI * np.arcsin(np.sqrt(a))


def main():
    # ---- land = lower-48 nation outline (already clipped to shoreline incl. Great Lakes) minus big lakes
    nation = gpd.read_file(RAW / "nation.zip").to_crs(4326)
    land = shapely.intersection(nation.geometry.union_all(), LOWER48)
    lakes = gpd.read_file(RAW / "lakes.zip").to_crs(4326)
    lakes = lakes[lakes.intersects(LOWER48)]
    lakes = lakes[lakes.to_crs(5070).area > 100e6]  # > 100 km^2 only
    log(f"subtracting {len(lakes)} large lakes:", ", ".join(sorted(lakes['name'].dropna().unique())[:40]))
    land = shapely.difference(land, lakes.geometry.union_all())
    land_cells = cells_from_geom(land)
    log(f"land cells: {len(land_cells):,}")

    # ---- wilderness (legally roadless) -> blocked
    wz = zipfile.ZipFile(RAW / "wilderness.zip")
    shp = [n for n in wz.namelist() if n.endswith(".shp")][0]
    wild = gpd.read_file(f"zip://{RAW / 'wilderness.zip'}!{shp}").to_crs(4326)
    wild = wild[wild.intersects(LOWER48)]
    # 'full' containment: only hexes entirely inside wilderness are blocked, so road corridors
    # carved out of wilderness polygons (e.g. Trail Ridge Rd through RMNP) stay drivable
    wild_cells = cells_from_geom(wild.geometry.union_all(), contain="full")
    log(f"wilderness polygons: {len(wild):,} -> cells: {len(wild_cells):,}")

    # ---- freeways (60 mph): TIGER primary roads + OSM divided trunk (expressways)
    roads = gpd.read_file(RAW / "primaryroads.zip").to_crs(4326)
    roads = roads[roads.intersects(LOWER48)]
    trunk_div, trunk_other = osm_trunk()
    prim_cells = line_cells(roads.geometry.values)
    hwy_cells = prim_cells | line_cells(trunk_div)
    log(f"primary road segments: {len(roads):,} -> {len(prim_cells):,} cells; + OSM divided trunk "
        f"{len(trunk_div):,} ways -> freeway cells: {len(hwy_cells):,}")

    # ---- highways (45 mph): TIGER secondary roads (US / state highways) + undivided OSM trunk
    sec = []
    for f in sorted((RAW / "prisecroads").glob("*.zip")):
        g = gpd.read_file(f).to_crs(4326)
        sec.append(g[g.MTFCC == "S1200"].geometry.values)
    sec = np.concatenate(sec)
    mid_cells = (line_cells(sec) | line_cells(trunk_other)) - hwy_cells
    log(f"secondary road segments: {len(sec):,} + undivided OSM trunk {len(trunk_other):,} -> "
        f"45 mph cells: {len(mid_cells):,}")

    # ---- connectivity-only roads (Natural Earth, US secondary highways): a mapped road makes a hex
    # passable (at land speed) even if it's water or wilderness -- fixes the Keys, Outer Banks, Cape Cod
    ne = gpd.read_file(RAW / "ne_roads.zip").to_crs(4326)
    ne = ne[(ne.sov_a3 == "USA") & (ne["type"] != "Ferry Route") & ne.intersects(LOWER48)]
    ne_coords = shapely.get_coordinates(shapely.segmentize(ne.geometry.values, 0.005))
    road_cells = {h3.latlng_to_cell(lat, lon, RES) for lon, lat in ne_coords} - hwy_cells - mid_cells
    log(f"natural earth US roads: {len(ne):,} -> connectivity cells: {len(road_cells):,} "
        f"({len(road_cells - land_cells):,} over water, {len(road_cells & wild_cells):,} in wilderness)")

    # any mapped road makes a hex passable, even over water (bridges, causeways) or inside wilderness
    passable_any = hwy_cells | mid_cells | road_cells
    blocked = (land_cells & wild_cells) - passable_any
    trav = (land_cells - wild_cells) | passable_any

    # ---- water: lakes, bays and sea within ~50 mi of the US coast (not Canadian/Mexican land)
    zone = shapely.intersection(shapely.simplify(land, 0.02).buffer(0.75), LOWER48)
    world = gpd.read_file(RAW / "land.zip").to_crs(4326)
    world_land = shapely.intersection(world.geometry.union_all(), zone)
    world_land = shapely.difference(world_land, lakes.geometry.union_all())  # NE land fills in the Great Lakes
    foreign = shapely.difference(world_land, nation.geometry.union_all())
    water_cells = cells_from_geom(zone) - land_cells - cells_from_geom(foreign) - trav
    log(f"water cells (counterfactual only): {len(water_cells):,}")

    cells = sorted(trav | blocked | water_cells)
    idx = {c: i for i, c in enumerate(cells)}
    n = len(cells)
    kind = np.array([1 if c in hwy_cells else 0 if c in trav else 3 if c in blocked else 2 for c in cells],
                    dtype=np.int8)
    is_hwy = kind == 1
    is_trav = kind <= 1
    is_mid = np.array([c in mid_cells for c in cells]) & (kind == 0)
    speed = np.where(is_hwy, HWY_MPH, np.where(is_mid, MID_MPH, LAND_MPH))
    latlon = np.array([h3.cell_to_latlng(c) for c in cells])
    log(f"nodes: {n:,} = traversable {is_trav.sum():,} (freeway {is_hwy.sum():,}, 45 mph {is_mid.sum():,}) + "
        f"water {(kind == 2).sum():,} + blocked wilderness {(kind == 3).sum():,}")

    # ---- connected components of the real graph (zips prefer snapping onto the big network)
    g = build_graphs(np.array(cells), latlon[:, 0], latlon[:, 1], kind, speed)["graph"]
    ncomp, labels = sparse.csgraph.connected_components(g, directed=False)
    comp_sizes = np.bincount(labels)
    main_size = comp_sizes[labels[is_trav]].max()
    log(f"real-model edges: {g.nnz // 2:,}; largest component {main_size:,}; "
        f"traversable cells outside it: {is_trav.sum() - main_size:,}")
    OUT.mkdir(exist_ok=True)

    pd.DataFrame({
        "cell": cells, "lat": latlon[:, 0], "lon": latlon[:, 1], "kind": kind, "speed_mph": speed,
        "is_highway": is_hwy, "in_wilderness": [c in wild_cells for c in cells],
        "component": labels, "component_size": comp_sizes[labels],
    }).to_parquet(OUT / f"cells_r{RES}.parquet", index=False, compression="zstd")

    # ---- ZCTAs (lower 48), snapped to nearest traversable cell
    with zipfile.ZipFile(RAW / "gaz_zcta.zip") as z:
        name = z.namelist()[0]
        zdf = pd.read_csv(z.open(name), sep="\t", dtype={"GEOID": str})
    zdf.columns = [c.strip() for c in zdf.columns]
    zdf = zdf.rename(columns={"GEOID": "zip", "INTPTLAT": "lat", "INTPTLONG": "lon"})[["zip", "lat", "lon"]]
    zdf = zdf[(zdf.lon > -125) & (zdf.lon < -66.8) & (zdf.lat > 24.3) & (zdf.lat < 49.5)].reset_index(drop=True)

    big = (comp_sizes[labels] >= 1000) & is_trav  # prefer snapping onto the mainland-ish network
    cell_idx = np.empty(len(zdf), dtype=np.int64)
    snap = np.empty(len(zdf))
    for k, (lat, lon) in enumerate(zip(zdf.lat.values, zdf.lon.values)):
        home = h3.latlng_to_cell(lat, lon, RES)
        best = None
        for ring in range(0, 25):
            cand = [idx[c] for c in (h3.grid_ring(home, ring) if ring else [home]) if c in trav]
            cand_big = [j for j in cand if big[j]]
            if cand_big or (ring >= 3 and cand):
                cand = cand_big or cand
                d = hav_miles(lat, lon, latlon[cand, 0], latlon[cand, 1])
                best = (cand[int(np.argmin(d))], float(d.min()))
                break
        if best is None:
            best = (-1, np.nan)
        cell_idx[k], snap[k] = best
    zdf["cell_idx"] = cell_idx
    zdf["snap_miles"] = snap
    zdf.to_parquet(OUT / f"zips_r{RES}.parquet", index=False, compression="zstd")
    log(f"zips: {len(zdf):,}; unique origin cells: {zdf.cell_idx.nunique():,}; "
        f"unsnapped: {(cell_idx < 0).sum()}; snapped >3mi: {(snap > 3).sum()}; "
        f"in small components: {(~big[cell_idx[cell_idx >= 0]]).sum()}")
    json.dump({"res": RES, "hwy_mph": HWY_MPH, "mid_mph": MID_MPH, "land_mph": LAND_MPH, "n_nodes": n,
               "n_traversable": int(is_trav.sum()), "n_highway_cells": int(is_hwy.sum()),
               "n_mid_cells": int(is_mid.sum()),
               "n_water": int((kind == 2).sum()), "n_blocked": len(blocked), "n_zips": len(zdf)},
              open(OUT / f"grid_meta_r{RES}.json", "w"), indent=2)


if __name__ == "__main__":
    main()
