"""Step 2: for every zip pair within MAX_MILES (crow), model the drive on the hex grid.

All measures are taken between the two snapped hex centers (so they don't depend on distance):
  circuity       route miles along the fastest modeled route / straight-line miles. Speed-independent:
                 a direct trip reads ~1.1 (hex zig-zag) with or without a freeway.
  freeway_share  share of those route miles on freeway hexes (60 mph: interstates + expressways).
                 1.0 = straight down the interstate. The "how well is this pair served" column.
  highway_share  share on any highway hex (freeway or 45 mph US/state highway); 1 - this = local roads.
  ratio          time ratio: model hours / straight-line hours at 60 mph
                 (~1.0 freeway, ~1.33 two-lane highway, ~3.0 local roads).
  route_miles / drive_hours  = circuity / ratio applied to the zip-centroid distance.

Factor attribution. The time ratio factors exactly as  ratio = circuity x slowness  (slowness =
60 mph / average route speed), so  log(ratio) = log(circuity) + log(slowness).
  slowness part   -> no_freeway (two-lane highways or local roads instead of freeway)
  circuity part   -> split by geometry: the extra miles the shortest possible *distance* route needs
                     because of water (vs. the same grid with water crossable) -> water; because of
                     roadless wilderness -> wilderness; any detour left is the fastest route swinging
                     out of the way to reach a freeway -> no_freeway
-> water_share / wilderness_share / no_freeway_share (shares of log(ratio), sum to 1; null for direct_freeway),
   primary_factor (largest share), factors (text, shares rounded to 10%).
primary_factor is 'direct_freeway' when ratio < DIRECT_RATIO (nothing meaningful to attribute),
and 'unreachable' when there's no drivable path at all.

Writes output/zip_pairs_{MAX_MILES}mi.parquet (unordered pairs, zip_a < zip_b).
Usage: python compute_pairs.py [RES] [--test ZIP ZIP ...] [--workers N]
"""
import argparse
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from scipy import sparse
from scipy.sparse.csgraph import dijkstra
from sklearn.neighbors import BallTree

sys.path.insert(0, str(Path(__file__).resolve().parent))  # sibling module (python -I skips this)
from grid_graph import GRID, load_graphs  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
MAX_MILES = 150.0
LIMIT_HOURS = 30.0  # search cutoff; pairs beyond this are reported unreachable
EARTH_R_MI = 3958.8
BATCH = 32  # origin cells per dijkstra call
DIRECT_RATIO = 1.25  # below this the trip is "direct freeway" (hex zig-zag alone gives ~1.0-1.16)

FACTORS = np.array(["water", "wilderness", "no_freeway"])
PRIMARY = ["direct_freeway", "water", "wilderness", "no_freeway", "unreachable"]
_G = None


def _factor_labels():
    """Text for every combination of shares rounded to tenths, e.g. 'water 80%, no freeway 20%'."""
    names = ["water", "wilderness", "no freeway"]
    out = []
    for w in range(11):
        for wi in range(11):
            for r in range(11):
                parts = sorted([(v, n) for v, n in zip((w, wi, r), names) if v > 0], reverse=True)
                out.append(", ".join(f"{n} {v * 10}%" for v, n in parts) or "none")
    return out + ["direct freeway", "unreachable"]


FACTOR_TEXT = _factor_labels()


def hav_miles(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R_MI * np.arcsin(np.sqrt(a))


def route_miles(pred_row, clat, clon, hwy, road):
    """(total, freeway, any-highway) miles from the origin to every cell along the fastest-route tree.

    Each hex-to-hex step counts half its length in each hex. Sums use pointer doubling.
    """
    idx = np.arange(len(pred_row))
    p = np.where(pred_row < 0, idx, pred_row)  # origin and unreached cells point to themselves
    w = hav_miles(clat[p], clon[p], clat, clon)  # miles to predecessor (0 for self)
    f = w * 0.5 * (hwy[p] + hwy)
    h = w * 0.5 * (road[p] + road)
    while True:
        pp = p[p]
        if np.array_equal(pp, p):
            return w, f, h
        w = w + w[p]
        f = f + f[p]
        h = h + h[p]
        p = pp


def to_miles(g, clat, clon):
    """Same graph, weighted by hex-center distance instead of hours."""
    c = g.tocoo()
    return sparse.csr_matrix((hav_miles(clat[c.row], clon[c.row], clat[c.col], clon[c.col]), (c.row, c.col)),
                             shape=g.shape)


def load(res):
    cells = pd.read_parquet(GRID / f"cells_r{res}.parquet", columns=["lat", "lon", "is_highway", "speed_mph"])
    zips = pd.read_parquet(GRID / f"zips_r{res}.parquet").sort_values("zip").reset_index(drop=True)
    clat, clon = cells.lat.values, cells.lon.values
    g = load_graphs(res)
    graphs = {"hours": g["graph"]}
    graphs["miles"] = to_miles(g["graph"], clat, clon)
    graphs["miles_nowater"] = to_miles(g["graph_nowater"], clat, clon)
    graphs["miles_nowild"] = to_miles(g["graph_nowild"], clat, clon)
    return graphs, cells, zips


def make_state(res):
    graphs, cells, zips = load(res)
    return dict(graphs=graphs, clat=cells.lat.values, clon=cells.lon.values,
                hwy=cells.is_highway.values.astype(np.float64),
                road=(cells.speed_mph.values >= 45).astype(np.float64), zips=zips,
                zlat=zips.lat.values, zlon=zips.lon.values, zcell=zips.cell_idx.values, zip_str=zips.zip.values)


def init(res):
    global _G
    _G = make_state(res)
    _G["tree"] = BallTree(np.radians(_G["zips"][["lat", "lon"]].values), metric="haversine")


def measure(G, origin_cells, ca, cb):
    """All per-pair metrics for pairs (ca[i] -> cb[i]); every ca must be in origin_cells."""
    row_of = {c: k for k, c in enumerate(origin_cells)}
    rows = np.fromiter((row_of[c] for c in ca), dtype=np.int64, count=len(ca))
    g = G["graphs"]

    t, pred = dijkstra(g["hours"], directed=False, indices=origin_cells, limit=LIMIT_HOURS, return_predecessors=True)
    hours = t[rows, cb]
    del t
    rmiles = np.zeros(len(ca))
    fmiles = np.zeros(len(ca))
    hmiles = np.zeros(len(ca))
    order = np.argsort(rows, kind="stable")
    bounds = np.searchsorted(rows[order], np.arange(len(origin_cells) + 1))
    for k, pr in enumerate(pred):
        sel = order[bounds[k]:bounds[k + 1]]
        if len(sel):
            m, f, h = route_miles(pr, G["clat"], G["clon"], G["hwy"], G["road"])
            rmiles[sel], fmiles[sel], hmiles[sel] = m[cb[sel]], f[cb[sel]], h[cb[sel]]
    del pred
    lim = LIMIT_HOURS * 60  # miles
    d_land = dijkstra(g["miles"], directed=False, indices=origin_cells, limit=lim)[rows, cb]
    d_nowater = dijkstra(g["miles_nowater"], directed=False, indices=origin_cells, limit=lim)[rows, cb]
    d_nowild = dijkstra(g["miles_nowild"], directed=False, indices=origin_cells, limit=lim)[rows, cb]

    hex_crow = hav_miles(G["clat"][ca], G["clon"][ca], G["clat"][cb], G["clon"][cb])
    ideal = hex_crow / 60.0
    ok = (hex_crow > 0.5) & np.isfinite(hours)
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.where(ok, hours / ideal, np.nan)
        circuity = np.where(ok, rmiles / hex_crow, np.nan)
        freeway_share = np.where(ok & (rmiles > 0), fmiles / rmiles, np.nan)
        highway_share = np.where(ok & (rmiles > 0), hmiles / rmiles, np.nan)
        # log split: detour (circuity) vs slowness; detour split by forced extra shortest-distance miles
        total_log = np.log(np.maximum(ratio, 1.0))
        detour_log = np.clip(np.log(np.maximum(circuity, 1.0)), 0, total_log)
        extra = np.maximum(rmiles - hex_crow, 1.0)  # < 1 extra mile: nothing to attribute to obstacles
        water_f = np.clip((d_land - d_nowater) / extra, 0, 1)
        wild_f = np.clip((d_land - d_nowild) / extra, 0, 1)
        over = np.maximum(water_f + wild_f, 1.0)
        water_s = detour_log * water_f / over / total_log
        wild_s = detour_log * wild_f / over / total_log
        shares = np.where(ok & (total_log > 0), np.vstack([water_s, wild_s, 1 - water_s - wild_s]), np.nan)

    # primary factor + text label (codes index into PRIMARY / FACTOR_TEXT)
    direct = ok & (ratio < DIRECT_RATIO)
    unreachable = (hex_crow > 0.5) & ~np.isfinite(hours)
    top = np.argmax(np.nan_to_num(shares, nan=-1), axis=0)
    primary = np.where(direct, 0, top + 1)
    primary = np.where(unreachable, 4, primary)
    tenths = np.rint(np.nan_to_num(shares) * 10).astype(np.int64)
    text = tenths[0] * 121 + tenths[1] * 11 + tenths[2]
    text = np.where(direct, 1331, text)
    text = np.where(unreachable, 1332, text)
    shares[:, direct] = np.nan  # direct-freeway trips have nothing to attribute
    label_null = ~(ok | unreachable)  # same hex
    return dict(hex_crow=hex_crow, hours=hours, ratio=ratio, circuity=circuity, freeway_share=freeway_share,
                highway_share=highway_share,
                shares=shares, primary=primary, text=text, null=~ok, label_null=label_null)


def run_batch(args):
    bid, origin_cells, out_dir = args
    G = _G
    zi = np.nonzero(np.isin(G["zcell"], origin_cells))[0]
    nbrs = G["tree"].query_radius(np.radians(np.c_[G["zlat"][zi], G["zlon"][zi]]), r=MAX_MILES / EARTH_R_MI)
    A, B = [], []
    for i, nb in zip(zi, nbrs):
        nb = nb[nb > i]  # zips sorted -> zip_a < zip_b
        A.append(np.full(len(nb), i))
        B.append(nb)
    A = np.concatenate(A) if A else np.zeros(0, int)
    B = np.concatenate(B) if B else np.zeros(0, int)
    ca, cb = G["zcell"][A], G["zcell"][B]
    m = measure(G, origin_cells, ca, cb)
    crow = hav_miles(G["zlat"][A], G["zlon"][A], G["zlat"][B], G["zlon"][B])
    null, lnull = m["null"], m["label_null"]

    def f32(x):
        return pa.array(x.astype(np.float32), mask=null | np.isnan(x))

    def cat(codes, labels):
        return pa.DictionaryArray.from_arrays(pa.array(codes.astype(np.int32), mask=lnull), pa.array(labels))

    tbl = pa.table({
        "zip_a": G["zip_str"][A], "zip_b": G["zip_str"][B],
        "crow_miles": crow.astype(np.float32),
        "route_miles": f32(m["circuity"] * crow),
        "circuity": f32(m["circuity"]),
        "freeway_share": f32(m["freeway_share"]),
        "highway_share": f32(m["highway_share"]),
        "drive_hours": f32(m["ratio"] * crow / 60.0),
        "ratio": f32(m["ratio"]),
        "primary_factor": cat(m["primary"], PRIMARY),
        "factors": cat(m["text"], FACTOR_TEXT),
        "water_share": f32(m["shares"][0]),
        "wilderness_share": f32(m["shares"][1]),
        "no_freeway_share": f32(m["shares"][2]),
        "same_hex": ca == cb,
    })
    pq.write_table(tbl, out_dir / f"part-{bid:05d}.parquet", compression="zstd")
    return len(tbl)


def test(res, pairs):
    G = make_state(res)
    z = G["zips"].set_index("zip")
    for a, b in pairs:
        ca, cb = int(z.loc[a, "cell_idx"]), int(z.loc[b, "cell_idx"])
        t0 = time.time()
        m = measure(G, np.array([ca]), np.array([ca]), np.array([cb]))
        dt = time.time() - t0
        crow = hav_miles(z.loc[a, "lat"], z.loc[a, "lon"], z.loc[b, "lat"], z.loc[b, "lon"])
        print(f"{a}->{b}: crow {crow:6.1f} mi | {m['hours'][0]:5.2f} h | ratio {m['ratio'][0]:5.2f} | "
              f"circuity {m['circuity'][0]:4.2f} | freeway {m['freeway_share'][0]:4.0%} | "
              f"highway {m['highway_share'][0]:4.0%} | "
              f"{PRIMARY[m['primary'][0]]:>14}: {FACTOR_TEXT[m['text'][0]]}  ({dt * 1000:.0f} ms)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("res", nargs="?", type=int, default=6)
    ap.add_argument("--test", nargs="*")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    ap.add_argument("--limit-batches", type=int, default=0)
    a = ap.parse_args()
    if a.test:
        test(a.res, list(zip(a.test[::2], a.test[1::2])))
        return
    _, _, zips = load(a.res)
    origins = np.unique(zips.cell_idx.values)
    batches = [origins[i:i + BATCH] for i in range(0, len(origins), BATCH)]
    if a.limit_batches:
        batches = batches[:a.limit_batches]
    out_dir = ROOT / "output" / f"pairs_r{a.res}"
    out_dir.mkdir(parents=True, exist_ok=True)
    for f in out_dir.glob("part-*.parquet"):
        f.unlink()
    print(f"{len(origins):,} origin cells in {len(batches)} batches, {a.workers} workers", flush=True)
    t0, total = time.time(), 0
    with ProcessPoolExecutor(a.workers, initializer=init, initargs=(a.res,)) as ex:
        for k, n in enumerate(ex.map(run_batch, [(i, b, out_dir) for i, b in enumerate(batches)])):
            total += n
            if k % 50 == 0 or k == len(batches) - 1:
                el = time.time() - t0
                print(f"  batch {k + 1}/{len(batches)}  rows {total:,}  {el:.0f}s elapsed, "
                      f"~{el / (k + 1) * (len(batches) - k - 1):.0f}s left", flush=True)
    print(f"done: {total:,} pairs in {time.time() - t0:.0f}s", flush=True)
    if not a.limit_batches:
        import duckdb
        final = ROOT / "output" / f"zip_pairs_{int(MAX_MILES)}mi.parquet"
        con = duckdb.connect()
        con.sql("SET enable_progress_bar=false")
        con.sql(f"COPY (SELECT * FROM '{out_dir.as_posix()}/*.parquet' ORDER BY zip_a, zip_b) "
                f"TO '{final.as_posix()}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 1000000)")
        con.close()
        for f in out_dir.glob("part-*.parquet"):
            f.unlink()
        out_dir.rmdir()
        print(f"wrote {final.relative_to(ROOT)}", flush=True)


if __name__ == "__main__":
    main()
