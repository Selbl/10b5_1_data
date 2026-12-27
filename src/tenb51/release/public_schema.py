"""Release schema: the published tables, their columns, types and descriptions.

This module is the single source of truth for the data dictionary, the
Frictionless ``datapackage.json`` and the column order of every released file.

The public schema is deliberately separate from the pipeline's warehouse
models in ``tenb51.schema``: researchers cite and script against these column
names, so they only change with a ``RELEASE_SCHEMA_VERSION`` bump (minor for
additions, major for renames, removals or rows moved to another table). ``reconcile.py`` maps warehouse
columns onto these.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

RELEASE_SCHEMA_VERSION = "3.0.0"

EDGAR_ARCHIVE = "https://www.sec.gov/Archives/edgar/data"

# Values allowed in ``extraction_method``; the same as tenb51.schema.ExtractionMethod.
EXTRACTION_METHODS = ("xbrl", "form4_xml", "llm", "manual")


@dataclass(frozen=True)
class Column:
    name: str
    type: str  # one of: string, integer, number, boolean, date
    description: str
    required: bool = False
    enum: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Table:
    name: str
    description: str
    primary_key: tuple[str, ...]
    columns: tuple[Column, ...]
    foreign_keys: tuple[tuple[str, str, str], ...] = field(default=())  # (column, table, column)
    optional: bool = (
        False  # a large file most readers can skip; the browse site links to it but does not hold it
    )

    @property
    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]

    def column(self, name: str) -> Column:
        for c in self.columns:
            if c.name == name:
                return c
        raise KeyError(name)


# Provenance columns shared by every row-level table that can come from an
# extractor. Defined once so all tables describe them identically.
def _provenance(source_desc: str) -> tuple[Column, ...]:
    return (
        Column(
            "source_url",
            "string",
            f"Link to the source filing on EDGAR ({source_desc}). Every row has one.",
            required=True,
        ),
        Column(
            "extraction_method",
            "string",
            "How the row was produced: xbrl (Item 408 Inline XBRL tags), form4_xml (Form 4 XML or the SEC "
            "Insider Transactions data sets), llm (read from filing text by a language model), manual (added "
            "or fixed by a reviewed correction).",
            required=True,
            enum=EXTRACTION_METHODS,
        ),
        Column(
            "is_llm_extracted",
            "boolean",
            "True when the row itself was found by a language model (extraction_method = llm). Filter it out "
            "to keep only rows backed by structured SEC data.",
            required=True,
        ),
        Column(
            "llm_filled_fields",
            "string",
            "Semicolon-separated columns of a structured-data row whose values were filled from the LLM reading "
            "because the structured source does not carry them (for example direction). Empty when none.",
        ),
        Column(
            "passage_sha256",
            "string",
            "SHA-256 of the filing passage the values were read from, for reproducibility.",
        ),
        Column(
            "llm_provider",
            "string",
            "Extractor backend (for example ollama, mlx, anthropic). Empty when no LLM was used.",
        ),
        Column("llm_model", "string", "Model identifier used for extraction. Empty when no LLM was used."),
        Column("llm_quantization", "string", "Model quantization for local models (for example 8bit)."),
        Column("llm_prompt_version", "string", "Version of the extraction prompt."),
        Column("confidence", "number", "Confidence between 0 and 1. 1.0 for structured-data rows."),
        Column(
            "needs_review",
            "boolean",
            "True when the row failed a check: XBRL and LLM disagree, one source found the event and the other "
            "did not, or a validation rule failed. Flagged rows are released, not dropped. A reviewed correction clears the flag "
            "when it settles everything the row was flagged for.",
            required=True,
        ),
        Column(
            "corrected",
            "boolean",
            "True when at least one value was changed by a reviewed user correction.",
            required=True,
        ),
        Column(
            "correction_ids",
            "string",
            "Semicolon-separated IDs of corrections applied to this row (see corrections_applied.csv).",
        ),
    )


FILINGS = Table(
    name="filings",
    description=(
        "One row per 10-K, 10-Q or amendment screened for trading-arrangement disclosures, plus the 8-Ks "
        "that report a plan in this release and the Form 4s that reflect one: linked to a plan, or with a "
        "footnote that gives a plan's adoption date. Other 8-Ks and Form 4s are not listed, so do not use "
        "this table to count them."
    ),
    primary_key=("accession",),
    columns=(
        Column(
            "accession",
            "string",
            "EDGAR accession number, dashed form (0001234567-24-000123).",
            required=True,
        ),
        Column("issuer_cik", "integer", "Issuer CIK.", required=True),
        Column("issuer_name", "string", "Issuer name as filed."),
        Column(
            "ticker",
            "string",
            "Ticker where known, from SEC company tickers. For merging only; may be stale.",
        ),
        Column("form", "string", "Form type: 10-K, 10-Q, 8-K or 4, with /A for an amendment.", required=True),
        Column("filing_date", "date", "Date filed with the SEC.", required=True),
        Column("period_of_report", "date", "Fiscal period end the filing covers. 10-K and 10-Q only."),
        Column("is_amendment", "boolean", "True for amendments (forms ending in /A)."),
        Column("is_inline_xbrl", "boolean", "True when the filing is Inline XBRL."),
        Column(
            "has_ecd_xbrl", "boolean", "True when the filing carries ECD Item 408 trading-arrangement tags."
        ),
        Column("has_item408_passage", "boolean", "True when an Item 408 passage was found in the text."),
        Column(
            "n_plan_events",
            "integer",
            "Rows of plans whose filing_accession is this filing. 0 when it reports none, when it only repeats a "
            "plan (see plans.repeat_accessions), and for every Form 4.",
        ),
        Column(
            "superseded_by",
            "string",
            "Accession of a later amendment whose Item 408 disclosure replaces this one.",
        ),
        Column("source_url", "string", "Link to the filing index on EDGAR.", required=True),
    ),
)

REVIEW_REASONS = (
    "shares_differ",
    "dates_differ",
    "type_differs",
    "other_field_differs",
    "not_in_text",
    "not_in_tags",
    "shares_rescaled",
    "name_from_text",
    "modification_from_text",
    "termination_after_filing",
    "not_one_person",
    "surname_only",
    "adopted_or_intended",
    "quote_not_in_text",
    "date_not_in_text",
    "end_date_not_in_text",
    "date_after_filing",
    "other_check",
)

PLANS = Table(
    name="plans",
    description=(
        "One row per disclosed adoption, modification or termination of a Rule 10b5-1 plan, "
        "from 10-Ks and 10-Qs (since 2023 under Item 408(a) of Regulation S-K) "
        "and, where the release includes them, 8-Ks and their press releases. "
        "A plan disclosed again in later filings is one row. "
        "Trading arrangements that are not under Rule 10b5-1 are left out; the readings of them are in "
        "extraction_records."
    ),
    primary_key=("plan_event_id",),
    foreign_keys=(("filing_accession", "filings", "accession"), ("insider_id", "insiders", "insider_id")),
    columns=(
        Column(
            "plan_event_id",
            "string",
            "Stable ID for this disclosure event: filing accession, a colon and a sequence number.",
            required=True,
        ),
        Column(
            "plan_id",
            "string",
            "ID of the plan. An adoption and its later termination share a plan_id when they can be matched.",
            required=True,
        ),
        Column("issuer_cik", "integer", "Issuer CIK.", required=True),
        Column("issuer_name", "string", "Issuer name as filed."),
        Column("ticker", "string", "Ticker where known. For merging only."),
        Column(
            "insider_id",
            "string",
            "Insider ID (see insiders): cik:<owner CIK> when matched to Form 4 filings, otherwise name:<issuer CIK>:<normalised name>.",
            required=True,
        ),
        Column("insider_cik", "integer", "Reporting-owner CIK when the name was matched to Form 4 filings."),
        Column(
            "insider_name",
            "string",
            'Insider name as disclosed. A bare surname ("Mr. Kimmel") is replaced by the full name when only '
            "one insider of the company has it; notes then gives the name as disclosed.",
            required=True,
        ),
        Column(
            "insider_title",
            "string",
            "Title or role as disclosed (for example Chief Financial Officer, Director).",
        ),
        Column("action", "string", "Disclosed action.", required=True, enum=("adopt", "terminate", "modify")),
        Column(
            "intended_only",
            "boolean",
            "True when an 8-K says only that the insider intends to adopt the plan. action is then adopt, but no "
            "filing confirms that it was adopted. Leave these rows out to count adopted plans.",
            required=True,
        ),
        Column(
            "arrangement_type",
            "string",
            "rule10b5_1 for a Rule 10b5-1(c) plan; unknown where the filing does not say whether the plan is under "
            "the Rule. Non-Rule 10b5-1 trading arrangements are not in this table.",
            required=True,
            enum=("rule10b5_1", "unknown"),
        ),
        Column(
            "action_date",
            "date",
            "Date of adoption, modification or termination as disclosed. Empty when the text gives only another "
            "date, such as that of the announcement (see announced_date and notes).",
        ),
        Column(
            "adoption_date",
            "date",
            "Adoption date of the plan: equal to action_date for adoptions, taken from the matched adoption for terminations, "
            "or from the filing of the termination when the adoption is not in the data.",
        ),
        Column(
            "announced_date",
            "date",
            "Date on which the company announced the plan (on termination rows, the termination), when the filing states it ('On May 13, 2002, the Company "
            "announced...'). Not the adoption date, which is usually earlier or not given. Empty when the filing "
            "gives no such date; first_disclosed_date is then the first date the plan is known to be public.",
        ),
        Column(
            "plan_end_date",
            "date",
            "Scheduled expiry of the plan, if disclosed. For a plan that covers only options about to expire, it can be the "
            "day the options expire, when the filing gives no other end.",
        ),
        Column("duration_text", "string", "Duration as written (for example 'until all shares are sold')."),
        Column(
            "direction",
            "string",
            "Whether the plan covers sales, purchases or both; unknown when the filing does not say or the plan covers only gifts.",
            enum=("sale", "purchase", "both", "unknown"),
        ),
        Column(
            "aggregate_shares",
            "number",
            "Aggregate number of securities the plan covers, if disclosed as a number. Empty when the filing gives only "
            "a total for several people, an amount per week, month or quarter, a dollar amount, or shares already traded or left unsold.",
        ),
        Column(
            "filing_accession",
            "string",
            "Accession of the 10-K, 10-Q or 8-K that disclosed the event. When both an 8-K and a 10-K or 10-Q "
            "did, and the latter gives the date, it is the latter.",
            required=True,
        ),
        Column("filing_form", "string", "Form type of the disclosing filing."),
        Column("filing_date", "date", "Filing date of the disclosing filing.", required=True),
        Column("period_of_report", "date", "Fiscal period end of the disclosing filing."),
        Column(
            "notes",
            "string",
            "What the text says about the plan that no other column holds, in fixed wording: when it was "
            "announced, when the company was told of it, the month or quarter of adoption when no day is given, "
            "when trading under it starts and by when it ends, a name given only as a surname, the trust or company "
            "whose name the plan is in, and what the filing's tag says where the text corrects it. Read by rules, not by a model. Empty when none was found.",
        ),
        Column("n_filings_disclosing", "integer", "Number of filings that disclosed this event."),
        Column("first_disclosed_date", "date", "Filing date of the first filing that disclosed this event."),
        Column("last_disclosed_date", "date", "Filing date of the last filing that disclosed this event."),
        Column(
            "repeat_accessions",
            "string",
            "Semicolon-separated accessions of the other filings that disclosed this event. Empty when none.",
        ),
        Column(
            "possible_repeat_of",
            "string",
            "plan_event_id of an earlier event that may be the same one, when the filings do not say enough "
            "to be sure (usually no exact date). Rows where this is not empty can be left out, but many "
            "undated repeats are not marked: to count plans, also keep only adoptions with an action_date.",
        ),
        Column(
            "xbrl_llm_agree",
            "boolean",
            "For events read from both XBRL tags and text: True when they match on dates and share counts. Empty when only one source exists.",
        ),
        Column(
            "review_reason",
            "string",
            "Why needs_review is true, as one or more codes separated by semicolons. shares_differ, dates_differ, type_differs, other_field_differs: "
            "the filing's tags and its text say different things. not_in_text: tagged, but not found in the text. not_in_tags: "
            "found in the text of a filing whose tags lack it. shares_rescaled: the tag was 1,000 or 1,000,000 times too high. "
            "name_from_text: the tag names someone else. modification_from_text: tagged as an adoption or termination, called a "
            "modification in the text. termination_after_filing: dated after the filing. not_one_person: a group, a role, a trust "
            "or a company. surname_only: the filing gives no first name there. adopted_or_intended: the 8-K may speak of a plan still "
            "to come. quote_not_in_text, date_not_in_text, end_date_not_in_text: a check found the model's quote, or a date it gave, not "
            "word for word in the text; a date that fails is left empty. date_after_filing: the model's date is after the filing. In a "
            "filing with several plans these four may be about another of them. share_sum_unclear: aggregate_shares adds up several "
            "amounts in the text, and a reading of it does not settle the plan's total (monthly amounts, or several people's plans together). other_check: "
            "none of these; mostly rows that a first comparison flagged and on which tag and text now agree.",
        ),
        Column(
            "n_trades_linked", "integer", "Trades linked to this plan in plan_trade_links (on adoption rows)."
        ),
        Column(
            "plan_outcome",
            "string",
            "What the filings show happened to the plan; the same on every row of a plan_id. The first that "
            "applies: intended (intended_only is true), terminated (a termination dated no later than its filing was disclosed; n_trades_linked on the adoption row says whether "
            "it traded before), traded (at least one linked trade), unknown (no adoption date or end date, the "
            "insider was not matched to Form 4s, or Form 4s are not loaded for the whole period), still_open "
            "(the end date is later than the Form 4s loaded can show), possible_trades (the insider "
            "traded in the plan's direction between adoption and end date, but nothing ties the trades to the plan), "
            "no_trades_seen (the plan ended with no such trade). no_trades_seen is not proof of a "
            "cancellation: many plans trade only above a set price.",
            enum=(
                "intended",
                "terminated",
                "traded",
                "possible_trades",
                "no_trades_seen",
                "still_open",
                "unknown",
            ),
        ),
        *_provenance("the 10-K, 10-Q or 8-K that disclosed the event"),
    ),
)

TRADES = Table(
    name="trades",
    description=(
        "Plan trades only: Form 4 transactions that are linked to a plan (plan_trade_links), have a footnote that "
        "mentions a 10b5-1 plan, or are on a Form 4 with the 10b5-1 checkbox ticked. The checkbox covers a whole form, "
        "so grants (A), shares withheld for tax (F), returns to the company (D), inheritances (W) and voting-trust "
        "moves (Z) with neither a link nor such a footnote are in other_trades. All other Form 4 transactions are "
        "there too, with the same columns: stack the two files for every trade."
    ),
    primary_key=("trade_id",),
    foreign_keys=(("insider_id", "insiders", "insider_id"),),
    columns=(
        Column(
            "trade_id",
            "string",
            "Stable ID: Form 4 accession, a colon and the row key within the filing.",
            required=True,
        ),
        Column("accession", "string", "Form 4 accession number.", required=True),
        Column("form", "string", "4 or 4/A."),
        Column("issuer_cik", "integer", "Issuer CIK.", required=True),
        Column("ticker", "string", "Issuer trading symbol as reported on the Form 4."),
        Column("insider_id", "string", "Insider ID (see insiders).", required=True),
        Column("insider_cik", "integer", "Reporting-owner CIK."),
        Column("insider_name", "string", "Reporting-owner name as filed."),
        Column("is_director", "boolean", "Reporting owner is a director."),
        Column("is_officer", "boolean", "Reporting owner is an officer."),
        Column("is_ten_percent_owner", "boolean", "Reporting owner holds 10% or more."),
        Column("officer_title", "string", "Officer title as reported."),
        Column("filing_date", "date", "Form 4 filing date."),
        Column("transaction_date", "date", "Transaction date."),
        Column("security_title", "string", "Security title."),
        Column("is_derivative", "boolean", "True for Table II (derivative) rows."),
        Column("transaction_code", "string", "SEC transaction code (S, P, M, F, G and so on)."),
        Column("shares", "number", "Number of securities in the transaction."),
        Column("price", "number", "Price per security, if reported."),
        Column("acquired_disposed", "string", "A (acquired) or D (disposed).", enum=("A", "D")),
        Column("shares_owned_after", "number", "Securities owned following the transaction."),
        Column("direct_indirect", "string", "D (direct) or I (indirect) ownership.", enum=("D", "I")),
        Column(
            "rule_10b5_1_checkbox",
            "boolean",
            "The Form 4 Rule 10b5-1 checkbox (AFF10B5ONE), on Forms 4 filed from April 2023.",
        ),
        Column(
            "superseded_by",
            "string",
            "Accession of a later 4/A that reports this transaction again. Leave these rows out when counting "
            "or adding up trades.",
        ),
        Column(
            "is_joint_filer_copy",
            "boolean",
            "True on the second and later reporting owners' rows of a jointly filed Form 4. They repeat the "
            "first owner's transaction, so leave them out when adding up shares across insiders.",
        ),
        Column(
            "price_check",
            "string",
            "Open-market prices (codes P and S, not derivative) against other Form 4s for the same security within 10 days, "
            "before and after the trade. unusual: more than 1.5 times above or below all of them. in_line: compared and not "
            "unusual, which does not prove the price right. not_checked: fewer than two other Form 4s to compare with, or they "
            "disagree with each other, or not an open-market trade with a price. The price itself is always as filed.",
            required=True,
            enum=("unusual", "in_line", "not_checked"),
        ),
        Column(
            "price_check_reason",
            "string",
            "For unusual prices, the likely cause from fixed rules, not from reading the filing. decimal_point: 10, 100 or more times "
            "off. share_count_or_total: the number of shares or the total value. option_exercise_price: the price of an option "
            "exercise in the same filing. direction_contradicts_code: a sale marked acquired, or a purchase marked disposed. "
            "transaction_year: fits other Form 4s if the trade was in the filing's year. unexplained: none of these; it can be "
            "right, such as an offering price.",
            enum=(
                "decimal_point",
                "share_count_or_total",
                "option_exercise_price",
                "direction_contradicts_code",
                "transaction_year",
                "unexplained",
            ),
        ),
        Column(
            "footnote_mentions_plan", "boolean", "True when a footnote on this row refers to a 10b5-1 plan."
        ),
        Column("footnote_plan_adoption_date", "date", "Plan adoption date stated in a footnote, if any."),
        *_provenance("the Form 4"),
    ),
)

OTHER_TRADES = replace(
    TRADES,
    name="other_trades",
    description=(
        "Optional and large: every Form 4 transaction collected that is not in trades, so with no sign of a 10b5-1 plan. "
        "Same columns and trade_id as trades, and no row is in both. You need it only to compare plan trades with other "
        "insider trades. Before April 2023 Form 4s had no checkbox, so some of these may have been under a plan."
    ),
    optional=True,
)

PLAN_TRADE_LINKS = Table(
    name="plan_trade_links",
    description="Links between plans and the Form 4 trades executed under them. Links are inferred; see link_method.",
    primary_key=("plan_id", "trade_id"),
    foreign_keys=(("trade_id", "trades", "trade_id"),),
    columns=(
        Column("plan_id", "string", "Plan (see plans.plan_id).", required=True),
        Column("trade_id", "string", "Linked trade.", required=True),
        Column(
            "link_method",
            "string",
            "footnote_date: a Form 4 footnote gives this plan's adoption date. checkbox_window: the Rule 10b5-1 "
            "checkbox is ticked and the trade falls between adoption and termination or expiry, unless its footnote dates another plan or it is "
            "in the first 90 days of a plan adopted after February 27, 2023. Grants and tax withholding are not linked. manual: added "
            "by a correction.",
            required=True,
            enum=("footnote_date", "checkbox_window", "manual"),
        ),
        Column(
            "link_confidence",
            "number",
            "Between 0 and 1. Lower when several plans of the same insider overlap the trade date.",
        ),
    ),
)

INSIDERS = Table(
    name="insiders",
    description="One row per insider appearing in plans, trades or other_trades.",
    primary_key=("insider_id",),
    columns=(
        Column(
            "insider_id",
            "string",
            "cik:<owner CIK> when known, otherwise name:<issuer CIK>:<normalised name>.",
            required=True,
        ),
        Column("insider_cik", "integer", "Reporting-owner CIK, when known."),
        Column("insider_name", "string", "Name as most recently reported.", required=True),
        Column(
            "normalized_name", "string", "Lower-case name without titles or punctuation, used for matching."
        ),
        Column("issuer_ciks", "string", "Semicolon-separated CIKs of issuers this insider appears with."),
        Column("latest_title", "string", "Most recent title disclosed in a plan event."),
        Column("n_plan_events", "integer", "Plan events for this insider in the release."),
        Column("n_trades", "integer", "Form 4 trades for this insider, in trades and other_trades together."),
    ),
)

INSIDER_COMPANIES = Table(
    name="insider_companies",
    description=(
        "One row per insider and company, to follow people who change companies. The dates are those of the "
        "filings in this release that name the person there, not hiring or departure dates."
    ),
    primary_key=("insider_id", "issuer_cik"),
    foreign_keys=(("insider_id", "insiders", "insider_id"),),
    columns=(
        Column(
            "insider_id",
            "string",
            "Insider ID (see insiders). cik: IDs follow a person between companies; name: IDs cannot, so "
            "someone never matched to a Form 4 has a different ID at each company.",
            required=True,
        ),
        Column("issuer_cik", "integer", "Issuer CIK.", required=True),
        Column("insider_cik", "integer", "Reporting-owner CIK, when known."),
        Column("insider_name", "string", "Name as most recently reported at this company.", required=True),
        Column("issuer_name", "string", "Issuer name as most recently filed, where known."),
        Column("ticker", "string", "Ticker as most recently reported. For merging only."),
        Column(
            "title",
            "string",
            "Most recent title at this company, from a plan disclosure or a Form 4. Officer, Director or 10% "
            "owner when the Form 4 gives only the relationship.",
        ),
        Column("first_seen_date", "date", "Filing date of the first filing that names them at this company."),
        Column("last_seen_date", "date", "Filing date of the last filing that names them at this company."),
        Column("n_plan_events", "integer", "Plan events for this insider at this company."),
        Column(
            "n_trades",
            "integer",
            "Form 4 trades for this insider at this company, in trades and other_trades together.",
        ),
    ),
)

FOOTNOTE_PLANS = Table(
    name="footnote_plans",
    description=(
        "One row per insider, company and plan adoption date given in a Form 4 footnote, with what was traded "
        "under it so far. Most of these plans were never disclosed in a 10-K, 10-Q or 8-K, so plans does not "
        "have them (plan_id is then empty). A footnote says when a plan was adopted, not its size or end. "
        "Form 4 rows replaced by a 4/A and copies for joint filers are not counted."
    ),
    primary_key=("insider_id", "issuer_cik", "adoption_date"),
    foreign_keys=(("insider_id", "insiders", "insider_id"),),
    columns=(
        Column("insider_id", "string", "Insider ID (see insiders).", required=True),
        Column("issuer_cik", "integer", "Issuer CIK.", required=True),
        Column("adoption_date", "date", "Plan adoption date given in the footnote.", required=True),
        Column("insider_cik", "integer", "Reporting-owner CIK."),
        Column("insider_name", "string", "Reporting-owner name on the latest of these Form 4s."),
        Column(
            "insider_title",
            "string",
            "Title on the latest of these Form 4s. Officer, Director or 10% owner when it gives only the relationship.",
        ),
        Column("issuer_name", "string", "Issuer name as most recently filed, where known."),
        Column("ticker", "string", "Ticker on the latest of these Form 4s. For merging only."),
        Column(
            "plan_id",
            "string",
            "The plan in plans that this insider adopted at this company on this date. Empty when there is none; "
            "the first when there are several.",
        ),
        Column(
            "n_matching_plans",
            "integer",
            "Plans in plans adopted by this insider on this date.",
            required=True,
        ),
        Column(
            "first_trade_date",
            "date",
            "Date of the first transaction whose footnote gives this adoption date.",
        ),
        Column("last_trade_date", "date", "Date of the last such transaction."),
        Column(
            "n_trades",
            "integer",
            "Form 4 transactions whose footnote gives this adoption date, of every kind, including option exercises.",
            required=True,
        ),
        Column(
            "security_title",
            "string",
            "The non-derivative security with the most shares sold or bought under the plan. The next four columns "
            "are about this security only. Empty when there was no open-market sale or purchase.",
        ),
        Column("n_sales", "integer", "Sales (transaction code S) of security_title.", required=True),
        Column("shares_sold", "number", "Shares of security_title sold. Empty when none."),
        Column("n_purchases", "integer", "Purchases (transaction code P) of security_title.", required=True),
        Column("shares_purchased", "number", "Shares of security_title bought. Empty when none."),
        Column(
            "other_securities",
            "string",
            "Other non-derivative securities sold or bought under the plan, not added in (see trades).",
        ),
        Column("n_form4s", "integer", "Form 4 filings with these transactions.", required=True),
        Column(
            "date_from_llm",
            "boolean",
            "True when a language model read the date in at least one footnote; False when a regular expression read them all.",
            required=True,
        ),
        Column(
            "needs_review",
            "boolean",
            "True when one of the transactions needs review, or the adoption date is after the first transaction.",
            required=True,
        ),
    ),
)

TABLES: dict[str, Table] = {
    t.name: t
    for t in (
        FILINGS,
        PLANS,
        TRADES,
        OTHER_TRADES,
        PLAN_TRADE_LINKS,
        INSIDERS,
        INSIDER_COMPANIES,
        FOOTNOTE_PLANS,
    )
}

# Types used when casting into DuckDB.
DUCKDB_TYPES = {
    "string": "VARCHAR",
    "integer": "BIGINT",
    "number": "DOUBLE",
    "boolean": "BOOLEAN",
    "date": "DATE",
}
