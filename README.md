# Zip-to-zip travel difficulty (≤ 150 mi)

For every pair of lower-48 ZCTAs within 150 straight-line miles: how many times longer the modeled
drive takes than flying straight at 60 mph.

![Detour ratio map and model inputs](docs/qa_map.png)

## Outputs (`output/`)

| file | what |
|---|---|
| `zip_pairs_150mi.parquet` | **the table** – 19.9M unordered pairs (`zip_a < zip_b`), ~190 MB |
| `zip_pairs_300mi.parquet` | earlier 300-mile version (64.3M pairs), kept for reference |
| `zip_summary.csv` | one row per zip: mean/median ratio to zips 50–150 mi away |
| `colorado_pairs.csv` | the table filtered to CO→CO pairs (zips 80000–81699) |
| `qa_map.png` | map of per-zip median ratio + the model's highway/wilderness hexes |

Columns of the main table:

- `zip_a`, `zip_b` – 5-digit ZCTA strings
- `crow_miles` – great-circle distance between ZCTA centroids
- `ratio` – model drive time ÷ straight-line time at 60 mph. **~1.0** = a freeway goes straight there; **3.0** = no freeway at all; **>3** = forced detour (lake, bay, roadless wilderness)
- `drive_hours` – `ratio × crow_miles / 60`
- `same_hex` – both zips fall in the same hexagon; `ratio` is null
- `ratio` null with `same_hex = false` → no drivable path (ferry/fly-in only: Nantucket, Martha's Vineyard, Catalina, Madeline Is., Big Creek ID…)

Query it with DuckDB (installed in this project's env):

```
uv run python -c "import duckdb; print(duckdb.sql(\"SELECT * FROM 'output/zip_pairs_150mi.parquet' WHERE zip_a='80202' ORDER BY ratio DESC LIMIT 20\"))"
```

## Model

1. **Grid:** Uber H3 resolution 6 (hex edge ≈ 2.3 mi, centers ≈ 4 mi apart), ~208k land hexes.
2. **Land:** Census cartographic US outline (shoreline-clipped, so the Great Lakes are water) minus Natural Earth lakes > 100 km².
3. **Highway hexes – 60 mph:** every hex touched by a Census TIGER 2024 *primary road* (interstates and other limited-access highways).
4. **Other land hexes – 20 mph.**
5. **Blocked:** hexes *entirely* inside a federal Wilderness Area (wilderness.net 2024). These are roadless by law. A highway always overrides, and "entirely inside" keeps road corridors carved out of wilderness (e.g. Trail Ridge Rd) open.
6. **Connectivity fix:** any hex on a Natural Earth US secondary highway is passable (still 20 mph) even over water or wilderness. This joins the Keys, outer Cape Cod, etc.
7. **Cost** of a step between neighbor hexes = center distance × (½/speed₁ + ½/speed₂). Shortest paths come from Dijkstra (scipy), one run per origin hex.
8. Each ZCTA is snapped to the nearest passable hex. The ratio is measured hex-center to hex-center, so a straight freeway reads ~1.0 at any distance.

## Caveats

- **20 mph off-freeway dominates.** In this model the biggest driver of a high ratio is "how far is the nearest interstate". The Dakotas and eastern Montana look bad. Real two-lane US highways run 55–65 mph, so absolute ratios are high in the rural West. Rankings *within* a region are more trustworthy than raw values.
- Hex zig-zag inflates even perfect freeway routes by ~5–15% (ratio floor ≈ 1.1).
- Pairs < ~15 mi apart are quantized by the 4-mile hex spacing; treat those ratios as noisy.
- Known gap: Hatteras Island, NC (NC-12 is in neither road layer) shows as unreachable.
- No ferries, tolls, traffic, or seasonal closures.

## Rebuild

Fetch the raw data (~90 MB; `data/` and `output/` are git-ignored):

```
mkdir -p data/raw output && cd data/raw
curl -sSLo gaz_zcta.zip     https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/2024_Gaz_zcta_national.zip
curl -sSLo primaryroads.zip https://www2.census.gov/geo/tiger/TIGER2024/PRIMARYROADS/tl_2024_us_primaryroads.zip
curl -sSLo nation.zip       https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_nation_5m.zip
curl -sSLo states.zip       https://www2.census.gov/geo/tiger/GENZ2024/shp/cb_2024_us_state_5m.zip
curl -sSLo lakes.zip        https://naciscdn.org/naturalearth/10m/physical/ne_10m_lakes.zip
curl -sSLo ne_roads.zip     https://naciscdn.org/naturalearth/10m/cultural/ne_10m_roads.zip
curl -sSLo wilderness.zip   https://wilderness.net/GIS/Wilderness_Areas.zip
cd ../.. && uv sync
```

```
uv run python -I scripts/build_grid.py 6     # grid + graph + zip snapping (~1 min)
uv run python -I scripts/compute_pairs.py 6  # all pairs, 14 workers (~75 s) -> output/pairs_r6/
# consolidate: COPY (SELECT * FROM 'output/pairs_r6/*.parquet' ORDER BY zip_a, zip_b) TO 'output/zip_pairs_150mi.parquet'
uv run python -I scripts/summarize.py
uv run python -I scripts/make_map.py
uv run python -I scripts/compute_pairs.py 6 --test 80202 81611   # spot-check one pair
```

Speeds are constants at the top of `scripts/build_grid.py` (`HWY_MPH`, `LAND_MPH`).

Raw inputs are in `data/raw/`: Census gazetteer 2024 ZCTA, TIGER 2024 primary roads, cb_2024 nation/state, Natural Earth 10m lakes and roads, and wilderness.net areas.
