"""Financial terminology lexicon and matcher (Phase 1F EDA).

The lexicon is a documented, hand-built list of financial terms grouped into ten areas. It is a
*measurement instrument* for the EDA (how much financial vocabulary each corpus and partition
contains, and whether evaluation slices use vocabulary unseen in training); it is not used to
build, filter or label any record.

Matching rules (:func:`lexicon_text`, :func:`match_terms`)
    * Only the natural-language request (``intent.text`` in v2, ``intent`` in v1) is matched –
      never code or schema – so the measure reflects what an analyst writes.
    * The text is NFKC-normalised and lower-cased (natural language only, DESIGN.md §3), and
      ``_``, ``-`` and ``/`` become spaces so that ``net_sales``, ``net-sales`` and ``net sales``
      match the same term. Whitespace is collapsed. Other punctuation is kept (``p&l``).
    * Each term is one regular expression with word boundaries; plural and inflected forms are
      part of the pattern. A record *mentions* a term when the pattern matches at least once;
      *occurrences* count every non-overlapping match.
    * Ambiguous words are guarded: ``return`` alone (an imperative in many requests: "Return the
      account code…") is never a term – only ``refund``, ``product/sales returns`` and ``return
      rate`` are; bare ``credit`` (also a university course credit) counts only in ledger
      collocations (``credit amount/side/balance/entries…``, ``credited``) while ``debit`` always
      counts; ``pd`` (also the pandas alias) counts only when not preceded by ``as`` and not followed
      by ``.``/``(``; ``position``, ``market`` and ``statement`` need a financial qualifier
      (``net/closing/desk position``, ``stock/capital market``, ``market price``, ``bank statement``,
      ``statement lines``); ``instrument`` is not counted before ``used/did/played`` (musical
      instruments); ``stock code`` (a product key) is not a market term. These guards were set by
      inspecting matches in context on non-BookSQL records. Residual false positives remain
      possible for general words such as ``limit``, ``balance`` or ``segment``; per-term counts are
      published (``tables/terminology_by_corpus.csv``) so a reader can discount any term.

Areas: ``revenue_sales``, ``accounting_ledger``, ``receivables_payables``, ``banking``,
``credit_risk``, ``regulatory``, ``trading_market``, ``corporate_reporting``, ``fx_currency``,
``data_quality``.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache

__all__ = ["AREAS", "LEXICON", "Term", "lexicon_text", "match_terms", "term_occurrences"]

AREAS = ("revenue_sales", "accounting_ledger", "receivables_payables", "banking", "credit_risk",
         "regulatory", "trading_market", "corporate_reporting", "fx_currency", "data_quality")


@dataclass(frozen=True)
class Term:
    term_id: str
    area: str
    label: str
    pattern: str

    @property
    def regex(self) -> re.Pattern[str]:
        return _compiled(self.pattern)


@lru_cache(maxsize=None)
def _compiled(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


def _t(area: str, term_id: str, label: str, pattern: str) -> Term:
    return Term(term_id, area, label, pattern)


_R, _L, _AR, _B, _CR = "revenue_sales", "accounting_ledger", "receivables_payables", "banking", "credit_risk"
_REG, _TM, _CO, _FX, _DQ = "regulatory", "trading_market", "corporate_reporting", "fx_currency", "data_quality"

LEXICON: tuple[Term, ...] = (
    # --- revenue and sales (12) -----------------------------------------------------------------
    _t(_R, "revenue", "revenue / turnover", r"\brevenues?\b|\bturnover\b"),
    _t(_R, "net_sales", "net sales", r"\bnet sales\b"),
    _t(_R, "gross_sales", "gross sales", r"\bgross sales\b"),
    _t(_R, "sales", "sales (other)", r"(?<!net )(?<!gross )\bsales?\b"),
    _t(_R, "discount", "discount", r"\bdiscount(?:s|ed)?\b"),
    _t(_R, "returns_refunds", "returns / refunds / return rate", r"\brefund(?:s|ed)?\b|\b(?:product|sales|customer) returns?\b|\breturns? rate\b|\breturned\b"),
    _t(_R, "basket_aov", "basket / average order value", r"\baverage order value\b|\baov\b|\bbaskets?\b"),
    _t(_R, "gross_margin", "gross margin", r"\bgross (?:profit )?margins?\b"),
    _t(_R, "cogs", "cost of goods sold", r"\bcost of (?:goods sold|sales|revenue)\b|\bcogs\b"),
    _t(_R, "orders", "orders", r"\borders\b"),
    _t(_R, "price", "price", r"\bprices?\b|\bpricing\b"),
    _t(_R, "cohort_retention", "cohort / retention", r"\bcohorts?\b|\bretention\b|\bchurn\b|\brepeat customers?\b"),
    # --- accounting and ledger (15) -------------------------------------------------------------
    _t(_L, "ledger", "ledger", r"\b(?:general )?ledgers?\b|\bgl\b"),
    _t(_L, "journal", "journal", r"\bjournals?\b"),
    _t(_L, "debit_credit", "debit / credit", r"\bdebit(?:s|ed)?\b(?! cards?)|\bcredited\b|\bcredit (?:amounts?|side|balances?|entr(?:y|ies)|postings?|transactions?|totals?|movements?|turnover)\b"),
    _t(_L, "trial_balance", "trial balance", r"\btrial balances?\b"),
    _t(_L, "balance_sheet", "balance sheet", r"\bbalance sheets?\b"),
    _t(_L, "profit_and_loss", "profit and loss / income statement", r"\bprofit (?:and|&) loss\b|\bp ?& ?l\b|\bpnl\b|\bincome statements?\b"),
    _t(_L, "account_code", "account code / chart of accounts", r"\baccount codes?\b|\bchart of accounts\b"),
    _t(_L, "accrual_depreciation", "accrual / depreciation", r"\baccru(?:al|als|ed|e)\b|\bdepreciation\b|\bamorti[sz]ation\b"),
    _t(_L, "reversal", "reversal", r"\brevers(?:al|als|ed|ing)\b"),
    _t(_L, "posting", "posting", r"\bposted\b(?! (?:a|an|this|my|here|some|on)\b)|\bpostings?\b"),
    _t(_L, "budget_variance", "budget / variance / cost centre", r"\bbudget(?:s|ed)?\b|\bvariances?\b|\bcost cent(?:re|er)s?\b"),
    _t(_L, "expense", "expense", r"\bexpens(?:e|es)\b|\bexpenditures?\b"),
    _t(_L, "balance_sheet_item", "asset / liability / equity", r"(?<!total )\bassets?\b|\bliabilit(?:y|ies)\b|\bequity\b"),
    _t(_L, "accounting_period", "accounting period / close", r"\b(?:accounting|fiscal|financial) periods?\b|\bperiod close\b|\bclosed periods?\b"),
    _t(_L, "tax", "tax / VAT", r"\btax(?:es)?\b|\bvat\b"),
    # --- receivables and payables (13) ----------------------------------------------------------
    _t(_AR, "receivable_payable", "receivables / payables", r"\breceivables?\b|\bpayables?\b"),
    _t(_AR, "invoice", "invoice", r"\binvoic(?:e|es|ed|ing)\b"),
    _t(_AR, "overdue", "overdue / past due", r"\boverdue\b|\bpast due\b"),
    _t(_AR, "ageing", "ageing", r"\bag(?:e)?ing\b"),
    _t(_AR, "dso", "days sales outstanding", r"\bdays sales outstanding\b|\bdso\b"),
    _t(_AR, "credit_note", "credit note", r"\bcredit notes?\b"),
    _t(_AR, "receipt", "receipt", r"\breceipts?\b"),
    _t(_AR, "cash_application", "cash application / remittance", r"\bcash application\b|\bunapplied\b|\ballocat(?:ion|ions|ed)\b|\bremittances?\b"),
    _t(_AR, "write_off", "write-off / bad debt", r"\bwrit(?:e|es|ten|ing) offs?\b|\bbad debts?\b"),
    _t(_AR, "payment_terms", "payment terms / due date", r"\bpayment terms\b|\bdue dates?\b"),
    _t(_AR, "credit_limit", "credit limit", r"\bcredit limits?\b"),
    _t(_AR, "supplier", "supplier / vendor", r"\bsuppliers?\b|\bvendors?\b"),
    _t(_AR, "payment", "payment", r"\bpayments?\b|\bpaid\b"),
    # --- banking (11) ---------------------------------------------------------------------------
    _t(_B, "deposit_withdrawal", "deposit / withdrawal", r"\bdeposits?\b|\bwithdrawals?\b"),
    _t(_B, "transaction", "transaction", r"\btransactions?\b"),
    _t(_B, "transfer", "transfer", r"\btransfers?\b"),
    _t(_B, "fee", "fee", r"\bfees?\b"),
    _t(_B, "interest", "interest", r"\binterest\b"),
    _t(_B, "dormant", "dormant account", r"\bdorman(?:t|cy)\b"),
    _t(_B, "statement", "bank statement", r"\b(?:bank|account|card|monthly|customer) statements?\b|\bstatement (?:feeds?|lines?|dates?|balances?|periods?)\b"),
    _t(_B, "balance", "balance", r"(?<!trial )\bbalances?\b(?! sheets?)"),
    _t(_B, "branch", "branch", r"\bbranch(?:es)?\b"),
    _t(_B, "bank", "bank / overdraft / mortgage", r"\bbank(?:s|ing)?\b|\boverdrafts?\b|\bmortgages?\b"),
    _t(_B, "value_date", "value / posting date", r"\bvalue dates?\b|\bposting dates?\b"),
    # --- credit risk (13) -----------------------------------------------------------------------
    _t(_CR, "loan", "loan", r"\bloans?\b"),
    _t(_CR, "borrower", "borrower", r"\bborrowers?\b|\bobligors?\b"),
    _t(_CR, "default", "default", r"(?<!by )(?<!to )\bdefault(?:s|ed)?\b(?! values?)"),
    _t(_CR, "pd", "probability of default", r"\bprobabilit(?:y|ies) of default\b|(?<!as )\bpd\b(?![\.\(])"),
    _t(_CR, "lgd", "loss given default", r"\bloss given default\b|\blgd\b"),
    _t(_CR, "ead", "exposure at default", r"\bexposure at default\b|\bead\b"),
    _t(_CR, "expected_loss", "expected loss / provision", r"\bexpected (?:credit )?loss(?:es)?\b|\becl\b|\bprovision(?:s|ing)?\b"),
    _t(_CR, "dpd", "days past due / delinquency", r"\bdays past due\b|\bdpd\b|\bdelinquen(?:t|cy|cies)\b|\barrears\b"),
    _t(_CR, "npl", "non-performing / impaired", r"\bnon performing\b|\bnpl\b|\bimpair(?:ed|ment)\b"),
    _t(_CR, "collateral", "collateral / LTV", r"\bcollateral\b|\bloan to value\b|\bltv\b"),
    _t(_CR, "rating", "credit rating / credit risk", r"\b(?:credit|risk|internal) ratings?\b|\brating (?:grades?|migration|scale)\b|\bcredit risk\b"),
    _t(_CR, "exposure", "exposure", r"(?<!large )\bexposures?\b"),
    _t(_CR, "repayment", "repayment / instalment", r"\brepayments?\b|\binstal(?:l)?ments?\b"),
    # --- regulatory (13) ------------------------------------------------------------------------
    _t(_REG, "capital_ratio", "capital ratio / CET1", r"\bcapital (?:adequacy )?ratios?\b|\bcet ?1\b|\btier ?1\b"),
    _t(_REG, "leverage_ratio", "leverage ratio", r"\bleverage ratios?\b"),
    _t(_REG, "liquidity_ratio", "LCR / NSFR", r"\bliquidity coverage\b|\blcr\b|\bnet stable funding\b|\bnsfr\b"),
    _t(_REG, "large_exposure", "large exposure", r"\blarge exposures?\b"),
    _t(_REG, "rwa", "risk-weighted assets", r"\brisk weighted assets?\b|\brwa\b"),
    _t(_REG, "breach", "breach", r"\bbreach(?:es|ed)?\b"),
    _t(_REG, "limit", "limit / threshold", r"(?<!credit )\blimits?\b|\bthresholds?\b"),
    _t(_REG, "regulatory", "regulatory / regulator", r"\bregulat(?:ory|or|ors|ion|ions)\b|\bsupervisory\b|\bbasel\b"),
    _t(_REG, "submission", "submission", r"\bsubmissions?\b|\bsubmitted\b"),
    _t(_REG, "compliance", "compliance", r"\bcomplian(?:t|ce)\b"),
    _t(_REG, "rag", "RAG status", r"\brag\b|\bamber\b"),
    _t(_REG, "headroom", "headroom", r"\bheadroom\b"),
    _t(_REG, "legal_entity", "legal / reporting entity", r"\b(?:legal|reporting) entit(?:y|ies)\b"),
    # --- trading and market (13) ----------------------------------------------------------------
    _t(_TM, "trade", "trade", r"\btrad(?:e|es|ed|ing)\b"),
    _t(_TM, "position", "position", r"\b(?:closing|opening|net|long|short|open|trading|trade date|settlement date|deposit|cash|liquidity|month end|desk) positions?\b|\bpositions? (?:of|per|by|for) (?:the )?(?:desk|instrument|counterpart|account|portfolio)\w*|\bposition (?:values?|size|limits?|mark|mtm)\b|\bmark(?:ed)? to market positions?\b"),
    _t(_TM, "notional", "notional", r"\bnotional\b"),
    _t(_TM, "counterparty", "counterparty", r"\bcounterpart(?:y|ies)\b"),
    _t(_TM, "instrument", "instrument / bond / derivative", r"\binstruments?\b(?! (?:used|did|does|do|that|which|played|is|are)\b)|\bbonds?\b|\bcoupons?\b|\bmaturit(?:y|ies)\b|\bderivatives?\b|\b(?:interest rate|currency|credit default) swaps?\b|\bfutures\b"),
    _t(_TM, "vwap", "VWAP", r"\bvwap\b|\bvolume weighted\b"),
    _t(_TM, "mark_to_market", "mark-to-market / market value", r"\bmark(?:ed)? to market\b|\bmtm\b|\bmarket values?\b"),
    _t(_TM, "settlement", "settlement", r"\bsettle(?:ment|ments|d)?\b"),
    _t(_TM, "portfolio", "portfolio", r"\bportfolios?\b"),
    _t(_TM, "stock", "stock / shares", r"\bstocks?\b(?! (?:codes?|adjustments?))|\bshareholders?\b"),
    _t(_TM, "fund", "fund / NAV", r"\bfunds?\b|\bnet asset values?\b|\bnav\b"),
    _t(_TM, "yield", "yield", r"\byields?\b"),
    _t(_TM, "market", "market", r"\b(?:stock|equity|bond|financial|capital|money|fx|securities) markets?\b|\bmarket (?:prices?|data|risk|cap|capitali[sz]ation|index|indices|rates?|makers?)\b"),
    # --- corporate reporting (13) ---------------------------------------------------------------
    _t(_CO, "fiscal_year", "fiscal year", r"\bfiscal (?:years?|quarters?)\b|\bfinancial years?\b|\bfy ?\d{2,4}\b|\bfy\b"),
    _t(_CO, "filing", "10-K / filing / annual report", r"\b10 ?k\b|\bannual reports?\b|\bfilings?\b|\bfilers?\b"),
    _t(_CO, "net_income", "net income / earnings / profit", r"\bnet (?:income|profit|earnings|loss)\b|\bearnings (?:per share|before)\b|\beps\b|\bprofit(?:s|ability|able)?\b(?! (?:and|&) loss)"),
    _t(_CO, "operating_income", "operating income / EBITDA", r"\boperating (?:income|profit)\b|\bebitda?\b"),
    _t(_CO, "total_assets", "total assets", r"\btotal assets\b"),
    _t(_CO, "cash_flow", "cash flow / capex", r"\bcash flows?\b|\bfcf\b|\bcfo\b|\bcapital expenditures?\b|\bcapex\b"),
    _t(_CO, "return_on", "return on assets / equity", r"\breturn on (?:assets|equity|investment|capital)\b|\broa\b|\broe\b|\broi\b"),
    _t(_CO, "restatement", "restatement / amendment", r"\brestat(?:e|ed|ement|ements)\b|\bamend(?:ed|ment|ments)\b"),
    _t(_CO, "growth", "growth / YoY / CAGR", r"\byear over year\b|\byoy\b|\bgrowth\b|\bcagr\b|\bcompound annual\b"),
    _t(_CO, "dividend", "dividend / buyback", r"\bdividends?\b|\bbuybacks?\b|\brepurchases?\b"),
    _t(_CO, "segment", "segment / sector", r"(?<!line )\bsegments?\b|\bsectors?\b"),
    _t(_CO, "margin", "margin (other)", r"(?<!gross )(?<!gross profit )\bmargins?\b"),
    _t(_CO, "reporting_period", "quarter / month-end / year-end", r"\bquarter(?:ly|s)?\b|\bq[1-4]\b|\bmonth end\b|\byear end\b"),
    # --- FX and currency (5) --------------------------------------------------------------------
    _t(_FX, "currency", "currency", r"\bcurrenc(?:y|ies)\b"),
    _t(_FX, "exchange_rate", "exchange rate / FX", r"\bexchange rates?\b|\bfx\b|\bforex\b"),
    _t(_FX, "currency_code", "currency code / name", r"\b(?:usd|gbp|eur|jpy|chf|cny|rmb|cad|aud|inr|hkd)\b|\b(?:dollars?|euros?|sterling|yen|yuan)\b"),
    _t(_FX, "reporting_currency", "reporting / functional currency", r"\b(?:reporting|functional|base|billing|presentation) currency\b"),
    _t(_FX, "conversion", "currency conversion", r"\bcurrency conversion\b|\bconver(?:t|ted|ting|sion)\w* (?:\w+ ){0,3}(?:usd|gbp|eur|reporting currency|base currency|functional currency)\b"),
    # --- data quality (10) ----------------------------------------------------------------------
    _t(_DQ, "duplicate", "duplicate", r"\b(?:de )?duplicat(?:e|es|ed|ion)\b|\bdedup(?:e|licate|lication)?\b"),
    _t(_DQ, "missing", "missing / null", r"\bmissing\b|\bnulls?\b|\bnan\b|\bblanks?\b"),
    _t(_DQ, "validation", "validation / invalid", r"\bvalidat(?:e|es|ed|ion|ions)\b|\binvalid\b|\bimpossible\b|\bmalformed\b"),
    _t(_DQ, "reconciliation", "reconciliation", r"\breconcil(?:e|es|ed|ing|iation|iations)\b|\bbridge\b"),
    _t(_DQ, "integrity", "orphan / integrity", r"\borphan(?:s|ed)?\b|\breferential integrity\b|\bunmatched\b"),
    _t(_DQ, "anomaly", "outlier / anomaly", r"\boutliers?\b|\banomal(?:y|ies|ous)\b"),
    _t(_DQ, "inconsistency", "inconsistency / mismatch", r"\binconsisten(?:t|cy|cies)\b|\bmismatch(?:es|ed)?\b|\bdiscrepanc(?:y|ies)\b"),
    _t(_DQ, "cleaning", "cleaning / standardisation", r"\bclean(?:s|ed|ing|se|sing)?\b|\bstandardi[sz](?:e|ed|ation|ing)\b|\btrim(?:med|ming)?\b"),
    _t(_DQ, "completeness", "completeness / coverage", r"\bcompleteness\b|\bcoverage\b"),
    _t(_DQ, "data_quality", "data quality / audit", r"\bdata quality\b|\bdata profil(?:e|ing)\b|\bquality (?:checks?|issues?|rules?)\b|\baudit(?:s|ed|ing)?\b"),
)

_SEP = re.compile(r"[_\-/]+")
_WS = re.compile(r"\s+")


def lexicon_text(text: str) -> str:
    """Normalised form used for matching: NFKC, lower-cased, ``_ - /`` → space, whitespace collapsed."""
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = _SEP.sub(" ", t)
    return _WS.sub(" ", t).strip()


def term_occurrences(text: str, lexicon: tuple[Term, ...] = LEXICON) -> Counter[str]:
    """``{term_id: number of non-overlapping matches}`` for terms that occur in ``text``."""
    t = lexicon_text(text)
    out: Counter[str] = Counter()
    for term in lexicon:
        n = len(term.regex.findall(t))
        if n:
            out[term.term_id] = n
    return out


def match_terms(text: str, lexicon: tuple[Term, ...] = LEXICON) -> set[str]:
    """Set of term ids mentioned in ``text``."""
    return set(term_occurrences(text, lexicon))


TERM_AREA = {t.term_id: t.area for t in LEXICON}
assert len(TERM_AREA) == len(LEXICON), "duplicate term ids"
