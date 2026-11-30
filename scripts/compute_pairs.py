"""Step 2: for every zip pair within MAX_MILES (crow), model drive time on the hex grid.

ratio = model_hours / (crow_hours at 60 mph), measured between the two snapped hex centers
        (so a straight highway reads ~1.0 and pure 20 mph off-road reads ~3.0).
drive_hours = ratio * crow_miles / 60, i.e. the ratio applied to the zip-centroid distance.

Writes output/pairs_r{RES}/part-*.parquet (unordered pairs, zip_a < zip_b).
Usage: python compute_pairs.py [RES] [--test ZIP ZIP ...] [--workers N]
"""
import argparse
import os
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

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
MAX_MILES = 150.0
LIMIT_HOURS = 30.0  # search cutoff; pairs beyond this are reported unreachable (ratio null)
EARTH_R_MI = 3958.8
BATCH = 64  # origin cells per dijkstra call

_G = None


def hav_miles(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R_MI * np.arcsin(np.sqrt(a))


def load(res):
    g = sparse.load_npz(DATA / f"graph_r{res}.npz")
    cells = pd.read_parquet(DATA / f"cells_r{res}.parquet", columns=["lat", "lon"])
    zips = pd.read_parquet(DATA / f"zips_r{res}.parquet").sort_values("zip").reset_index(drop=True)
    return g, cells, zips


def init(res):
    global _G
    g, cells, zips = load(res)
    tree = BallTree(np.radians(zips[["lat", "lon"]].values), metric="haversine")
    _G = dict(g=g, clat=cells.lat.values, clon=cells.lon.values, zips=zips, tree=tree,
              zlat=zips.lat.values, zlon=zips.lon.values, zcell=zips.cell_idx.values,
              zip_str=zips.zip.values, res=res)


def run_batch(args):
    bid, origin_cells, out_dir = args
    G = _G
    t = dijkstra(G["g"], directed=False, indices=origin_cells, limit=LIMIT_HOURS)
    row_of = {c: k for k, c in enumerate(origin_cells)}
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
    rows = np.fromiter((row_of[c] for c in ca), dtype=np.int64, count=len(ca))
    hours = t[rows, cb]
    crow = hav_miles(G["zlat"][A], G["zlon"][A], G["zlat"][B], G["zlon"][B])
    hex_crow = hav_miles(G["clat"][ca], G["clon"][ca], G["clat"][cb], G["clon"][cb])
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.where((hex_crow > 0.5) & np.isfinite(hours), hours / (hex_crow / 60.0), np.nan)
    null = np.isnan(ratio)  # same hex, or no drivable path (islands without bridges)
    tbl = pa.table({
        "zip_a": G["zip_str"][A], "zip_b": G["zip_str"][B],
        "crow_miles": crow.astype(np.float32),
        "drive_hours": pa.array((ratio * crow / 60.0).astype(np.float32), mask=null),
        "ratio": pa.array(ratio.astype(np.float32), mask=null),
        "same_hex": ca == cb,
    })
    pq.write_table(tbl, out_dir / f"part-{bid:05d}.parquet", compression="zstd")
    return len(tbl)


def test(res, pairs):
    g, cells, zips = load(res)
    z = zips.set_index("zip")
    for a, b in pairs:
        ca, cb = int(z.loc[a, "cell_idx"]), int(z.loc[b, "cell_idx"])
        t0 = time.time()
        d, pred = dijkstra(g, directed=False, indices=[ca], limit=LIMIT_HOURS, return_predecessors=True)
        dt = time.time() - t0
        crow = hav_miles(z.loc[a, "lat"], z.loc[a, "lon"], z.loc[b, "lat"], z.loc[b, "lon"])
        hc = hav_miles(cells.lat[ca], cells.lon[ca], cells.lat[cb], cells.lon[cb])
        h = d[0, cb]
        reached = np.isfinite(d[0]).sum()
        print(f"{a}->{b}: crow {crow:6.1f} mi | model {h:5.2f} h | ratio {h / (hc / 60):.2f} | "
              f"dijkstra {dt * 1000:.0f} ms, {reached:,} cells reached")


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
            if k % 25 == 0 or k == len(batches) - 1:
                el = time.time() - t0
                print(f"  batch {k + 1}/{len(batches)}  rows {total:,}  {el:.0f}s elapsed, "
                      f"~{el / (k + 1) * (len(batches) - k - 1):.0f}s left", flush=True)
    print(f"done: {total:,} pairs in {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
