#!/usr/bin/env python3
"""Tag every source with the country it is from / about. No LLM, no network.

Writes pipeline/source_countries.json, a lookup that merge_all.py joins onto
every edge occurrence (`source_country`) and every merged node/edge
(`source_countries`). It covers all sources the merge sees AND every URL in
site_input/news.json, site_input/companies.json and
site_input/philipp_companies.json, so those lists can be pre-filtered by
country before spending LLM budget on them.

How each source type is tagged:

  PDFs       pdf_metadata.json (hand-checked: countries, level, region, year).
  News       Deterministic keyword tagger (country_keywords.json) over the
             article title (the news.json key minus date prefix and [hash]),
             plus -- for articles with crawl_output/ markdown -- a "dominant
             country" rule on title+body: body = text from the first "# "
             heading, with lines that repeat across many articles (menus,
             footers, country pickers, related-article lists) removed;
             dominant = >= 3 hits and >= 2x the runner-up. Result = title
             countries + dominant country.
  Sites      site_countries.json, keyed by hostname. This run adds an entry
             for any host whose country-code TLD is unambiguous (.de, .fr,
             .nl, .co.uk, ...; table in country_keywords.json "site_tlds")
             and never overwrites existing entries, so hand-added HQ
             countries ("method": "manual") survive. Other hosts stay unset.

Usage (from pipeline/):
    python tag_countries.py            # write source_countries.json (+ seed site_countries.json)
    python tag_countries.py --dry-run  # print the summary only
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from merge_all import (countries_for_source, find_output_pairs,
                       match_source_key, normalize_source_url, source_hostname)

ROOT = Path(__file__).parent.resolve()
KEYWORDS_FILE = ROOT / "country_keywords.json"
PDF_METADATA_FILE = ROOT / "pdf_metadata.json"
SITE_COUNTRIES_FILE = ROOT / "site_countries.json"
OUTPUT_FILE = ROOT / "source_countries.json"
SITE_INPUT_FILES = ("companies.json", "philipp_companies.json")

DOMINANT_MIN_HITS = 3
DOMINANT_RATIO = 2.0
# A body line seen in at least this many different articles is site chrome.
REPEATED_LINE_MIN_DOCS = 10

_URL_RE = re.compile(r"\]\([^)]*\)|https?://\S+|www\.\S+")
_KEY_PREFIX_RE = re.compile(r"^\s*\d{4}-\d{2}-\d{2}\s*-\s*")
_KEY_HASH_RE = re.compile(r"\s*\[[0-9a-f]{6,}\]\s*$", re.I)


def _is_all_caps(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 4:
        return False
    return sum(1 for c in letters if c.isupper()) / len(letters) >= 0.7


def _is_slug_title_case(text: str) -> bool:
    """news.json keys: every word capitalised, never two capitals in a row."""
    words = re.findall(r"[A-Za-z]+", text)
    return (len(words) >= 3 and not re.search(r"[A-Z]{2}", text)
            and all(w[0].isupper() or w[0].isdigit() for w in words))


def _compile(patterns: list[str] | None, flags: int,
             possessive: bool = False) -> re.Pattern | None:
    if not patterns:
        return None
    # Longest first so "South Korea" wins over "Korea" (one hit, not two).
    alts = sorted(patterns, key=len, reverse=True)
    # Slug titles glue the possessive on: "China's" -> "Chinas", "UK's" -> "Uks".
    suffix = "s?" if possessive else ""
    return re.compile(
        r"(?<![A-Za-z0-9])(?:" + "|".join(f"(?:{p})" for p in alts) + r")"
        + suffix + r"(?![A-Za-z0-9])",
        flags,
    )


class CountryTagger:
    """Keyword-based country counter driven by country_keywords.json."""

    def __init__(self, table: dict):
        countries = table["countries"]
        self.names = {code: v["name"] for code, v in countries.items()}
        self.names.update(table.get("extra_names") or {})
        self.ci = {c: _compile(v.get("patterns"), re.IGNORECASE) for c, v in countries.items()}
        self.cs = {c: _compile(v.get("cs_patterns"), 0) for c, v in countries.items()}
        # Variants for slug-derived Title Case lines (see _is_slug_title_case).
        self.title_ci = {c: _compile(v.get("patterns"), re.IGNORECASE, possessive=True)
                         for c, v in countries.items()}
        self.title_cs = {c: _compile(v.get("title_case_patterns"), 0, possessive=True)
                         for c, v in countries.items()}
        strip = table.get("strip_patterns") or []
        self.strip = re.compile("|".join(f"(?:{p})" for p in strip), re.IGNORECASE) if strip else None
        self.tlds = {k: v for k, v in (table.get("site_tlds") or {}).items()
                     if not k.startswith("_")}

    @classmethod
    def from_file(cls, path: Path = KEYWORDS_FILE) -> "CountryTagger":
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    def count(self, text: str) -> Counter:
        """Country-code -> number of keyword hits in `text`."""
        hits: Counter = Counter()
        text = _URL_RE.sub(" ", text or "")
        if self.strip is not None:
            text = self.strip.sub(" ", text)
        for line in text.splitlines():
            if not line.strip():
                continue
            # Slug-derived Title Case ("Us Air Force", "Chinas") has lost the
            # case and apostrophe signals; use the title-case variants there.
            slug = _is_slug_title_case(line)
            for code, rx in (self.title_ci if slug else self.ci).items():
                if rx is not None:
                    hits[code] += len(rx.findall(line))
            if _is_all_caps(line):
                continue  # "CONTACT US", "WHY US", shouty headings
            for code, rx in (self.title_cs if slug else self.cs).items():
                if rx is not None:
                    hits[code] += len(rx.findall(line))
        return +hits

    def mentioned(self, text: str) -> list[str]:
        return sorted(self.count(text))

    def dominant(self, text: str) -> str | None:
        ranked = self.count(text).most_common()
        if not ranked:
            return None
        top, n = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else 0
        if n >= DOMINANT_MIN_HITS and n >= DOMINANT_RATIO * runner_up:
            return top
        return None

    def tld_country(self, host: str) -> str | None:
        label = (host or "").rsplit(".", 1)[-1].lower()
        return self.tlds.get(label)


def title_from_key(key: str) -> str:
    """'2024-03-25 - UK, Germany Say ... [3569401a]' -> 'UK, Germany Say ...'."""
    return _KEY_HASH_RE.sub("", _KEY_PREFIX_RE.sub("", key or "")).strip()


def article_body_lines(markdown: str) -> list[str]:
    """Distinct non-empty stripped lines from the first '# ' heading on."""
    md = markdown or ""
    if md.startswith("# "):
        start = 0
    else:
        i = md.find("\n# ")
        start = i + 1 if i >= 0 else 0
    seen: dict[str, None] = {}
    for line in md[start:].splitlines():
        s = line.strip()
        if s:
            seen.setdefault(s, None)
    return list(seen)


def tag_news(tagger: CountryTagger, title: str, body: str | None) -> tuple[list[str], str]:
    title_codes = set(tagger.mentioned(title))
    dom = tagger.dominant(title + "\n" + body) if body is not None else None
    codes = sorted(title_codes | ({dom} if dom else set()))
    if not codes:
        method = "none"
    elif dom and dom not in title_codes:
        method = "title+body" if title_codes else "body"
    else:
        method = "title"
    return codes, method


# --------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------

def load_crawled_markdown(news_root: Path) -> dict[str, str]:
    """normalized article URL -> crawled markdown (news_outputs/*/crawl_output/*.json)."""
    out: dict[str, str] = {}
    for f in sorted(news_root.glob("*/crawl_output/*.json")):
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"WARNING: could not read {f}: {exc}")
            continue
        url = rec.get("url") or ""
        if url and rec.get("markdown"):
            out.setdefault(normalize_source_url(url), rec["markdown"])
    return out


def repeated_lines(markdowns: list[str], min_docs: int = REPEATED_LINE_MIN_DOCS) -> set[str]:
    df: Counter = Counter()
    for md in markdowns:
        df.update(article_body_lines(md))
    return {line for line, n in df.items() if n >= min_docs}


def merged_source_documents() -> set[str]:
    docs: set[str] = set()
    for nodes_path, edges_path, _label in find_output_pairs(ROOT):
        for p in (nodes_path, edges_path):
            for rec in json.loads(p.read_text(encoding="utf-8")):
                sd = rec.get("source_document")
                if sd:
                    docs.add(sd)
    return docs


def missing_pdf_metadata(merged_docs, docs: dict) -> list[str]:
    """Merged PDF source documents with no pdf_metadata.json entry.

    `docs` is keyed "<stem>.pdf" as in pdf_metadata.json. A PDF whose name
    differs only by case ("japan25.pdf" vs "Japan25") counts as covered --
    merge_all.countries_for_source joins it the same way.
    """
    return sorted(d for d in merged_docs
                  if d.lower().endswith(".pdf") and match_source_key(d, docs) is None)


def _read_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _dump_entries(entries: dict) -> str:
    """One entry per line -- compact but still diff-friendly."""
    rows = [f"    {json.dumps(k, ensure_ascii=False)}: "
            f"{json.dumps(v, ensure_ascii=False, separators=(', ', ': '))}"
            for k, v in entries.items()]
    return "{\n" + ",\n".join(rows) + ("\n  }" if rows else "  }")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def build(dry_run: bool = False) -> dict:
    tagger = CountryTagger.from_file()
    pdf_meta = _read_json(PDF_METADATA_FILE, {}).get("docs", {})
    site_file = _read_json(SITE_COUNTRIES_FILE, {})
    site_hosts: dict = dict(site_file.get("hosts") or {})

    merged_docs = merged_source_documents()
    docs: dict[str, dict] = {}
    hosts: dict[str, dict] = {}

    # PDFs ---------------------------------------------------------------
    for stem, meta in sorted(pdf_meta.items()):
        entry = {"countries": meta.get("countries", []), "level": meta.get("level"),
                 "method": "pdf_metadata"}
        for k in ("region", "year"):
            if k in meta:
                entry[k] = meta[k]
        docs[f"{stem}.pdf"] = entry
    missing_pdfs = missing_pdf_metadata(merged_docs, docs)

    # News ---------------------------------------------------------------
    news = _read_json(ROOT / "site_input" / "news.json", {})
    crawled = load_crawled_markdown(ROOT / "news_outputs")
    chrome = repeated_lines(list(crawled.values()))
    news_norm: set[str] = set()
    for key, links in news.items():
        url = ((links or {}).get("website_link") or "").strip()
        if not url:
            continue
        norm = normalize_source_url(url)
        news_norm.add(norm)
        md = crawled.get(norm)
        body = None
        if md is not None:
            body = "\n".join(l for l in article_body_lines(md) if l not in chrome)
        codes, method = tag_news(tagger, title_from_key(key), body)
        docs[url] = {"countries": codes, "method": method}

    # Sites --------------------------------------------------------------
    site_urls: list[str] = []
    for name in SITE_INPUT_FILES:
        for _company, links in _read_json(ROOT / "site_input" / name, {}).items():
            u = ((links or {}).get("website_link") or "").strip()
            if u:
                site_urls.append(u)
    site_docs = [d for d in merged_docs
                 if d.startswith("http") and normalize_source_url(d) not in news_norm]
    all_hosts = sorted({h for h in map(source_hostname, site_urls + site_docs) if h})
    seeded = 0
    for host in all_hosts:
        if host not in site_hosts:
            cc = tagger.tld_country(host)
            if cc:
                site_hosts[host] = {"countries": [cc], "method": "cctld"}
                seeded += 1
    for host in all_hosts:
        e = site_hosts.get(host)
        hosts[host] = ({"countries": list(e.get("countries") or []),
                        "method": e.get("method", "manual")}
                       if e else {"countries": [], "method": "none"})
    # Hand-added hosts that no longer appear anywhere are still exported.
    for host, e in site_hosts.items():
        hosts.setdefault(host, {"countries": list(e.get("countries") or []),
                                "method": e.get("method", "manual")})

    # Coverage check: every merged source document must resolve to an entry.
    lookup = {"docs": {**docs, **{normalize_source_url(k): v for k, v in docs.items()}},
              "hosts": hosts}
    unresolved = sorted(
        d for d in merged_docs
        if d not in lookup["docs"] and normalize_source_url(d) not in lookup["docs"]
        and source_hostname(d) not in hosts
    )

    # Summary ------------------------------------------------------------
    def kind(doc: str) -> str:
        if doc.lower().endswith(".pdf"):
            return "pdf"
        return "news" if normalize_source_url(doc) in news_norm else "site"

    merged_by_kind: dict[str, list[str]] = defaultdict(list)
    for d in merged_docs:
        merged_by_kind[kind(d)].append(d)
    summary = {}
    for k, ds in sorted(merged_by_kind.items()):
        tagged = sum(1 for d in ds if countries_for_source(d, lookup))
        summary[f"merged_{k}_docs"] = f"{tagged}/{len(ds)} with >=1 country"
    news_entries = [docs[u] for u in docs if not u.lower().endswith(".pdf")]
    summary["news_json_urls"] = (f"{sum(1 for e in news_entries if e['countries'])}"
                                 f"/{len(news_entries)} with >=1 country")
    summary["news_methods"] = dict(Counter(e["method"] for e in news_entries))
    summary["hosts"] = f"{sum(1 for e in hosts.values() if e['countries'])}/{len(hosts)} with >=1 country"
    by_code = Counter(c for e in list(docs.values()) + list(hosts.values()) for c in e["countries"])
    summary["entries_per_country"] = dict(by_code.most_common())
    summary["site_countries_seeded"] = seeded
    summary["crawled_articles"] = len(crawled)
    summary["repeated_lines_removed"] = len(chrome)

    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if missing_pdfs:
        print(f"WARNING: PDFs without pdf_metadata.json entry: {missing_pdfs}")
    if unresolved:
        print(f"WARNING: {len(unresolved)} merged source documents have no lookup entry, "
              f"e.g. {unresolved[:5]}")

    if dry_run:
        print("--dry-run: not writing files.")
        return summary

    used = sorted({c for e in list(docs.values()) + list(hosts.values()) for c in e["countries"]})
    names = {c: tagger.names.get(c, c) for c in used}
    if seeded:
        site_comment = site_file.get("_comment") or (
            "Company-site country by hostname (used by tag_countries.py). "
            "'cctld' entries are seeded automatically from an unambiguous "
            "country-code TLD; add HQ countries by hand with \"method\": "
            "\"manual\" -- existing entries are never overwritten. Hosts "
            "without a reliable signal are deliberately left out.")
        SITE_COUNTRIES_FILE.write_text(
            "{\n  \"_comment\": " + json.dumps(site_comment, ensure_ascii=False)
            + ",\n  \"hosts\": " + _dump_entries(dict(sorted(site_hosts.items()))) + "\n}\n",
            encoding="utf-8")
        print(f"Wrote {SITE_COUNTRIES_FILE} ({len(site_hosts)} hosts, {seeded} newly seeded)")

    comment = ("Generated by tag_countries.py -- do not edit by hand; edit "
               "pdf_metadata.json / site_countries.json / country_keywords.json "
               "and rerun. docs: source document (PDF file name or news URL) -> "
               "{countries: ISO 3166-1 alpha-2 codes, method, [level, region, "
               "year for PDFs]}. hosts: company-site hostname -> {countries, "
               "method}. Joined by merge_all.py (exact document first, then "
               "hostname).")
    text = ("{\n  \"_comment\": " + json.dumps(comment)
            + ",\n  \"country_names\": " + json.dumps(names, ensure_ascii=False)
            + ",\n  \"docs\": " + _dump_entries(docs)
            + ",\n  \"hosts\": " + _dump_entries(hosts) + "\n}\n")
    json.loads(text)  # sanity
    OUTPUT_FILE.write_text(text, encoding="utf-8")
    print(f"Wrote {OUTPUT_FILE} ({len(docs)} docs, {len(hosts)} hosts, "
          f"{OUTPUT_FILE.stat().st_size / 1e6:.1f} MB)")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        formatter_class=argparse.RawDescriptionHelpFormatter, description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="Print the coverage summary; don't write files.")
    args = parser.parse_args()
    build(dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
