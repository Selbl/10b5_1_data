"""An unchanged table keeps the earlier release's Parquet file, byte for byte."""

import gzip

import duckdb

from tenb51.release import build


def test_only_the_same_rows_keep_the_old_file(tmp_path, monkeypatch):
    table = next(iter(build.TABLES.values()))
    monkeypatch.setattr(build, "TABLES", {"same": table, "changed": table})
    key = table.primary_key[0]
    monkeypatch.setattr(build, "_order_by", lambda t: f'"{key}"')
    con = duckdb.connect()
    for name in ("same", "changed"):
        con.execute(f'CREATE TABLE {name} AS SELECT range AS "{key}", range % 7 AS b FROM range(9000)')
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    build.write_tables(con, old)
    # the same rows in other row groups, as another run of DuckDB may write them
    for name in ("same", "changed"):
        con.execute(f"COPY {name} TO '{old / name}.parquet' (FORMAT PARQUET, ROW_GROUP_SIZE 2048)")
    con.execute("UPDATE changed SET b = 99 WHERE b = 3")
    files = build.write_tables(con, new, old)
    assert (new / "same.parquet").read_bytes() == (old / "same.parquet").read_bytes()
    assert files["same"]["parquet"]["sha256"] == build._sha256(old / "same.parquet")
    assert (new / "changed.parquet").read_bytes() != (old / "changed.parquet").read_bytes()
    assert "99" in gzip.open(new / "changed.csv.gz", "rt").read()
