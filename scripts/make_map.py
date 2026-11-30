"""Step 4: QA map - each zip colored by its median ratio to zips 50-150 mi away, plus the grid layers."""
from pathlib import Path

import geopandas as gpd
import matplotlib
import pandas as pd

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
z = pd.read_csv(ROOT / "output" / "zip_summary.csv", dtype={"zip": str})
cells = pd.read_parquet(ROOT / "data" / "cells_r6.parquet", columns=["lat", "lon", "is_highway"])
blocked = pd.read_parquet(ROOT / "data" / "blocked_r6.parquet")
states = gpd.read_file(ROOT / "data" / "raw" / "states.zip").cx[-125:-66.8, 24.3:49.5]

fig, axes = plt.subplots(2, 1, figsize=(14, 17), dpi=110)
ax = axes[0]
states.boundary.plot(ax=ax, color="#999", lw=0.4)
s = ax.scatter(z.lon, z.lat, c=z.median_ratio.clip(1, 3.2), s=1.2, cmap="magma_r", vmin=1, vmax=3.2)
fig.colorbar(s, ax=ax, shrink=0.6, label="median ratio to zips 50-150 mi away")
ax.set_title("Detour ratio by zip (model drive time / straight-line time at 60 mph)")
ax = axes[1]
states.boundary.plot(ax=ax, color="#999", lw=0.4)
h = cells[cells.is_highway]
ax.scatter(h.lon, h.lat, s=0.3, c="#d62728", label="highway hex (60 mph)")
ax.scatter(blocked.lon, blocked.lat, s=0.6, c="#2ca02c", label="blocked wilderness hex")
ax.legend(markerscale=12, loc="lower left")
ax.set_title("Model inputs: H3 res-6 hexes (everything else on land = 20 mph)")
for ax in axes:
    ax.set_xlim(-125, -66.8)
    ax.set_ylim(24.3, 49.5)
    ax.set_aspect(1.25)
    ax.axis("off")
fig.tight_layout()
fig.savefig(ROOT / "output" / "qa_map.png")
print("wrote output/qa_map.png")
