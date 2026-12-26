#!/usr/bin/env python3
"""Replay the deterministic cleaning stages on existing outputs (no LLM calls).

For every selected source folder it copies the raw LLM results
(1_actor_results.json, 3_interaction_results.json) into a scratch directory and
re-runs, in-process:

    clean_actors  ->  [reuse 3_interaction_results.json]  ->  clean_interactions  ->  helix

once with the code as committed at a git revision (default HEAD, "old") and
once with the code in the working tree ("new"). It then compares node/edge
counts with the committed 2_actor_nodes.json / 4_edges.json / 5_*.json files.
Nothing under pipeline/*_outputs is written (except with --apply, below).

LIMITATION: 3_interaction_results.json was extracted by the LLM against the
actor list that survived the OLD clean_actors filter. Actors that the new
composite-name rule keeps were never offered to the interaction prompt, so
this replay understates the edge gain from that fix (it only shows up as
extra nodes here). A real rerun of the interaction step is needed to measure it.

Usage (from pipeline/):
    ../.venv/bin/python tools/replay_clean.py --out /path/to/scratch/replay
    ../.venv/bin/python tools/replay_clean.py --out DIR --news 100 --sites 20 --seed 7
    ../.venv/bin/python tools/replay_clean.py --out DIR --only-pdf UK24 France23 --news 0 --sites 0
    ../.venv/bin/python tools/replay_clean.py --apply            # rewrite ALL outputs in place

--apply is the one mode that writes into pipeline/*_outputs: for every
document folder that has 1_actor_results.json and 5_edges.json it re-runs the
working-tree clean_actors -> clean_interactions -> helix (no LLM call) and
replaces 2_actor_nodes.json, 4_edges.json, 5_nodes.json and 5_edges.json
(1_ and 3_ are never touched; network.html is not regenerated). It takes all
PDFs, news articles and sites unless --only-pdf / --news N / --sites N narrow
it. Run merge_all.py afterwards. Do not run it while a pipeline run is
writing into the same output folders.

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
if str(PIPELINE) not in sys.path:  # the stages import edge_verdicts.py
    sys.path.insert(0, str(PIPELINE))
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


def select_docs(args, outputs_root: Path = PIPELINE) -> list[tuple[str, Path]]:
    rng = random.Random(args.seed)
    docs: list[tuple[str, Path]] = []

    def complete(d: Path) -> bool:
        return (d / "1_actor_results.json").exists() and (d / "5_edges.json").exists()

    pdf = sorted(d for d in (outputs_root / "pdf_outputs").iterdir() if d.is_dir() and complete(d))
    if args.only_pdf:
        pdf = [d for d in pdf if d.name in set(args.only_pdf)]
    docs += [("pdf", d) for d in pdf]
    for corpus, n in (("news", args.news), ("site", args.sites)):
        root = outputs_root / f"{corpus}_outputs"
        pool = sorted(d for d in root.iterdir() if d.is_dir() and complete(d))
        if n and n < len(pool):
            pool = sorted(rng.sample(pool, n))
        elif not n:
            pool = []
        docs += [(corpus, d) for d in pool]
    return docs


# Inputs of the replay; 4_verdicts.json is optional (edge check results).
RAW_FILES = ("1_actor_results.json", "3_interaction_results.json", "4_verdicts.json")
APPLIED_FILES = ("2_actor_nodes.json", "4_edges.json", "5_nodes.json", "5_edges.json")


_APPLY_MODS: dict | None = None


def _apply_one(task: tuple[Path, Path, str]) -> dict:
    """Re-clean one document folder in place; returns its counts."""
    global _APPLY_MODS
    if _APPLY_MODS is None:
        _APPLY_MODS = load_stage_set("apply", PIPELINE)
    src, work, stamp = task
    work.mkdir()
    for name in RAW_FILES:
        if (src / name).exists():
            shutil.copy2(src / name, work / name)
    run_stages(_APPLY_MODS, work)
    row = {"docs": 1, "nodes_before": count(src / "5_nodes.json") or 0,
           "edges_before": count(src / "5_edges.json") or 0}
    for name in APPLIED_FILES:
        partial = src / f".{name}.replay_tmp"
        shutil.copyfile(work / name, partial)
        os.replace(partial, src / name)  # same folder: atomic
    row["nodes_after"] = count(src / "5_nodes.json") or 0
    row["edges_after"] = count(src / "5_edges.json") or 0
    log = src / "run.log"
    if log.exists():
        with log.open("a", encoding="utf-8") as f:
            f.write(f"\n{stamp} tools/replay_clean.py --apply: re-ran clean_actors, "
                    f"clean_interactions and helix on the existing LLM results (no LLM call); "
                    f"network.html not regenerated.\n")
    shutil.rmtree(work)
    return row


def _collect(rows, totals: dict, n: int) -> None:
    for i, row in enumerate(rows, 1):
        for key, value in row.items():
            totals[key] += value
        if i % 500 == 0:
            print(f"  applied {i}/{n}", file=sys.stderr)


def apply_in_place(args, outputs_root: Path = PIPELINE) -> None:
    """Re-run the working-tree cleaning stages and write the results back into
    the document folders (see --apply in the module docstring)."""
    import datetime
    import tempfile
    from concurrent.futures import ProcessPoolExecutor

    docs = select_docs(args, outputs_root)
    stamp = datetime.datetime.now().isoformat(timespec="seconds")
    totals = {"docs": 0, "nodes_before": 0, "nodes_after": 0, "edges_before": 0, "edges_after": 0}
    # One document per task: folders are independent, and each worker process
    # has its own working directory and its own copy of the stage modules.
    with tempfile.TemporaryDirectory(prefix="replay_apply_") as tmp:
        tasks = [(src, Path(tmp) / f"{i:05d}", stamp) for i, (_corpus, src) in enumerate(docs)]
        jobs = max(1, min(getattr(args, "jobs", None) or 1, len(tasks) or 1))
        if jobs == 1:
            results = map(_apply_one, tasks)
            _collect(results, totals, len(tasks))
        else:
            with ProcessPoolExecutor(max_workers=jobs) as pool:
                _collect(pool.map(_apply_one, tasks, chunksize=8), totals, len(tasks))
    print(f"Applied to {totals['docs']} document folder(s): "
          f"5_nodes {totals['nodes_before']} -> {totals['nodes_after']}, "
          f"5_edges {totals['edges_before']} -> {totals['edges_after']}.")
    print("Now run: python merge_all.py")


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
    ap.add_argument("--out", help="Scratch directory for the replay (created). Required unless --apply.")
    ap.add_argument("--apply", action="store_true",
                    help="Rewrite 2_/4_/5_ files of every selected document folder in place "
                         "with the working-tree code (all documents unless narrowed).")
    ap.add_argument("--rev", default="HEAD", help="Git revision for the 'old' code (default HEAD).")
    ap.add_argument("--news", type=int, default=None,
                    help="Random news docs to include (0 = none; default 100, with --apply all).")
    ap.add_argument("--sites", type=int, default=None,
                    help="Random site docs to include (0 = none; default 20, with --apply all).")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 2),
                    help="Parallel processes for --apply (default: CPU count minus 2).")
    ap.add_argument("--only-pdf", nargs="*", default=None, help="Restrict PDFs to these stems.")
    args = ap.parse_args()

    if args.apply:
        if args.out:
            sys.exit("--apply writes into the output folders; do not combine it with --out.")
        everything = 10**9
        args.news = everything if args.news is None else args.news
        args.sites = everything if args.sites is None else args.sites
        apply_in_place(args)
        return
    if not args.out:
        sys.exit("--out is required (or use --apply).")
    args.news = 100 if args.news is None else args.news
    args.sites = 20 if args.sites is None else args.sites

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
            for name in RAW_FILES:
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
