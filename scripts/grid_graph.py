"""Routing graphs built from the hex table (grid/cells_r{RES}.parquet, committed to the repo).

Three graphs share the hex table's row order as node index; edge cost = hours between neighbor
hex centers, center distance x (1/2 / speed1 + 1/2 / speed2):
  graph          the real model: only land + freeway nodes (kind 0, 1) are connected
  graph_nowater  counterfactual: water hexes (kind 2) also crossable at their (land) speed
  graph_nowild   counterfactual: blocked wilderness hexes (kind 3) also crossable
Built in ~10 s and cached in data/ (git-ignored); the cache is rebuilt whenever the hex table is newer.
"""
from pathlib import Path

import h3
import numpy as np
import pandas as pd
from scipy import sparse

ROOT = Path(__file__).resolve().parents[1]
GRID = ROOT / "grid"
CACHE = ROOT / "data"
EARTH_R_MI = 3958.8
GRAPHS = {"graph": [0, 1], "graph_nowater": [0, 1, 2], "graph_nowild": [0, 1, 3]}


def hav_miles(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R_MI * np.arcsin(np.sqrt(a))


def build_graphs(cells, lat, lon, kind, speed):
    """{name: symmetric CSR matrix of hours} for the three graphs."""
    idx = {c: i for i, c in enumerate(cells)}
    rows, cols = [], []
    for i, c in enumerate(cells):
        for nb in h3.grid_ring(c, 1):
            j = idx.get(nb)
            if j is not None and j > i:
                rows.append(i)
                cols.append(j)
    rows, cols = np.array(rows), np.array(cols)
    hours = hav_miles(lat[rows], lon[rows], lat[cols], lon[cols]) * 0.5 * (1 / speed[rows] + 1 / speed[cols])
    n = len(cells)
    out = {}
    for name, allowed in GRAPHS.items():
        ok = np.isin(kind, allowed)
        keep = ok[rows] & ok[cols]
        g = sparse.coo_matrix((hours[keep], (rows[keep], cols[keep])), shape=(n, n)).tocsr()
        out[name] = (g + g.T).tocsr()
    return out


def load_graphs(res):
    src = GRID / f"cells_r{res}.parquet"
    files = {k: CACHE / f"{k}_r{res}.npz" for k in GRAPHS}
    if all(f.exists() and f.stat().st_mtime >= src.stat().st_mtime for f in files.values()):
        return {k: sparse.load_npz(f) for k, f in files.items()}
    c = pd.read_parquet(src, columns=["cell", "lat", "lon", "kind", "speed_mph"])
    graphs = build_graphs(c.cell.values, c.lat.values, c.lon.values, c.kind.values, c.speed_mph.values)
    CACHE.mkdir(exist_ok=True)
    for k, g in graphs.items():
        sparse.save_npz(files[k], g)
    return graphs
