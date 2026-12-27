"""Render the human-readable data dictionary from ``public_schema``."""

from __future__ import annotations

from .public_schema import RELEASE_SCHEMA_VERSION, TABLES


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_data_dictionary(version: str | None = None) -> str:
    head = f"Release {version}, schema " if version else "Schema "
    lines = [
        "# Data dictionary",
        "",
        f"{head}version {RELEASE_SCHEMA_VERSION}. Generated from `src/tenb51/release/public_schema.py`; "
        "do not edit by hand.",
        "",
        "Every table ships as Parquet (typed, recommended) and gzipped CSV (UTF-8, comma-separated, "
        "ISO dates, empty field for missing). `datapackage.json` holds the same schema in Frictionless form.",
        "",
        "Join keys: `issuer_cik` (every table but plan_trade_links and insiders, which lists companies in issuer_ciks) to "
        "your own Compustat, CRSP or other data through a CIK link; it is a number with no leading zeros. "
        "`ticker` is provided for convenience but changes over time. `plans.plan_id` joins to "
        "`plan_trade_links.plan_id`, and `trade_id` joins links to `trades`. `insider_id` joins plans, "
        "trades, other_trades, insiders, insider_companies and footnote_plans.",
        "",
        "Form 4 trades come in two files. **`trades` has the plan trades** and is the one most work needs. "
        "**`other_trades` has every other Form 4 trade** and is optional and much larger. They have the same columns and "
        "share no row, so stacking them gives all trades: "
        "`SELECT * FROM 'trades.parquet' UNION ALL SELECT * FROM 'other_trades.parquet'`.",
        "",
        "## Tables",
        "",
    ]
    for t in TABLES.values():
        lines.append(f"- [`{t.name}`](#{t.name}): {t.description}")
    lines.append("")
    for t in TABLES.values():
        lines += [
            f"## {t.name}",
            "",
            t.description,
            "",
            f"Primary key: {', '.join(f'`{c}`' for c in t.primary_key)}.",
        ]
        if t.foreign_keys:
            refs = "; ".join(f"`{c}` to `{rt}.{rc}`" for c, rt, rc in t.foreign_keys)
            lines.append(f"References: {refs}.")
        lines += ["", "| Column | Type | Required | Description |", "|---|---|---|---|"]
        for c in t.columns:
            desc = c.description
            if c.enum:
                desc += " Values: " + ", ".join(f"`{v}`" for v in c.enum) + "."
            lines.append(f"| `{c.name}` | {c.type} | {'yes' if c.required else ''} | {_cell(desc)} |")
        lines.append("")
    return "\n".join(lines)
