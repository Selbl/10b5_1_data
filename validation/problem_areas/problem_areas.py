"""List the plan rows most worth a second reading, and price it. Reads a release; calls no model.

    python validation/problem_areas/problem_areas.py dist/releases/v2026.12.4

Writes targets.csv (one row per plan event and group) and counts.json next to this script.
"""
import json
import sys
from pathlib import Path

import duckdb

from tenb51.extract.pricing import Workload, cost

rel, here = Path(sys.argv[1]), Path(__file__).parent
c = duckdb.connect()
q = lambda s: c.execute(s).fetchall()
for t in ("plans", "trades", "plan_trade_links", "extraction_records", "extraction_passages"):
    c.execute(f"create view {t} as select * from '{rel}/{t}.parquet'")
c.execute("""create table p as select *, lower(split_part(insider_name,' ',-1)) as last,
  case when filing_form like '8-K%' then '8-K' when extraction_method='xbrl' then '10-K/Q tags'
  when filing_date<'2023-07-01' then '10-K/Q text before July 2023' else '10-K/Q text later' end as seg from plans""")
c.execute("""create table rec as select accession, action, extraction_method as m, passage_sha256 as sha,
  lower(split_part(insider_name,' ',-1)) as last, plan_date, aggregate_shares as sh from extraction_records""")
# The tag and the model's reading of the same event: same filing, action and last name, closest values.
c.execute("""create table pairs as select p.plan_event_id, l.sha, x.plan_date xd, l.plan_date ld, x.sh xs, l.sh ls
from p join rec x on x.m='xbrl' and x.accession=p.filing_accession and x.action=p.action and x.last=p.last
join rec l on l.m='llm' and l.accession=p.filing_accession and l.action=p.action and l.last=p.last
where p.xbrl_llm_agree=false and p.seg='10-K/Q tags' and p.llm_model is not null
qualify row_number() over (partition by plan_event_id
  order by (x.plan_date=l.plan_date) desc nulls last, (x.sh=l.sh) desc nulls last)=1""")
NOT_A_PERSON = r"(?i)\\b(inc|llc|l\\.?p\\.?|corp|fund|partners|capital|company|holdings|group|officers|directors|certain|management)\\b".replace("\\\\", "\\")
c.execute(f"""create table targets as
select 'A tag and text disagree on shares or date' as grp, plan_event_id, sha from pairs where xs<>ls or xd<>ld
union all select 'B name is a company, a bare surname or unnamed people', plan_event_id, passage_sha256 from p
  where not contains(trim(insider_name),' ') or regexp_matches(insider_name,'{NOT_A_PERSON}')
union all select 'C 10-K/Q text before July 2023, first disclosure', plan_event_id, passage_sha256 from p
  where seg='10-K/Q text before July 2023' and possible_repeat_of is null
union all select 'D later 10-K/Q text, flagged', plan_event_id, passage_sha256 from p
  where seg='10-K/Q text later' and needs_review""")
c.execute("create table ps as select passage_sha256 as sha, any_value(passage_text) as txt from extraction_passages group by 1")


def price(where):
    n, chars = q(f"select count(*), avg(length(txt)) from (select distinct sha from targets where {where}) join ps using (sha)")[0]
    # 2,200 system tokens, about 3 characters a token; output lengths are assumed, thinking included
    return {"passages": n, **{m: [round(cost(m, Workload(n, 2200, chars/3, o), cache_hit_rate=h), 2) for h in (0.9, 0)]
            for m, o in (("claude-haiku-5-5", 200), ("claude-sonnet-5-5", 600), ("claude-opus-5-5", 900))}}


out = {"release": rel.name, "usd_range": "batch API: 90% cache hits, no cache hits", "groups": {}}
for g, n, linked in q("""select grp, count(*), count(*) filter (n_trades_linked>0) from targets
                         join plans using (plan_event_id) group by 1 order by 1"""):
    out["groups"][g] = {"rows": n, "with_linked_trades": linked, **price(f"grp='{g}'")}
out["all_groups"] = {"rows": q("select count(distinct plan_event_id) from targets")[0][0], **price("true")}
out["share_disagreements"] = dict(q("""select case when p.aggregate_shares=ls then 'text value released'
  when p.aggregate_shares=xs then 'tag value released' else 'other' end, count(*)
  from pairs join p using (plan_event_id) where xs<>ls group by 1"""))
out["plan_rows"] = {s: dict(zip(("rows", "flagged", "possible_repeat", "no_date", "no_shares", "no_sec_number"), r))
  for s, *r in q("""select seg, count(*), count(*) filter (needs_review), count(possible_repeat_of),
  count(*) filter (action_date is null), count(*) filter (aggregate_shares is null), count(*) filter (insider_cik is null)
  from p group by 1 order by 2 desc""")}
out["flagged_with_no_visible_reason"] = q("""select count(*) from p where needs_review and coalesce(xbrl_llm_agree,true)
  and possible_repeat_of is null and action_date is not null and insider_cik is not null and llm_model is not null and notes is null""")[0][0]
(here / "counts.json").write_text(json.dumps(out, indent=2) + "\n")
c.execute(f"""copy (select grp, plan_event_id, issuer_name, insider_name, action, action_date, aggregate_shares,
  n_trades_linked, filing_date, source_url from targets join plans using (plan_event_id) order by 1, 2) to '{here}/targets.csv' (header)""")
print(json.dumps(out, indent=1))
