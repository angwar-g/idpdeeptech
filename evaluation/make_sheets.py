#!/usr/bin/env python3
"""Build annotation workbooks for ONE pipeline output folder (read-only on pipeline files).

Two workbooks are written, so that annotators can first build their own gold
standard from the source text (no anchoring on model output) and only then
review the pipeline's predictions:

  <doc>_blind.xlsx   Pages (source text) + empty Gold_Actors / Gold_Interactions
  <doc>_review.xlsx  Actors_raw (1_), Interactions (3_ with kept/dropped flag from 4_),
                     Merges (clean_actors merges to check), Possible_splits
  <doc>_sample.json  seed, sampled pages, input file hashes (reproducibility)

Usage (from the repo root):
  python3 evaluation/make_sheets.py --doc-dir pipeline/pdf_outputs/Austria24 \
      --pdf pipeline/pdf_input/Austria24.pdf --out evaluation/sheets --pages-n 6 --seed 13
  python3 evaluation/make_sheets.py ... --pages 5,7,15      # explicit pages instead of sampling

Matching between pipeline stages is approximate (normalised names), see norm().
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
from difflib import SequenceMatcher
from pathlib import Path

import fitz  # PyMuPDF, same library the pipeline uses
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

CATEGORIES = [
    "universities", "research institutes", "vocational training institutions",
    "small and medium-sized enterprises", "large enterprises", "corporate labs",
    "national government institutions", "sub-national government institutions",
    "supranational government institutions", "media and cultural institutions",
    "user communities", "non-governmental and non-profit organizations",
    "joint research centers", "business support institutions",
    "financial support institutions", "entrepreneurial scientist",
    "innovation organizer", "individual", "country", "other", "unknown",
]
RELATION_LABELS = [
    "technology_transfer", "collaborative_leadership", "substitution",
    "networking", "collaboration_conflict_moderation", "no_explicit_relation",
]
ACTOR_ERRORS = [
    "not_an_actor", "wrong_boundary", "wrong_category",
    "duplicate_not_merged", "wrongly_merged", "wrongly_dropped", "other",
]
EDGE_ERRORS = [
    "no_such_relation", "wrong_direction", "wrong_actor", "wrong_label",
    "wrongly_dropped", "wrongly_kept", "other",
]

HEADER_FILL = PatternFill("solid", fgColor="DDE6F3")
PRED_FILL = PatternFill("solid", fgColor="F2F2F2")
ANNO_FILL = PatternFill("solid", fgColor="FFF4CC")
WRAP = Alignment(wrap_text=True, vertical="top")


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def load_records(path: Path) -> tuple[list[dict], int]:
    """Return (dict records, number of non-dict items skipped)."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    out, skipped = [], 0
    for item in raw:
        if isinstance(item, dict):
            out.append(item)
        else:
            skipped += 1
    return out, skipped


def norm(value: str) -> str:
    """Loose normalisation used ONLY to link records between stages."""
    text = (value or "").lower()
    text = re.sub(r"\([^)]*\)", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def name_keys(value: str) -> set[str]:
    """Keys for a name: with and without the parenthetical part."""
    stripped = norm(value)
    inner = re.findall(r"\(([^)]*)\)", value or "")
    keys = {stripped, norm(re.sub(r"[()]", " ", value or ""))}
    keys.update(norm(i) for i in inner)
    return {k for k in keys if k}


def sentence_key(value: str) -> str:
    return norm(value)[:80]


def extract_pages(pdf_path: Path) -> dict[int, str]:
    doc = fitz.open(pdf_path)
    return {i: page.get_text("text") for i, page in enumerate(doc, start=1)}  # type: ignore


def pick_pages(pages: dict[int, str], edge_pages: set[int], n: int, seed: int) -> list[int]:
    """Half of the sample from pages with >= 1 extracted interaction, the rest
    from other pages with text (so missed relations / actors can show up)."""
    usable = [p for p, t in pages.items() if len(t.strip()) > 300]
    rng = random.Random(seed)
    with_edges = sorted(p for p in usable if p in edge_pages)
    without = sorted(p for p in usable if p not in edge_pages)
    k1 = min(len(with_edges), (n + 1) // 2)
    k2 = min(len(without), n - k1)
    chosen = rng.sample(with_edges, k1) + rng.sample(without, k2)
    # if one group was too small, fill up from the remaining usable pages
    rest = [p for p in usable if p not in chosen]
    if len(chosen) < n and rest:
        chosen += rng.sample(rest, min(n - len(chosen), len(rest)))
    return sorted(chosen)


def style_sheet(ws, widths: dict[str, int], header_row: int = 1, anno_from: int | None = None) -> None:
    for col, w in widths.items():
        ws.column_dimensions[col].width = w
    for cell in ws[header_row]:
        cell.font = Font(bold=True)
        cell.fill = HEADER_FILL
        cell.alignment = WRAP
    if anno_from:
        for cell in ws[header_row][anno_from - 1:]:
            cell.fill = ANNO_FILL
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)


def add_list_validation(ws, col_letter: str, source_range: str, first: int, last: int) -> None:
    dv = DataValidation(type="list", formula1=f"={source_range}", allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"{col_letter}{first}:{col_letter}{last}")


def add_lists_sheet(wb: Workbook) -> dict[str, str]:
    ws = wb.create_sheet("Lists")
    lists = {
        "YN": ["Y", "N"],
        "YNNA": ["Y", "N", "NA"],
        "CATEGORY": CATEGORIES,
        "LABEL": RELATION_LABELS,
        "ACTOR_ERROR": ACTOR_ERRORS,
        "EDGE_ERROR": EDGE_ERRORS,
    }
    ranges = {}
    for col, (name, values) in enumerate(lists.items(), start=1):
        ws.cell(row=1, column=col, value=name).font = Font(bold=True)
        for r, v in enumerate(values, start=2):
            ws.cell(row=r, column=col, value=v)
        letter = ws.cell(row=1, column=col).column_letter
        ranges[name] = f"Lists!${letter}$2:${letter}${len(values) + 1}"
        ws.column_dimensions[letter].width = 38
    return ranges


def readme_sheet(wb: Workbook, lines: list[str]) -> None:
    ws = wb.active
    ws.title = "README"
    ws.column_dimensions["A"].width = 120
    for i, line in enumerate(lines, start=1):
        c = ws.cell(row=i, column=1, value=line)
        c.alignment = WRAP
        if i == 1:
            c.font = Font(bold=True, size=13)


def write_rows(ws, header: list[str], rows: list[list], pred_cols: int, widths: dict[str, int]) -> None:
    ws.append(header)
    for row in rows:
        ws.append(row)
    style_sheet(ws, widths, anno_from=pred_cols + 1)
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = WRAP
        for cell in row[:pred_cols]:
            cell.fill = PRED_FILL


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--doc-dir", required=True, type=Path, help="pipeline/pdf_outputs/<doc>")
    ap.add_argument("--pdf", required=True, type=Path, help="the source PDF of that document")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--pages-n", type=int, default=6, help="number of pages to sample")
    ap.add_argument("--pages", type=str, default="", help="explicit comma-separated pages (overrides sampling)")
    ap.add_argument("--seed", type=int, default=13)
    ap.add_argument("--commit", type=str, default="", help="git commit of the pipeline outputs (recorded only)")
    args = ap.parse_args()

    doc_dir: Path = args.doc_dir
    doc_name = doc_dir.name
    inputs = {n: doc_dir / n for n in
              ["1_actor_results.json", "2_actor_nodes.json", "3_interaction_results.json", "4_edges.json"]}
    for p in list(inputs.values()) + [args.pdf]:
        if not p.exists():
            raise SystemExit(f"missing input: {p}")

    raw_actors, skipped_1 = load_records(inputs["1_actor_results.json"])
    nodes, _ = load_records(inputs["2_actor_nodes.json"])
    raw_edges, _ = load_records(inputs["3_interaction_results.json"])
    kept_edges, _ = load_records(inputs["4_edges.json"])
    pages = extract_pages(args.pdf)

    edge_pages = {e.get("page") for e in raw_edges if isinstance(e.get("page"), int)}
    if args.pages.strip():
        sample = sorted({int(x) for x in args.pages.split(",") if x.strip()})
        bad = [p for p in sample if p not in pages]
        if bad:
            raise SystemExit(f"pages not in PDF: {bad}")
    else:
        sample = pick_pages(pages, edge_pages, args.pages_n, args.seed)
    sample_set = set(sample)

    # --- link stages -------------------------------------------------------
    key_to_node: dict[str, str] = {}
    for node in nodes:
        for name in [node.get("entity", ""), node.get("canonical_actor_key", ""), *(node.get("aliases") or [])]:
            for k in name_keys(str(name)):
                key_to_node.setdefault(k, node.get("entity", ""))
    kept_by_key = {
        (norm(e.get("source_actor", "")), norm(e.get("target_actor", "")), sentence_key(e.get("occurrence_sentence", ""))): e
        for e in kept_edges
    }

    # --- review rows -------------------------------------------------------
    actor_rows = []
    for i, a in enumerate((a for a in raw_actors if a.get("page") in sample_set), start=1):
        entity = str(a.get("entity", ""))
        node_name = next((key_to_node[k] for k in name_keys(entity) if k in key_to_node), "")
        actor_rows.append([
            f"A{i:03d}", a.get("page"), entity, a.get("status"), a.get("category"), a.get("confidence"),
            a.get("occurrence_sentence"), "Y" if node_name else "N", node_name,
        ])

    edge_rows = []
    for i, e in enumerate((e for e in raw_edges if e.get("page") in sample_set), start=1):
        kept = kept_by_key.get((norm(e.get("source_actor", "")), norm(e.get("target_actor", "")),
                                sentence_key(e.get("occurrence_sentence", ""))))
        edge_rows.append([
            f"E{i:03d}", e.get("page"), e.get("source_actor"), e.get("target_actor"),
            e.get("interaction_phrase"), e.get("occurrence_sentence"),
            "Y" if kept else "N", kept.get("relation_label") if kept else "", kept.get("relation_label_confidence") if kept else "",
        ])

    merge_rows = []
    for node in nodes:
        raw_names = {str(m.get("entity", "")) for m in (node.get("mentions") or []) if isinstance(m, dict)}
        distinct = {norm(n): n for n in raw_names if norm(n)}
        if len(distinct) > 1:
            merge_rows.append([node.get("entity"), node.get("category"), " | ".join(sorted(raw_names)), str(node.get("pages"))])

    split_rows = []
    names = [(n.get("entity", ""), norm(n.get("entity", ""))) for n in nodes]
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = names[i][1], names[j][1]
            if a and b:
                ratio = SequenceMatcher(None, a, b).ratio()
                if ratio >= 0.8:
                    split_rows.append((ratio, [names[i][0], names[j][0], round(ratio, 2)]))
    split_rows = [r for _, r in sorted(split_rows, key=lambda x: -x[0])[:60]]

    args.out.mkdir(parents=True, exist_ok=True)

    # --- workbook 1: blind -------------------------------------------------
    wb1 = Workbook()
    readme_sheet(wb1, [
        f"Blind annotation - {doc_name}",
        "Step 1 of 2. Do this BEFORE opening the *_review.xlsx file, so the pipeline output does not influence you.",
        "For every page listed in 'Pages', read the text and list ALL actors and ALL interactions you find in 'Gold_Actors' and 'Gold_Interactions'.",
        "Use the annotation guideline agreed with the supervisor (actor boundaries, category list, relation label definitions). Open questions go into the comment column.",
        "An actor = a specifically named institution, company, government body or person (not 'companies', not a programme or technology).",
        "An interaction = an explicit relation between two named actors stated in the text (not just two actors mentioned on the same page). Give the direction source -> target.",
        "Copy the interaction phrase and the full sentence from the text. Pick category / label from the dropdowns; if unsure, leave blank and comment.",
        "Pages are from a fixed random sample (see *_sample.json). Each annotator fills the file separately; do not discuss before both are done.",
    ])
    ws = wb1.create_sheet("Pages")
    ws.append(["doc", "page", "text", "annotator_comment"])
    for p in sample:
        ws.append([doc_name, p, pages[p].strip()[:32000], ""])
    style_sheet(ws, {"A": 14, "B": 7, "C": 110, "D": 30})
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = WRAP
    ranges1 = add_lists_sheet(wb1)
    ga = wb1.create_sheet("Gold_Actors")
    ga.append(["doc", "page", "entity", "category_gold", "sentence", "comment", "annotator"])
    style_sheet(ga, {"A": 14, "B": 7, "C": 42, "D": 40, "E": 80, "F": 30, "G": 14})
    add_list_validation(ga, "D", ranges1["CATEGORY"], 2, 600)
    gi = wb1.create_sheet("Gold_Interactions")
    gi.append(["doc", "page", "source_actor", "target_actor", "interaction_phrase", "sentence", "label_gold", "comment", "annotator"])
    style_sheet(gi, {"A": 14, "B": 7, "C": 36, "D": 36, "E": 30, "F": 80, "G": 30, "H": 30, "I": 14})
    add_list_validation(gi, "G", ranges1["LABEL"], 2, 600)
    f1 = args.out / f"{doc_name}_blind.xlsx"
    wb1.save(f1)

    # --- workbook 2: review ------------------------------------------------
    wb2 = Workbook()
    readme_sheet(wb2, [
        f"Prediction review - {doc_name}",
        "Step 2 of 2. Do this AFTER finishing the blind file. Grey columns = pipeline output (do not edit). Yellow columns = your judgement.",
        "Actors_raw: one row per actor record from step 1 (LLM). is_actor: is it a specifically named actor? category_ok: is the predicted category right? If not, pick category_gold.",
        "   kept_in_2 / merged_into show what the cleaning step (clean_actors.py) did with it (approximate name matching).",
        "Interactions: one row per interaction from step 3 (LLM). kept_in_4 = survived clean_interactions.py; relation_label_pred only exists for kept rows.",
        "   valid: does the sentence really state this relation between these two actors? direction_ok: is source -> target the right direction (NA if symmetric)? label_gold: your label.",
        "   For rows with kept_in_4 = N, judge them too: error_type = wrongly_dropped when the relation was valid but was removed by cleaning.",
        "Merges: nodes in 2_actor_nodes.json that combine several raw names. merge_correct: are all those names really the same organisation?",
        "Possible_splits: pairs of nodes with similar names. same_org: are they actually the same organisation (a missed merge)?",
        "Interactions or actors that the pipeline missed are measured from the blind file, not here.",
    ])
    r2 = add_lists_sheet(wb2)

    wa = wb2.create_sheet("Actors_raw")
    header_a = ["id", "page", "entity", "status_pred", "category_pred", "confidence", "sentence", "kept_in_2", "merged_into",
                "is_actor", "category_ok", "category_gold", "error_type", "comment", "annotator"]
    write_rows(wa, header_a, actor_rows, 9, {"A": 7, "B": 6, "C": 40, "D": 12, "E": 30, "F": 10, "G": 70, "H": 9, "I": 36,
                                              "J": 9, "K": 11, "L": 34, "M": 22, "N": 30, "O": 12})
    last = max(len(actor_rows) + 1, 2)
    add_list_validation(wa, "J", r2["YN"], 2, last)
    add_list_validation(wa, "K", r2["YNNA"], 2, last)
    add_list_validation(wa, "L", r2["CATEGORY"], 2, last)
    add_list_validation(wa, "M", r2["ACTOR_ERROR"], 2, last)

    wi = wb2.create_sheet("Interactions")
    header_i = ["id", "page", "source_actor", "target_actor", "phrase", "sentence", "kept_in_4", "relation_label_pred", "label_conf_pred",
                "valid", "direction_ok", "label_gold", "error_type", "comment", "annotator"]
    write_rows(wi, header_i, edge_rows, 9, {"A": 7, "B": 6, "C": 32, "D": 32, "E": 28, "F": 80, "G": 9, "H": 28, "I": 10,
                                             "J": 8, "K": 11, "L": 30, "M": 20, "N": 30, "O": 12})
    last = max(len(edge_rows) + 1, 2)
    add_list_validation(wi, "J", r2["YN"], 2, last)
    add_list_validation(wi, "K", r2["YNNA"], 2, last)
    add_list_validation(wi, "L", r2["LABEL"], 2, last)
    add_list_validation(wi, "M", r2["EDGE_ERROR"], 2, last)

    wm = wb2.create_sheet("Merges")
    write_rows(wm, ["node_entity", "category", "raw_names_merged", "pages", "merge_correct", "comment", "annotator"],
               [r + ["", "", ""] for r in merge_rows], 4,
               {"A": 42, "B": 30, "C": 90, "D": 14, "E": 13, "F": 30, "G": 12})
    add_list_validation(wm, "E", r2["YN"], 2, max(len(merge_rows) + 1, 2))

    wsx = wb2.create_sheet("Possible_splits")
    write_rows(wsx, ["node_a", "node_b", "name_similarity", "same_org", "comment", "annotator"],
               [r + ["", "", ""] for r in split_rows], 3,
               {"A": 48, "B": 48, "C": 14, "D": 10, "E": 30, "F": 12})
    add_list_validation(wsx, "D", r2["YN"], 2, max(len(split_rows) + 1, 2))
    f2 = args.out / f"{doc_name}_review.xlsx"
    wb2.save(f2)

    manifest = {
        "doc": doc_name, "seed": args.seed, "pages": sample, "sampling": "half pages with >=1 step-3 interaction, rest other pages with text; pages with <=300 chars excluded"
        if not args.pages.strip() else "explicit pages",
        "pipeline_commit": args.commit,
        "inputs": {n: {"sha256_16": sha256(p)} for n, p in inputs.items()} | {args.pdf.name: {"sha256_16": sha256(args.pdf)}},
        "counts": {"actors_raw": len(actor_rows), "interactions": len(edge_rows), "kept_in_4": sum(1 for r in edge_rows if r[6] == "Y"),
                   "merges": len(merge_rows), "possible_splits": len(split_rows), "non_dict_items_in_1": skipped_1},
        "note": "name matching between stages uses norm(); it is approximate",
    }
    (args.out / f"{doc_name}_sample.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {f1.name}, {f2.name}, {doc_name}_sample.json -> pages {sample}")
    print(json.dumps(manifest["counts"]))


if __name__ == "__main__":
    main()
