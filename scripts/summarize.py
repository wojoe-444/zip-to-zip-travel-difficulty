"""Step 3: QA stats + small derived outputs (per-zip summary, Colorado CSV, top outliers)."""
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
T = f"'{(ROOT / 'output' / 'zip_pairs_150mi.parquet').as_posix()}'"
OUT = ROOT / "output"
ZIPS = f"'{(ROOT / 'grid' / 'zips_r6.parquet').as_posix()}'"
SUMMARY = f"'{(OUT / 'zip_summary.csv').as_posix()}'"
CO = f"'{(OUT / 'colorado_pairs.csv').as_posix()}'"
con = duckdb.connect()
con.sql("SET enable_progress_bar=false")


def show(title, q):
    print(f"\n== {title}")
    print(con.sql(q).df().to_string(index=False))


show("counts", f"""SELECT count(*) n, count(circuity) with_value, sum(same_hex::int) same_hex,
    count(*) FILTER (WHERE primary_factor = 'unreachable') unreachable FROM {T}""")
show("by distance band", f"""SELECT CASE WHEN crow_miles<10 THEN '00-10' WHEN crow_miles<25 THEN '10-25'
      WHEN crow_miles<50 THEN '25-50' WHEN crow_miles<100 THEN '50-100' ELSE '100-150' END AS miles, count(*) pairs,
    round(median(circuity),2) med_circuity, round(quantile_cont(circuity,0.99),2) p99_circuity,
    round(avg(freeway_share),2) avg_freeway_share, round(avg(highway_share),2) avg_highway_share,
    round(median(ratio),2) med_time_ratio
  FROM {T} WHERE circuity IS NOT NULL GROUP BY 1 ORDER BY min(crow_miles)""")
show("primary factor", f"""SELECT primary_factor, count(*) n, round(100.0*count(*)/sum(count(*)) OVER (),1) pct,
    round(median(ratio),2) med_ratio, round(median(circuity),2) med_circuity
  FROM {T} WHERE primary_factor IS NOT NULL GROUP BY 1 ORDER BY n DESC""")
show("most common factor labels", f"""SELECT factors, count(*) n FROM {T} WHERE factors IS NOT NULL
  GROUP BY 1 ORDER BY n DESC LIMIT 12""")

# per-zip: everything 25-150 mi away (both directions)
con.sql(f"""COPY (
  WITH both_dirs AS (
    SELECT zip_a zip, circuity, freeway_share, highway_share, ratio, primary_factor, crow_miles FROM {T}
    UNION ALL SELECT zip_b, circuity, freeway_share, highway_share, ratio, primary_factor, crow_miles FROM {T})
  SELECT b.zip, z.lat, z.lon, count(*) n_pairs_25_150,
         round(median(circuity),3) median_circuity, round(quantile_cont(circuity,0.9),3) p90_circuity,
         round(avg(freeway_share),3) mean_freeway_share, round(avg(highway_share),3) mean_highway_share,
         round(median(ratio),3) median_time_ratio,
         round(avg((primary_factor='water')::int),3) pct_water,
         round(avg((primary_factor='wilderness')::int),3) pct_wilderness,
         round(avg((primary_factor='no_freeway')::int),3) pct_no_freeway,
         round(avg((primary_factor='direct_freeway')::int),3) pct_direct_freeway,
         count(*) FILTER (WHERE primary_factor='unreachable') n_unreachable
  FROM both_dirs b JOIN {ZIPS} z USING(zip)
  WHERE crow_miles >= 25 GROUP BY ALL ORDER BY zip) TO {SUMMARY} (HEADER)""")
show("zips with highest median circuity (25-150 mi)", f"SELECT * FROM {SUMMARY} ORDER BY median_circuity DESC LIMIT 10")

# Colorado (ZCTAs 80000-81699) - both ends in CO
con.sql(f"""COPY (SELECT zip_a, zip_b, round(crow_miles,1) crow_miles, round(route_miles,1) route_miles,
    round(circuity,3) circuity, round(freeway_share,3) freeway_share, round(highway_share,3) highway_share,
    round(drive_hours,2) drive_hours,
    round(ratio,3) time_ratio, primary_factor, factors
  FROM {T} WHERE zip_a BETWEEN '80000' AND '81699' AND zip_b BETWEEN '80000' AND '81699' ORDER BY zip_a, zip_b)
  TO {CO} (HEADER)""")
show("Colorado: highest time ratio, 50-150 mi apart", f"""SELECT * FROM {CO}
  WHERE crow_miles BETWEEN 50 AND 150 ORDER BY time_ratio DESC LIMIT 10""")
show("national: highest circuity, >= 50 mi apart", f"""SELECT zip_a, zip_b, round(crow_miles,1) crow_miles,
  round(circuity,2) circuity, round(freeway_share,2) freeway_share, round(ratio,2) time_ratio, factors
  FROM {T} WHERE crow_miles>=50 ORDER BY circuity DESC NULLS LAST LIMIT 10""")
show("wilderness-driven pairs (largest wilderness share)", f"""SELECT zip_a, zip_b, round(crow_miles,1) crow_miles,
  round(circuity,2) circuity, round(ratio,2) time_ratio, factors
  FROM {T} WHERE crow_miles>=25 ORDER BY wilderness_share DESC NULLS LAST LIMIT 10""")
