"""Task contracts of the Phase 1B pilot, written before any reference code.

A :class:`Contract` fixes everything an implementation must agree on: input schema, valid joins,
filters, the calculation, output columns and grain, rounding, NULL behaviour, and how duplicates and
invalid rows are handled. It also declares the *negative controls* – deliberately wrong, single-defect
implementations – and, per fixture, the outcome the benchmark evaluator must report for each of them
(``pass`` when the fixture cannot reveal the defect, otherwise a :data:`execution.compare.MISMATCH_CODES`
code). Nothing here depends on the references; the references, oracle and fixtures depend on this module.

Main workflows (the pilot exit check):

* ``posted_totals``   – posted transaction totals by account type and currency (banking);
* ``regional_margin`` – regional margin on a net-sales basis by region and currency (retail).

Follow-up cases (run after the pilot, same machinery):

* ``fiscal_boundary`` – ``posted_totals`` restricted to fiscal Q1 of FY2025/26 (fiscal year starts 1 April)
  by posting date;
* ``missing_values``  – ``regional_margin`` unchanged, on a fixture built around NULL cost and NULL
  discount/returns.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from ..execution.compare import MISMATCH_CODES
from ..tasks.fixtures import Column

__all__ = [
    "ACCOUNTS_COLUMNS", "BRANCHES_COLUMNS", "CONTRACTS", "Contract", "FOLLOW_UP", "MAIN", "NegativeControl",
    "PILOT_SEED", "PILOT_VERSION", "SALES_LINES_COLUMNS", "TRANSACTIONS_COLUMNS", "contract",
]

PILOT_VERSION = "1.0.0"
PILOT_SEED = 20251209

# ------------------------------------------------------------------------------------ fixture ids
PT_CLEAN, PT_EDGE, PT_FISCAL = "posted_totals_clean", "posted_totals_edge", "posted_totals_fiscal_boundary"
RM_CLEAN, RM_EDGE, RM_MISSING = "regional_margin_clean", "regional_margin_edge", "regional_margin_missing_values"

# ------------------------------------------------------------------------------------ vocabularies
ACCOUNT_TYPES = ("business", "current", "savings")
ACCOUNT_BRANCH_REGIONS = ("Edinburgh", "Leeds", "London", "Manchester")
TXN_STATUSES = ("posted", "pending", "failed", "reversed")
TXN_CURRENCIES = ("EUR", "GBP", "USD")
REGIONS = ("AMER", "APAC", "EMEA")
SALES_BRANCH_REGIONS = ("Australia", "Benelux", "Canada", "DACH", "Japan", "UK North", "UK South", "US East",
                        "US West")
SALES_CURRENCIES = ("AUD", "CAD", "EUR", "GBP", "JPY", "USD")

# ------------------------------------------------------------------------------------ input schemas
ACCOUNTS_COLUMNS = (
    Column("account_id", "text", "account identifier", nullable=False, primary_key=True, additivity="identifier"),
    Column("account_type", "text", "product family of the account", nullable=False, allowed_values=ACCOUNT_TYPES),
    Column("branch_region", "text", "region of the branch that holds the account (descriptive; not part of the "
           "output grain)", nullable=False, allowed_values=ACCOUNT_BRANCH_REGIONS),
    Column("opened_date", "date", "date the account was opened", nullable=False),
)
TRANSACTIONS_COLUMNS = (
    Column("line_id", "integer", "surrogate key of the raw feed row (load sequence); not a business key",
           nullable=False, primary_key=True, additivity="identifier"),
    Column("txn_id", "text", "business transaction identifier; the raw feed may deliver one transaction more than "
           "once", nullable=False, additivity="identifier"),
    Column("account_id", "text", "account the transaction belongs to; may be NULL or reference an account that is "
           "missing from accounts", foreign_key="accounts.account_id", additivity="identifier"),
    Column("txn_date", "date", "date the customer initiated the transaction", nullable=False),
    Column("posting_date", "date", "date the transaction was posted to the ledger; NULL while not posted"),
    Column("status", "text", "processing status", nullable=False, allowed_values=TXN_STATUSES),
    Column("currency", "text", "ISO 4217 currency of the transaction; NULL when not captured",
           allowed_values=TXN_CURRENCIES),
    Column("amount", "decimal", "unsigned transaction amount in its own currency (2 dp); NULL when not captured",
           unit="currency", additivity="additive"),
)
BRANCHES_COLUMNS = (
    Column("branch_id", "text", "branch identifier", nullable=False, primary_key=True, additivity="identifier"),
    Column("region", "text", "reporting region of the branch", nullable=False, allowed_values=REGIONS),
    Column("branch_region", "text", "sub-region of the branch, finer than region (descriptive; not part of the "
           "output grain)", nullable=False, allowed_values=SALES_BRANCH_REGIONS),
)
SALES_LINES_COLUMNS = (
    Column("line_id", "integer", "invoice line identifier", nullable=False, primary_key=True, additivity="identifier"),
    Column("invoice_id", "text", "invoice the line belongs to", nullable=False, additivity="identifier"),
    Column("branch_id", "text", "selling branch", nullable=False, foreign_key="branches.branch_id",
           additivity="identifier"),
    Column("sale_date", "date", "invoice date", nullable=False),
    Column("currency", "text", "ISO 4217 invoice currency (all amounts of the line are in it)", nullable=False,
           allowed_values=SALES_CURRENCIES),
    Column("gross_sales", "decimal", "line value at list price before discounts and returns", nullable=False,
           unit="currency", additivity="additive"),
    Column("discount_amount", "decimal", "discount granted on the line; NULL when no discount was recorded",
           unit="currency", additivity="additive"),
    Column("returns_amount", "decimal", "value of goods returned against the line; NULL when nothing was returned",
           unit="currency", additivity="additive"),
    Column("cost_of_sales", "decimal", "cost of the goods sold on the line, net of returned goods; NULL when the "
           "cost is not yet known", unit="currency", additivity="additive"),
)

_OUTCOMES = {"pass"} | {c for c in MISMATCH_CODES if c not in {"match", "no_prediction", "no_expected"}}


@dataclass(frozen=True)
class NegativeControl:
    """A deliberately wrong implementation with exactly one defect.

    ``expected`` maps every fixture of the contract to the evaluator outcome on that fixture: ``pass``
    when the fixture cannot reveal the defect, else the mismatch code it must be rejected for.
    """

    control_id: str
    defect: str
    expected: Mapping[str, str]
    why: str
    origin: str = "guideline"  # guideline (named in section 4) | contract (tests another contract rule)

    def __post_init__(self) -> None:
        bad = {f: o for f, o in self.expected.items() if o not in _OUTCOMES}
        if bad:
            raise ValueError(f"{self.control_id}: unknown expected outcomes {bad}")
        if all(o == "pass" for o in self.expected.values()):
            raise ValueError(f"{self.control_id}: a negative control must be rejected on at least one fixture")

    def expected_outcome(self, fixture_id: str) -> str:
        code = self.expected[fixture_id]
        return code if code == "pass" else f"mismatch:{code}"


@dataclass(frozen=True)
class Contract:
    contract_id: str
    family_id: str
    title: str
    stage: str  # pilot | follow_up
    domain: str
    task_type: str
    task_category: str
    difficulty: str
    intent: str
    inputs: Mapping[str, str]  # table -> role; column schema in the *_COLUMNS tuples
    joins: tuple[str, ...]
    filters: tuple[str, ...]
    calculation: tuple[str, ...]
    output_columns: tuple[tuple[str, str, str], ...]  # (name, logical type, meaning)
    grain: tuple[str, ...]
    grain_note: str
    rounding: str
    null_behaviour: tuple[str, ...]
    duplicates: tuple[str, ...]
    invalid_rows: tuple[str, ...]
    ordering: str
    fixtures: tuple[str, str]  # (clean fixture, edge-case fixture)
    negative_controls: tuple[NegativeControl, ...]
    definitions: Mapping[str, str]
    measures: tuple[str, ...]
    units: str
    currency_basis: str
    extends: str | None = None
    parameters: Mapping[str, Any] = field(default_factory=dict)
    compare_rules: Mapping[str, Any] = field(default_factory=dict)

    REQUIRED = ("inputs", "joins", "filters", "calculation", "output_columns", "grain", "rounding", "null_behaviour",
                "duplicates", "invalid_rows")

    def __post_init__(self) -> None:
        for nc in self.negative_controls:
            if set(nc.expected) != set(self.fixtures):
                raise ValueError(f"{self.contract_id}/{nc.control_id}: expected outcomes must cover {self.fixtures}")
        if len({nc.control_id for nc in self.negative_controls}) != len(self.negative_controls):
            raise ValueError(f"{self.contract_id}: duplicate negative-control ids")

    @property
    def tables(self) -> list[str]:
        return list(self.inputs)

    @property
    def output_names(self) -> list[str]:
        return [c[0] for c in self.output_columns]

    def missing_sections(self) -> list[str]:
        return [name for name in self.REQUIRED if not getattr(self, name)]

    def control(self, control_id: str) -> NegativeControl:
        for nc in self.negative_controls:
            if nc.control_id == control_id:
                return nc
        raise KeyError(f"{self.contract_id}: no negative control {control_id}")

    def business_context(self) -> dict[str, Any]:
        """What the model sees besides the intent (``schema.business_context`` of the v2 record)."""
        ctx: dict[str, Any] = {"definitions": dict(self.definitions), "output_columns": self.output_names,
                               "output_grain": list(self.grain), "rounding": self.rounding,
                               "row_order": self.ordering}
        ctx.update(self.parameters)
        return ctx

    def record_contract(self) -> dict[str, Any]:
        """The hidden ``contract`` block of the v2 record."""
        return {"output_grain": list(self.grain), "measures": list(self.measures), "units": self.units,
                "currency_basis": self.currency_basis, "order_matters": bool(self.compare_rules.get("order_matters")),
                "output_columns": self.output_names, "rounding": self.rounding,
                "null_behaviour": list(self.null_behaviour), "duplicates": list(self.duplicates)}

    def as_dict(self, schemas: Mapping[str, tuple[Column, ...]] | None = None) -> dict[str, Any]:
        schemas = schemas or TABLE_COLUMNS
        return {
            "contract_id": self.contract_id, "family_id": self.family_id, "title": self.title, "stage": self.stage,
            "extends": self.extends, "domain": self.domain, "task_type": self.task_type,
            "task_category": self.task_category, "difficulty": self.difficulty, "intent": self.intent,
            "inputs": {t: {"role": role, "columns": [
                {"name": c.name, "type": c.type, "nullable": c.nullable, "primary_key": c.primary_key,
                 "foreign_key": c.foreign_key, "allowed_values": list(c.allowed_values) if c.allowed_values else None,
                 "description": c.description} for c in schemas[t]]} for t, role in self.inputs.items()},
            "joins": list(self.joins), "filters": list(self.filters), "calculation": list(self.calculation),
            "output_columns": [{"name": n, "type": t, "meaning": m} for n, t, m in self.output_columns],
            "grain": list(self.grain), "grain_note": self.grain_note, "rounding": self.rounding,
            "null_behaviour": list(self.null_behaviour), "duplicates": list(self.duplicates),
            "invalid_rows": list(self.invalid_rows), "ordering": self.ordering, "fixtures": list(self.fixtures),
            "parameters": dict(self.parameters), "compare_rules": dict(self.compare_rules),
            "definitions": dict(self.definitions),
            "negative_controls": [{"control_id": nc.control_id, "defect": nc.defect, "why": nc.why,
                                   "origin": nc.origin, "expected": dict(nc.expected)}
                                  for nc in self.negative_controls],
            "missing_sections": self.missing_sections(),
        }


TABLE_COLUMNS: dict[str, tuple[Column, ...]] = {
    "accounts": ACCOUNTS_COLUMNS, "transactions": TRANSACTIONS_COLUMNS,
    "branches": BRANCHES_COLUMNS, "sales_lines": SALES_LINES_COLUMNS,
}

_EVALUATOR_RULES = ("Evaluator defaults: column names ignored, column count and order significant, row order "
                    "ignored, numeric tolerance 1e-6 (so the stated rounding is enforced), NULL equals only NULL.")

# ================================================================== workflow 1: posted transaction totals
_PT_VERSION = ("A transaction version is the tuple of every transactions column except line_id (txn_id, account_id, "
               "txn_date, posting_date, status, currency, amount); two NULLs in the same column are equal.")
_PT_DUPLICATES = (
    _PT_VERSION,
    "Exact duplicate: a txn_id delivered more than once with a single distinct version is one transaction and is "
    "counted once.",
    "Conflicting duplicate: a txn_id with two or more distinct versions cannot be resolved, so every row of that "
    "txn_id is excluded (a data-quality exception; never summed, never 'first row wins').",
    "Duplicate resolution runs on the whole raw feed before any filter, so a txn_id delivered once as posted and "
    "once as pending is a conflicting duplicate.",
)
_PT_FILTERS = (
    "status = 'posted'; pending, failed and reversed rows are excluded.",
    "account_id must exist in accounts; a NULL or unknown account_id is a missing account and the transaction is "
    "excluded (its account type is unknown).",
    "currency IS NOT NULL and amount IS NOT NULL; otherwise the transaction is excluded.",
)
_PT_NULLS = (
    "NULL amount on a posted transaction: excluded from posted_txn_count and total_amount (never zero-filled).",
    "NULL currency on a posted transaction: excluded (never assigned a default currency).",
    "NULL account_id: treated as a missing account (excluded).",
    "posting_date is not used by this contract; it is NULL on rows that were never posted.",
)
_PT_OUTPUT = (
    ("account_type", "text", "accounts.account_type"),
    ("currency", "text", "transactions.currency"),
    ("posted_txn_count", "integer", "number of qualifying transactions (after duplicate resolution)"),
    ("total_amount", "decimal", "sum of amount in that currency, rounded to 2 dp"),
)
_PT_DEFS = {
    "transaction version": _PT_VERSION,
    "exact duplicate": _PT_DUPLICATES[1],
    "conflicting duplicate": _PT_DUPLICATES[2] + " " + _PT_DUPLICATES[3],
    "posted transaction": "A transaction whose status is 'posted'. Pending, failed and reversed transactions are "
                          "not posted.",
    "missing account": _PT_FILTERS[1],
    "missing values": "A posted transaction with a NULL amount or a NULL currency is excluded from the count and the "
                      "total; amounts are never zero-filled and currencies never defaulted.",
    "total_amount": "Sum of transactions.amount per account type and currency, in that currency (amounts in different "
                    "currencies are never added), rounded to 2 decimal places.",
    "posted_txn_count": "Number of distinct qualifying transactions per account type and currency.",
    "output grain": "One row per (account_type, currency) with at least one qualifying transaction; the branch "
                    "region is not part of the grain.",
}

POSTED_TOTALS = Contract(
    contract_id="posted_totals", family_id="FCS2-PILOT-BANKING-0001",
    title="Posted transaction totals by account type and currency", stage="pilot", domain="banking",
    task_type="posted_totals_by_dimension", task_category="aggregation", difficulty="intermediate",
    intent=("Report posted transaction totals by account type and currency. Join transactions to accounts on "
            "account_id. Resolve duplicate deliveries first: rows with the same txn_id that agree on every column "
            "except line_id are one transaction and count once; a txn_id whose rows disagree on any column is a "
            "conflicting duplicate and all of its rows are excluded. Then keep only transactions with status 'posted' "
            "whose account_id exists in accounts and whose currency and amount are not NULL. Group by "
            "accounts.account_type and transactions.currency (never add amounts in different currencies) and return "
            "account_type, currency, posted_txn_count (number of transactions) and total_amount (sum of amount "
            "rounded to 2 decimal places), one row per account type and currency."),
    inputs={"transactions": "raw transaction feed, one row per delivered record (may contain duplicates, "
                            "unknown accounts and NULLs)",
            "accounts": "account master, one row per account"},
    joins=("transactions.account_id = accounts.account_id (many-to-one, inner join); accounts.account_id is "
           "unique, so the join cannot multiply transactions.",),
    filters=_PT_FILTERS,
    calculation=("posted_txn_count = COUNT of qualifying transactions per (account_type, currency).",
                 "total_amount = SUM(amount) per (account_type, currency) in the transaction currency."),
    output_columns=_PT_OUTPUT, grain=("account_type", "currency"),
    grain_note="One row per (account_type, currency) with at least one qualifying transaction. accounts.branch_region "
               "is descriptive and must not be added to the grain.",
    rounding="total_amount rounded to 2 dp (half away from zero; the fixtures contain no rounding ties); "
             "posted_txn_count is an integer.",
    null_behaviour=_PT_NULLS, duplicates=_PT_DUPLICATES,
    invalid_rows=("Missing account (NULL or unknown account_id): excluded.",
                  "Non-posted rows (pending, failed, reversed): excluded.",
                  "Conflicting duplicates: every row of the txn_id excluded.",
                  "A group left with no qualifying transaction does not appear in the output."),
    ordering="Row order is not significant (references order by the grain for readability).",
    fixtures=(PT_CLEAN, PT_EDGE),
    negative_controls=(
        NegativeControl("cross_currency", "Currency removed from the GROUP BY, so amounts in different currencies "
                        "are added; the output keeps a currency column filled with MAX(currency), so the schema "
                        "still looks right.", {PT_CLEAN: "row_count", PT_EDGE: "row_count"},
                        "Both fixtures hold more than one currency for an account type, so merged groups yield "
                        "fewer rows (the shape-only variant without a currency column would be column_count)."),
        NegativeControl("double_count", "No duplicate resolution: every delivered row is counted.",
                        {PT_CLEAN: "pass", PT_EDGE: "value_mismatch"},
                        "The clean feed never repeats a txn_id, so it cannot reveal the defect; on the edge fixture "
                        "savings/USD becomes 3 transactions / 450.00 instead of 2 / 350.00 within the same groups."),
        NegativeControl("conflicting_duplicates_kept", "Exact duplicates removed with SELECT DISTINCT, but both "
                        "versions of a conflicting txn_id are kept.", {PT_CLEAN: "pass", PT_EDGE: "value_mismatch"},
                        "Only the edge fixture has a conflicting txn_id (T006: 75.00 vs 57.00 in current/USD).",
                        origin="contract"),
        NegativeControl("branch_region_in_grain", "accounts.branch_region added to the output grain (GROUP BY and "
                        "output column).", {PT_CLEAN: "column_count", PT_EDGE: "column_count"},
                        "Five output columns instead of four; the extra grain also splits savings/USD (London, "
                        "Manchester) and current/USD (London, Edinburgh) on the edge fixture."),
        NegativeControl("non_posted_included", "Status filter dropped: pending, failed and reversed rows are summed.",
                        {PT_CLEAN: "value_mismatch", PT_EDGE: "value_mismatch"},
                        "Both fixtures contain non-posted rows that fall into groups that also have posted rows.",
                        origin="contract"),
    ),
    definitions=_PT_DEFS, measures=("posted_txn_count", "total_amount"), units="transaction currency",
    currency_basis="transaction currency; no conversion, currencies are never combined",
)

# ================================================================== workflow 2: regional margin (net-sales basis)
_RM_NET = ("net_sales (per line) = gross_sales - COALESCE(discount_amount, 0) - COALESCE(returns_amount, 0), in the "
           "line currency. Gross sales are never a margin basis.")
_RM_COST = "cost (per line) = cost_of_sales, the cost of the goods sold on the line net of returned goods."
_RM_MARGIN = ("margin_pct = 100 * (total net_sales - total cost) / total net_sales per (region, currency): a ratio of "
              "sums (net-sales weighted), not an average of line margins, computed from unrounded totals.")
_RM_ZERO = ("When total net_sales rounds to 0.00 (|total| < 0.005) margin_pct is NULL (undefined) - never 0 and never "
            "plus or minus infinity.")
_RM_NULLS = (
    "NULL discount_amount or returns_amount means no adjustment was recorded and counts as 0 (source convention of "
    "the point-of-sale extract).",
    "NULL cost_of_sales means the cost is unknown: the line is excluded from both total net_sales and total cost "
    "(like-for-like margin; treating it as 0 would overstate the margin).",
    "A (region, currency) group whose lines all have a NULL cost has no included line and does not appear.",
    _RM_ZERO,
)
_RM_OUTPUT = (
    ("region", "text", "branches.region"),
    ("currency", "text", "sales_lines.currency"),
    ("net_sales", "decimal", "total net sales of the included lines, 2 dp"),
    ("cost", "decimal", "total cost of the included lines, 2 dp"),
    ("margin_pct", "decimal", "margin in percent, 2 dp (39.13 means 39.13 %); NULL when net sales are zero"),
)
_RM_DEFS = {
    "net sales": _RM_NET,
    "cost": _RM_COST,
    "margin": _RM_MARGIN,
    "zero net sales": _RM_ZERO,
    "missing adjustments": _RM_NULLS[0],
    "missing cost": _RM_NULLS[1] + " " + _RM_NULLS[2],
    "rounding": "net_sales and cost are rounded to 2 dp; margin_pct is a percentage rounded to 2 dp, computed "
                "before any rounding of the totals.",
    "output grain": "One row per (region, currency) with at least one included line. Currencies are never combined "
                    "and the branch region is not part of the grain.",
}

REGIONAL_MARGIN = Contract(
    contract_id="regional_margin", family_id="FCS2-PILOT-RETAIL-0002",
    title="Regional margin on a net-sales basis", stage="pilot", domain="retail",
    task_type="margin_ratio_of_sums", task_category="calculation", difficulty="intermediate",
    intent=("Calculate the regional margin on a net-sales basis by region and currency. Join sales_lines to branches "
            "on branch_id to get the region. Per line, net_sales = gross_sales - discount_amount - returns_amount, "
            "where a NULL discount_amount or returns_amount counts as 0, and cost = cost_of_sales. Exclude lines "
            "whose cost_of_sales is NULL from both totals. Aggregate net_sales and cost by region and currency "
            "(never across currencies), then margin_pct = 100 * (total net_sales - total cost) / total net_sales, "
            "computed from the unrounded totals and rounded to 2 decimal places; when total net_sales rounds to 0.00, "
            "margin_pct is NULL. Return region, currency, net_sales and cost (each rounded to 2 decimal places) and "
            "margin_pct, one row per region and currency."),
    inputs={"sales_lines": "invoice lines, one row per line (line_id is unique)",
            "branches": "branch master, one row per branch"},
    joins=("sales_lines.branch_id = branches.branch_id (many-to-one, inner join); branch_id is NOT NULL and the "
           "foreign key is enforced, so every line has exactly one branch.",),
    filters=("Lines with a NULL cost_of_sales are excluded from both totals.",),
    calculation=(_RM_NET, _RM_COST, "Aggregate SUM(net_sales) and SUM(cost) by (region, currency) over the included "
                 "lines.", _RM_MARGIN),
    output_columns=_RM_OUTPUT, grain=("region", "currency"),
    grain_note="One row per (region, currency) with at least one included line. branches.branch_region is "
               "descriptive and must not be added to the grain.",
    rounding="net_sales and cost: 2 dp. margin_pct: percentage with 2 dp (ratio x 100, rounded half away from zero; "
             "the fixtures are checked to contain no rounding ties), computed from unrounded totals.",
    null_behaviour=_RM_NULLS,
    duplicates=("sales_lines.line_id is the primary key and every line is a distinct sale; this workflow has no "
                "duplicate-delivery rule.",),
    invalid_rows=("Lines with unknown cost: excluded from both totals.",
                  "Negative line net sales (returns larger than the discounted value) are valid and summed.",
                  "Zero total net sales: the group is reported with margin_pct NULL."),
    ordering="Row order is not significant (references order by the grain for readability).",
    fixtures=(RM_CLEAN, RM_EDGE),
    negative_controls=(
        NegativeControl("cross_currency", "Currency removed from the GROUP BY, so net sales and costs in different "
                        "currencies are added; the output keeps a currency column filled with MAX(currency).",
                        {RM_CLEAN: "row_count", RM_EDGE: "row_count"},
                        "Every region of both fixtures sells in two currencies, so merged groups yield fewer rows."),
        NegativeControl("gross_sales_denominator", "margin_pct divides by total gross_sales instead of total net "
                        "sales (the zero-net-sales guard is kept).", {RM_CLEAN: "value_mismatch",
                                                                     RM_EDGE: "value_mismatch"},
                        "Both fixtures have discounts or returns, so gross and net sales differ in some group."),
        NegativeControl("average_of_line_margins", "margin_pct is the unweighted mean of line margins instead of "
                        "the ratio of the summed totals.", {RM_CLEAN: "value_mismatch", RM_EDGE: "value_mismatch"},
                        "Lines of different size and margin: EMEA/GBP on the edge fixture is 39.13 on the "
                        "ratio-of-sums basis but 36.67 as an average of 40.00 and 33.33."),
        NegativeControl("branch_region_in_grain", "branches.branch_region added to the output grain (GROUP BY and "
                        "output column).", {RM_CLEAN: "column_count", RM_EDGE: "column_count"},
                        "Six output columns instead of five; on the edge fixture EMEA/GBP is also split into UK North "
                        "and UK South."),
        NegativeControl("zero_net_sales_as_zero", "A group with zero total net sales is reported with margin_pct "
                        "0.00 instead of NULL.", {RM_CLEAN: "pass", RM_EDGE: "null_mismatch"},
                        "The clean fixture has no zero-net-sales group; on the edge fixture APAC/JPY (a 100 % "
                        "promotional discount) must have a NULL margin.", origin="contract"),
    ),
    definitions=_RM_DEFS, measures=("net_sales", "cost", "margin_pct"), units="line currency; margin in percent",
    currency_basis="invoice currency; no conversion, currencies are never combined",
)

# ================================================================== follow-up 1: fiscal-period boundary
FISCAL_PERIOD = {"fiscal_year_start_month": 4, "fiscal_year": "FY2025/26", "fiscal_quarter": "Q1",
                 "period": {"label": "FY2025/26 Q1", "start": "2025-04-01", "end": "2025-06-30",
                            "basis": "posting_date", "bounds": "inclusive"}}
_FB_PERIOD = ("Fiscal years start on 1 April and are named by both calendar years: FY2025/26 runs from 2025-04-01 to "
              "2026-03-31 and its Q1 is posting_date 2025-04-01 to 2025-06-30, both bounds inclusive.")
_FB_BASIS = ("A transaction belongs to the period of its posting_date (ledger date), not its txn_date; a posted "
             "transaction without a posting_date belongs to no period and is excluded.")

FISCAL_BOUNDARY = Contract(
    contract_id="fiscal_boundary", family_id="FCS2-PILOT-BANKING-0003",
    title="Posted transaction totals for fiscal Q1 (fiscal-period boundary)", stage="follow_up", domain="banking",
    task_type="posted_totals_fiscal_period", task_category="aggregation", difficulty="advanced",
    intent=("For fiscal Q1 of FY2025/26 report posted transaction totals by account type and currency. The fiscal "
            "year starts on 1 April, so Q1 is posting_date from 2025-04-01 to 2025-06-30 inclusive; assign "
            "transactions by posting_date, not txn_date, and exclude posted rows without a posting_date. Otherwise "
            "apply the posted-totals rules: join transactions to accounts on account_id; rows with the same txn_id "
            "that agree on every column except line_id count once, and a txn_id whose rows disagree is excluded "
            "entirely; keep status 'posted' with an existing account and non-NULL currency and amount. Return "
            "account_type, currency, posted_txn_count and total_amount (rounded to 2 decimal places), one row per "
            "account type and currency."),
    inputs=POSTED_TOTALS.inputs, joins=POSTED_TOTALS.joins,
    filters=POSTED_TOTALS.filters + (_FB_PERIOD, _FB_BASIS),
    calculation=POSTED_TOTALS.calculation, output_columns=_PT_OUTPUT, grain=POSTED_TOTALS.grain,
    grain_note=POSTED_TOTALS.grain_note, rounding=POSTED_TOTALS.rounding,
    null_behaviour=POSTED_TOTALS.null_behaviour[:3] + ("A posted transaction with a NULL posting_date belongs to no "
                                                        "fiscal period and is excluded.",),
    duplicates=_PT_DUPLICATES,
    invalid_rows=POSTED_TOTALS.invalid_rows + ("Posted rows outside the period or without a posting_date: excluded.",),
    ordering=POSTED_TOTALS.ordering, fixtures=(PT_CLEAN, PT_FISCAL),
    negative_controls=(
        NegativeControl("transaction_date_basis", "Period assigned by txn_date instead of posting_date.",
                        {PT_CLEAN: "value_mismatch", PT_FISCAL: "value_mismatch"},
                        "Both fixtures have transactions initiated on 31 March / 30 June and posted on 1 April / "
                        "1 July, and the boundary fixture a posted row without a posting_date.", origin="contract"),
        NegativeControl("calendar_quarter", "Calendar Q1 (posting_date 2025-01-01 to 2025-03-31) instead of fiscal "
                        "Q1.", {PT_CLEAN: "value_mismatch", PT_FISCAL: "row_count"},
                        "On the clean fixture every group has activity in both quarters (same groups, other totals); "
                        "the boundary fixture has calendar-Q1 activity for savings/GBP only.", origin="contract"),
        NegativeControl("end_date_exclusive", "Upper bound treated as exclusive (posting_date < 2025-06-30), dropping "
                        "the last day of the quarter.", {PT_CLEAN: "value_mismatch", PT_FISCAL: "value_mismatch"},
                        "Both fixtures post transactions on 2025-06-30 in groups that have other Q1 activity.",
                        origin="contract"),
    ),
    definitions={**_PT_DEFS, "fiscal period": _FB_PERIOD, "period basis": _FB_BASIS},
    measures=POSTED_TOTALS.measures, units=POSTED_TOTALS.units, currency_basis=POSTED_TOTALS.currency_basis,
    extends="posted_totals", parameters=FISCAL_PERIOD,
)

# ================================================================== follow-up 2: missing values
MISSING_VALUES = Contract(
    contract_id="missing_values", family_id="FCS2-PILOT-RETAIL-0004",
    title="Regional margin with missing cost and adjustment values", stage="follow_up", domain="retail",
    task_type="margin_ratio_of_sums", task_category="calculation", difficulty="advanced",
    intent=REGIONAL_MARGIN.intent, inputs=REGIONAL_MARGIN.inputs, joins=REGIONAL_MARGIN.joins,
    filters=REGIONAL_MARGIN.filters, calculation=REGIONAL_MARGIN.calculation, output_columns=_RM_OUTPUT,
    grain=REGIONAL_MARGIN.grain, grain_note=REGIONAL_MARGIN.grain_note, rounding=REGIONAL_MARGIN.rounding,
    null_behaviour=_RM_NULLS, duplicates=REGIONAL_MARGIN.duplicates, invalid_rows=REGIONAL_MARGIN.invalid_rows,
    ordering=REGIONAL_MARGIN.ordering, fixtures=(RM_CLEAN, RM_MISSING),
    negative_controls=(
        NegativeControl("null_cost_as_zero", "NULL cost_of_sales treated as 0 (COALESCE / fillna), so lines with "
                        "unknown cost stay in both totals.", {RM_CLEAN: "pass", RM_MISSING: "row_count"},
                        "The clean fixture has no NULL cost; on the missing-value fixture EMEA/EUR, whose lines all "
                        "lack a cost, appears with a 100 % margin (an extra row).", origin="contract"),
        NegativeControl("null_adjustments_propagate", "NULL discount_amount / returns_amount not treated as 0, so "
                        "the line's net sales become NULL and drop out of the sum while its cost stays.",
                        {RM_CLEAN: "pass", RM_MISSING: "value_mismatch"},
                        "The clean fixture records every adjustment; on the missing-value fixture EMEA/GBP net sales "
                        "fall from 1,650.00 to 200.00 (same rows, wrong values).", origin="contract"),
    ),
    definitions=_RM_DEFS, measures=REGIONAL_MARGIN.measures, units=REGIONAL_MARGIN.units,
    currency_basis=REGIONAL_MARGIN.currency_basis, extends="regional_margin",
)

MAIN: tuple[Contract, ...] = (POSTED_TOTALS, REGIONAL_MARGIN)
FOLLOW_UP: tuple[Contract, ...] = (FISCAL_BOUNDARY, MISSING_VALUES)
CONTRACTS: dict[str, Contract] = {c.contract_id: c for c in MAIN + FOLLOW_UP}


def contract(contract_id: str) -> Contract:
    return CONTRACTS[contract_id]
