"""UCI Online Retail II: acquisition, typed conversion and data-quality profile (input to 1D).

Provenance
----------
* UCI Machine Learning Repository dataset 502, "Online Retail II" (Chen, D., 2012;
  DOI 10.24432/C5CG6D), licence CC BY 4.0. Official file:
  ``https://archive.ics.uci.edu/static/public/502/online+retail+ii.zip`` containing
  ``online_retail_II.xlsx`` with two sheets, ``Year 2009-2010`` and ``Year 2010-2011``, columns
  ``Invoice, StockCode, Description, Quantity, InvoiceDate, Price, Customer ID, Country``.
  UCI metadata (``/api/dataset?id=502``) states 1,067,371 instances, 01/12/2009-09/12/2011,
  prices in sterling.
* Acquisition modes (``--mode``):
  - ``official``: the UCI zip (xlsx extracted with path-traversal checks);
  - ``mirror``: the byte-pinned Hugging Face copy ``michaelmallari/online-retail-ii`` (CC BY 4.0
    tag, file ``online-retail-ii.xlsx``, LFS SHA-256 checked). Used when the official URL is not
    reachable (on the development network a McAfee Web Gateway answers the UCI zip with HTTP 403
    "Media Type Blocked");
  - ``manual``: a zip or xlsx the user downloaded from UCI (``--path``);
  - ``auto`` (default): ``official``, falling back to ``mirror`` and recording why.
  Whatever the mode, the workbook is verified against the UCI metadata (sheet names, header,
  per-sheet and total row counts, date range); the result is ``manifest.verification``. When an
  official copy is later obtained its xlsx SHA-256 is compared with the mirror's.

Typed conversion (``data/interim/uci_online_retail_ii/online_retail_ii.parquet`` + ``.csv.gz``)
------------------------------------------------------------------------------------------------
``line_id`` (1..N in workbook order), ``sheet`` (sheet name), ``sheet_row`` (Excel row number),
``invoice`` (string; numeric cells rendered without ``.0``), ``stock_code`` (string, kept byte for
byte - including a trailing blank on one code), ``description`` (string, nullable, not stripped),
``quantity`` (Int64), ``invoice_date`` (datetime64, naive UK local time, minute resolution),
``price`` (float64, GBP per unit), ``customer_id`` (Int64, nullable - **never zero-filled**),
``country`` (string). No value is altered, trimmed or imputed.

Classification (``online_retail_ii_flags.parquet``, keyed by ``line_id``) - see :func:`classify`.

CLI::

    python -m fincode_synth.ingest.uci_retail download [--mode auto|official|mirror|manual --path P]
    python -m fincode_synth.ingest.uci_retail transform   # xlsx -> parquet/csv.gz + flags
    python -m fincode_synth.ingest.uci_retail profile     # uci_profile.json/.md + charts
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..common.io import sha256_file, write_text
from .base import hf_dataset_info, hf_resolve_url, raw_dir, read_manifest, utc_now, write_manifest
from .py_common import fetch, INTERIM_ROOT, REPORT_DIR, ROOT, hf_tree, length_stats, safe_extract, write_report_json

SOURCE_ID = "uci_online_retail_ii"
OFFICIAL_URL = "https://archive.ics.uci.edu/static/public/502/online+retail+ii.zip"
UCI_API_URL = "https://archive.ics.uci.edu/api/dataset?id=502"
HOMEPAGE = "https://archive.ics.uci.edu/dataset/502/online+retail+ii"
CITATION = "Chen, D. (2012) 'Online Retail II' [Dataset]. UCI Machine Learning Repository. https://doi.org/10.24432/C5CG6D."
LICENSE = "CC-BY-4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by/4.0/"
MIRROR_REPO = "michaelmallari/online-retail-ii"
MIRROR_REVISION = "433602ba287f8dc687f4ded85148827eeb4b0c68"
MIRROR_FILE = "online-retail-ii.xlsx"
MIRROR_SHA256 = "bcbe73b35f5b7babf197fb0cb983a11f5d9ff929078d4aa53d171b1f2df2e980"
HEADER = ("Invoice", "StockCode", "Description", "Quantity", "InvoiceDate", "Price", "Customer ID", "Country")
COLUMNS = ("invoice", "stock_code", "description", "quantity", "invoice_date", "price", "customer_id", "country")
EXPECTED_SHEETS = {"Year 2009-2010": 525_461, "Year 2010-2011": 541_910}
EXPECTED_ROWS = 1_067_371
EXPECTED_RANGE = ("2009-12-01", "2011-12-09")
OUT_DIR = INTERIM_ROOT / SOURCE_ID
SVG_DIR = REPORT_DIR / "figures"

# ------------------------------------------------------------------------------ classification
#: Standard product code: 5 digits plus an optional 1-2 letter variant suffix (``85123A``, ``15056BL``).
PRODUCT_CODE = re.compile(r"^\d{5}[A-Za-z]{0,2}$")
#: Non-standard codes that still denote merchandise (dotcom/eBay channel ``DCGS*`` items, ``SP1002``).
PRODUCT_NONSTANDARD = re.compile(r"^(DCGS[0-9A-Z]+|SP\d{4})$")
#: Service / fee / adjustment codes (exact match) -> class. Evidence: dominant Description per code.
NON_PRODUCT_CODES: Mapping[str, str] = {
    "POST": "postage", "DOT": "postage", "C2": "postage",          # POSTAGE, DOTCOM POSTAGE, CARRIAGE
    "M": "manual", "m": "manual",                                   # "Manual" price lines
    "D": "discount",                                                # "Discount"
    "BANK CHARGES": "fee", "AMAZONFEE": "fee", "CRUK": "fee",       # bank charges, Amazon fee, CRUK commission
    "ADJUST": "adjustment", "ADJUST2": "adjustment", "B": "adjustment",  # manual adjustments, "Adjust bad debt"
    "S": "samples",                                                 # "SAMPLES"
    "TEST001": "test", "TEST002": "test",                           # "This is a test product."
    "PADS": "placeholder",                                          # "PADS TO MATCH ALL CUSHIONS" @ 0.001
    "GIFT": "gift_voucher",
}
GIFT_VOUCHER = re.compile(r"^gift_\d{4}_\d+$")                       # "Dotcomgiftshop Gift Voucher £NN"


def classify_stock_code(code: Any) -> str:
    """``product`` | ``product_nonstandard`` | one of the :data:`NON_PRODUCT_CODES` classes |
    ``gift_voucher`` | ``unknown``. Surrounding blanks are ignored for classification only (the
    stored code is not altered)."""
    if code is None or (isinstance(code, float) and code != code):
        return "unknown"
    s = str(code)
    t = s.strip()
    if PRODUCT_CODE.match(t):
        return "product"
    if s in NON_PRODUCT_CODES:
        return NON_PRODUCT_CODES[s]
    if GIFT_VOUCHER.match(t):
        return "gift_voucher"
    if PRODUCT_NONSTANDARD.match(t):
        return "product_nonstandard"
    return "unknown"


LINE_TYPES = ("sale", "return", "non_product", "non_product_reversal", "bad_debt_adjustment",
              "stock_adjustment", "zero_price")


def classify(df):
    """Per-line classification (returns a new frame keyed by ``line_id``; the input is not modified).

    Columns
    -------
    ``stock_class``           :func:`classify_stock_code`
    ``is_product``            stock_class in {product, product_nonstandard}
    ``invoice_prefix``        leading letter of ``invoice`` (``C`` cancellation, ``A`` bad-debt adjustment) or ''
    ``is_cancellation``       invoice starts with ``C``
    ``line_type`` (first matching rule wins):
        1. ``bad_debt_adjustment``  invoice prefix ``A``
        2. ``return``               cancellation of a product line
        3. ``non_product_reversal`` cancellation of a non-product line (postage/fee/discount/manual ...)
        4. ``non_product``          non-product line that is not cancelled
        5. ``stock_adjustment``     product line, not cancelled, quantity < 0 (damages, "check", "?" notes)
        6. ``zero_price``           product line, quantity > 0, price == 0 (free / unpriced lines)
        7. ``sale``                 product line, quantity > 0, price > 0
    ``missing_customer``      customer_id is null (kept for revenue, excluded from customer metrics)
    ``missing_description``   description is null
    ``negative_price``        price < 0
    ``line_value``            quantity * price (float, not rounded)
    ``exact_dup_rank``        0 for the first occurrence of an identical 8-column line within its sheet,
                              1, 2, ... for later copies
    ``sheet_overlap_copy``    True for lines of the later sheet that duplicate the earlier sheet's
                              overlapping period (see :func:`overlap_cutoff`)
    """
    import pandas as pd

    out = pd.DataFrame({"line_id": df["line_id"]})
    sc = df["stock_code"].astype("string")
    out["stock_class"] = sc.map(classify_stock_code, na_action="ignore").fillna("unknown").astype("string")
    out["is_product"] = out["stock_class"].isin(["product", "product_nonstandard"])
    inv = df["invoice"].astype("string")
    first = inv.str[0]
    out["invoice_prefix"] = first.where(~first.str.isdigit(), "").fillna("").astype("string")
    out["is_cancellation"] = inv.str.startswith("C").fillna(False).astype(bool)
    q, p = df["quantity"], df["price"]
    lt = pd.Series("sale", index=df.index, dtype="object")
    lt[(q > 0) & (p == 0)] = "zero_price"
    lt[(q < 0) & ~out["is_cancellation"]] = "stock_adjustment"
    lt[~out["is_product"]] = "non_product"
    lt[~out["is_product"] & out["is_cancellation"]] = "non_product_reversal"
    lt[out["is_product"] & out["is_cancellation"]] = "return"
    lt[out["invoice_prefix"] == "A"] = "bad_debt_adjustment"
    out["line_type"] = lt.astype("string")
    out["missing_customer"] = df["customer_id"].isna()
    out["missing_description"] = df["description"].isna()
    out["negative_price"] = p < 0
    out["line_value"] = q.astype("float64") * p
    key = list(COLUMNS)
    out["exact_dup_rank"] = df.groupby(["sheet", *key], dropna=False, sort=False).cumcount().astype("int32")
    out["sheet_overlap_copy"] = overlap_mask(df)
    return out


def overlap_cutoff(df) -> tuple[Any, Any] | None:
    """``(start, end)`` of the period covered by both sheets: from the first date of the later sheet
    to the last date of the earlier sheet (``None`` when the sheets do not overlap)."""
    sheets = sorted(df["sheet"].dropna().unique())
    if len(sheets) < 2:
        return None
    a, b = df[df["sheet"] == sheets[0]], df[df["sheet"] == sheets[1]]
    start, end = b["invoice_date"].min(), a["invoice_date"].max()
    return (start, end) if start <= end else None


def overlap_mask(df):
    """True for lines of the later sheet dated up to the earlier sheet's last timestamp (the copy)."""
    import pandas as pd

    win = overlap_cutoff(df)
    mask = pd.Series(False, index=df.index)
    if win is None:
        return mask
    later = sorted(df["sheet"].dropna().unique())[1]
    return (df["sheet"] == later) & (df["invoice_date"] <= win[1])


# ---------------------------------------------------------------------------------- reading
def _as_text(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def typed_frame(rows: Iterable[Sequence[Any]]):
    """Typed DataFrame from ``(sheet, sheet_row, *8 workbook values)`` tuples (see module docstring)."""
    import pandas as pd

    rows = list(rows)
    cols = list(zip(*rows)) if rows else [()] * 10
    df = pd.DataFrame({
        "line_id": pd.array(range(1, len(rows) + 1), dtype="Int64"),
        "sheet": pd.array(cols[0], dtype="string"),
        "sheet_row": pd.array(cols[1], dtype="Int64"),
        "invoice": pd.array([_as_text(v) for v in cols[2]], dtype="string"),
        "stock_code": pd.array([_as_text(v) for v in cols[3]], dtype="string"),
        "description": pd.array([_as_text(v) for v in cols[4]], dtype="string"),
        "quantity": pd.array([None if v is None else int(v) for v in cols[5]], dtype="Int64"),
        "invoice_date": pd.to_datetime(pd.Series(cols[6], dtype="object")).astype("datetime64[ns]"),
        "price": pd.array([None if v is None else float(v) for v in cols[7]], dtype="float64"),
        "customer_id": pd.array([None if v is None else int(v) for v in cols[8]], dtype="Int64"),
        "country": pd.array([_as_text(v) for v in cols[9]], dtype="string"),
    })
    return df


def read_workbook(path: Path) -> tuple[Any, dict[str, Any]]:
    """Stream the workbook with openpyxl (read-only, values only) into :func:`typed_frame`; also return
    per-column cell-type counts (evidence for the typing decisions)."""
    import collections

    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows: list[tuple[Any, ...]] = []
    types: collections.Counter[str] = collections.Counter()
    headers: dict[str, list[str]] = {}
    try:
        for ws in wb.worksheets:
            it = ws.iter_rows(values_only=True)
            hdr = [str(h) for h in next(it)]
            headers[ws.title] = hdr
            for i, r in enumerate(it, start=2):
                if r is None or all(v is None for v in r):
                    continue
                for c, v in zip(hdr, r):
                    types[f"{c}:{type(v).__name__}"] += 1
                rows.append((ws.title, i, *r[:8]))
    finally:
        wb.close()
    return typed_frame(rows), {"sheets": list(headers), "headers": headers, "cell_types": dict(sorted(types.items()))}


# -------------------------------------------------------------------------------- acquisition
def _uci_metadata() -> dict[str, Any]:
    import requests

    from .base import UA_DEFAULT, ca_bundle

    try:
        r = requests.get(UCI_API_URL, headers={"User-Agent": UA_DEFAULT}, timeout=60, verify=ca_bundle())
        r.raise_for_status()
        d = r.json().get("data") or {}
        return {"url": UCI_API_URL, "uci_id": d.get("uci_id"), "name": d.get("name"),
                "num_instances": d.get("num_instances"), "doi": d.get("dataset_doi"),
                "last_updated": d.get("last_updated"), "creators": d.get("creators"),
                "summary": (d.get("additional_info") or {}).get("summary")}
    except Exception as exc:  # noqa: BLE001 - metadata is best effort, recorded as such
        return {"url": UCI_API_URL, "error": repr(exc)}


def xlsx_path() -> Path:
    m = read_manifest(SOURCE_ID) or {}
    p = m.get("xlsx_path")
    if p and (ROOT / p).exists():
        return ROOT / p
    for cand in (raw_dir(SOURCE_ID) / "official" / "online_retail_II.xlsx", raw_dir(SOURCE_ID) / "mirror" / MIRROR_FILE):
        if cand.exists():
            return cand
    raise SystemExit("no workbook - run: python -m fincode_synth.ingest.uci_retail download")


def verify_workbook(df, meta: Mapping[str, Any], uci: Mapping[str, Any]) -> dict[str, Any]:
    per_sheet = df.groupby("sheet").size().to_dict()
    lo, hi = df["invoice_date"].min(), df["invoice_date"].max()
    checks = {
        "sheet_names": sorted(meta["sheets"]) == sorted(EXPECTED_SHEETS),
        "headers": all(tuple(h[:8]) == HEADER for h in meta["headers"].values()),
        "rows_per_sheet": {k: int(v) for k, v in per_sheet.items()} == EXPECTED_SHEETS,
        "total_rows_equals_uci_num_instances": len(df) == (uci.get("num_instances") or EXPECTED_ROWS),
        "date_range": [str(lo.date()), str(hi.date())] == list(EXPECTED_RANGE),
    }
    return {"checks": checks, "all_passed": all(checks.values()), "rows": len(df),
            "rows_per_sheet": {k: int(v) for k, v in per_sheet.items()}, "date_min": str(lo), "date_max": str(hi)}


def download_stage(mode: str = "auto", path: str | None = None, force: bool = False) -> dict[str, Any]:
    uci = _uci_metadata()
    attempts: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    acquired = None
    xlsx: Path | None = None
    if mode in ("auto", "official"):
        try:
            z = fetch(OFFICIAL_URL, raw_dir(SOURCE_ID) / "official" / "online_retail_ii.zip", force=force,
                         retries=2, timeout=300)
            files.append(z)
            xlsx = safe_extract(ROOT / z["path"], raw_dir(SOURCE_ID) / "official", ["online_retail_II.xlsx"])[0]
            files.append({"path": str(xlsx.relative_to(ROOT)), "extracted_from": z["path"], "bytes": xlsx.stat().st_size,
                          "sha256": sha256_file(xlsx)})
            acquired = "official"
            attempts.append({"mode": "official", "url": OFFICIAL_URL, "ok": True})
        except Exception as exc:  # noqa: BLE001
            attempts.append({"mode": "official", "url": OFFICIAL_URL, "ok": False, "error": str(exc),
                             "note": "development network: McAfee Web Gateway returns HTTP 403 'Media Type Blocked' "
                                     "for this zip (HEAD returns 200)"})
            if mode == "official":
                raise
    if acquired is None and mode == "manual":
        if not path:
            raise SystemExit("--mode manual needs --path to the UCI zip or xlsx")
        src = Path(path).expanduser().resolve()
        dest_dir = raw_dir(SOURCE_ID) / "manual"
        if src.suffix.lower() == ".zip":
            dz = dest_dir / "online_retail_ii.zip"
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dz)
            files.append({"path": str(dz.relative_to(ROOT)), "bytes": dz.stat().st_size, "sha256": sha256_file(dz),
                          "provided_by_user": str(src)})
            xlsx = safe_extract(dz, dest_dir, ["online_retail_II.xlsx"])[0]
        else:
            xlsx = dest_dir / "online_retail_II.xlsx"
            dest_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, xlsx)
        files.append({"path": str(xlsx.relative_to(ROOT)), "bytes": xlsx.stat().st_size, "sha256": sha256_file(xlsx)})
        acquired = "manual"
        attempts.append({"mode": "manual", "path": str(src), "ok": True})
    if acquired is None and mode in ("auto", "mirror"):
        info = hf_dataset_info(MIRROR_REPO, MIRROR_REVISION)
        tree = hf_tree(MIRROR_REPO, info["sha"])
        m = fetch(hf_resolve_url(MIRROR_REPO, MIRROR_FILE, info["sha"]), raw_dir(SOURCE_ID) / "mirror" / MIRROR_FILE,
                     force=force, timeout=600, expected_sha256=(tree.get(MIRROR_FILE) or {}).get("lfs_sha256") or MIRROR_SHA256)
        m.pop("final_url", None)  # signed CDN URL: not stable, not useful in a manifest
        files.append(m)
        xlsx = ROOT / m["path"]
        acquired = "mirror"
        attempts.append({"mode": "mirror", "hf_repo": MIRROR_REPO, "revision": info["sha"], "ok": True,
                         "mirror_license_tag": info["license"]})
    assert xlsx is not None
    df, meta = read_workbook(xlsx)
    ver = verify_workbook(df, meta, uci)
    xsha = sha256_file(xlsx)
    ver["xlsx_sha256"] = xsha
    ver["mirror_sha256"] = MIRROR_SHA256
    ver["byte_identical_to_mirror"] = xsha == MIRROR_SHA256
    status, reasons = "ok", []
    if acquired == "mirror":
        status = "ok_mirror"
        reasons.append("official UCI zip blocked on this network; pinned Hugging Face mirror used. Content verified "
                       "against UCI metadata (sheets, header, per-sheet rows, total = num_instances, date range); "
                       "byte identity with the UCI xlsx is unverified until the official zip is ingested "
                       "(--mode official or --mode manual --path <zip>).")
    if not ver["all_passed"]:
        status = "verification_failed"
        reasons.append(f"verification failed: {ver['checks']}")
    manifest = {
        "name": "UCI Online Retail II", "role": "real_financial", "priority": "essential",
        "homepage": HOMEPAGE, "citation": CITATION,
        "license": {"id": LICENSE, "url": LICENSE_URL, "as_stated_by": "UCI dataset page (CC BY 4.0)",
                    "mirror_license_tag": "cc-by-4.0" if acquired == "mirror" else None},
        "may_redistribute": "yes_with_attribution", "may_train": True,
        "usage_notes": [
            "Real transactional data of a UK online gift-ware retailer (many wholesale customers), GBP prices.",
            "Used by 1D for the paired SQL/Pandas benchmark (evaluation slice paired_real_world, never training).",
            "Customer ID is a pseudonymous 5-digit number; no direct personal data. Do not attempt re-identification.",
            "Repository commits only scripts/manifests; data is regenerated from the official or pinned mirror file.",
        ],
        "revision": {"official_url": OFFICIAL_URL, "uci_last_updated": uci.get("last_updated"),
                     "acquired_via": acquired, "mirror": {"hf_repo": MIRROR_REPO, "sha": MIRROR_REVISION,
                                                          "file": MIRROR_FILE, "sha256": MIRROR_SHA256}},
        "uci_api_metadata": uci,
        "acquisition_attempts": attempts,
        "files": files,
        "xlsx_path": str(xlsx.relative_to(ROOT)),
        "workbook": meta,
        "verification": ver,
        "raw_counts": {"rows": len(df), **{k: int(v) for k, v in df.groupby("sheet").size().items()}},
        "status": status, "status_reasons": reasons, "retrieved_utc": utc_now(),
    }
    write_manifest(SOURCE_ID, manifest)
    return manifest


# ---------------------------------------------------------------------------------- transform
def transform_stage() -> dict[str, Any]:
    df, _ = read_workbook(xlsx_path())
    flags = classify(df)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    df.to_parquet(OUT_DIR / "online_retail_ii.parquet", index=False)
    flags.to_parquet(OUT_DIR / "online_retail_ii_flags.parquet", index=False)
    df.to_csv(OUT_DIR / "online_retail_ii.csv.gz", index=False, date_format="%Y-%m-%d %H:%M:%S",
              compression={"method": "gzip", "mtime": 0}, lineterminator="\n")
    return {"rows": len(df), "parquet": str(OUT_DIR / "online_retail_ii.parquet"),
            "flags": str(OUT_DIR / "online_retail_ii_flags.parquet")}


def load_typed():
    import pandas as pd

    p = OUT_DIR / "online_retail_ii.parquet"
    if not p.exists():
        transform_stage()
    df = pd.read_parquet(p)
    fp = OUT_DIR / "online_retail_ii_flags.parquet"
    flags = pd.read_parquet(fp) if fp.exists() else classify(df)
    return df, flags


# ------------------------------------------------------------------------------------ profile
def _num(x: Any) -> Any:
    try:
        import numpy as np

        if isinstance(x, np.generic):
            x = x.item()
    except Exception:  # pragma: no cover
        pass
    if isinstance(x, float):
        return round(x, 4)
    return x


def returns_matching(df, flags) -> dict[str, Any]:
    """Match product cancellation lines to earlier sales of the same (customer_id, stock_code).

    * ``has_prior_sale``: at least one sale (line_type ``sale``) of the same customer and stock code
      at or before the cancellation timestamp;
    * ``prior_qty_covers``: cumulative quantity sold to that customer for that code up to the
      cancellation >= cumulative quantity cancelled so far (``merge_asof`` on time);
    * ``same_price``: the most recent prior sale has the same unit price.
    Cancellations without a customer id cannot be matched and are counted separately. Cancellation
    invoices carry no reference to the original invoice, so matching is necessarily heuristic.
    """
    import pandas as pd

    d = df.join(flags.set_index("line_id")[["line_type", "exact_dup_rank", "sheet_overlap_copy"]], on="line_id")
    d = d[~d["sheet_overlap_copy"]]
    ret = d[d["line_type"] == "return"].copy()
    sales = d[d["line_type"] == "sale"].copy()
    ret_c = ret[ret["customer_id"].notna()].copy()
    sales = sales[sales["customer_id"].notna()]
    if ret_c.empty:
        return {"return_lines": int(len(ret)), "with_customer": 0}
    sales = sales.sort_values("invoice_date")
    sales["cum_qty"] = sales.groupby(["customer_id", "stock_code"])["quantity"].cumsum()
    ret_c = ret_c.sort_values("invoice_date")
    ret_c["cum_ret"] = (-ret_c["quantity"]).groupby([ret_c["customer_id"], ret_c["stock_code"]]).cumsum()
    left = ret_c[["line_id", "invoice_date", "customer_id", "stock_code", "cum_ret", "price"]].copy()
    right = sales[["invoice_date", "customer_id", "stock_code", "cum_qty", "price"]].rename(columns={"price": "sale_price"})
    left["key"] = left["customer_id"].astype("string") + "|" + left["stock_code"]
    right["key"] = right["customer_id"].astype("string") + "|" + right["stock_code"]
    m = pd.merge_asof(left.sort_values("invoice_date"), right[["invoice_date", "key", "cum_qty", "sale_price"]]
                      .sort_values("invoice_date"), on="invoice_date", by="key", direction="backward")
    has = m["cum_qty"].notna()
    covers = has & (m["cum_qty"] >= m["cum_ret"])
    same_price = has & ((m["sale_price"] - m["price"]).abs() < 1e-9)
    value = (ret["quantity"].astype("float64") * ret["price"])
    return {
        "return_lines": int(len(ret)), "return_value_gbp": round(float(value.sum()), 2),
        "with_customer": int(len(ret_c)), "without_customer": int(len(ret) - len(ret_c)),
        "has_prior_sale": int(has.sum()), "prior_qty_covers": int(covers.sum()), "same_price_as_last_sale": int(same_price.sum()),
        "no_prior_sale": int((~has).sum()),
        "share_matched_of_customer_returns": round(float(has.mean()), 4),
        "note": "no_prior_sale returns most plausibly refer to purchases before 2009-12-01 or to a different customer id",
    }


def offsetting_pairs(df, flags, top: int = 5) -> dict[str, Any]:
    """Cancellations that exactly offset an earlier sale line (same customer, stock code, price and
    |quantity|): the large ones (e.g. a single 80,995-unit order cancelled minutes later) dominate
    revenue statistics and must be treated as a pair."""
    d = df.join(flags.set_index("line_id")[["line_type", "sheet_overlap_copy", "line_value"]], on="line_id")
    d = d[~d["sheet_overlap_copy"] & d["customer_id"].notna()]
    s = d[d["line_type"] == "sale"][["customer_id", "stock_code", "price", "quantity", "invoice_date", "invoice", "line_value", "description"]]
    r = d[d["line_type"] == "return"][["customer_id", "stock_code", "price", "quantity", "invoice_date", "invoice"]].copy()
    r["quantity"] = -r["quantity"]
    j = s.merge(r, on=["customer_id", "stock_code", "price", "quantity"], suffixes=("_sale", "_ret"))
    j = j[j["invoice_date_ret"] >= j["invoice_date_sale"]]
    j = j.drop_duplicates(subset=["invoice_ret", "stock_code", "quantity"])
    big = j.sort_values("line_value", ascending=False).head(top)
    return {"pairs": int(len(j)), "pairs_value_gbp": round(float(j["line_value"].sum()), 2),
            "largest": [{"stock_code": str(x.stock_code), "description": str(x.description), "quantity": int(x.quantity),
                         "price": float(x.price), "value_gbp": round(float(x.line_value), 2),
                         "sale_invoice": str(x.invoice_sale), "cancel_invoice": str(x.invoice_ret),
                         "sale_time": str(x.invoice_date_sale), "cancel_time": str(x.invoice_date_ret)}
                        for x in big.itertuples()]}


def profile(df, flags) -> dict[str, Any]:
    """Data-quality profile used by 1D (all counts computed on the typed frame; nothing is dropped)."""
    import numpy as np
    import pandas as pd

    d = df.join(flags.set_index("line_id"), on="line_id")
    n = len(d)
    per_sheet = {}
    for s, g in d.groupby("sheet"):
        per_sheet[s] = {"rows": int(len(g)), "date_min": str(g["invoice_date"].min()), "date_max": str(g["invoice_date"].max()),
                        "invoices": int(g["invoice"].nunique()), "customers": int(g["customer_id"].nunique()),
                        "products": int(g.loc[g["is_product"], "stock_code"].nunique())}
    win = overlap_cutoff(df)
    ov = d[d["sheet_overlap_copy"]]
    sheets = sorted(d["sheet"].unique())
    early_win = d[(d["sheet"] == sheets[0]) & (d["invoice_date"] >= win[0])] if win else d.iloc[0:0]
    early_from_dec1 = d[(d["sheet"] == sheets[0]) & (d["invoice_date"] >= pd.Timestamp(ov["invoice_date"].min().date()))] if win else d.iloc[0:0]
    key = list(COLUMNS)
    ka = early_from_dec1[key].astype("string").fillna("<NA>").value_counts(dropna=False)
    kb = ov[key].astype("string").fillna("<NA>").value_counts(dropna=False)
    both = pd.concat([ka.rename("a"), kb.rename("b")], axis=1).fillna(0)
    dedup = d[~d["sheet_overlap_copy"]]
    nulls = {c: int(df[c].isna().sum()) for c in COLUMNS}
    lt_counts = dedup["line_type"].value_counts().to_dict()
    sc_counts = dedup.groupby("stock_class").agg(lines=("line_id", "size"), value_gbp=("line_value", "sum"),
                                                 codes=("stock_code", "nunique")).reset_index()
    sale = dedup[dedup["line_type"] == "sale"]
    price = dedup["price"]
    whole_pence = np.isclose(price * 100, np.round(price * 100), atol=1e-6)
    cust_country = dedup.dropna(subset=["customer_id"]).groupby("customer_id")["country"].nunique()
    inv = dedup.groupby("invoice").agg(cust=("customer_id", "nunique"), dates=("invoice_date", "nunique"),
                                       countries=("country", "nunique"))
    code_desc = dedup.dropna(subset=["description"]).groupby("stock_code")["description"].nunique()
    desc = dedup["description"].dropna()
    countries = dedup["country"].value_counts()
    lv = sale["line_value"]
    gross = float(sale["line_value"].sum())
    ret_value = float(dedup.loc[dedup["line_type"] == "return", "line_value"].sum())
    by_month = (dedup.assign(month=dedup["invoice_date"].dt.strftime("%Y-%m"))
                .groupby(["month", "line_type"])["line_value"].sum().unstack(fill_value=0.0))
    nonstd_country = sorted(c for c in countries.index if c in {"Unspecified", "European Community", "EIRE", "RSA",
                                                                "Channel Islands", "West Indies"})
    neg_desc = dedup.loc[dedup["line_type"] == "stock_adjustment", "description"].fillna("<NA>").str.lower().value_counts().head(12)
    prof: dict[str, Any] = {
        "source_id": SOURCE_ID,
        "rows": n, "per_sheet": per_sheet,
        "columns": {"typed": {c: str(df[c].dtype) for c in df.columns},
                    "source_to_typed": dict(zip(HEADER, COLUMNS))},
        "sheet_overlap": {
            "window": [str(win[0]), str(win[1])] if win else None,
            "later_sheet_copy_lines": int(len(ov)), "later_sheet_copy_invoices": int(ov["invoice"].nunique()),
            "earlier_sheet_lines_same_days": int(len(early_from_dec1)),
            "multiset_identical_lines": int(both.min(axis=1).sum()),
            "only_in_earlier": int((both["a"] - both["b"]).clip(lower=0).sum()),
            "only_in_later": int((both["b"] - both["a"]).clip(lower=0).sum()),
            "earlier_lines_from_window_start": int(len(early_win)),
            "rows_after_removing_copy": int(len(dedup)),
        },
        "nulls": nulls,
        "null_share": {c: round(v / n, 4) for c, v in nulls.items()},
        "nulls_after_overlap_removal": {c: int(dedup[c].isna().sum()) for c in COLUMNS},
        "missing_description_by_line_type": {k: int(v) for k, v in
                                             dedup.loc[dedup["missing_description"], "line_type"].value_counts().items()},
        "after_overlap_removal": {
            "rows": int(len(dedup)), "invoices": int(dedup["invoice"].nunique()),
            "customers": int(dedup["customer_id"].nunique()), "countries": int(dedup["country"].nunique()),
            "stock_codes": int(dedup["stock_code"].nunique()),
            "product_codes": int(dedup.loc[dedup["is_product"], "stock_code"].nunique()),
            "date_min": str(dedup["invoice_date"].min()), "date_max": str(dedup["invoice_date"].max()),
            "missing_customer_lines": int(dedup["missing_customer"].sum()),
            "missing_customer_share": round(float(dedup["missing_customer"].mean()), 4),
            "missing_customer_value_gbp": round(float(dedup.loc[dedup["missing_customer"], "line_value"].sum()), 2),
        },
        "line_types": {k: int(v) for k, v in sorted(lt_counts.items())},
        "cancellations": {
            "lines": int(dedup["is_cancellation"].sum()), "invoices": int(dedup.loc[dedup["is_cancellation"], "invoice"].nunique()),
            "positive_quantity_cancellation_lines": int((dedup["is_cancellation"] & (dedup["quantity"] > 0)).sum()),
            "value_gbp": round(float(dedup.loc[dedup["is_cancellation"], "line_value"].sum()), 2),
            "product_return_lines": int(lt_counts.get("return", 0)),
            "non_product_reversal_lines": int(lt_counts.get("non_product_reversal", 0)),
        },
        "invoice_prefixes": {k or "digit": int(v) for k, v in dedup["invoice_prefix"].value_counts().sort_index().items()},
        "negative_quantity_not_cancelled": {
            "lines": int(((dedup["quantity"] < 0) & ~dedup["is_cancellation"]).sum()),
            "stock_adjustment_lines": int(lt_counts.get("stock_adjustment", 0)),
            "all_price_zero": bool((dedup.loc[dedup["line_type"] == "stock_adjustment", "price"] == 0).all()),
            "missing_customer_share": round(float(dedup.loc[dedup["line_type"] == "stock_adjustment", "missing_customer"].mean()), 4),
            "top_descriptions": {k: int(v) for k, v in neg_desc.items()},
        },
        "prices": {
            "zero_price_lines": int((price == 0).sum()), "negative_price_lines": int((price < 0).sum()),
            "zero_price_by_line_type": {k: int(v) for k, v in dedup.loc[price == 0, "line_type"].value_counts().items()},
            "negative_price_rows": [{"invoice": str(r.invoice), "stock_code": str(r.stock_code), "description": str(r.description),
                                     "price": float(r.price), "quantity": int(r.quantity)}
                                    for r in dedup[price < 0].itertuples()],
            "not_whole_pence_lines": int((~whole_pence).sum()),
            "max_price_product_sale": float(sale["price"].max()),
            "price_stats_sales": length_stats(sale["price"].tolist()),
        },
        "stock_classes": [{"stock_class": str(r.stock_class), "lines": int(r.lines), "codes": int(r.codes),
                           "value_gbp": round(float(r.value_gbp), 2)} for r in sc_counts.itertuples()],
        "non_product_codes": [{"stock_code": str(k), "class": classify_stock_code(k), "lines": int(v)}
                              for k, v in dedup.loc[~dedup["is_product"], "stock_code"].value_counts().items()],
        "exact_duplicates": {
            "within_sheet_extra_copies": int((d["exact_dup_rank"] > 0).sum()),
            "after_overlap_removal_extra_copies": int((dedup["exact_dup_rank"] > 0).sum()),
            "after_overlap_removal_lines_in_dup_groups": int(dedup.duplicated(subset=key, keep=False).sum()),
            "value_gbp_of_extra_copies": round(float(dedup.loc[dedup["exact_dup_rank"] > 0, "line_value"].sum()), 2),
            "extra_copies_by_line_type": {k: int(v) for k, v in dedup.loc[dedup["exact_dup_rank"] > 0, "line_type"].value_counts().items()},
        },
        "consistency": {
            "invoices_with_multiple_customers": int((inv["cust"] > 1).sum()),
            "invoices_with_multiple_timestamps": int((inv["dates"] > 1).sum()),
            "invoices_with_multiple_countries": int((inv["countries"] > 1).sum()),
            "customers_with_multiple_countries": int((cust_country > 1).sum()),
            "stock_codes_with_multiple_descriptions": int((code_desc > 1).sum()),
            "descriptions_with_leading_or_trailing_space": int((desc != desc.str.strip()).sum()),
            "stock_codes_with_surrounding_space": int((dedup["stock_code"] != dedup["stock_code"].str.strip()).sum()),
            "lowercase_product_code_suffix_lines": int(dedup["stock_code"].str.match(r"^\d{5}[a-z]+$").sum()),
        },
        "countries": {"n": int(len(countries)), "top10": {k: int(v) for k, v in countries.head(10).items()},
                      "uk_share": round(float(countries.get("United Kingdom", 0) / len(dedup)), 4),
                      "nonstandard_names": {c: int(countries[c]) for c in nonstd_country}},
        "revenue": {
            "gross_product_sales_gbp": round(gross, 2),
            "product_returns_gbp": round(ret_value, 2),
            "net_product_sales_gbp": round(gross + ret_value, 2),
            "non_product_net_gbp": round(float(dedup.loc[dedup["line_type"].isin(["non_product", "non_product_reversal"]), "line_value"].sum()), 2),
            "bad_debt_adjustment_gbp": round(float(dedup.loc[dedup["line_type"] == "bad_debt_adjustment", "line_value"].sum()), 2),
            "all_lines_net_gbp": round(float(dedup["line_value"].sum()), 2),
            "sum_of_line_values_rounded_2dp_gbp": round(float(np.round(dedup["line_value"], 2).sum()), 2),
            "sale_line_value_stats": length_stats(lv.tolist()),
            "sale_line_value_quantiles": {q: round(float(lv.quantile(q)), 2) for q in (0.01, 0.5, 0.9, 0.99, 0.999)},
            "monthly_by_line_type": {m: {k: round(float(v), 2) for k, v in row.items()} for m, row in by_month.iterrows()},
        },
        "returns_matching": returns_matching(df, flags),
        "offsetting_pairs": offsetting_pairs(df, flags),
        "samples": [_sample_row(dedup[dedup["line_type"] == lt].iloc[0]) for lt in ("sale", "return", "non_product")
                    if (dedup["line_type"] == lt).any()],
    }
    return prof


def _sample_row(r) -> dict[str, Any]:
    """First line of a given line_type, as JSON-safe values (typed columns + classification)."""
    import pandas as pd

    keys = ["line_id", "sheet", "sheet_row", *COLUMNS, "stock_class", "line_type", "line_value"]
    return {k: (None if pd.isna(r[k]) else str(r[k]) if k == "invoice_date" else _num(r[k])) for k in keys}


TREATMENTS: tuple[tuple[str, str, str], ...] = (
    ("Sheet overlap (Dec 1-9 2010 in both sheets)", "sheet_overlap_copy",
     "Drop the later sheet's copy (verified line-for-line identical) before any aggregate; keep `sheet` for lineage."),
    ("Cancellations (Invoice 'C...')", "line_type in {return, non_product_reversal}",
     "Returns/credit notes: include in net revenue (negative), exclude from gross sales and order counts; never match by invoice number (no reference)."),
    ("Non-product codes (POST, DOT, C2, M, D, BANK CHARGES, AMAZONFEE, CRUK, ADJUST*, B, S, TEST*, PADS, gift_*)", "stock_class",
     "Exclude from product revenue, product counts and basket metrics; report postage/fees separately; tasks must state the rule."),
    ("Bad-debt adjustments (Invoice 'A...', code B, negative price)", "line_type == bad_debt_adjustment",
     "Accounting adjustments, not sales: exclude from revenue; only used in reconciliation tasks."),
    ("Negative quantity, not cancelled", "line_type == stock_adjustment",
     "Stock write-offs (damaged/lost/'check'), price 0, no customer: value 0; exclude from sales and unit counts."),
    ("Zero price on product lines", "line_type == zero_price",
     "Keep as free/unpriced lines (value 0); exclude from average-price metrics; do not impute prices."),
    ("Missing Customer ID", "missing_customer",
     "Keep for revenue totals; exclude from customer-level metrics (RFM, retention, per-customer averages); never zero-fill or impute."),
    ("Missing Description", "missing_description",
     "Keep (almost all are zero-price stock adjustments/unpriced lines); never fill silently; product naming uses the modal description per code."),
    ("Descriptions with leading/trailing blanks; one StockCode with a trailing blank", "consistency",
     "Keep raw values; string predicates in tasks use TRIM()/str.strip() explicitly; group products by stock_code, not description."),
    ("Exact duplicate lines", "exact_dup_rank > 0",
     "Flag, do not drop by default (no line id proves they are errors); dedup only in tasks whose contract says so (financial_edge_case slice)."),
    ("Exactly offsetting sale/cancel pairs (pairs; e.g. 80,995 units)", "offsetting_pairs",
     "Keep both lines so net revenue nets to zero; robust statistics (median, trimmed) for line-value distributions."),
    ("Prices with sub-penny precision (e.g. 0.001)", "prices.not_whole_pence_lines",
     "Store as REAL; compute line value = quantity*price and round only at reporting (2 dp, GBP); compare with tolerance."),
    ("Country names (EIRE, RSA, Unspecified, European Community, Channel Islands)", "countries.nonstandard_names",
     "Keep source values; any normalisation (EIRE -> Ireland) is an explicit mapping table, 'Unspecified' stays unknown."),
)


def profile_markdown(p: Mapping[str, Any]) -> str:
    a = p["after_overlap_removal"]
    ov = p["sheet_overlap"]
    lines = ["## UCI Online Retail II - data-quality profile", "",
             f"Rows: **{p['rows']:,}** ({', '.join(f'{k}: {v['rows']:,}' for k, v in p['per_sheet'].items())}). "
             f"After removing the later sheet's copy of {ov['window'][0][:10]}-{ov['window'][1][:10]} "
             f"({ov['later_sheet_copy_lines']:,} lines, {ov['multiset_identical_lines']:,} identical to the earlier sheet, "
             f"{ov['only_in_earlier'] + ov['only_in_later']} differing): **{a['rows']:,}** lines, {a['invoices']:,} invoices, "
             f"{a['customers']:,} customers, {a['countries']} countries, {a['product_codes']:,} product codes, "
             f"{a['date_min'][:10]} to {a['date_max'][:10]}.", "",
             "| Anomaly | Count (lines unless stated) | Proposed treatment |", "|---|---:|---|"]
    counts = {
        "sheet_overlap_copy": ov["later_sheet_copy_lines"],
        "line_type in {return, non_product_reversal}": p["cancellations"]["lines"],
        "stock_class": sum(r["lines"] for r in p["stock_classes"] if r["stock_class"] not in ("product", "product_nonstandard")),
        "line_type == bad_debt_adjustment": p["line_types"].get("bad_debt_adjustment", 0),
        "line_type == stock_adjustment": p["line_types"].get("stock_adjustment", 0),
        "line_type == zero_price": p["line_types"].get("zero_price", 0),
        "missing_customer": a["missing_customer_lines"],
        "missing_description": p["nulls_after_overlap_removal"]["description"],
        "exact_dup_rank > 0": p["exact_duplicates"]["after_overlap_removal_extra_copies"],
        "offsetting_pairs": p["offsetting_pairs"]["pairs"],
        "prices.not_whole_pence_lines": p["prices"]["not_whole_pence_lines"],
        "countries.nonstandard_names": sum(p["countries"]["nonstandard_names"].values()),
        "consistency": p["consistency"]["descriptions_with_leading_or_trailing_space"],
    }
    for name, key, treat in TREATMENTS:
        lines.append(f"| {name} | {counts[key]:,} | {treat} |")
    r = p["revenue"]
    rm = p["returns_matching"]
    lines += ["", f"Revenue (GBP, overlap removed): gross product sales {r['gross_product_sales_gbp']:,.2f}; product returns "
              f"{r['product_returns_gbp']:,.2f}; net product sales {r['net_product_sales_gbp']:,.2f}; non-product net "
              f"{r['non_product_net_gbp']:,.2f}; bad-debt adjustments {r['bad_debt_adjustment_gbp']:,.2f}.",
              f"Returns matching: of {rm['with_customer']:,} product-return lines with a customer, {rm['has_prior_sale']:,} "
              f"({rm['share_matched_of_customer_returns']:.1%}) have an earlier sale of the same code to the same customer, "
              f"{rm['prior_qty_covers']:,} are fully covered by earlier quantity; {rm['without_customer']:,} return lines have no customer.",
              f"Missing Customer ID: {a['missing_customer_lines']:,} lines ({a['missing_customer_share']:.1%}), "
              f"GBP {a['missing_customer_value_gbp']:,.2f} of net line value."]
    return "\n".join(lines) + "\n"


def charts(p: Mapping[str, Any]) -> list[str]:
    from ..eda import svgchart

    SVG_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    lt = {k: v for k, v in p["line_types"].items()}
    svgchart.bar_chart(lt, "UCI Online Retail II: lines by line_type (overlap removed)", SVG_DIR / "uci_line_types.svg",
                       sort=True, xlabel="lines")
    out.append("figures/uci_line_types.svg")
    months = p["revenue"]["monthly_by_line_type"]
    data = {m: {"sale": v.get("sale", 0.0) / 1e3, "return": -v.get("return", 0.0) / 1e3} for m, v in months.items()}
    svgchart.grouped_bar_chart(data, "UCI: monthly gross product sales vs returns (GBP thousand)",
                               SVG_DIR / "uci_monthly_sales_returns.svg", ylabel="GBP thousand")
    out.append("figures/uci_monthly_sales_returns.svg")
    nulls = {k: v for k, v in p["nulls"].items() if v}
    anomalies = {"sheet overlap copy": p["sheet_overlap"]["later_sheet_copy_lines"],
                 "missing customer_id": p["after_overlap_removal"]["missing_customer_lines"],
                 "cancellation lines": p["cancellations"]["lines"],
                 "exact duplicate copies": p["exact_duplicates"]["after_overlap_removal_extra_copies"],
                 "zero price": p["prices"]["zero_price_lines"],
                 "missing description": p["nulls_after_overlap_removal"]["description"],
                 "neg. qty not cancelled": p["negative_quantity_not_cancelled"]["lines"],
                 "non-product lines": sum(r["lines"] for r in p["stock_classes"] if r["stock_class"] not in ("product", "product_nonstandard"))}
    svgchart.bar_chart(anomalies, "UCI Online Retail II: anomaly counts (lines)", SVG_DIR / "uci_anomalies.svg",
                       sort=True, xlabel="lines", color=svgchart.PALETTE[3])
    out.append("figures/uci_anomalies.svg")
    return out


def line_value_histogram(df, flags) -> str:
    import numpy as np

    from ..eda import svgchart

    d = flags[(flags["line_type"] == "sale") & ~flags["sheet_overlap_copy"]]
    vals = np.log10(d["line_value"].clip(lower=0.01)).tolist()
    svgchart.histogram(vals, "UCI: sale line value, log10(GBP)", SVG_DIR / "uci_line_value_hist.svg", bins=40,
                       xlabel="log10(quantity x price)", log_y=True)
    return "figures/uci_line_value_hist.svg"


def profile_stage() -> dict[str, Any]:
    df, flags = load_typed()
    p = profile(df, flags)
    p["figures"] = charts(p) + [line_value_histogram(df, flags)]
    p["treatments"] = [{"anomaly": a, "flag": k, "treatment": t} for a, k, t in TREATMENTS]
    m = read_manifest(SOURCE_ID) or {}
    p["acquired_via"] = (m.get("revision") or {}).get("acquired_via")
    p["verification"] = m.get("verification")
    write_report_json("uci_profile.json", p)
    write_text(REPORT_DIR / "uci_profile.md", profile_markdown(p))
    return p


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stage", choices=["download", "transform", "profile", "all"])
    ap.add_argument("--mode", choices=["auto", "official", "mirror", "manual"], default="auto")
    ap.add_argument("--path", help="for --mode manual: UCI zip or xlsx downloaded by the user")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    if a.stage in ("download", "all"):
        m = download_stage(a.mode, a.path, a.force)
        print(json.dumps({"status": m["status"], "verification": m["verification"]["checks"]}, sort_keys=True))
    if a.stage in ("transform", "all"):
        print(json.dumps(transform_stage(), sort_keys=True))
    if a.stage in ("profile", "all"):
        p = profile_stage()
        print(json.dumps({"rows": p["rows"], "line_types": p["line_types"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
