#!/usr/bin/env python3
"""Regenerate per-host boilerplate data (boilerplate_data/<host>.json) from
existing single-page (news/article) crawls.

For every host with at least --min-articles crawled articles it learns:

  chrome_lines     whitespace-normalised lines that occur in at least
                   min_df = max(--min-df, ceil(--df-fraction * n_articles))
                   articles of that host (navigation, footers, cookie banner,
                   author bylines, newsletter boxes). Stored as sha1 prefixes
                   with the document frequency and an 80-char preview.
  trailer_markers  lines that mark the end of the article body: lines present
                   in >= --marker-df of the host's articles whose FIRST
                   occurrence after the H1 is followed by little prose
                   (<= --marker-max-prose-after chars in >= 99% of articles)
                   and preceded by the body (>= 200 prose chars in >= 99%).
                   The earliest few (by median position) are kept.

boilerplate.strip_crawl_pages() reads these files at run time; hosts without a
file use the generic fallback, so this script only needs re-running when a
host's layout changes or a new host has accumulated crawls.

Usage (from pipeline/):
    ../.venv/bin/python tools/build_boilerplate_chrome.py
    ../.venv/bin/python tools/build_boilerplate_chrome.py --crawl-root news_outputs --out boilerplate_data
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import math
import statistics
import sys
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))

import boilerplate as B  # noqa: E402


def load_articles(crawl_root: Path) -> dict[str, list[list[str]]]:
    """host -> list of articles (each a list of raw lines); single-page crawls only."""
    by_host: dict[str, list[list[str]]] = collections.defaultdict(list)
    for doc_dir in sorted(p for p in crawl_root.iterdir() if p.is_dir()):
        files = sorted((doc_dir / "crawl_output").glob("*.json"))
        if len(files) != 1:
            continue
        try:
            data = json.loads(files[0].read_text(encoding="utf-8"))
        except Exception:
            continue
        md = data.get("markdown") or ""
        if not isinstance(md, str) or len(md) < 200:
            continue
        by_host[B.host_of(data.get("url", ""))].append(md.split("\n"))
    return by_host


def learn_host(articles: list[list[str]], args) -> dict:
    n = len(articles)
    df: collections.Counter = collections.Counter()
    for lines in articles:
        df.update({B.normalize_line(l) for l in lines if B.normalize_line(l)})

    min_df = max(args.min_df, math.ceil(args.df_fraction * n))
    chrome = sorted(
        ({"hash": B.line_hash(k), "df": c, "preview": k[:80]} for k, c in df.items() if c >= min_df),
        key=lambda x: (-x["df"], x["hash"]),
    )

    # Trailer markers: evaluate the first occurrence after the H1.
    marker_min = math.ceil(args.marker_df * n)
    candidates = [k for k, c in df.items() if c >= marker_min]
    stats: dict[str, list[tuple[int, int, float]]] = collections.defaultdict(list)
    for lines in articles:
        norm = [B.normalize_line(l) for l in lines]
        start = next((i for i, l in enumerate(lines) if l.startswith("# ")), None)
        if start is None:
            continue
        # prose of non-chrome lines only (chrome lines are dropped anyway)
        prose = [0 if df[k] >= min_df else B.prose_chars(l) for k, l in zip(norm, lines)]
        prose = [p if p >= B.PROSE_LINE_MIN else 0 for p in prose]
        first_idx: dict[str, int] = {}
        for i in range(start + 1, len(lines)):
            if norm[i] and norm[i] not in first_idx:
                first_idx[norm[i]] = i
        for k in candidates:
            i = first_idx.get(k)
            if i is None:
                continue
            stats[k].append((sum(prose[start:i]), sum(prose[i + 1:]), (i - start) / max(1, len(lines) - start)))

    markers = []
    for k, v in stats.items():
        if len(v) < marker_min:
            continue
        after_ok = sum(1 for _, a, _ in v if a <= args.marker_max_prose_after) / len(v)
        before_ok = sum(1 for b, _, _ in v if b >= B.ARTICLE_MIN_BODY_PROSE) / len(v)
        if after_ok >= 0.99 and before_ok >= 0.99:
            markers.append((statistics.median(p for _, _, p in v), k))
    markers.sort()
    trailer = [k for _, k in markers[: args.max_markers]]

    return {
        "n_articles": n,
        "min_df": min_df,
        "df_fraction": args.df_fraction,
        "trailer_markers": trailer,
        "chrome_lines": chrome,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--crawl-root", default=str(PIPELINE / "news_outputs"))
    ap.add_argument("--out", default=str(B.DEFAULT_DATA_DIR))
    ap.add_argument("--min-articles", type=int, default=20)
    ap.add_argument("--min-df", type=int, default=10)
    ap.add_argument("--df-fraction", type=float, default=0.02)
    ap.add_argument("--marker-df", type=float, default=0.5)
    ap.add_argument("--marker-max-prose-after", type=int, default=1500)
    ap.add_argument("--max-markers", type=int, default=5)
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    by_host = load_articles(Path(args.crawl_root))
    for host, articles in sorted(by_host.items()):
        if not host or len(articles) < args.min_articles:
            print(f"skip {host or '?'}: {len(articles)} articles (< {args.min_articles})")
            continue
        data = {"host": host, "generated": datetime.date.today().isoformat(), **learn_host(articles, args)}
        path = out / f"{host}.json"
        path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {path}: {data['n_articles']} articles, min_df={data['min_df']}, "
              f"{len(data['chrome_lines'])} chrome lines, markers={[m[:60] for m in data['trailer_markers']]}")


if __name__ == "__main__":
    main()
