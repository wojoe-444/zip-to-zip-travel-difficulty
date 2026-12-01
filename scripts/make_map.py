"""Step 4: QA map - per-zip circuity, freeway share and time ratio (to zips 25-150 mi away), plus the grid layers."""
from pathlib import Path

import geopandas as gpd
import matplotlib
import pandas as pd

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
z = pd.read_csv(ROOT / "output" / "zip_summary.csv", dtype={"zip": str})
cells = pd.read_parquet(ROOT / "grid" / "cells_r6.parquet", columns=["lat", "lon", "kind", "is_highway", "speed_mph"])
blocked = cells[cells.kind == 3]
STATES = ROOT / "data" / "raw" / "states.zip"  # outlines are optional (only present after a full rebuild)
states = gpd.read_file(STATES).cx[-125:-66.8, 24.3:49.5] if STATES.exists() else None

fig, axes = plt.subplots(2, 2, figsize=(24, 14), dpi=90)
axes = axes.ravel()
panels = [
    (axes[0], "median_circuity", 1.1, 1.8, "magma_r", "median circuity",
     "Detour: circuity (route miles / straight-line miles)"),
    (axes[1], "mean_freeway_share", 0.0, 1.0, "viridis", "mean freeway share",
     "Infrastructure: share of route miles on freeway"),
    (axes[2], "median_time_ratio", 1.0, 2.5, "magma_r", "median time ratio",
     "Overall: time ratio (drive time / straight-line time at 60 mph)"),
]
for ax, col, lo, hi, cmap, label, title in panels:
    if states is not None:
        states.boundary.plot(ax=ax, color="#999", lw=0.4)
    s = ax.scatter(z.lon, z.lat, c=z[col].clip(lo, hi), s=1.0, cmap=cmap, vmin=lo, vmax=hi)
    fig.colorbar(s, ax=ax, shrink=0.7, label=f"{label} to zips 25-150 mi away")
    ax.set_title(title, fontsize=14)
ax = axes[3]
if states is not None:
    states.boundary.plot(ax=ax, color="#999", lw=0.4)
mid = cells[~cells.is_highway & (cells.speed_mph >= 45)]
ax.scatter(mid.lon, mid.lat, s=0.15, c="#e8b400", label="US/state highway hex (45 mph)")
h = cells[cells.is_highway]
ax.scatter(h.lon, h.lat, s=0.3, c="#d62728", label="freeway / expressway hex (60 mph)")
ax.scatter(blocked.lon, blocked.lat, s=0.6, c="#2ca02c", label="blocked wilderness hex")
ax.legend(markerscale=12, loc="lower left")
ax.set_title("Model inputs: H3 res-6 hexes (everything else on land = 20 mph)", fontsize=14)
for ax in axes:
    ax.set_xlim(-125, -66.8)
    ax.set_ylim(24.3, 49.5)
    ax.set_aspect(1.25)
    ax.axis("off")
fig.tight_layout()
fig.savefig(ROOT / "output" / "qa_map.png")
(ROOT / "docs").mkdir(exist_ok=True)
fig.savefig(ROOT / "docs" / "qa_map.png")
print("wrote output/qa_map.png and docs/qa_map.png")
