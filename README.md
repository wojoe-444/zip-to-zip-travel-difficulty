# Zip-to-zip travel difficulty (≤ 150 mi)

For every pair of lower-48 ZCTAs within 150 straight-line miles, four things about the modeled
fastest drive:

- **Detour:** how much farther it goes than a straight line (`circuity`)
- **Infrastructure:** how much of it is on freeway, on other highways, or on local roads (`freeway_share`, `highway_share`)
- **Overall difficulty:** how much longer it takes than flying straight at 60 mph (`ratio`)
- **Why:** water, roadless wilderness, or lack of freeway (`primary_factor`, `factors`, `*_share`)

![Maps of circuity, freeway share, time ratio and model inputs](docs/qa_map.png)

## Outputs (`output/`)

| file | what |
|---|---|
| `zip_pairs_150mi.parquet` | **the table** – 19.9M unordered pairs (`zip_a < zip_b`), ~410 MB |
| `zip_summary.csv` | one row per zip, over zips 25–150 mi away: circuity, freeway and highway share, time ratio, and % of pairs by primary factor |
| `colorado_pairs.csv` | the table filtered to CO→CO pairs (zips 80000–81699) |
| `qa_map.png` | maps of per-zip circuity, freeway share and time ratio + the model's highway/wilderness hexes |

Columns of the main table:

- `zip_a`, `zip_b` – 5-digit ZCTA strings
- `crow_miles` – great-circle distance between ZCTA centroids
- `route_miles` – `circuity × crow_miles`
- `circuity` – **detour.** Miles along the fastest modeled route ÷ straight-line miles. It doesn't depend on speed: a direct trip reads **~1.1** (the hex zig-zag) whether or not there's a freeway. Higher values mean a real detour: going around a lake, bay or roadless wilderness, or a fastest route that swings out of the way to use a freeway.
- `freeway_share` – **infrastructure support.** Share of the route's miles on freeway hexes (interstates and expressways, 60 mph). **1.0** = straight down the interstate.
- `highway_share` – share of the route's miles on *any* highway hex: freeway, or a US/state highway (45 mph). `1 − highway_share` is the share on local roads.
- `drive_hours` – `ratio × crow_miles / 60`
- `ratio` – **overall difficulty (time ratio).** Model drive time ÷ straight-line time at 60 mph. **~1.0** = a freeway goes straight there; **~1.33** = a two-lane highway the whole way (45 mph); **~3.0** = local roads the whole way (20 mph). Higher still means a detour on top. It equals `circuity × slowness`, where slowness = 60 ÷ average route speed.
- `primary_factor` – the biggest reason the trip is harder than a straight 60 mph line:
  - `direct_freeway` – `ratio` < 1.25, nothing to explain
  - `water` – a lake, bay or sound forces a detour
  - `wilderness` – roadless wilderness forces a detour (the model's only mountain signal; see caveats)
  - `no_freeway` – slower roads (two-lane highway or local) instead of freeway, or a fastest route that detours to reach one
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
3. **Freeway hexes – 60 mph:** every hex touched by a Census TIGER 2024 *primary road* (interstates and other limited-access highways), or by an OpenStreetMap `highway=trunk` road that is divided (one-way carriageways or 4+ lanes). The second source adds expressways with at-grade crossings, like the four-lane US-30, US-20 and US-61 in Iowa.
4. **Highway hexes – 45 mph:** every other hex touched by a TIGER *secondary road* (MTFCC S1200: US, state and some county highways) or by an undivided OSM trunk road.
5. **Other land hexes – 20 mph.**
6. **Blocked:** hexes *entirely* inside a federal Wilderness Area (wilderness.net 2024). These are roadless by law. Any mapped road always overrides, and "entirely inside" keeps road corridors carved out of wilderness (e.g. Trail Ridge Rd) open.
7. **Bridges and causeways:** any hex on a mapped road (either tier above, or a Natural Earth US road at 20 mph) is passable even over water or wilderness. This joins the Keys, outer Cape Cod, the Outer Banks, etc.
8. **Cost** of a step between neighbor hexes = center distance × (½/speed₁ + ½/speed₂). Shortest paths come from Dijkstra (scipy), one run per origin hex.
9. Each ZCTA is snapped to the nearest passable hex. Both measures are taken hex-center to hex-center, so a straight route reads the same at any distance.
10. **Circuity** follows the fastest (time-based) route and adds up the hex-to-hex miles along it, by walking Dijkstra's predecessor tree. **Freeway share** and **highway share** add up the freeway-hex and highway-hex miles along the same route.

### Attribution

The time ratio splits exactly: `log(ratio) = log(circuity) + log(slowness)`.

- The **slowness** part (not driving 60 mph: two-lane highways or local roads) goes to `no_freeway`.
- The **detour** part is split by geometry. For each pair the model also finds the shortest possible *distance* on the land grid three ways: as is, with water crossable, and with wilderness crossable. The miles water forces onto the shortest route, as a fraction of the actual route's extra miles, is water's part of the detour. Wilderness works the same way. Any detour left over means the fastest route swung out of the way to use a freeway, which goes to `no_freeway`.

Examples:

| pair | circuity | freeway share | time ratio | factors |
|---|---|---|---|---|
| Burlington → Ottumwa, IA (US-34 expressway) | 1.10 | 100% | 1.10 | `direct freeway` |
| Denver → Aspen, CO | 1.25 | 59% | 1.43 | `no freeway 100%` |
| Chicago → Grand Rapids (around Lake Michigan) | 1.40 | 100% | 1.40 | `water 60%, no freeway 40%` |
| Seattle → Bremerton (around Puget Sound) | 1.93 | 25% | 2.96 | `water 60%, no freeway 40%` |
| Copper Harbor, MI → Grand Portage, MN (around Lake Superior) | 4.41 | 43% | 5.25 | `water 80%, no freeway 20%` |

## Caveats

- **Speeds are three flat tiers** (60 / 45 / 20 mph), with no speed limits, curves, towns or grades. A rural two-lane highway at 45 mph is conservative (real ones often run 55–65); a road through a town is generous.
- TIGER secondary roads include some county highways in some states, and OSM `trunk` tagging varies a little by state. Divided trunk roads include some urban boulevards, which the model treats as 60 mph.
- Circuity still depends on the speeds, since they decide *which* route is fastest. A pair can get a high circuity because the model prefers a long freeway detour over a slow direct route. Attribution labels these `no_freeway`.
- **Mountains are only modeled through wilderness**, and only hexes entirely inside a Wilderness Area are blocked (~1,700 hexes). So `wilderness` is rarely the primary factor. There's no terrain or elevation layer: a mountain range with roads through it reads as `no_freeway` if no interstate crosses it.
- Hex zig-zag inflates even perfectly straight routes by ~5–15% (floor ≈ 1.1 for both measures).
- Pairs < ~10 mi apart are quantized by the 4-mile hex spacing; treat those values as noisy.
- No ferries, tolls, traffic, or seasonal closures.

## Rebuild

### Quick path (uses the committed hex grid, no downloads)

The model's hex grid ships in `grid/` (~6 MB), so the pair table can be rebuilt straight from a clone:

```
uv sync
uv run python -I scripts/compute_pairs.py 6  # all pairs (~10 min on 14 workers) -> output/zip_pairs_150mi.parquet
uv run python -I scripts/summarize.py         # -> output/zip_summary.csv, output/colorado_pairs.csv
uv run python -I scripts/make_map.py          # -> output/qa_map.png (state outlines only if data/raw/states.zip exists)
uv run python -I scripts/compute_pairs.py 6 --test 80202 81611   # spot-check one pair
```

The routing graphs are built from the hex table on first use (~10 s) and cached in `data/` (git-ignored).

`grid/` contents:

| file | what |
|---|---|
| `cells_r6.parquet` | **the hex table**, one row per H3 res-6 hex in the model (~235k). `cell` (H3 id), `lat`, `lon`, `kind` (0 land, 1 freeway, 2 water, 3 blocked wilderness), `speed_mph` (60 / 45 / 20; water and wilderness carry 20 for the counterfactual graphs), `is_highway` (= freeway), `in_wilderness`, `component` / `component_size` (connected pieces of the real road graph) |
| `zips_r6.parquet` | each ZCTA's centroid and the hex it snaps to: `zip`, `lat`, `lon`, `cell_idx` (row in the hex table), `snap_miles` |
| `grid_meta_r6.json` | speeds and counts |

### Full rebuild (regenerates `grid/` from the raw sources)

Only needed to change the inputs: speeds, road layers, wilderness, resolution. Fetch the raw data (~500 MB; `data/` and `output/` are git-ignored):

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
uv run python -I scripts/fetch_roads.py      # per-state TIGER secondary roads (~280 MB) + OSM trunk roads via Overpass (~100 MB, 30-60 min; re-run to resume)
uv run python -I scripts/build_grid.py 6     # -> grid/ (~2 min)
```

Then run the quick path.

Speeds are constants at the top of `scripts/build_grid.py` (`HWY_MPH`, `MID_MPH`, `LAND_MPH`). The distance cutoff is `MAX_MILES` in `scripts/compute_pairs.py`.

Raw inputs are in `data/raw/`: Census gazetteer 2024 ZCTA, TIGER 2024 primary and secondary roads, cb_2024 nation/state, Natural Earth 10m lakes, land and roads, OpenStreetMap trunk roads (© OpenStreetMap contributors, ODbL), and wilderness.net areas.
