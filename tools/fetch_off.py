"""Download EN/DE ingredient lists from the Open Food Facts parquet (ODbL) with DuckDB.

Only the needed columns are read over HTTP. Output: data/off_en_de.jsonl
"""
import json
import sys
from pathlib import Path

import duckdb

OUT = Path(sys.argv[1])
LIMIT = int(sys.argv[2]) if len(sys.argv) > 2 else 8000
URL = "https://huggingface.co/datasets/openfoodfacts/product-database/resolve/main/food.parquet"

con = duckdb.connect()
con.execute("INSTALL httpfs; LOAD httpfs; SET threads=1; SET http_retries=12; SET http_retry_wait_ms=8000; SET http_retry_backoff=2;")
sql = f"""
WITH t AS (
  SELECT code, brands, categories_tags,
         list_filter(ingredients_text, lambda x: x.lang = 'en') AS en,
         list_filter(ingredients_text, lambda x: x.lang = 'de') AS de
  FROM read_parquet('{URL}')
  WHERE len(ingredients_text) >= 2
)
SELECT code, brands, categories_tags, en[1].text AS en, de[1].text AS de
FROM t
WHERE len(en) > 0 AND len(de) > 0
  AND length(en[1].text) BETWEEN 40 AND 1500
  AND length(de[1].text) BETWEEN 40 AND 1500
  AND en[1].text <> de[1].text
LIMIT {LIMIT}
"""
OUT.parent.mkdir(parents=True, exist_ok=True)
n = 0
with OUT.open("w", encoding="utf-8") as f:
    cur = con.execute(sql)
    while True:
        rows = cur.fetchmany(200)
        if not rows:
            break
        for code, brands, cats, en, de in rows:
            f.write(json.dumps({"code": code, "brands": brands, "cats": cats, "en": en, "de": de}, ensure_ascii=False) + "\n")
            n += 1
        print("rows", n, flush=True)
print("done", n)
