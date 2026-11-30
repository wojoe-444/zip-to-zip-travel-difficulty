"""Step 3: QA stats + small derived outputs (per-zip summary, Colorado CSV, top outliers)."""
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
T = f"'{(ROOT / 'output' / 'zip_pairs_150mi.parquet').as_posix()}'"
OUT = ROOT / "output"
con = duckdb.connect()
con.sql("SET enable_progress_bar=false")


def show(title, q):
    print(f"\n== {title}")
    print(con.sql(q).df().to_string(index=False))


show("counts", f"""SELECT count(*) n, count(ratio) with_ratio, sum(same_hex::int) same_hex,
    sum((ratio IS NULL AND NOT same_hex)::int) unreachable FROM {T}""")
show("ratio quantiles, pairs >= 25 mi", f"""SELECT unnest([0.01,0.1,0.25,0.5,0.75,0.9,0.99]) q,
    unnest(quantile_cont(ratio,[0.01,0.1,0.25,0.5,0.75,0.9,0.99])) ratio FROM {T} WHERE crow_miles>=25""")
show("histogram, pairs >= 25 mi", f"""SELECT least(floor(ratio*2)/2, 5) bucket, count(*) n FROM {T}
    WHERE crow_miles>=25 AND ratio IS NOT NULL GROUP BY 1 ORDER BY 1""")

# per-zip: average ratio to everything 50-150 mi away (both directions)
con.sql(f"""COPY (
  WITH both_dirs AS (SELECT zip_a zip, ratio, crow_miles FROM {T} UNION ALL SELECT zip_b, ratio, crow_miles FROM {T})
  SELECT b.zip, z.lat, z.lon, count(*) n_pairs_50_150,
         round(avg(ratio),3) mean_ratio, round(median(ratio),3) median_ratio, count(*) - count(ratio) n_unreachable
  FROM both_dirs b JOIN '{(ROOT / 'data' / 'zips_r6.parquet').as_posix()}' z USING(zip)
  WHERE crow_miles >= 50 GROUP BY ALL ORDER BY zip) TO '{(OUT / 'zip_summary.csv').as_posix()}' (HEADER)""")
show("zips with highest mean ratio (50-150 mi)", f"SELECT * FROM '{(OUT / 'zip_summary.csv').as_posix()}' ORDER BY mean_ratio DESC LIMIT 15")

# Colorado (ZCTAs 80000-81699) - both ends in CO
con.sql(f"""COPY (SELECT zip_a, zip_b, round(crow_miles,1) crow_miles, round(drive_hours,2) drive_hours, round(ratio,3) ratio
  FROM {T} WHERE zip_a BETWEEN '80000' AND '81699' AND zip_b BETWEEN '80000' AND '81699' ORDER BY zip_a, zip_b)
  TO '{(OUT / 'colorado_pairs.csv').as_posix()}' (HEADER)""")
show("Colorado: highest ratios, 75-150 mi apart", f"""SELECT * FROM '{(OUT / 'colorado_pairs.csv').as_posix()}'
  WHERE crow_miles BETWEEN 75 AND 150 ORDER BY ratio DESC LIMIT 15""")
show("national: highest ratios, >= 100 mi apart", f"""SELECT zip_a, zip_b, round(crow_miles,1) crow_miles,
  round(drive_hours,2) drive_hours, round(ratio,2) ratio FROM {T} WHERE crow_miles>=100 ORDER BY ratio DESC NULLS LAST LIMIT 15""")
