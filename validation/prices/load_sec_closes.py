"""Load the downloaded SEC fails-to-deliver files into a DuckDB file of closing prices.

    python validation/prices/load_sec_closes.py CACHE_DIR closes.duckdb

Table closes: sd (settlement date), sym, descr, px (the close on the trading day before sd).
"""
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import duckdb
import pyarrow as pa



def read(path):
    rows = []
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            for line in z.read(name).decode("latin-1").splitlines():
                p = line.split("|")  # the description can itself contain a pipe
                if len(p) >= 6 and p[0].isdigit():
                    rows.append((p[0], p[2], "|".join(p[4:-1]), p[-1].strip()))
    return pa.table(dict(zip(("d", "sym", "descr", "px"), map(list, zip(*rows)))))


def main():
    c = duckdb.connect(sys.argv[2])
    with ProcessPoolExecutor(4) as pool:
        raw = pa.concat_tables(pool.map(read, sorted(Path(sys.argv[1]).glob("*.zip")), chunksize=8))
    c.register("raw", raw)
    c.execute("""create or replace table closes as
    select try_strptime(d,'%Y%m%d')::date as sd, regexp_replace(upper(sym),'[^A-Z0-9]','','g') as sym,
      any_value(descr) as descr, median(try_cast(px as double)) as px
    from raw where try_cast(px as double) > 0 group by 1,2
    having sym <> '' and max(try_cast(px as double)) <= 1.01*min(try_cast(px as double))""")
    print(c.execute("select count(*), min(sd), max(sd), count(distinct sym) from closes").fetchall())


if __name__ == "__main__":
    main()
