"""Overlap and duplicate analysis for the SQL sources (deliverable 1B, input to 1E).

FINCH re-packages BookSQL, BULL, a Spider subset and a BIRD subset, so the same NL–SQL pair can
reach the project twice. This module quantifies, on the *valid* v2 records:

1. **Within-source exact duplicates** (per source): identical ``(db_id, intent_norm,
   sql_key_ci)`` → all but the lowest ``task_id`` are flagged ``exact_duplicate``; also reported:
   repeated ``intent_norm``, repeated ``(db_id, intent_norm)``, repeated ``(db_id, sql_norm)``.
2. **Conflicting labels**: the same ``(db_id, intent_norm)`` with more than one distinct SQL.
3. **FINCH-spider ∩ Spider**: same ``db_id`` + ``intent_norm`` (question match) and same
   ``db_id`` + ``sql_key_ci`` (SQL match, case-insensitive because FINCH lower-cased its SQL);
   literal-case changes are counted on matched pairs.
4. **FINCH-bird ∩ BIRD Mini-Dev** (question files only; see ``bird.py``).
5. **Near-duplicate questions**: MinHash/LSH (``common.minhash``; character 5-grams, 128
   permutations, exact-Jaccard confirmation) on distinct ``intent_norm`` texts at threshold 0.9,
   across FINCH and Spider; each pair also reports the SQL shingle Jaccard.

Normalisation: ``intent_norm`` and ``sql_norm`` from ``common.normalize``; ``sql_key_ci`` =
``sql_norm`` lower-cased with ``"`` → ``'`` (overlap only).

Outputs: ``reports/phase1b/sql_sources/overlap.csv`` (ids only – no text), ``overlap_summary.json``
(counts, funnel and recommendations) and ``data/interim/<source>/overlap_flags.jsonl`` (per-record
flags for 1E).

``python -m fincode_synth.ingest.sql_overlap [--threshold 0.9]``
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..common.env import environment
from ..common.io import read_json, write_csv, write_json, write_jsonl
from ..common.normalize import intent_norm, sql_norm
from . import sql_common as sc

REPORTS = sc.ROOT / "reports" / "phase1b" / "sql_sources"
INTERIM = sc.ROOT / "data" / "interim"
GROUP_LABEL = {"book_sql": "FINCH-BookSQL", "bull": "FINCH-BULL", "spider": "FINCH-Spider", "bird": "FINCH-BIRD"}
CSV_FIELDS = ("relation", "left_source", "left_id", "left_db", "right_source", "right_id", "right_db", "detail")
ADVISORY_TARGETS = {"FINCH (non-BookSQL)": 8000, "BookSQL": 5000, "Spider": 5000}


def slim(rec: Mapping[str, Any]) -> dict[str, Any]:
    """The fields the overlap analysis needs from a v2 record."""
    src = rec["source"]
    sql = rec["reference"]["code"]
    group = GROUP_LABEL.get(src.get("finch_db_name"), "Spider") if src["dataset"] == "FINCH" else "Spider"
    return {"id": rec["task_id"], "source": src["dataset"].lower(), "group": group, "db": rec["schema"]["db_id"],
            "partition": src.get("partition"), "q": rec["intent"]["text"], "qn": intent_norm(rec["intent"]["text"]),
            "sql": rec["reference"].get("source_code") or sql, "sn": sql_norm(sql), "sk": sc.sql_key_ci(sql),
            "flag_db": bool(src.get("finch_financial_db"))}


def load_slim(path: Path) -> list[dict[str, Any]]:
    out = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                out.append(slim(json.loads(line)))
    return out


# ------------------------------------------------------------------------------- analyses
def within_source(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Exact-duplicate and conflict statistics for one source (pure; used by the tests)."""
    by_pair: dict[tuple, list[str]] = defaultdict(list)
    by_dq: dict[tuple, set[str]] = defaultdict(set)
    by_dq_ids: dict[tuple, list[str]] = defaultdict(list)
    for it in items:
        by_pair[(it["db"], it["qn"], it["sk"])].append(it["id"])
        by_dq[(it["db"], it["qn"])].add(it["sk"])
        by_dq_ids[(it["db"], it["qn"])].append(it["id"])
    dup_of: dict[str, str] = {}
    for ids in by_pair.values():
        ids = sorted(ids)
        for x in ids[1:]:
            dup_of[x] = ids[0]
    conflicts = {k: sorted(by_dq_ids[k]) for k, sks in by_dq.items() if len(sks) > 1}
    by_group = defaultdict(Counter)
    for it in items:
        g = by_group[it["group"]]
        g["valid"] += 1
        if it["id"] in dup_of:
            g["exact_duplicate"] += 1
    grp_of = {it["id"]: it["group"] for it in items}
    for ids in conflicts.values():
        for x in ids:
            by_group[grp_of[x]]["in_conflict_group"] += 1
    return {
        "records": len(items),
        "distinct_intent_norm": len({it["qn"] for it in items}),
        "distinct_db_question": len(by_dq),
        "distinct_db_sql_norm": len({(it["db"], it["sn"]) for it in items}),
        "distinct_db_question_sql": len(by_pair),
        "exact_duplicates": len(dup_of),
        "conflict_groups": len(conflicts),
        "conflict_records": sum(len(v) for v in conflicts.values()),
        "by_group": {k: dict(v) for k, v in sorted(by_group.items())},
        "_dup_of": dup_of,
        "_conflicts": conflicts,
    }


def _literal_case_changed(a_sql: str, b_sql: str) -> bool:
    la = [x.replace('"', "'") for x in sc.sql_string_literals(a_sql)]
    lb = [x.replace('"', "'") for x in sc.sql_string_literals(b_sql)]
    return la != lb and [x.lower() for x in la] == [x.lower() for x in lb]


def cross_overlap(left: Sequence[Mapping[str, Any]], right: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Matches of ``left`` records in ``right`` by (db, question) and by (db, SQL ci)."""
    rq: dict[tuple, list[Mapping[str, Any]]] = defaultdict(list)
    rs: dict[tuple, list[Mapping[str, Any]]] = defaultdict(list)
    for r in right:
        rq[(r["db"], r["qn"])].append(r)
        rs[(r["db"], r["sk"])].append(r)
    q_matches, s_only, rows = [], [], []
    stats = Counter()
    for le in left:
        mq = rq.get((le["db"], le["qn"]), [])
        ms = rs.get((le["db"], le["sk"]), [])
        if mq:
            r = sorted(mq, key=lambda x: x["id"])[0]
            same_sql = r["sk"] == le["sk"]
            stats["question_match"] += 1
            stats["question_and_sql_match"] += int(same_sql)
            stats["question_match_sql_differs"] += int(not same_sql)
            stats["exact_sql_norm_equal"] += int(r["sn"] == le["sn"])
            stats["literal_case_changed"] += int(_literal_case_changed(le["sql"], r["sql"]))
            stats[f"matched_right_partition:{r.get('partition')}"] += 1
            q_matches.append((le, r))
            rows.append({"relation": "cross_question_match", "left_source": le["group"], "left_id": le["id"],
                         "left_db": le["db"], "right_source": r["group"], "right_id": r["id"], "right_db": r["db"],
                         "detail": f"sql_ci_equal={same_sql}"})
        elif ms:
            r = sorted(ms, key=lambda x: x["id"])[0]
            stats["sql_match_only"] += 1
            s_only.append((le, r))
            rows.append({"relation": "cross_sql_match_only", "left_source": le["group"], "left_id": le["id"],
                         "left_db": le["db"], "right_source": r["group"], "right_id": r["id"], "right_db": r["db"],
                         "detail": ""})
        else:
            stats["no_match"] += 1
            stats[f"no_match_left_partition:{le.get('partition')}"] += 1
    right_dbs = {r["db"] for r in right}
    stats["left_records_on_right_dbs"] = sum(1 for le in left if le["db"] in right_dbs)
    matched_right = {r["id"] for _, r in q_matches} | {r["id"] for _, r in s_only}
    return {"left": len(left), "right": len(right), "stats": dict(sorted(stats.items())),
            "right_records_matched": len(matched_right), "_rows": rows,
            "_left_matched": {le["id"]: r["id"] for le, r in q_matches + s_only}}


def near_duplicates(items: Sequence[Mapping[str, Any]], threshold: float = 0.9) -> dict[str, Any]:
    """MinHash near-duplicate questions over distinct ``intent_norm`` texts (pure)."""
    texts = {it["id"]: it["qn"] for it in items}
    pairs, members = sc.near_duplicate_groups(texts, threshold=threshold)
    by_id = {it["id"]: it for it in items}
    rows, combos = [], Counter()
    both = 0
    for ta, tb, j in pairs:
        a = by_id[sorted(members[ta])[0]]
        b = by_id[sorted(members[tb])[0]]
        jsql = round(sc.shingle_jaccard(a["sk"], b["sk"]), 4)
        both += int(jsql >= threshold)
        ga = sorted({by_id[i]["group"] for i in members[ta]})
        gb = sorted({by_id[i]["group"] for i in members[tb]})
        for x in ga:
            for y in gb:
                key = " | ".join(sorted((x, y)))
                combos[key + (" (same db)" if a["db"] == b["db"] else " (cross db)")] += 1
        rows.append({"relation": "near_dup_question", "left_source": a["group"], "left_id": a["id"], "left_db": a["db"],
                     "right_source": b["group"], "right_id": b["id"], "right_db": b["db"],
                     "detail": f"jaccard_q={j};jaccard_sql={jsql}"})
    return {"threshold": threshold, "distinct_texts": len(members), "pairs": len(pairs),
            "pairs_sql_also_ge_threshold": both, "by_group_pair": sc.counter_dict(combos), "_rows": rows}


def bird_overlap(finch_bird: Sequence[Mapping[str, Any]], bird_rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    right = [{"id": f"bird_minidev:{r['question_id']}", "group": "BIRD-MiniDev", "db": r["db_id"], "qn": intent_norm(r["question"]),
              "sql": r["SQL"], "sn": sql_norm(r["SQL"]), "sk": sc.sql_key_ci(r["SQL"]), "partition": "mini_dev"} for r in bird_rows]
    res = cross_overlap(finch_bird, right)
    r_sql = {r["id"]: r["sql"] for r in right}
    l_sql = {x["id"]: x["sql"] for x in finch_bird}
    res["stats"]["matched_with_strftime_Y_to_y"] = sum(
        1 for le_id, r_id in res["_left_matched"].items() if "%Y" in r_sql[r_id] and "%y" in l_sql[le_id])
    res["stats"]["bird_rows_on_finch_dbs"] = sum(1 for r in right if r["db"] in {x["db"] for x in finch_bird})
    return res


# ---------------------------------------------------------------------------------- driver
def run(threshold: float = 0.9) -> dict[str, Any]:
    finch = load_slim(INTERIM / "finch" / "records.jsonl")
    spider = load_slim(INTERIM / "spider" / "records.jsonl")
    fman = read_json(sc.ROOT / "data" / "manifests" / "finch.json")
    sman = read_json(sc.ROOT / "data" / "manifests" / "spider.json")
    w_f, w_s = within_source(finch), within_source(spider)
    f_spider = [x for x in finch if x["group"] == "FINCH-Spider"]
    cross = cross_overlap(f_spider, spider)
    bird_res = {}
    from .bird import QUESTION_FILES, RAW as BIRD_RAW, load_questions

    f_bird = [x for x in finch if x["group"] == "FINCH-BIRD"]
    for p in QUESTION_FILES:
        if (BIRD_RAW / p).exists():
            bird_res[p] = bird_overlap(f_bird, load_questions(BIRD_RAW / p))
    near = near_duplicates(finch + spider, threshold=threshold)

    # funnel per group
    raw_by = {GROUP_LABEL[k]: v for k, v in fman["raw_counts"]["by_origin"].items()}
    raw_by["Spider"] = sman["raw_counts"]["total"]
    funnel: dict[str, dict[str, int]] = {}
    for g in ("FINCH-BookSQL", "FINCH-BULL", "FINCH-Spider", "FINCH-BIRD", "Spider"):
        w = w_s if g == "Spider" else w_f
        valid = w["by_group"].get(g, {}).get("valid", 0)
        dup = w["by_group"].get(g, {}).get("exact_duplicate", 0)
        funnel[g] = {"raw": raw_by.get(g, 0), "valid": valid, "dedup_exact": valid - dup}
    dup_s = w_s["_dup_of"]
    spider_on_finch_dbs = [x for x in spider if x["flag_db"] and x["id"] not in dup_s]
    funnel["Spider"]["after_cross_source"] = funnel["Spider"]["dedup_exact"] - len(spider_on_finch_dbs)
    for g in ("FINCH-BookSQL", "FINCH-BULL", "FINCH-Spider", "FINCH-BIRD"):
        funnel[g]["after_cross_source"] = funnel[g]["dedup_exact"]

    # per-database counts and reserved-evaluation proposal
    dup_f = w_f["_dup_of"]
    per_db = defaultdict(Counter)
    for x in finch:
        per_db[x["db"]]["valid"] += 1
        per_db[x["db"]]["dedup"] += int(x["id"] not in dup_f)
        per_db[x["db"]][f"partition:{x['partition']}"] += 1
    spider_dbs = {x["db"] for x in spider}
    from .finch import DOMAIN_MAP, RELEVANCE

    db_table = {db: {"group": next(x["group"] for x in finch if x["db"] == db), "domain": DOMAIN_MAP.get(db),
                     "finance_relevance": RELEVANCE.get(db), "in_spider_train_dev": db in spider_dbs, **dict(c)}
                for db, c in sorted(per_db.items())}
    reserved = [db for db, v in db_table.items() if v["group"] == "FINCH-BIRD" and db != "retails"]
    reserved_n = sum(db_table[d]["dedup"] for d in reserved)
    spider_test_dbs = [db for db, v in db_table.items() if v["group"] == "FINCH-Spider" and not v["in_spider_train_dev"]]

    rows = cross["_rows"] + near["_rows"]
    for p, res in bird_res.items():
        rows += [dict(r, detail=f"{r['detail']};file={p.split('/')[-1]}") for r in res["_rows"]]
    for src_items, w in ((finch, w_f), (spider, w_s)):
        grp = {it["id"]: it for it in src_items}
        for (db, _qn), ids in sorted(w["_conflicts"].items()):
            for x in ids[1:]:
                rows.append({"relation": "conflicting_sql", "left_source": grp[x]["group"], "left_id": x, "left_db": db,
                             "right_source": grp[ids[0]]["group"], "right_id": ids[0], "right_db": db,
                             "detail": "same db+question, different SQL"})
    rows.sort(key=lambda r: (r["relation"], r["left_id"], r["right_id"]))
    write_csv(REPORTS / "overlap.csv", rows, CSV_FIELDS)

    # per-record flags for 1E
    for name, items, w, extra in (("finch", finch, w_f, cross["_left_matched"]), ("spider", spider, w_s, {})):
        conf = {x for ids in w["_conflicts"].values() for x in ids}
        flags = []
        for it in sorted(items, key=lambda x: x["id"]):
            fl = []
            if it["id"] in w["_dup_of"]:
                fl.append(f"exact_duplicate_of:{w['_dup_of'][it['id']]}")
            if it["id"] in conf:
                fl.append("conflicting_sql_group")
            if it["id"] in extra:
                fl.append(f"spider_overlap:{extra[it['id']]}")
            if name == "spider" and it["flag_db"]:
                fl.append("on_finch_financial_db")
            if fl:
                flags.append({"task_id": it["id"], "flags": fl})
        write_jsonl(INTERIM / name / "overlap_flags.jsonl", flags)

    strip = lambda d: {k: v for k, v in d.items() if not k.startswith("_")}  # noqa: E731
    summary = {
        "threshold": threshold,
        "within_source": {"finch": strip(w_f), "spider": strip(w_s)},
        "cross_source": {"finch_spider_vs_spider": strip(cross),
                         "finch_bird_vs_bird_minidev": {p: strip(r) for p, r in bird_res.items()},
                         "spider_records_on_finch_dbs_after_dedup": len(spider_on_finch_dbs)},
        "near_duplicates": strip(near),
        "funnel": funnel,
        "per_database_finch": db_table,
        "recommendations": {
            "spider_general_corpus": "exclude the 22 databases FINCH treats as financial "
                                     f"({len(spider_on_finch_dbs)} Spider train/dev records) so the general and finance "
                                     "corpora are disjoint at database level; FINCH keeps its Spider-financial rows.",
            "finch_exact_duplicates": f"drop {w_f['exact_duplicates']:,} exact duplicates (keep lowest task_id); "
                                      f"exclude or adjudicate {w_f['conflict_groups']:,} conflicting-SQL groups "
                                      f"({w_f['conflict_records']:,} records) from training.",
            "reserved_finch_eval_databases": reserved,
            "reserved_finch_eval_size": reserved_n,
            "reserved_rationale": "BIRD-origin databases are absent from Spider train/dev and from BookSQL, cover banking "
                                  "and retail, and have realistic data volumes; holding them out whole gives an "
                                  "unseen-schema finance slice of ≈500 questions (retails excluded: database outside "
                                  "the download plan).",
            "secondary_unseen_schema_candidates": {"databases": spider_test_dbs,
                                                   "size": sum(db_table[d]["dedup"] for d in spider_test_dbs),
                                                   "note": "FINCH-Spider databases from Spider's test split (not in "
                                                           "Spider train/dev); safe to hold out for the general vs "
                                                           "finance comparison."},
            "advisory_targets": ADVISORY_TARGETS,
            "double_counting_note": "BookSQL is inside FINCH: the 'BookSQL 5,000' target must be drawn from FINCH's "
                                    "book_sql rows, and 'FINCH 8,000' can then only mean non-BookSQL FINCH rows "
                                    f"(available after dedup and reserving: {sum(funnel[g]['dedup_exact'] for g in ('FINCH-BULL', 'FINCH-Spider', 'FINCH-BIRD')) - reserved_n:,}).",
        },
        "environment": environment(),
    }
    write_json(REPORTS / "overlap_summary.json", summary)
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m fincode_synth.ingest.sql_overlap", description=__doc__.split("\n")[0])
    ap.add_argument("--threshold", type=float, default=0.9)
    args = ap.parse_args(argv)
    s = run(args.threshold)
    print(json.dumps({"funnel": s["funnel"], "cross": s["cross_source"]["finch_spider_vs_spider"]["stats"],
                      "near_pairs": s["near_duplicates"]["pairs"]}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
