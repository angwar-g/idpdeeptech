#!/usr/bin/env python3
"""Measure what boilerplate.strip_crawl_pages() saves and verify it is safe.

No LLM calls. For every existing crawl under news_outputs/ and site_outputs/
that has a 5_edges.json it:
  * counts actor-stage chunks (feed_site.paragraph_chunks, 1500 chars,
    overlap 1) before vs after stripping -- one chunk = one actor LLM call;
  * approximates interaction-stage calls: chunks in which >= 2 actors of the
    existing 2_actor_nodes.json are present (interactions_site rule);
  * checks that every occurrence_sentence of 5_edges.json (and, secondarily,
    every actor mention sentence of 2_actor_nodes.json) that can be found in
    the original markdown is still found in the stripped markdown.

The chunking / actor-matching helpers are taken from the git HEAD versions of
feed_site.py / interactions_site.py (parsed with ast, so llm_client is never
imported), so the measurement does not depend on work-in-progress edits.

Usage (from pipeline/):
    ../.venv/bin/python tools/measure_boilerplate.py --out DIR [--sample-seed 7]
"""

from __future__ import annotations

import argparse
import ast
import json
import random
import re
import statistics
import subprocess
import sys
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))

import boilerplate as B  # noqa: E402


def _load_head_functions(relpath: str, names: set[str]) -> dict:
    src = subprocess.run(
        ["git", "show", f"HEAD:pipeline/{relpath}"], cwd=PIPELINE,
        capture_output=True, text=True, check=True,
    ).stdout
    tree = ast.parse(src)
    body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    ns: dict = {"re": re}
    exec(compile(ast.Module(body=body, type_ignores=[]), relpath, "exec"), ns)
    return ns


_FS = _load_head_functions("feed_site.py", {"split_oversized_paragraph", "paragraph_chunks"})
_IS = _load_head_functions(
    "interactions_site.py",
    {"normalize_name", "actor_is_valid", "build_actor_maps_all", "build_short_aliases", "get_present_actors"},
)
_IS["VALID_STATUSES"] = {"entity", "actor"}
_IS["INVALID_CATEGORIES"] = {"", "null", "unknown"}
_IS["SKIP_REVIEW_REASONS"] = {"generic_fragment"}
for _fn in ("actor_is_valid", "build_actor_maps_all", "get_present_actors", "build_short_aliases"):
    _IS[_fn].__globals__.update(_IS)

paragraph_chunks = _FS["paragraph_chunks"]
DATA_DIR = None  # None -> boilerplate.DEFAULT_DATA_DIR; --data-dir overrides (e.g. an empty dir to test the generic fallback)

_MDLINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")


def norm_text(s: str) -> str:
    s = _MDLINK.sub(r"\1", s or "")
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = re.sub(r"[*_#`>]", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def shingles(s: str, k: int = 6) -> set:
    w = s.split()
    return {" ".join(w[i:i + k]) for i in range(max(1, len(w) - k + 1))}


def found(sentence_n: str, doc_n: str, doc_sh: set) -> bool:
    if not sentence_n:
        return False
    if sentence_n in doc_n:
        return True
    sh = shingles(sentence_n)
    return bool(sh) and len(sh & doc_sh) / len(sh) >= 0.8


def load_crawl(doc_dir: Path) -> list[tuple[str, str]]:
    pages = []
    for f in sorted((doc_dir / "crawl_output").glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        pages.append((d.get("url", f.stem), d.get("markdown") or ""))
    return pages


def interaction_calls(texts: list[str], actors: list[dict]) -> int:
    names, alias_map = _IS["build_actor_maps_all"](actors)
    if not names:
        return 0
    short = _IS["build_short_aliases"](actors)
    n = 0
    for t in texts:
        if not t.strip():
            continue
        for ch in paragraph_chunks(t, max_chars=1500, overlap_paragraphs=1):
            if len(_IS["get_present_actors"](ch, alias_map, short)) >= 2:
                n += 1
    return n


def measure(kind: str, root: Path, rows: list, losses: list, mention_losses: list) -> None:
    for doc_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        if not (doc_dir / "5_edges.json").exists():
            continue
        pages = load_crawl(doc_dir)
        if not pages:
            continue
        log_lines: list[str] = []
        stripped = B.strip_crawl_pages(pages, log=log_lines.append, data_dir=DATA_DIR)
        fallback = sum("FALLBACK" in l for l in log_lines)
        orig = [md for _, md in pages]
        c0 = sum(len(paragraph_chunks(t, 1500, 1)) for t in orig if t.strip())
        c1 = sum(len(paragraph_chunks(t, 1500, 1)) for t in stripped if t.strip())
        try:
            actors = json.loads((doc_dir / "2_actor_nodes.json").read_text(encoding="utf-8"))
        except Exception:
            actors = []
        i0 = interaction_calls(orig, actors)
        i1 = interaction_calls(stripped, actors)

        doc0 = norm_text("\n".join(orig))
        doc1 = norm_text("\n".join(stripped))
        sh0, sh1 = shingles(doc0), shingles(doc1)
        edges = json.loads((doc_dir / "5_edges.json").read_text(encoding="utf-8"))
        e_found = e_lost = 0
        for sent in sorted({e.get("occurrence_sentence", "") for e in edges}):
            s = norm_text(sent)
            if found(s, doc0, sh0):
                e_found += 1
                if not found(s, doc1, sh1):
                    e_lost += 1
                    losses.append({"kind": kind, "doc": doc_dir.name, "sentence": sent})
        m_found = m_lost = 0
        for a in actors:
            for m in a.get("mentions", []) or []:
                s = norm_text(m.get("occurrence_sentence", ""))
                if len(s.split()) < 4:
                    continue
                if found(s, doc0, sh0):
                    m_found += 1
                    if not found(s, doc1, sh1):
                        m_lost += 1
                        mention_losses.append({"kind": kind, "doc": doc_dir.name,
                                               "entity": m.get("entity"), "sentence": m.get("occurrence_sentence")})
        rows.append({
            "kind": kind, "doc": doc_dir.name, "pages": len(pages),
            "chars_before": sum(map(len, orig)), "chars_after": sum(map(len, stripped)),
            "chunks_before": c0, "chunks_after": c1,
            "icalls_before": i0, "icalls_after": i1,
            "edge_sentences_found": e_found, "edge_sentences_lost": e_lost,
            "mention_sentences_found": m_found, "mention_sentences_lost": m_lost,
            "fallback_pages": fallback,
        })


def summarize(rows: list, kind: str) -> str:
    r = [x for x in rows if x["kind"] == kind]
    if not r:
        return f"{kind}: no rows"
    tot = lambda k: sum(x[k] for x in r)  # noqa: E731
    med = lambda k: statistics.median(x[k] for x in r)  # noqa: E731
    pct = lambda a, b: 100.0 * (1 - tot(b) / tot(a)) if tot(a) else 0.0  # noqa: E731
    return (
        f"{kind}: n={len(r)}\n"
        f"  chars    {tot('chars_before'):>10} -> {tot('chars_after'):>10}  (-{pct('chars_before','chars_after'):.1f}%)  "
        f"median {med('chars_before'):.0f} -> {med('chars_after'):.0f}\n"
        f"  actor-stage chunks (=calls) {tot('chunks_before'):>7} -> {tot('chunks_after'):>7}  "
        f"(-{pct('chunks_before','chunks_after'):.1f}%)  median {med('chunks_before'):.0f} -> {med('chunks_after'):.0f}\n"
        f"  interaction-stage calls (approx) {tot('icalls_before'):>7} -> {tot('icalls_after'):>7}  "
        f"(-{pct('icalls_before','icalls_after'):.1f}%)\n"
        f"  edge sentences found in original: {tot('edge_sentences_found')}, lost by stripping: {tot('edge_sentences_lost')}\n"
        f"  actor-mention sentences found: {tot('mention_sentences_found')}, lost: {tot('mention_sentences_lost')}\n"
        f"  pages falling back to unstripped text: {tot('fallback_pages')}"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="Directory for report.txt and the JSON details (created).")
    ap.add_argument("--sample-seed", type=int, default=7)
    ap.add_argument("--only", choices=["news", "site"], default=None)
    ap.add_argument("--data-dir", default=None,
                    help="Host chrome data dir; pass an empty dir to measure the generic (no host file) fallback.")
    args = ap.parse_args()
    global DATA_DIR
    DATA_DIR = Path(args.data_dir) if args.data_dir else None
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    rows: list = []
    losses: list = []
    mention_losses: list = []
    if args.only in (None, "news"):
        measure("news", PIPELINE / "news_outputs", rows, losses, mention_losses)
    if args.only in (None, "site"):
        measure("site", PIPELINE / "site_outputs", rows, losses, mention_losses)

    (out / "measure_rows.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    (out / "edge_sentence_losses.json").write_text(json.dumps(losses, indent=1, ensure_ascii=False), encoding="utf-8")
    (out / "mention_sentence_losses.json").write_text(json.dumps(mention_losses, indent=1, ensure_ascii=False), encoding="utf-8")

    report = [summarize(rows, "news"), summarize(rows, "site")]
    news_docs = sorted(x["doc"] for x in rows if x["kind"] == "news")
    if news_docs:
        sample = random.Random(args.sample_seed).sample(news_docs, min(20, len(news_docs)))
        by = {x["doc"]: x for x in rows}
        report.append(f"20-article sample (seed {args.sample_seed}):")
        for d in sample:
            x = by[d]
            report.append(f"  {d}: chunks {x['chunks_before']}->{x['chunks_after']}, "
                          f"edge sentences found {x['edge_sentences_found']}, lost {x['edge_sentences_lost']}")
        report.append(f"  sample total lost: {sum(by[d]['edge_sentences_lost'] for d in sample)}")
    text = "\n".join(report)
    (out / "report.txt").write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
