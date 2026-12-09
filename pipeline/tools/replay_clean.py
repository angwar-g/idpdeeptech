#!/usr/bin/env python3
"""Replay the deterministic cleaning stages on existing outputs (no LLM calls).

For every selected source folder it copies the raw LLM results
(1_actor_results.json, 3_interaction_results.json) into a scratch directory and
re-runs, in-process:

    clean_actors  ->  [reuse 3_interaction_results.json]  ->  clean_interactions  ->  helix

once with the code as committed at a git revision (default HEAD, "old") and
once with the code in the working tree ("new"). It then compares node/edge
counts with the committed 2_actor_nodes.json / 4_edges.json / 5_*.json files.
Nothing under pipeline/*_outputs is written.

LIMITATION: 3_interaction_results.json was extracted by the LLM against the
actor list that survived the OLD clean_actors filter. Actors that the new
composite-name rule keeps were never offered to the interaction prompt, so
this replay understates the edge gain from that fix (it only shows up as
extra nodes here). A real rerun of the interaction step is needed to measure it.

Usage (from pipeline/):
    ../.venv/bin/python tools/replay_clean.py --out /path/to/scratch/replay
    ../.venv/bin/python tools/replay_clean.py --out DIR --news 100 --sites 20 --seed 7
    ../.venv/bin/python tools/replay_clean.py --out DIR --only-pdf UK24 France23 --news 0 --sites 0

Outputs in --out:
    old/<corpus>/<doc>/...    replay with the --rev code
    new/<corpus>/<doc>/...    replay with the working-tree code
    replay_rows.json          per-document counts (committed / old / new)
    replay_report.txt         totals + per-document table
    edges_old.jsonl, edges_new.jsonl   all replayed 5_edges (for diffing / sampling)
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import random
import shutil
import subprocess
import sys
from pathlib import Path

PIPELINE = Path(__file__).resolve().parent.parent
STAGE_MODULES = ("clean_actors", "clean_interactions", "helix")
WEAK_PDFS = [
    "TexasBill25", "France23", "UK24", "UAE25", "Luxembourg25", "Bavaria",
    "Germany25", "GlobalQuantumStrategies26", "NATO23", "Russia19",
    "Luis_Korea23", "Taiwan25", "SaudiArabia19",
]


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    assert spec and spec.loader
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def export_revision(rev: str, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for name in STAGE_MODULES:
        src = subprocess.run(
            ["git", "show", f"{rev}:pipeline/{name}.py"],
            cwd=PIPELINE, check=True, capture_output=True, text=True,
        ).stdout
        (dest / f"{name}.py").write_text(src, encoding="utf-8")
    return dest


def load_stage_set(tag: str, code_dir: Path) -> dict:
    return {name: load_module(f"replay_{tag}_{name}", code_dir / f"{name}.py") for name in STAGE_MODULES}


def count(path: Path) -> int | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return len(data) if isinstance(data, list) else None
    except Exception:
        return None


def run_stages(mods: dict, work: Path) -> None:
    """Run clean_actors -> clean_interactions -> helix inside `work`."""
    cwd = os.getcwd()
    argv = sys.argv
    sink = io.StringIO()
    try:
        os.chdir(work)
        with contextlib.redirect_stdout(sink):
            mods["clean_actors"].main()
            mods["clean_interactions"].main()
            sys.argv = [
                "helix.py", "--actors", "2_actor_nodes.json", "--interactions", "4_edges.json",
                "--out-actors", "5_nodes.json", "--out-interactions", "5_edges.json",
            ]
            mods["helix"].main()
    finally:
        sys.argv = argv
        os.chdir(cwd)


def select_docs(args) -> list[tuple[str, Path]]:
    rng = random.Random(args.seed)
    docs: list[tuple[str, Path]] = []

    def complete(d: Path) -> bool:
        return (d / "1_actor_results.json").exists() and (d / "5_edges.json").exists()

    pdf = sorted(d for d in (PIPELINE / "pdf_outputs").iterdir() if d.is_dir() and complete(d))
    if args.only_pdf:
        pdf = [d for d in pdf if d.name in set(args.only_pdf)]
    docs += [("pdf", d) for d in pdf]
    for corpus, n in (("news", args.news), ("site", args.sites)):
        root = PIPELINE / f"{corpus}_outputs"
        pool = sorted(d for d in root.iterdir() if d.is_dir() and complete(d))
        if n and n < len(pool):
            pool = sorted(rng.sample(pool, n))
        elif not n:
            pool = []
        docs += [(corpus, d) for d in pool]
    return docs


def edge_rows(path: Path, corpus: str, doc: str) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for e in json.loads(path.read_text(encoding="utf-8")):
        out.append({
            "corpus": corpus, "doc": doc,
            "source_actor": e.get("source_actor"), "target_actor": e.get("target_actor"),
            "interaction_phrase": e.get("interaction_phrase"),
            "relation_label": e.get("relation_label"),
            "occurrence_sentence": e.get("occurrence_sentence"),
            "page": e.get("page"), "source_document": e.get("source_document"),
        })
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, help="Scratch directory for the replay (created).")
    ap.add_argument("--rev", default="HEAD", help="Git revision for the 'old' code (default HEAD).")
    ap.add_argument("--news", type=int, default=100, help="Random news docs to include (0 = none, default 100).")
    ap.add_argument("--sites", type=int, default=20, help="Random site docs to include (0 = none, default 20).")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--only-pdf", nargs="*", default=None, help="Restrict PDFs to these stems.")
    args = ap.parse_args()

    out = Path(args.out).resolve()
    if PIPELINE in out.parents and out.parts[len(PIPELINE.parts)].endswith("_outputs"):
        sys.exit("Refusing to write inside pipeline/*_outputs.")
    out.mkdir(parents=True, exist_ok=True)

    old_mods = load_stage_set("old", export_revision(args.rev, out / "_code_old"))
    new_mods = load_stage_set("new", PIPELINE)

    docs = select_docs(args)
    rows = []
    edges = {"old": [], "new": []}
    for i, (corpus, src) in enumerate(docs, 1):
        row = {
            "corpus": corpus, "doc": src.name,
            "committed_nodes": count(src / "2_actor_nodes.json"),
            "committed_edges": count(src / "4_edges.json"),
            "committed_5_nodes": count(src / "5_nodes.json"),
            "committed_5_edges": count(src / "5_edges.json"),
            "raw_interactions": count(src / "3_interaction_results.json") or 0,
        }
        for tag, mods in (("old", old_mods), ("new", new_mods)):
            work = out / tag / corpus / src.name
            if work.exists():
                shutil.rmtree(work)
            work.mkdir(parents=True)
            for name in ("1_actor_results.json", "3_interaction_results.json"):
                if (src / name).exists():
                    shutil.copy2(src / name, work / name)
            run_stages(mods, work)
            row[f"{tag}_nodes"] = count(work / "5_nodes.json")
            row[f"{tag}_edges"] = count(work / "5_edges.json")
            edges[tag] += edge_rows(work / "5_edges.json", corpus, src.name)
        rows.append(row)
        if i % 50 == 0:
            print(f"  replayed {i}/{len(docs)}", file=sys.stderr)

    (out / "replay_rows.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    for tag in ("old", "new"):
        with (out / f"edges_{tag}.jsonl").open("w", encoding="utf-8") as f:
            for e in edges[tag]:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")

    lines = []

    def total(corpus, key):
        return sum((r.get(key) or 0) for r in rows if corpus in ("all", r["corpus"]))

    lines.append("Totals (5_nodes / 5_edges):")
    lines.append(f"{'corpus':8} {'docs':>5} {'nodes committed':>15} {'old replay':>10} {'new replay':>10}"
                 f" {'edges committed':>15} {'old replay':>10} {'new replay':>10}")
    for corpus in ("pdf", "news", "site", "all"):
        n = sum(1 for r in rows if corpus in ("all", r["corpus"]))
        if not n:
            continue
        lines.append(
            f"{corpus:8} {n:>5} {total(corpus, 'committed_5_nodes'):>15} {total(corpus, 'old_nodes'):>10}"
            f" {total(corpus, 'new_nodes'):>10} {total(corpus, 'committed_5_edges'):>15}"
            f" {total(corpus, 'old_edges'):>10} {total(corpus, 'new_edges'):>10}"
        )
    mismatch = [r["doc"] for r in rows
                if (r["old_nodes"], r["old_edges"]) != (r["committed_5_nodes"], r["committed_5_edges"])]
    lines.append(f"\nOld-code replay differs from committed 5_* counts in {len(mismatch)} doc(s)"
                 + (f": {mismatch[:20]}" if mismatch else " (replay reproduces the committed outputs)."))

    lines.append("\nWeak PDFs:")
    lines.append(f"{'doc':28} {'raw rel':>7} {'nodes old->new':>15} {'edges old->new':>15}")
    for r in rows:
        if r["corpus"] == "pdf" and r["doc"] in WEAK_PDFS:
            lines.append(f"{r['doc']:28} {r['raw_interactions']:>7} {r['old_nodes']:>7}->{r['new_nodes']:<7}"
                         f" {r['old_edges']:>7}->{r['new_edges']:<7}")
    lines.append("\nAll documents:")
    lines.append(f"{'corpus':6} {'doc':60} {'raw rel':>7} {'nodes old->new':>15} {'edges old->new':>15}")
    for r in rows:
        lines.append(f"{r['corpus']:6} {r['doc'][:60]:60} {r['raw_interactions']:>7} {r['old_nodes']:>7}->{r['new_nodes']:<7}"
                     f" {r['old_edges']:>7}->{r['new_edges']:<7}")
    report = "\n".join(lines)
    (out / "replay_report.txt").write_text(report + "\n", encoding="utf-8")
    print("\n".join(lines[: lines.index("\nAll documents:")]))
    print(f"\nFull report: {out / 'replay_report.txt'}")


if __name__ == "__main__":
    main()
