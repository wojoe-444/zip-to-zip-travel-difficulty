# Zip-to-zip travel difficulty (≤ 150 mi)

For every pair of lower-48 ZCTAs within 150 straight-line miles, four things about the modeled
fastest drive:

- **Detour:** how much farther it goes than a straight line (`circuity`)
- **Infrastructure:** how much of it is on freeway vs. local roads (`freeway_share`)
- **Overall difficulty:** how much longer it takes than flying straight at 60 mph (`ratio`)
- **Why:** water, roadless wilderness, or lack of freeway (`primary_factor`, `factors`, `*_share`)

![Maps of circuity, freeway share, time ratio and model inputs](docs/qa_map.png)

## Outputs (`output/`)

| file | what |
|---|---|
| `zip_pairs_150mi.parquet` | **the table** – 19.9M unordered pairs (`zip_a < zip_b`), ~390 MB |
| `zip_summary.csv` | one row per zip, over zips 25–150 mi away: circuity, freeway share, time ratio, and % of pairs by primary factor |
| `colorado_pairs.csv` | the table filtered to CO→CO pairs (zips 80000–81699) |
| `qa_map.png` | maps of per-zip circuity, freeway share and time ratio + the model's highway/wilderness hexes |

Columns of the main table:

- `zip_a`, `zip_b` – 5-digit ZCTA strings
- `crow_miles` – great-circle distance between ZCTA centroids
- `route_miles` – `circuity × crow_miles`
- `circuity` – **detour.** Miles along the fastest modeled route ÷ straight-line miles. It doesn't depend on speed: a direct trip reads **~1.1** (the hex zig-zag) whether or not there's a freeway. Higher values mean a real detour: going around a lake, bay or roadless wilderness, or a fastest route that swings out of the way to use a freeway.
- `freeway_share` – **infrastructure support.** Share of the route's miles on freeway hexes. **1.0** = straight down the interstate, **0** = all local roads.
- `drive_hours` – `ratio × crow_miles / 60`
- `ratio` – **overall difficulty (time ratio).** Model drive time ÷ straight-line time at 60 mph. **~1.0** = a freeway goes straight there; **~3.0** = local roads the whole way (off-freeway is modeled at 20 mph); **>3** = local roads *and* a detour. It equals `circuity × slowness`, where slowness = 60 ÷ average route speed.
- `primary_factor` – the biggest reason the trip is harder than a straight 60 mph line:
  - `direct_freeway` – `ratio` < 1.25, nothing to explain
  - `water` – a lake, bay or sound forces a detour
  - `wilderness` – roadless wilderness forces a detour (the model's only mountain signal; see caveats)
  - `no_freeway` – local roads instead of interstate, or a fastest route that detours to reach one
  - `unreachable` – no drivable path at all (ferry/fly-in only: Nantucket, Martha's Vineyard, Catalina, Madeline Is., Big Creek ID…)
- `factors` – readable mix, e.g. `water 60%, no freeway 40%` (shares rounded to 10%)
- `water_share`, `wilderness_share`, `no_freeway_share` – exact shares (sum to 1; null for `direct_freeway`). See *Attribution* below
- `same_hex` – both zips fall in the same hexagon; the measures are null

Query it with DuckDB (installed in this project's env):

```
uv run python -c "import duckdb; print(duckdb.sql(\"SELECT * FROM 'output/zip_pairs_150mi.parquet' WHERE zip_a='80202' ORDER BY circuity DESC LIMIT 20\"))"
```

## Model

1. **Grid:** Uber H3 resolution 6 (hex edge ≈ 2.3 mi, centers ≈ 4 mi apart), ~208k land hexes.
2. **Land:** Census cartographic US outline (shoreline-clipped, so the Great Lakes are water) minus Natural Earth lakes > 100 km².
3. **Highway hexes – 60 mph:** every hex touched by a Census TIGER 2024 *primary road* (interstates and other limited-access highways).
4. **Other land hexes – 20 mph.**
5. **Blocked:** hexes *entirely* inside a federal Wilderness Area (wilderness.net 2024). These are roadless by law. A highway always overrides, and "entirely inside" keeps road corridors carved out of wilderness (e.g. Trail Ridge Rd) open.
6. **Connectivity fix:** any hex on a Natural Earth US secondary highway is passable (still 20 mph) even over water or wilderness. This joins the Keys, outer Cape Cod, etc.
7. **Cost** of a step between neighbor hexes = center distance × (½/speed₁ + ½/speed₂). Shortest paths come from Dijkstra (scipy), one run per origin hex.
8. Each ZCTA is snapped to the nearest passable hex. Both measures are taken hex-center to hex-center, so a straight route reads the same at any distance.
9. **Circuity** follows the fastest (time-based) route and adds up the hex-to-hex miles along it, by walking Dijkstra's predecessor tree. **Freeway share** adds up the freeway-hex miles along the same route.

### Attribution

The time ratio splits exactly: `log(ratio) = log(circuity) + log(slowness)`.

- The **slowness** part (not driving 60 mph) goes to `no_freeway`.
- The **detour** part is split by geometry. For each pair the model also finds the shortest possible *distance* on the land grid three ways: as is, with water crossable, and with wilderness crossable. The miles water forces onto the shortest route, as a fraction of the actual route's extra miles, is water's part of the detour. Wilderness works the same way. Any detour left over means the fastest route swung out of the way to use a freeway, which goes to `no_freeway`.

Examples: Seattle→Bremerton `water 90%, no freeway 10%`; Chicago→Grand Rapids (around Lake Michigan) `water 60%, no freeway 40%`; Julesburg→Burlington, CO (direct roads are local, so the fastest route goes via Denver) `no freeway 100%`.

## Caveats

- **The time ratio is dominated by the 20 mph off-freeway speed.** Its biggest driver is "how far is the nearest interstate", which is why `circuity` is the main measure. Real two-lane US highways run 55–65 mph.
- Circuity still depends on the speeds, since they decide *which* route is fastest. A pair can get a high circuity because the model prefers a long freeway detour over a slow direct route. Attribution labels these `no_freeway`.
- **Mountains are only modeled through wilderness**, and only hexes entirely inside a Wilderness Area are blocked (~1,700 hexes). So `wilderness` is rarely the primary factor. There's no terrain or elevation layer: a mountain range with roads through it reads as `no_freeway` if no interstate crosses it.
- Hex zig-zag inflates even perfectly straight routes by ~5–15% (floor ≈ 1.1 for both measures).
- Pairs < ~10 mi apart are quantized by the 4-mile hex spacing; treat those values as noisy.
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
curl -sSLo land.zip         https://naciscdn.org/naturalearth/10m/physical/ne_10m_land.zip
cd ../.. && uv sync
```

```
uv run python -I scripts/build_grid.py 6     # grid + graph + zip snapping (~1 min)
uv run python -I scripts/compute_pairs.py 6  # all pairs (~10 min on 14 workers) -> output/zip_pairs_150mi.parquet
uv run python -I scripts/summarize.py
uv run python -I scripts/make_map.py
uv run python -I scripts/compute_pairs.py 6 --test 80202 81611   # spot-check one pair
```

Speeds are constants at the top of `scripts/build_grid.py` (`HWY_MPH`, `LAND_MPH`). The distance cutoff is `MAX_MILES` in `scripts/compute_pairs.py`.

Raw inputs are in `data/raw/`: Census gazetteer 2024 ZCTA, TIGER 2024 primary roads, cb_2024 nation/state, Natural Earth 10m lakes, land and roads, and wilderness.net areas.
