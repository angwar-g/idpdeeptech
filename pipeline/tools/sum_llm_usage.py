#!/usr/bin/env python3
"""Sum the "LLM usage:" lines that llm_client.py prints at the end of every
LLM step (they end up in each document's run.log).

Usage (from pipeline/):
    ../.venv/bin/python tools/sum_llm_usage.py pdf_outputs news_outputs
    ../.venv/bin/python tools/sum_llm_usage.py pdf_outputs/UK24/run.log
    ../.venv/bin/python tools/sum_llm_usage.py site_outputs --price-in 1 --price-out 5

Paths may be files or directories (searched recursively for run.log). Prints
totals per provider/model. With --price-in and --price-out (USD per million
tokens) it also prints an estimated cost from input/output tokens; cache
tokens are listed but not priced.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

MARKER = "LLM usage:"
FIELDS = (
    "calls",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "failed_attempts",
    "calls_without_usage",
)
_PAIR = re.compile(r"(\w+)=(\S+)")


def parse_line(line: str) -> dict | None:
    """Parse one 'LLM usage:' line (any log prefix before it is ignored)."""
    idx = line.find(MARKER)
    if idx < 0:
        return None
    pairs = dict(_PAIR.findall(line[idx + len(MARKER):]))
    out: dict = {
        "provider": pairs.get("provider", "?"),
        "model": pairs.get("model", "?"),
    }
    for f in FIELDS:
        try:
            out[f] = int(pairs.get(f, 0))
        except ValueError:
            out[f] = 0
    return out


def iter_log_files(paths: list[str]):
    for p in paths:
        path = Path(p)
        if path.is_dir():
            yield from sorted(path.rglob("run.log"))
        elif path.is_file():
            yield path
        else:
            print(f"warning: not found: {p}", file=sys.stderr)


def sum_usage(lines) -> dict:
    """Return {(provider, model): totals} over all usage lines in `lines`."""
    totals: dict = {}
    for line in lines:
        rec = parse_line(line)
        if rec is None:
            continue
        key = (rec["provider"], rec["model"])
        t = totals.setdefault(key, {f: 0 for f in FIELDS} | {"lines": 0})
        t["lines"] += 1
        for f in FIELDS:
            t[f] += rec[f]
    return totals


def _read_lines(files):
    for f in files:
        with open(f, encoding="utf-8", errors="replace") as fh:
            yield from fh


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="+", help="run.log files or directories")
    ap.add_argument("--price-in", type=float, help="USD per million input tokens")
    ap.add_argument("--price-out", type=float, help="USD per million output tokens")
    args = ap.parse_args(argv)

    files = list(iter_log_files(args.paths))
    totals = sum_usage(_read_lines(files))
    print(f"run.log files scanned: {len(files)}")
    if not totals:
        print("No 'LLM usage:' lines found.")
        return 0

    price = args.price_in is not None and args.price_out is not None
    grand = 0.0
    for (provider, model), t in sorted(totals.items()):
        print(f"\nprovider={provider} model={model}")
        print(f"  steps (usage lines): {t['lines']}")
        for f in FIELDS:
            print(f"  {f}: {t[f]}")
        if t["calls_without_usage"]:
            print("  note: some calls returned no token counts; totals undercount.")
        if price:
            cost = (t["input_tokens"] * args.price_in
                    + t["output_tokens"] * args.price_out) / 1_000_000
            grand += cost
            print(f"  estimated cost (input+output only): ${cost:,.4f}")
    if price and len(totals) > 1:
        print(f"\nestimated total cost: ${grand:,.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
