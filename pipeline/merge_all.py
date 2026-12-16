#!/usr/bin/env python3
"""Merge per-document network outputs into one combined graph.

Walks pdf_outputs/*/, site_outputs/*/, and news_outputs/*/ for 5_nodes.json +
5_edges.json pairs, applies document-relative rewrites (e.g. "We" -> "Japan"
in japan25.pdf), deduplicates actors across sources, collapses edges into
logical edges with occurrence lists, joins news article dates from the news
manifest (URL /YYYY/MM/DD/ preferred) and source countries from
source_countries.json (written by tag_countries.py), and writes:

    pipeline/merged_outputs/
      combined_nodes.json       <- one record per canonical actor
      combined_edges.json       <- one record per logical edge, with
                                   occurrences[] listing every (source, page,
                                   sentence, date) mention
      combined_manifest.json    <- ordered file names (and record counts) for
                                   nodes and edges; see below
      merge_report.json         <- diagnostics: rewrite counts, helix conflicts

A combined list whose JSON would exceed MAX_COMBINED_FILE_BYTES (GitHub
rejects files over 100 MB) is written as combined_<kind>.part1.json,
.part2.json, ... instead; combined_manifest.json lists the files in order.

After writing, the combined_*.json files and the manifest are also copied to
docs/data/ (configurable via --publish-to) so the UI can fetch them when served
locally or via GitHub Pages. The merge_report.json is NOT copied -- it's a
development/audit artifact and doesn't belong on the public site.

The output is consumed by the frontend UI (vis-network) directly. We do not
render an HTML preview here -- the UI is the renderer.

Rewrites are configured in merge_rewrites.json next to this script. Edit it
when you spot new patterns (a country's PDF using "we", a site using generic
"government", etc.) and re-run. Use --dry-run to preview the impact of a
rewrite change without writing files.

Usage:
    python3 merge_all.py                          # write merged outputs + publish
    python3 merge_all.py --dry-run                # show actions, don't write
    python3 merge_all.py --no-publish             # don't copy to docs/data/
    python3 merge_all.py --publish-to <dir>       # copy to a different dir
    python3 merge_all.py --rewrites custom.json   # use a non-default rewrite file
    python3 merge_all.py --source-countries x.json # use a non-default country lookup
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


# --------------------------------------------------------------------------
# Rewrite map handling
# --------------------------------------------------------------------------

DEFAULT_REWRITE_FILE = "merge_rewrites.json"
DEFAULT_FIXTURES_FILE = "merge_fixtures.json"


# --------------------------------------------------------------------------
# Hardcoded helix overrides
# --------------------------------------------------------------------------
# Countries and sub-national regions are *definitionally* Government-helix
# actors regardless of how the LLM classified them in any individual source.
# Per-doc confidence-weighted helix resolution gets these wrong because some
# sources describe a country in industry context ("the UK quantum industry")
# and that gets picked up as helix="Industry".
#
# This override is applied AFTER cross-document helix resolution but BEFORE
# the conflict is logged, so the merge_report reflects the corrected helix
# and the override count is auditable.
#
# Add new entries here when you spot countries/regions in your data that
# aren't covered. Names are matched case-insensitively against the canonical
# actor name AFTER merge_rewrites has been applied -- so use the canonical
# form (e.g. "United States", not "USA"; "Germany", not "Deutschland").
COUNTRY_GOVERNMENT_ACTORS: frozenset[str] = frozenset({
    # Europe
    "austria", "belgium", "bulgaria", "croatia", "cyprus", "czech republic",
    "czechia", "denmark", "estonia", "finland", "france", "germany", "greece",
    "hungary", "iceland", "ireland", "italy", "latvia", "lithuania",
    "luxembourg", "malta", "netherlands", "norway", "poland", "portugal",
    "romania", "slovakia", "slovenia", "spain", "sweden", "switzerland",
    "united kingdom", "uk", "great britain", "scotland", "wales",
    "ukraine", "serbia",
    # Asia-Pacific
    "australia", "new zealand", "china", "japan", "south korea", "korea",
    "north korea", "republic of korea", "taiwan", "thailand", "vietnam",
    "philippines", "indonesia", "malaysia", "singapore", "india",
    "bangladesh", "pakistan", "sri lanka", "hong kong",
    # Americas
    "united states", "canada", "mexico", "brazil", "argentina", "chile",
    "colombia", "peru", "venezuela",
    # Middle East / Africa
    "israel", "saudi arabia", "kingdom of saudi arabia", "uae",
    "united arab emirates", "turkey", "iran", "iraq", "qatar", "kuwait",
    "egypt", "south africa", "kenya", "nigeria", "morocco",
    # Russia / Central Asia
    "russia", "kazakhstan",
    # Supranational
    "european union", "asean", "nato",
    # US states and major sub-national regions present in current data
    "california", "illinois", "texas", "massachusetts", "new york",
    "quebec", "ontario", "bavaria", "baden-württemberg",
})


DEFAULT_REWRITES = {
    "_comment": (
        "Per-source actor rewrites applied BEFORE cross-document merging. "
        "Keys are source_document values as they appear in 5_nodes.json "
        "(PDF file names match case-insensitively; an exact-case key wins). "
        "Each rewrite has a 'match' (case-insensitive regex on the full entity name) "
        "and 'replace' (the new entity name). "
        "Wildcards: use 'source_document' '*' to apply to every source."
    ),
    "rewrites": {
        "japan25.pdf": [
            {"match": "^we$", "replace": "Japan"},
            {"match": "^our country$", "replace": "Japan"},
            {"match": "^(the )?government$", "replace": "Japan Government"},
            {"match": "^(the )?national government$", "replace": "Japan Government"},
        ],
        "china25.pdf": [
            {"match": "^(the )?state council$", "replace": "China State Council"},
        ],
        "*": [
            # Patterns that apply regardless of source document. Add carefully.
        ],
    },
}


def load_rewrites(path: Path) -> dict:
    """Load rewrite map. Create with defaults if missing."""
    if not path.exists():
        path.write_text(
            json.dumps(DEFAULT_REWRITES, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(f"Created default rewrite map at {path}. Edit it as needed and re-run.")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return raw.get("rewrites", {})


_URL_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)


def is_url_source(source: str) -> bool:
    """True for site/news sources (http(s)://...), False for PDF file names."""
    return bool(_URL_SCHEME_RE.match((source or "").strip()))


def source_scope_key(source: str) -> str:
    """Identity of a source document for per-source scoping.

    PDF file names are case-insensitive ("japan25.pdf" and "Japan25.pdf" are
    the same document -- the input file was renamed between runs, config
    files key it with a capital). URLs are returned unchanged so site/news
    behaviour does not move.
    """
    source = source or ""
    return source if is_url_source(source) else source.casefold()


def match_source_key(source: str, mapping: dict) -> str | None:
    """Key of `mapping` that holds the config for `source`, or None.

    Exact-case key wins. Otherwise, for PDF names only (not URLs), fall back
    to a case-insensitive match; if several keys differ only by case, the
    first one in file order is used. The wildcard key "*" is never returned.
    """
    if not source or source == "*" or not mapping:
        return None
    if source in mapping:
        return source
    if is_url_source(source):
        return None
    folded = source.casefold()
    for key in mapping:
        if key != "*" and isinstance(key, str) and key.casefold() == folded:
            return key
    return None


def apply_rewrite(entity: str, source: str, rewrites: dict) -> tuple[str | None, str | None]:
    """Apply per-source rewrites to entity.

    Returns (new_entity, rule_used_or_None) where new_entity is:
      - the rewritten string (possibly with regex capture-group substitution)
      - the original entity if no rule matched
      - None if the actor was matched by a drop rule and should be removed

    Rule schema (in rewrites.json under "rewrites" -> source_document key):

      Standard rewrite:
        { "match": "<regex>", "replace": "<replacement>" }
        Supports capture groups: "match": "^(.+) ltd\\.?$", "replace": "$1"

      Drop unconditionally (actor + its edges removed):
        { "match": "<regex>", "drop": true }

      Drop only if no earlier rule already renamed this actor. Useful for
      generic terms like "Government" -- a doc-specific rule may already
      have rewritten it to "Japan Government", but if not, drop it.
        { "match": "<regex>", "drop_if_unmapped": true }

    Matching order: per-source rules first, then "*" (wildcard) rules. First
    match within either group wins. The per-source key is looked up with
    match_source_key(): exact case first, then case-insensitively for PDF
    file names (so "Japan25.pdf" rules apply to "japan25.pdf" records). The
    "drop_if_unmapped" flag is checked at the * stage and only fires if no
    per-source rule already produced a name change.
    """
    # Track whether an earlier (per-source) rule already changed the name.
    already_mapped = False
    current = entity

    source_rule_key = match_source_key(source, rewrites)
    for source_key in [source_rule_key, "*"]:
        if source_key is None:
            continue
        for rule in rewrites.get(source_key, []):
            match_re = rule.get("match", "")
            if not match_re:
                continue
            if not re.search(match_re, current, flags=re.IGNORECASE):
                continue

            # Drop rules return None as the new entity.
            if rule.get("drop"):
                return None, f"{source_key}: {match_re} -> [drop]"
            if rule.get("drop_if_unmapped"):
                if already_mapped:
                    # An earlier rule already renamed this actor, so don't drop.
                    continue
                return None, f"{source_key}: {match_re} -> [drop_if_unmapped]"

            # Standard rewrite with regex capture-group substitution.
            # Users write $1, $2, ... (JS-style); convert to Python's \1, \2.
            replace = rule.get("replace", "")
            replace_py = re.sub(r"\$(\d+)", r"\\\1", replace)
            try:
                new_entity = re.sub(
                    match_re, replace_py, current, flags=re.IGNORECASE
                )
            except re.error as exc:
                print(f"WARNING: bad regex in rewrite rule "
                      f"({source_key}: {match_re}): {exc}")
                continue

            # If we're in the per-source pass, remember and continue so that
            # later wildcard rules see the already-renamed value (and can
            # avoid re-dropping it via drop_if_unmapped).
            if source_key != "*":
                current = new_entity
                already_mapped = True
                # Keep applying later rules to the new name. Don't return yet --
                # this is what allows "Government" -> "Japan Government" (per-doc)
                # followed by no-op of the global "drop_if_unmapped" rule.
                # We return at the first WILDCARD match below, or after the loop.
                continue

            return new_entity, f"{source_key}: {match_re} -> {replace}"

    if already_mapped:
        # Per-source rule(s) renamed it but no wildcard rule fired.
        return current, "per-source rewrite chain"
    return entity, None


# --------------------------------------------------------------------------
# Source metadata joins (news dates, source countries)
# --------------------------------------------------------------------------

_URL_DATE_RE = re.compile(r"/((?:19|20)\d{2})/(\d{1,2})/(\d{1,2})(?=/|$)")
_KEY_DATE_RE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})\b")
DEFAULT_SOURCE_COUNTRIES_FILE = "source_countries.json"


def normalize_source_url(url: str) -> str:
    """Join key for URLs: trimmed, no trailing slash, lowercase.

    news.json / manifest.json URLs end in '/', while the crawler records
    source_document without it, so an exact-string join matches nothing.
    """
    return (url or "").strip().rstrip("/").lower()


def news_article_date(url: str, key_or_date: str = "") -> str:
    """Publication date of a news article as YYYY-MM-DD ("" if unknown).

    Prefers a /YYYY/MM/DD/ path segment in the URL (thequantuminsider.com),
    because the "YYYY-MM-DD - Title [hash]" prefix of news.json keys is a
    sitemap *modified* date there and is often years off. Falls back to the
    date prefix of `key_or_date` (a news.json key or a bare date), which is
    what insidequantumtechnology.com URLs (no date in the path) rely on.
    """
    m = _URL_DATE_RE.search(url or "")
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"
    k = _KEY_DATE_RE.match(key_or_date or "")
    return k.group(1) if k else ""


def source_hostname(url: str) -> str:
    """'https://www.Example.co.uk/x' -> 'example.co.uk' ('' for non-URLs)."""
    m = re.match(r"^[a-z][a-z0-9+.-]*://([^/?#:]+)", (url or "").strip(), re.I)
    if not m:
        return ""
    host = m.group(1).lower()
    return host[4:] if host.startswith("www.") else host


def load_source_countries(path: Path) -> dict:
    """Load source_countries.json (written by tag_countries.py).

    Returns a lookup with "docs" (source document / normalized URL -> entry)
    and "hosts" (hostname -> entry). Missing file -> empty lookup.
    """
    path = Path(path)
    if not path.exists():
        return {"docs": {}, "hosts": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"WARNING: could not parse {path}: {exc}")
        return {"docs": {}, "hosts": {}}
    docs = {}
    for k, v in (raw.get("docs") or {}).items():
        docs[k] = v
        docs[normalize_source_url(k)] = v
    return {"docs": docs, "hosts": dict(raw.get("hosts") or {})}


def countries_for_source(source_document: str, lookup: dict) -> list[str]:
    """ISO alpha-2 codes for a source document ([] if unknown).

    Exact document first (PDF file name or article URL), then the
    normalized (lower-cased) form, then -- PDF names only -- any key that
    differs only by case, then the site's hostname (company sites are
    tagged per host, not per page).
    """
    if not source_document or not lookup:
        return []
    docs = lookup.get("docs") or {}
    entry = docs.get(source_document) or docs.get(normalize_source_url(source_document))
    if entry is None and not is_url_source(source_document):
        # PDF names: case-insensitive fallback (load_source_countries already
        # adds lower-cased keys; this covers lookups built without them).
        key = match_source_key(source_document, docs)
        entry = docs.get(key) if key is not None else None
    if entry is None:
        # Host, then parent domains (docs.riverlane.com -> riverlane.com).
        hosts = lookup.get("hosts") or {}
        labels = source_hostname(source_document).split(".")
        for i in range(len(labels) - 1):
            entry = hosts.get(".".join(labels[i:]))
            if entry and entry.get("countries"):
                break
    return list((entry or {}).get("countries") or [])


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------

def find_output_pairs(root: Path) -> list[tuple[Path, Path, str]]:
    """Return list of (nodes_path, edges_path, label) tuples found on disk."""
    pairs: list[tuple[Path, Path, str]] = []

    pdf_root = root / "pdf_outputs"
    if pdf_root.exists():
        for sub in sorted(pdf_root.iterdir()):
            if sub.is_dir():
                n = sub / "5_nodes.json"
                e = sub / "5_edges.json"
                if n.exists() and e.exists():
                    pairs.append((n, e, f"pdf/{sub.name}"))

    site_root = root / "site_outputs"
    if site_root.exists():
        for sub in sorted(site_root.iterdir()):
            if sub.is_dir():
                # Batch layout: site_outputs/<company>/website/
                website = sub / "website"
                if website.exists():
                    n = website / "5_nodes.json"
                    e = website / "5_edges.json"
                    if n.exists() and e.exists():
                        pairs.append((n, e, f"site/{sub.name}/website"))
                # Single-URL layout: site_outputs/<domain>/
                else:
                    n = sub / "5_nodes.json"
                    e = sub / "5_edges.json"
                    if n.exists() and e.exists():
                        pairs.append((n, e, f"site/{sub.name}"))

    # News articles: same layout as site_outputs but a separate top folder.
    news_root = root / "news_outputs"
    if news_root.exists():
        for sub in sorted(news_root.iterdir()):
            if sub.is_dir():
                n = sub / "5_nodes.json"
                e = sub / "5_edges.json"
                if n.exists() and e.exists():
                    pairs.append((n, e, f"news/{sub.name}"))

    return pairs


# --------------------------------------------------------------------------
# Normalisation + merging
# --------------------------------------------------------------------------

def canonical_key(entity: str) -> str:
    """Loose key for cross-document actor matching.

    Strips:
      - Case (lowercase)
      - Parenthetical suffixes: 'X (Y)' -> 'X'
      - Trailing legal suffixes: 'X Corp.' / 'X GmbH' / 'X Ltd' -> 'X'
      - Non-alphanumeric chars
      - Leading articles 'the', 'a', 'an'

    The legal-suffix stripping matches what the '*' rewrite rule does at the
    top-level, which is important because if the rewrite fires on some
    source-forms (e.g. 'Allegro Merger Corp.') but not on parens-appended
    forms (e.g. 'Allegro Merger Corp. (Allegro)'), we would otherwise get two
    different canonical keys for the same actor -- and edges referring to
    the stripped form would fail to resolve to the node keyed on the
    parens form. Doing suffix-stripping here means both forms produce the
    same key regardless of which rewrites fire.
    """
    text = (entity or "").lower().strip()
    text = re.sub(r"\([^)]*\)", "", text)          # drop parentheticals
    # Trailing legal suffixes. Keep this list in sync with the '*' rewrite
    # rule that does the same thing.
    text = re.sub(
        r",?\s+(ltd\.?|limited|gmbh|llc|inc\.?|incorporated|corp\.?|corporation"
        r"|s\.a\.|sas|s\.r\.l\.|ag|kg|kgaa|pty ltd|pte ltd|bv|nv|oy|ab|spa|plc"
        r"|kk|kft|sa|sl|srl|sro|asa|holdings|holding)\s*$",
        "", text
    )
    text = re.sub(r"[^a-z0-9]+", " ", text)         # punct -> space
    text = re.sub(r"\b(the|a|an)\b", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def choose_better_actor(a: dict, b: dict) -> dict:
    """Pick the more confident actor record when two sources disagree.

    Preference order:
      1. classification_needs_review = False
      2. helix != 'Unknown'
      3. longer occurrence_sentence (proxy for richer context)
    """
    def score(rec: dict) -> tuple:
        return (
            0 if rec.get("classification_needs_review") else 1,
            0 if rec.get("helix") in (None, "", "Unknown") else 1,
            len(str(rec.get("occurrence_sentence", ""))),
        )
    return a if score(a) >= score(b) else b


def merge_nodes(
    all_nodes: list[tuple[dict, str]],   # (node, source_label)
    rewrites: dict,
    country_lookup: dict | None = None,
) -> tuple[list[dict], dict]:
    """Merge nodes across sources. Returns (merged_nodes, diagnostics).

    `country_lookup` (from load_source_countries) adds `source_countries`:
    the union of the ISO country codes of every source the actor appears in.
    """
    rewrite_log: Counter = Counter()
    helix_conflicts: list[dict] = []
    helix_overrides_applied: list[dict] = []
    dropped_log: Counter = Counter()  # rule_used -> count of dropped actors

    # First pass: apply rewrites in place (on a copy). Some rewrites are
    # drops (apply_rewrite returns None); those actors are removed entirely
    # and their canonical keys recorded so we can also drop edges touching
    # them later. Dropped keys are SOURCE-SCOPED -- (source_document, key) --
    # because drop rules are source-dependent: "government" is dropped in a
    # doc with no per-source rule but renamed (e.g. to a country government)
    # in a doc that has one, and a drop in one source must never remove the
    # correctly rewritten edges of another. The source part is
    # source_scope_key(src): PDF names compare case-insensitively (same
    # document), URLs exactly.
    rewritten: list[tuple[dict, str]] = []
    dropped_keys: set[tuple[str, str]] = set()
    for node, label in all_nodes:
        node = dict(node)
        src = node.get("source_document", "")
        original = node.get("entity", "")
        new_entity, rule_used = apply_rewrite(original, src, rewrites)

        if new_entity is None:
            # Drop rule fired -- skip this node and remember its key so we
            # can prune edges touching it.
            if rule_used:
                dropped_log[rule_used] += 1
            dropped_keys.add((source_scope_key(src), canonical_key(original)))
            continue

        if rule_used and new_entity != original:
            rewrite_log[rule_used] += 1
            node["entity"] = new_entity
            node["_rewritten_from"] = original
            # Also rewrite the canonical_actor_key so edges match cleanly later.
            node["canonical_actor_key"] = canonical_key(new_entity)
        rewritten.append((node, label))

    # Second pass: group by canonical key, merge groups.
    groups: dict[str, list[tuple[dict, str]]] = defaultdict(list)
    for node, label in rewritten:
        key = canonical_key(node.get("entity", ""))
        if not key:
            continue
        groups[key].append((node, label))

    merged: list[dict] = []
    for key, members in sorted(groups.items()):
        # Choose the best record as the base.
        base = members[0][0]
        for node, _label in members[1:]:
            base = choose_better_actor(base, node)
        base = dict(base)

        # Merge collections across all members.
        all_aliases: set[str] = set()
        all_pages: set = set()
        all_mentions: list[dict] = []
        source_documents: set[str] = set()
        source_labels: set[str] = set()
        helixes_seen: set[str] = set()
        countries: set[str] = set()

        for node, label in members:
            source_labels.add(label)
            sd = node.get("source_document")
            if sd:
                source_documents.add(sd)
                if country_lookup:
                    countries.update(countries_for_source(sd, country_lookup))
            for a in node.get("aliases", []) or []:
                if a:
                    all_aliases.add(a)
            for p in node.get("pages", []) or []:
                all_pages.add(p)
            # Mentions: keep raw if present, otherwise synthesise from the node itself.
            existing_mentions = node.get("mentions") or []
            if existing_mentions:
                all_mentions.extend(existing_mentions)
            else:
                all_mentions.append({
                    "entity": node.get("entity", ""),
                    "page": node.get("page"),
                    "role_in_text": node.get("role_in_text", ""),
                    "occurrence_sentence": node.get("occurrence_sentence", ""),
                    "source_document": sd or "",
                })
            h = node.get("helix")
            if h:
                helixes_seen.add(h)

        # Apply country/region helix override. Countries and sub-national
        # regions are Government by definition; this corrects the cases where
        # cross-source resolution picked up an "Industry context" mention and
        # mis-classified the country itself. We override BEFORE the conflict
        # is logged so the chosen_helix recorded in merge_report.json shows
        # the corrected value.
        entity_lower = (base.get("entity") or "").lower()
        original_helix_before_override = base.get("helix")
        if entity_lower in COUNTRY_GOVERNMENT_ACTORS:
            if base.get("helix") != "Government":
                base["helix"] = "Government"
                helix_overrides_applied.append({
                    "entity": base.get("entity"),
                    "canonical_actor_key": key,
                    "original_helix": original_helix_before_override,
                    "overridden_to": "Government",
                    "reason": "country_or_region",
                })

        if len(helixes_seen) > 1:
            helix_conflicts.append({
                "entity": base.get("entity"),
                "canonical_actor_key": key,
                "helixes": sorted(helixes_seen),
                "chosen_helix": base.get("helix"),
                "source_documents": sorted(source_documents),
            })

        base["canonical_actor_key"] = key
        base["aliases"] = sorted(all_aliases)
        base["pages"] = sorted(all_pages, key=lambda x: (isinstance(x, str), x))
        base["mentions"] = all_mentions
        base["source_documents"] = sorted(source_documents)
        if country_lookup is not None:
            base["source_countries"] = sorted(countries)
        base["_source_labels"] = sorted(source_labels)
        merged.append(base)

    merged.sort(key=lambda r: canonical_key(r.get("entity", "")))

    diagnostics = {
        "rewrites_applied": dict(rewrite_log),
        "actors_dropped": dict(dropped_log),
        "_dropped_keys": dropped_keys,  # used by merge_edges; not for JSON serialization
        "helix_conflicts": helix_conflicts,
        "helix_overrides_applied": helix_overrides_applied,
    }
    return merged, diagnostics


# Which relation labels are symmetric (undirected) vs directional.
# Symmetric: (A, B, label) and (B, A, label) collapse to one edge.
# Directional: (A, B, label) and (B, A, label) stay as two edges.
SYMMETRIC_RELATIONS = {
    "networking",
    "collaboration_conflict_moderation",
    "no_explicit_relation",
}
DIRECTIONAL_RELATIONS = {
    "technology_transfer",
    "collaborative_leadership",
    "substitution",
}


def merge_edges(
    all_edges: list[tuple[dict, str]],
    rewrites: dict,
    merged_nodes: list[dict],
    dropped_keys: set[tuple[str, str]] | None = None,
) -> list[dict]:
    """Collapse all edge mentions into one logical edge per
    (source_actor, target_actor, relation_label, directional) tuple.

    Each logical edge carries an `occurrences` list -- every (source_document,
    page, sentence, date, confidence) where this relation was extracted. The
    UI renders one line per logical edge but can show "this connection
    appears in N sources" via the occurrences list.

    For symmetric relations (networking, etc.), (A, B) and (B, A) collapse to
    the same logical edge; the pair is stored alphabetically for stability.
    For directional relations (technology_transfer, etc.), the direction is
    preserved.

    Also resolves source/target actor names to merged canonical keys.
    Edges touching an actor in `dropped_keys` (returned from merge_nodes) are
    removed -- these are the actors a drop rule removed. `dropped_keys` holds
    (source_scope_key(source_document), canonical_key) pairs, so the check
    only applies to edges from the same source document that dropped the
    actor (PDF names compared case-insensitively, URLs exactly).
    """
    dropped_keys = dropped_keys or set()
    # Build alias -> canonical_actor_key lookup from merged nodes.
    alias_to_key: dict[str, str] = {}
    for node in merged_nodes:
        key = node["canonical_actor_key"]
        for name in [node.get("entity", "")] + list(node.get("aliases") or []):
            ck = canonical_key(name)
            if ck:
                alias_to_key[ck] = key

    def resolve_key(name: str) -> str:
        ck = canonical_key(name)
        return alias_to_key.get(ck, ck)

    # First pass: apply rewrites and key resolution to every input edge.
    # An edge is dropped if either endpoint was matched by a drop rule, or
    # if either endpoint's canonical key matches an actor that was dropped
    # in the node pass (e.g. "Government" got dropped on a website source).
    rewritten: list[dict] = []
    for edge, _label in all_edges:
        edge = dict(edge)
        src = edge.get("source_document", "")
        scope = source_scope_key(src)
        endpoint_dropped = False
        for field in ("source_actor", "target_actor"):
            original = edge.get(field, "")
            new_name, _rule = apply_rewrite(original, src, rewrites)
            if new_name is None:
                # Drop rule fired on this endpoint -- discard the whole edge.
                endpoint_dropped = True
                break
            edge[field] = new_name
            # Also defend against the node pass having dropped this key in
            # the SAME source document under a spelling the edge-side regex
            # didn't match (e.g. node "The Government" dropped, edge endpoint
            # "Government." kept). Scoped to this edge's source document: a
            # drop elsewhere must not discard an endpoint this source renamed.
            if (scope, canonical_key(original)) in dropped_keys:
                endpoint_dropped = True
                break
        if endpoint_dropped:
            continue

        edge["source_actor_key"] = resolve_key(edge.get("source_actor", ""))
        edge["target_actor_key"] = resolve_key(edge.get("target_actor", ""))

        # Belt-and-braces: also drop if the resolved keys ended up in
        # dropped_keys (covers the case where both an edge endpoint and a
        # node share the same canonical name but the drop rule only matched
        # via the node pass).
        if ((scope, edge["source_actor_key"]) in dropped_keys or
                (scope, edge["target_actor_key"]) in dropped_keys):
            continue

        # Drop edges that would self-loop after rewriting (e.g. "We" + "Japan"
        # both rewritten to "Japan").
        if edge["source_actor_key"] and edge["source_actor_key"] == edge["target_actor_key"]:
            continue
        rewritten.append(edge)

    # Second pass: group into logical edges.
    # Key shape:
    #   directional: ("dir", source_key, target_key, label)
    #   symmetric:   ("sym", min(s,t), max(s,t), label)
    # The `directional` boolean is also recorded on the output for the UI.
    grouped: dict[tuple, dict] = {}
    for edge in rewritten:
        s = edge.get("source_actor_key", "")
        t = edge.get("target_actor_key", "")
        if not s or not t:
            continue
        label = edge.get("relation_label", "no_explicit_relation")
        is_directional = label in DIRECTIONAL_RELATIONS

        if is_directional:
            group_key = ("dir", s, t, label)
            canon_s, canon_t = s, t
            canon_src_name = edge.get("source_actor", "")
            canon_tgt_name = edge.get("target_actor", "")
        else:
            # Stable ordering: alphabetical by key. Picks one of the two
            # actor names as the canonical "source" side for display, but
            # the UI should treat both ends equivalently.
            if s <= t:
                canon_s, canon_t = s, t
                canon_src_name = edge.get("source_actor", "")
                canon_tgt_name = edge.get("target_actor", "")
            else:
                canon_s, canon_t = t, s
                canon_src_name = edge.get("target_actor", "")
                canon_tgt_name = edge.get("source_actor", "")
            group_key = ("sym", canon_s, canon_t, label)

        occurrence = {
            "source_document": edge.get("source_document", ""),
            "page": edge.get("page"),
            "interaction_phrase": edge.get("interaction_phrase", ""),
            "occurrence_sentence": edge.get("occurrence_sentence", ""),
            "source_date": edge.get("source_date", ""),
            "relation_label_confidence": edge.get("relation_label_confidence", ""),
            # Preserve the original direction so the UI can show "X did Y to Z"
            # even when the logical edge is stored canonically.
            "source_actor": edge.get("source_actor", ""),
            "target_actor": edge.get("target_actor", ""),
            # Helix + functional space come from the per-doc helix.py step. Each
            # occurrence keeps its own values because the same actor may be
            # classified differently across docs (cross-doc helix conflicts are
            # tracked in merge_report.json). Edge-level aggregates are computed
            # below from these per-occurrence values.
            "source_helix": edge.get("source_helix", ""),
            "target_helix": edge.get("target_helix", ""),
            "helix_pair": edge.get("helix_pair", ""),
            "functional_space": edge.get("functional_space", ""),
            "functional_space_needs_review": edge.get(
                "functional_space_needs_review", False
            ),
            "functional_space_review_reason": edge.get(
                "functional_space_review_reason", ""
            ),
        }
        # Country of the source document (joined in main() from
        # source_countries.json); only present when that join ran.
        if "source_country" in edge:
            occurrence["source_country"] = edge["source_country"]

        if group_key in grouped:
            grouped[group_key]["occurrences"].append(occurrence)
        else:
            grouped[group_key] = {
                "source_actor_key": canon_s,
                "target_actor_key": canon_t,
                "source_actor": canon_src_name,
                "target_actor": canon_tgt_name,
                "relation_label": label,
                "directional": is_directional,
                "occurrences": [occurrence],
            }

    # Deduplicate occurrences within each logical edge (same source_document
    # + page + sentence is the same fact picked up twice; collapse).
    for edge in grouped.values():
        seen: set = set()
        unique: list[dict] = []
        for occ in edge["occurrences"]:
            key = (
                str(occ.get("source_document", "")).strip(),
                str(occ.get("page", "")).strip(),
                (occ.get("occurrence_sentence", "") or "").strip().lower(),
            )
            if key in seen:
                continue
            seen.add(key)
            unique.append(occ)
        edge["occurrences"] = unique

        # Convenience aggregates for the UI / source-filter:
        #  - source_documents: list of unique source docs (in order of first appearance)
        #  - occurrence_count: how many distinct mentions
        #  - first_seen / last_seen: earliest and latest dated occurrence
        srcs_seen: list[str] = []
        seen_set: set = set()
        dates: list[str] = []
        countries: set[str] = set()
        has_country_join = False
        for occ in unique:
            if "source_country" in occ:
                has_country_join = True
                countries.update(occ["source_country"])
            sd = occ.get("source_document", "")
            if sd and sd not in seen_set:
                seen_set.add(sd)
                srcs_seen.append(sd)
            d = occ.get("source_date", "")
            if d:
                dates.append(d)
        edge["source_documents"] = srcs_seen
        if has_country_join:
            edge["source_countries"] = sorted(countries)
        edge["occurrence_count"] = len(unique)
        if dates:
            edge["first_seen"] = min(dates)
            edge["last_seen"] = max(dates)

        # Aggregate helix and functional_space across occurrences. Most common
        # value wins, with a tie-break preferring non-empty / non-Unknown. The
        # per-occurrence values are still preserved in `occurrences[]` for
        # anyone who wants source-by-source detail.
        def _most_common_nonempty(values: list[str]) -> str:
            counts: Counter = Counter(v for v in values if v)
            if not counts:
                return ""
            # Prefer non-"Unknown" when counts are equal.
            best = counts.most_common()
            top_count = best[0][1]
            top_tied = [v for v, c in best if c == top_count]
            non_unknown = [v for v in top_tied if v.lower() != "unknown"]
            return (non_unknown or top_tied)[0]

        edge["source_helix"] = _most_common_nonempty(
            [o.get("source_helix", "") for o in unique]
        )
        edge["target_helix"] = _most_common_nonempty(
            [o.get("target_helix", "") for o in unique]
        )
        edge["helix_pair"] = _most_common_nonempty(
            [o.get("helix_pair", "") for o in unique]
        )
        edge["functional_space"] = _most_common_nonempty(
            [o.get("functional_space", "") for o in unique]
        )
        # Rename Luis's verbose combined label. Same-helix IS Luis's own category
        # ("Intra-helix"), distinct from Unknown (data gap). The old per-doc data
        # uses the compound label; we normalize here so downstream sees just
        # "Intra-helix".
        if edge["functional_space"] == "Intra-helix / Not classified":
            edge["functional_space"] = "Intra-helix"
        # needs_review is true if ANY occurrence flagged it -- conservative.
        edge["functional_space_needs_review"] = any(
            o.get("functional_space_needs_review") for o in unique
        )

    return sorted(
        grouped.values(),
        key=lambda e: (e["source_actor_key"], e["target_actor_key"], e["relation_label"]),
    )


SYMMETRIC_RELATIONS_DOC = SYMMETRIC_RELATIONS  # exported for tests / introspection
DIRECTIONAL_RELATIONS_DOC = DIRECTIONAL_RELATIONS


def compute_layout(
    merged_nodes: list[dict],
    merged_edges: list[dict],
    scale: float = 3000.0,
) -> dict[str, dict[str, float]]:
    """Lay out the merged graph using networkx spring layout per connected
    component, then arrange components spatially so they don't overlap.

    Returns a {canonical_actor_key: {"x": ..., "y": ...}} map suitable for
    direct attachment to nodes. The frontend (vis-network) uses these as
    static positions when showing the full network.

    Layout philosophy:
      - One spring_layout per connected component (matches the look of the
        old per-component frontend layout the user prefers).
      - Edge weight = log(1 + occurrence_count). Well-attested relations
        pull their endpoints closer.
      - Components arranged in a spiral by size (largest at center).
      - Singletons clustered in a separate ring at the outer edge.
    """
    try:
        import networkx as nx
    except ImportError:
        print("WARNING: networkx not installed; skipping layout computation. "
              "Run: pip install networkx")
        return {}

    import math

    # Build the graph. Determinism: spring_layout's seeded initial positions
    # are assigned in node-iteration order, and networkx subgraph views of a
    # small component iterate in Python set order (hash-randomised per
    # process). So everything below is inserted in sorted order, components
    # are tie-broken by their smallest key, and each component is copied into
    # a fresh graph built from sorted nodes/edges before it is laid out.
    G = nx.Graph()
    node_keys = sorted({n["canonical_actor_key"] for n in merged_nodes if n.get("canonical_actor_key")})
    G.add_nodes_from(node_keys)

    pair_weights: dict[tuple[str, str], list[float]] = {}
    for edge in merged_edges:
        s = edge.get("source_actor_key", "")
        t = edge.get("target_actor_key", "")
        if not s or not t or s == t:
            continue
        # Multiple logical edges between same pair (e.g. different relation
        # labels): sum weights so the spring force adds up.
        pair = (s, t) if s < t else (t, s)
        pair_weights.setdefault(pair, []).append(math.log(1 + edge.get("occurrence_count", 1)))
    for (s, t) in sorted(pair_weights):
        # Sum in sorted order so float addition order is fixed as well.
        G.add_edge(s, t, weight=sum(sorted(pair_weights[(s, t)])))

    # Sort components by size, largest first; ties by smallest member key.
    components = sorted(
        (sorted(c) for c in nx.connected_components(G)),
        key=lambda c: (-len(c), c[0]),
    )

    positions: dict[str, dict[str, float]] = {}
    connected = [c for c in components if len(c) > 1]
    singletons = [c for c in components if len(c) == 1]

    # Lay out each multi-node component independently, then offset.
    # Use a spiral arrangement: component i goes to angle (i * 2.4) radians
    # at radius proportional to sqrt of accumulated previous-component sizes.
    cumulative_radius = 0.0
    for i, component in enumerate(connected):
        subgraph = nx.Graph()
        subgraph.add_nodes_from(component)  # already sorted
        subgraph.add_edges_from(
            sorted((min(u, v), max(u, v), d) for u, v, d in G.subgraph(component).edges(data=True))
        )
        size = len(component)
        # spring_layout: k controls optimal distance between nodes; larger
        # graphs need larger k so the layout doesn't compress.
        k = 1.0 / math.sqrt(size) if size > 1 else None
        try:
            sub_positions = nx.spring_layout(
                subgraph,
                k=k,
                iterations=80 if size < 100 else 50,
                weight="weight",
                seed=42,  # deterministic across runs
            )
        except Exception as exc:
            print(f"WARNING: layout failed for component {i} (size {size}): {exc}")
            continue

        # Scale to roughly fit the component in a box proportional to its size.
        component_scale = scale * math.sqrt(size) / 8.0
        # Component center: spiral outward by index.
        if i == 0:
            center_x, center_y = 0.0, 0.0
        else:
            angle = i * 2.4
            cumulative_radius += scale * 0.6 * math.sqrt(size) / 8.0
            center_x = cumulative_radius * math.cos(angle)
            center_y = cumulative_radius * math.sin(angle)

        for key, (nx_x, nx_y) in sub_positions.items():
            positions[key] = {
                "x": center_x + nx_x * component_scale,
                "y": center_y + nx_y * component_scale,
            }

    # Singletons: arrange in a grid in the outer ring, well clear of the main
    # component blob.
    if singletons:
        # Determine outer radius based on what we've already placed.
        max_existing = 0.0
        for p in positions.values():
            d = math.hypot(p["x"], p["y"])
            if d > max_existing:
                max_existing = d
        outer_radius = max(max_existing * 1.4, scale * 1.5)

        cols = max(8, int(math.sqrt(len(singletons))))
        spacing = scale * 0.08
        for i, component in enumerate(singletons):
            key = component[0]
            # Place in two columns far left and far right, alternating.
            side = -1 if i % 2 == 0 else 1
            row = i // 2
            x = side * outer_radius + side * (row % cols) * spacing
            y = (row // cols - len(singletons) // (cols * 4)) * spacing
            positions[key] = {"x": x, "y": y}

    return positions


# --------------------------------------------------------------------------
# Fixtures (manually-injected actors and edges)
# --------------------------------------------------------------------------

# Inlined from helix.py so merge_all.py has no runtime dependency on it.
# Keep in sync with helix.functional_space_for_pair -- both encode Luis's
# framework mapping.
def _functional_space_for_pair(source_helix: str, target_helix: str) -> str:
    pair = frozenset([source_helix or "Unknown", target_helix or "Unknown"])
    if "Unknown" in pair:
        return "Unknown"
    if "Civil Society" in pair:
        return "Public"
    if len(pair) == 1:
        return "Intra-helix"
    if pair == frozenset(["Academia", "Government"]):
        return "Knowledge"
    if pair in {
        frozenset(["Academia", "Industry"]),
        frozenset(["Academia", "Intermediary"]),
        frozenset(["Industry", "Intermediary"]),
    }:
        return "Innovation"
    if pair in {
        frozenset(["Government", "Industry"]),
        frozenset(["Government", "Intermediary"]),
    }:
        return "Consensus"
    return "Unknown"


def load_fixtures(path: Path) -> dict:
    """Load the manual-fixtures file. Returns {} if the file doesn't exist.

    The fixtures file lets you inject actors and edges that don't come from
    any source document -- e.g. IDP supervisors, co-authors, or credits.
    See merge_fixtures.json for the schema.
    """
    path = Path(path)
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"WARNING: could not parse {path}: {exc}")
        return {}
    # Only the "nodes" and "edges" arrays are functional -- everything else
    # is documentation.
    return {
        "nodes": raw.get("nodes", []) or [],
        "edges": raw.get("edges", []) or [],
    }


def inject_fixtures(
    fixtures: dict,
    merged_nodes: list[dict],
    merged_edges: list[dict],
    fixture_source_tag: str = "Manual Fixtures",
) -> dict:
    """Inject fixture actors and edges into the merged output in place.

    Fixtures are for actors NOT already in the extracted data. If a fixture
    actor's canonical_key matches an existing merged node, the fixture is
    skipped with a warning. If a fixture edge references an endpoint that
    resolves to no node, the edge is skipped with a warning.

    Auto-computed for fixture actors:
      - canonical_actor_key (from entity)
      - source_documents (a fake identifier so the UI knows where it came from)
      - defaults for helix/sphere/r_and_d if not provided

    Auto-computed for fixture edges:
      - source_actor_key, target_actor_key (canonical lookup)
      - source_helix, target_helix, helix_pair, functional_space (from the
        resolved endpoint nodes -- consistent with Luis's framework)
      - occurrences (a single stub occurrence so the UI has something to show)
      - directional flag (from the same SYMMETRIC_RELATIONS / DIRECTIONAL_RELATIONS
        sets used by merge_edges)

    Returns a diagnostics dict with counts of injected/skipped nodes and edges.
    """
    diagnostics = {
        "nodes_injected": 0,
        "nodes_skipped_already_exists": [],
        "edges_injected": 0,
        "edges_skipped_missing_endpoint": [],
        "edges_skipped_already_exists": [],
    }

    # Index existing nodes by canonical_key for O(1) lookup + collision check.
    node_by_key: dict[str, dict] = {
        n["canonical_actor_key"]: n
        for n in merged_nodes
        if n.get("canonical_actor_key")
    }
    # Also index by every alias's canonical_key so fixture edges can reference
    # actors by any known name and still resolve correctly.
    alias_to_key: dict[str, str] = {}
    for n in merged_nodes:
        key = n["canonical_actor_key"]
        for name in [n.get("entity", "")] + list(n.get("aliases") or []):
            ck = canonical_key(name)
            if ck:
                alias_to_key[ck] = key

    # Index existing edges by the same (source_key, target_key, relation,
    # directional) tuple that merge_edges uses -- so we can detect fixture
    # edges that would duplicate a real one.
    def _edge_key(edge: dict) -> tuple:
        s = edge.get("source_actor_key", "")
        t = edge.get("target_actor_key", "")
        label = edge.get("relation_label", "")
        directional = edge.get("directional", False)
        if directional:
            return ("dir", s, t, label)
        else:
            lo, hi = (s, t) if s <= t else (t, s)
            return ("sym", lo, hi, label)

    existing_edge_keys: set[tuple] = {_edge_key(e) for e in merged_edges}

    # ---- Inject nodes ----
    for fixture_node in fixtures.get("nodes", []):
        entity = (fixture_node.get("entity") or "").strip()
        if not entity:
            print(f"WARNING: fixture node with empty entity, skipping")
            continue

        key = canonical_key(entity)
        if not key:
            print(f"WARNING: fixture node {entity!r} produced empty canonical_key, skipping")
            continue

        if key in node_by_key:
            existing = node_by_key[key]
            diagnostics["nodes_skipped_already_exists"].append({
                "fixture_entity": entity,
                "existing_entity": existing.get("entity"),
                "canonical_key": key,
            })
            continue

        # Build the injected node record. Match the field set of a normal
        # merged node so the UI treats it uniformly.
        injected = {
            "entity": entity,
            "canonical_actor_key": key,
            "category": fixture_node.get("category", "Unknown"),
            "role_in_text": fixture_node.get("role_in_text", ""),
            "helix": fixture_node.get("helix", "Unknown"),
            "sphere": fixture_node.get("sphere", "Unknown"),
            "r_and_d": fixture_node.get("r_and_d", "Assessed"),
            "confidence": fixture_node.get("confidence", "high"),
            "aliases": [entity],
            "pages": [],
            "mentions": [],
            "source_documents": [fixture_source_tag],
            "_source_labels": [fixture_source_tag],
            # Route these actors through the UI's normal machinery.
            "classification_needs_review": False,
            "classification_review_reason": "",
            "_is_fixture": True,
        }
        merged_nodes.append(injected)
        node_by_key[key] = injected
        alias_to_key[key] = key
        diagnostics["nodes_injected"] += 1

    # ---- Inject edges ----
    for fixture_edge in fixtures.get("edges", []):
        source_name = (fixture_edge.get("source_actor") or "").strip()
        target_name = (fixture_edge.get("target_actor") or "").strip()
        relation = fixture_edge.get("relation_label", "no_explicit_relation")
        if not source_name or not target_name:
            print(f"WARNING: fixture edge missing source or target, skipping: "
                  f"{source_name!r} -> {target_name!r}")
            continue

        source_key = alias_to_key.get(canonical_key(source_name))
        target_key = alias_to_key.get(canonical_key(target_name))
        if not source_key or not target_key:
            diagnostics["edges_skipped_missing_endpoint"].append({
                "source_actor": source_name,
                "target_actor": target_name,
                "source_resolved": source_key,
                "target_resolved": target_key,
            })
            continue

        # Skip if this exact edge already exists (from a real source or a
        # previous fixture injection).
        directional_for_key = relation in DIRECTIONAL_RELATIONS
        if directional_for_key:
            existing_key = ("dir", source_key, target_key, relation)
        else:
            lo, hi = (source_key, target_key) if source_key <= target_key else (target_key, source_key)
            existing_key = ("sym", lo, hi, relation)
        if existing_key in existing_edge_keys:
            diagnostics["edges_skipped_already_exists"].append({
                "source_actor": source_name,
                "target_actor": target_name,
                "relation_label": relation,
            })
            continue
        existing_edge_keys.add(existing_key)

        # Look up the resolved endpoint nodes so we can copy helix values.
        # (Fixture edges are auto-classified by Luis's framework, not by the
        # user -- we don't trust the fixture author to compute functional_space.)
        source_node = node_by_key[source_key]
        target_node = node_by_key[target_key]
        source_helix = source_node.get("helix", "Unknown")
        target_helix = target_node.get("helix", "Unknown")
        directional = relation in DIRECTIONAL_RELATIONS

        # Canonical ordering for symmetric edges, matching merge_edges().
        if not directional and source_key > target_key:
            source_key, target_key = target_key, source_key
            source_name, target_name = target_name, source_name
            source_helix, target_helix = target_helix, source_helix

        occurrence = {
            "source_document": fixture_source_tag,
            "page": None,
            "interaction_phrase": fixture_edge.get("interaction_phrase", ""),
            "occurrence_sentence": fixture_edge.get("occurrence_sentence", ""),
            "source_date": "",
            "relation_label_confidence": fixture_edge.get(
                "relation_label_confidence", "high"
            ),
            "source_actor": source_name,
            "target_actor": target_name,
            "source_helix": source_helix,
            "target_helix": target_helix,
            "helix_pair": f"{source_helix}\u2013{target_helix}",
            "functional_space": _functional_space_for_pair(source_helix, target_helix),
            "functional_space_needs_review": False,
            "functional_space_review_reason": "",
        }

        injected_edge = {
            "source_actor_key": source_key,
            "target_actor_key": target_key,
            "source_actor": source_name,
            "target_actor": target_name,
            "relation_label": relation,
            "directional": directional,
            "occurrences": [occurrence],
            "source_documents": [fixture_source_tag],
            "occurrence_count": 1,
            "source_helix": source_helix,
            "target_helix": target_helix,
            "helix_pair": f"{source_helix}\u2013{target_helix}",
            "functional_space": _functional_space_for_pair(source_helix, target_helix),
            "functional_space_needs_review": False,
            "_is_fixture": True,
        }
        merged_edges.append(injected_edge)
        diagnostics["edges_injected"] += 1

    return diagnostics


# --------------------------------------------------------------------------
# Writing combined_*.json (split into parts above the size limit)
# --------------------------------------------------------------------------
# GitHub rejects files over 100 MB. A combined list whose JSON is larger than
# MAX_COMBINED_FILE_BYTES (UTF-8) is written as combined_<kind>.part1.json,
# .part2.json, ... of about equal size. Every part is a JSON array; the parts
# concatenated in order give the full list. The number of parts follows from
# the size. combined_manifest.json names the files in order, with a content
# version (used by the UI as a cache-busting query) and the record count.

MAX_COMBINED_FILE_BYTES = 80 * 1024 * 1024
COMBINED_KINDS = ("nodes", "edges")
COMBINED_MANIFEST = "combined_manifest.json"
# The only file names the stale-file cleanup may delete.
_COMBINED_FILE_RE = re.compile(r"^combined_(?:nodes|edges)(?:\.part\d+)?\.json$")


def _dump_json(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _chunk_by_size(items: list, sizes: list[int], n_parts: int) -> list[list]:
    """Cut items into at most n_parts contiguous runs of about equal byte size.

    Each cut goes at the item edge nearest to the next k * total/n_parts mark.
    """
    target = sum(sizes) / n_parts
    chunks: list[list] = []
    start, running = 0, 0
    for i, size in enumerate(sizes):
        mark = target * (len(chunks) + 1)
        if len(chunks) < n_parts - 1 and running + size >= mark:
            cut = i if i > start and mark - running < running + size - mark else i + 1
            chunks.append(items[start:cut])
            start = cut
        running += size
    if start < len(items):
        chunks.append(items[start:])
    return chunks


def split_combined(kind: str, items: list,
                   limit: int = MAX_COMBINED_FILE_BYTES) -> list[tuple[str, str]]:
    """Serialize one combined list as [(filename, json_text), ...].

    One file (combined_<kind>.json) if the JSON fits in `limit` bytes,
    otherwise the fewest combined_<kind>.partN.json files that each fit.
    """
    text = _dump_json(items)
    total = _utf8_len(text)
    if total <= limit:
        return [(f"combined_{kind}.json", text)]

    sizes = [_utf8_len(_dump_json(item)) for item in items]
    n_parts = math.ceil(total / limit)
    while n_parts <= len(items):
        texts = [_dump_json(chunk) for chunk in _chunk_by_size(items, sizes, n_parts)]
        if all(_utf8_len(t) <= limit for t in texts):
            return [(f"combined_{kind}.part{i}.json", t) for i, t in enumerate(texts, 1)]
        n_parts += 1
    raise ValueError(f"combined_{kind}: a single record exceeds {limit} bytes; cannot split")


def remove_stale_combined(directory: Path, keep: set[str]) -> None:
    """Delete combined_{nodes,edges}[.partN].json files not named in `keep`."""
    for path in sorted(directory.iterdir()):
        if _COMBINED_FILE_RE.match(path.name) and path.name not in keep:
            path.unlink()
            print(f"Removed stale {path}")


def write_combined(out_dir: Path, lists: dict[str, list],
                   limit: int = MAX_COMBINED_FILE_BYTES) -> dict:
    """Write combined_<kind> file(s) and the manifest; remove stale files.

    New files are written before stale ones are removed. Returns the manifest.
    """
    files = {kind: split_combined(kind, lists[kind], limit) for kind in COMBINED_KINDS}
    digest = hashlib.sha256()
    for kind in COMBINED_KINDS:
        for name, text in files[kind]:
            (out_dir / name).write_text(text, encoding="utf-8")
            digest.update(text.encode("utf-8"))
            print(f"Wrote {out_dir / name}")
    manifest = {"version": digest.hexdigest()[:16]}
    for kind in COMBINED_KINDS:
        manifest[kind] = {"files": [name for name, _ in files[kind]],
                          "count": len(lists[kind])}
    (out_dir / COMBINED_MANIFEST).write_text(_dump_json(manifest) + "\n", encoding="utf-8")
    print(f"Wrote {out_dir / COMBINED_MANIFEST}")
    remove_stale_combined(out_dir, {name for kind in COMBINED_KINDS
                                    for name in manifest[kind]["files"]})
    return manifest


# --------------------------------------------------------------------------
# Publishing (copy combined_*.json to the UI's data directory)
# --------------------------------------------------------------------------

def publish_to_ui(out_dir: Path, publish_dir: Path) -> None:
    """Copy the combined files listed in combined_manifest.json, and the
    manifest itself, to the UI data folder; then remove stale combined files
    there.

    Does not copy merge_report.json -- that's a development/audit artifact
    and doesn't belong on the public site.

    Creates publish_dir (and parents) if missing.
    """
    manifest_path = out_dir / COMBINED_MANIFEST
    if not manifest_path.exists():
        print(f"WARNING: {manifest_path} missing; nothing published.")
        return
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    filenames = [name for kind in COMBINED_KINDS for name in manifest[kind]["files"]]
    missing = [name for name in filenames if not (out_dir / name).exists()]
    if missing:
        print(f"WARNING: {', '.join(missing)} missing in {out_dir}; nothing published.")
        return
    publish_dir.mkdir(parents=True, exist_ok=True)
    for filename in filenames + [COMBINED_MANIFEST]:
        shutil.copy2(out_dir / filename, publish_dir / filename)
        print(f"Published {filename} -> {publish_dir / filename}")
    remove_stale_combined(publish_dir, set(filenames))


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=__doc__,
    )
    parser.add_argument(
        "--rewrites", default=DEFAULT_REWRITE_FILE,
        help=f"Path to rewrite map JSON (default: {DEFAULT_REWRITE_FILE} next to this script).",
    )
    parser.add_argument(
        "--out", default="merged_outputs",
        help="Output directory (default: merged_outputs/).",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Print what would be done; don't write any files.",
    )
    parser.add_argument(
        "--no-publish", action="store_true",
        help="Skip copying combined_*.json to the UI data directory. "
             "Useful when iterating on merge logic without touching deployed data.",
    )
    parser.add_argument(
        "--publish-to", default=None,
        help="Directory to publish combined_*.json into. "
             "Defaults to <repo_root>/docs/data/ (relative to the pipeline/ folder). "
             "Use --no-publish to skip publishing entirely.",
    )
    parser.add_argument(
        "--fixtures", default=DEFAULT_FIXTURES_FILE,
        help=f"Path to manually-injected actors/edges JSON "
             f"(default: {DEFAULT_FIXTURES_FILE} next to this script). "
             f"If the file doesn't exist, no fixtures are injected.",
    )
    parser.add_argument(
        "--no-fixtures", action="store_true",
        help="Skip loading manual fixtures entirely.",
    )
    parser.add_argument(
        "--source-countries", default=DEFAULT_SOURCE_COUNTRIES_FILE,
        help=f"Source -> country lookup written by tag_countries.py "
             f"(default: {DEFAULT_SOURCE_COUNTRIES_FILE} next to this script). "
             f"If missing, no source_country fields are added.",
    )
    args = parser.parse_args()

    root = Path(__file__).parent.resolve()
    rewrites_path = root / args.rewrites if not Path(args.rewrites).is_absolute() else Path(args.rewrites)
    rewrites = load_rewrites(rewrites_path)

    if args.no_fixtures:
        fixtures = {}
        fixtures_path = None
    else:
        fixtures_path = (
            root / args.fixtures
            if not Path(args.fixtures).is_absolute()
            else Path(args.fixtures)
        )
        fixtures = load_fixtures(fixtures_path)

    pairs = find_output_pairs(root)
    if not pairs:
        sys.exit(
            "No 5_nodes.json / 5_edges.json pairs found under pdf_outputs/, site_outputs/, or news_outputs/.\n"
            "Run the per-document pipelines first."
        )

    print(f"Found {len(pairs)} source(s):")
    for _n, _e, label in pairs:
        print(f"  - {label}")

    all_nodes: list[tuple[dict, str]] = []
    all_edges: list[tuple[dict, str]] = []
    for nodes_path, edges_path, label in pairs:
        try:
            nodes = json.loads(nodes_path.read_text(encoding="utf-8"))
            edges = json.loads(edges_path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"  WARNING: skipping {label} due to read/parse error: {e}")
            continue
        for n in nodes:
            all_nodes.append((n, label))
        for e in edges:
            all_edges.append((e, label))

    print(f"\nLoaded {len(all_nodes)} node records and {len(all_edges)} edge records.")

    # Load the news manifest (URL -> {date, title, slug}) so we can attach
    # article dates to each raw edge before they're grouped into occurrences.
    # Done before merge_edges so the dates flow into the occurrences list
    # naturally, and we can compute first_seen / last_seen per logical edge.
    news_manifest_path = root / "news_outputs" / "manifest.json"
    if news_manifest_path.exists():
        try:
            news_manifest = json.loads(news_manifest_path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"WARNING: could not read {news_manifest_path}: {e}")
            news_manifest = {}
    else:
        news_manifest = {}

    if news_manifest:
        # Keyed by normalized URL (manifest URLs end in "/", source_document
        # values don't). The date prefers /YYYY/MM/DD/ in the URL over the
        # manifest's key-derived date -- see news_article_date().
        url_to_date = {
            normalize_source_url(url): news_article_date(url, meta.get("date", ""))
            for url, meta in news_manifest.items()
        }
        for raw_edge, _label in all_edges:
            d = url_to_date.get(normalize_source_url(raw_edge.get("source_document", "")))
            if d:
                raw_edge["source_date"] = d
    else:
        url_to_date = {}

    # Source-country join (source_countries.json, written by tag_countries.py):
    # every raw edge gets `source_country` (list of ISO alpha-2 codes, possibly
    # empty) which merge_edges carries into its occurrence; merged nodes and
    # edges get the union as `source_countries`.
    country_path = root / args.source_countries
    country_lookup = None
    if country_path.exists():
        country_lookup = load_source_countries(country_path)
        for raw_edge, _label in all_edges:
            raw_edge["source_country"] = countries_for_source(
                raw_edge.get("source_document", ""), country_lookup
            )
    else:
        print(f"NOTE: {country_path.name} not found; skipping source-country join "
              f"(run tag_countries.py to create it).")

    merged_nodes, diagnostics = merge_nodes(all_nodes, rewrites, country_lookup)
    merged_edges = merge_edges(
        all_edges, rewrites, merged_nodes,
        dropped_keys=diagnostics.get("_dropped_keys", set()),
    )

    # Inject the same dates onto merged nodes (each node's source_documents
    # gives a list of URLs/PDFs; intersect with the manifest to get dates).
    if url_to_date:
        for n in merged_nodes:
            sds = n.get("source_documents") or []
            dates = sorted({d for d in (url_to_date.get(normalize_source_url(sd)) for sd in sds) if d})
            if dates:
                n["source_dates"] = dates
                n["earliest_date"] = dates[0]
                n["latest_date"] = dates[-1]
        joined_nodes = sum(1 for n in merged_nodes if "source_dates" in n)
        joined_edges = sum(1 for e in merged_edges if "first_seen" in e)
        print(f"\nJoined article dates from news manifest: "
              f"{joined_nodes} nodes, {joined_edges} edges tagged.")
    if country_lookup is not None:
        print(f"Joined source countries: "
              f"{sum(1 for n in merged_nodes if n.get('source_countries'))} nodes, "
              f"{sum(1 for e in merged_edges if e.get('source_countries'))} edges "
              f"with >=1 country.")

    print(f"\nAfter merge: {len(merged_nodes)} unique actors, {len(merged_edges)} unique logical edges.")

    # Inject manual fixtures. These are actors and edges that don't come
    # from any source document -- see merge_fixtures.json. Done AFTER
    # cross-document merging (fixtures bypass rewrites) and BEFORE layout
    # (fixture nodes get positioned properly in the graph).
    fixture_diag = {"nodes_injected": 0, "edges_injected": 0,
                    "nodes_skipped_already_exists": [],
                    "edges_skipped_missing_endpoint": [],
                    "edges_skipped_already_exists": []}
    if fixtures.get("nodes") or fixtures.get("edges"):
        fixture_diag = inject_fixtures(fixtures, merged_nodes, merged_edges)
        print(f"\nManual fixtures ({fixtures_path.name if fixtures_path else 'inline'}):")
        print(f"  Injected {fixture_diag['nodes_injected']} node(s), "
              f"{fixture_diag['edges_injected']} edge(s)")
        for skipped in fixture_diag["nodes_skipped_already_exists"]:
            print(f"  Skipped node {skipped['fixture_entity']!r} -- already exists "
                  f"as {skipped['existing_entity']!r} (canonical: {skipped['canonical_key']!r})")
        for skipped in fixture_diag["edges_skipped_missing_endpoint"]:
            print(f"  Skipped edge {skipped['source_actor']!r} <-> "
                  f"{skipped['target_actor']!r} -- endpoint not found")
        for skipped in fixture_diag["edges_skipped_already_exists"]:
            print(f"  Skipped edge {skipped['source_actor']!r} <-> "
                  f"{skipped['target_actor']!r} ({skipped['relation_label']}) "
                  f"-- already exists")

    # Compute node positions via networkx spring layout (per connected
    # component). The frontend uses these as static coordinates for the full
    # network view, replacing the JS-side layout that produced cluttered
    # placements. Filtered subsets fall back to vis-network's live physics.
    print("\nComputing node layout via networkx...")
    layout = compute_layout(merged_nodes, merged_edges)
    if layout:
        for n in merged_nodes:
            pos = layout.get(n.get("canonical_actor_key", ""))
            if pos:
                n["x"] = round(pos["x"], 2)
                n["y"] = round(pos["y"], 2)
        placed = sum(1 for n in merged_nodes if "x" in n)
        print(f"Placed {placed}/{len(merged_nodes)} actors.")

    if diagnostics["rewrites_applied"]:
        print("\nRewrites applied:")
        for rule, n in sorted(diagnostics["rewrites_applied"].items(), key=lambda x: -x[1]):
            print(f"  {n:4d}x  {rule}")
    else:
        print("\nNo rewrites applied.")

    if diagnostics.get("actors_dropped"):
        total_dropped = sum(diagnostics["actors_dropped"].values())
        print(f"\nActors dropped: {total_dropped}")
        for rule, n in sorted(diagnostics["actors_dropped"].items(), key=lambda x: -x[1]):
            print(f"  {n:4d}x  {rule}")

    if diagnostics.get("helix_overrides_applied"):
        overrides = diagnostics["helix_overrides_applied"]
        print(f"\nHelix overrides applied (countries/regions forced to "
              f"Government): {len(overrides)}")
        for o in overrides[:10]:
            print(f"  - {o['entity']}: {o['original_helix']!r} -> "
                  f"{o['overridden_to']!r}")
        if len(overrides) > 10:
            print(f"  ... and {len(overrides) - 10} more (see merge_report.json)")

    if diagnostics["helix_conflicts"]:
        print(f"\nHelix conflicts (same actor classified differently across sources): "
              f"{len(diagnostics['helix_conflicts'])}")
        for c in diagnostics["helix_conflicts"][:10]:
            print(f"  - {c['entity']}: {c['helixes']} -> chose {c['chosen_helix']}")
        if len(diagnostics["helix_conflicts"]) > 10:
            print(f"  ... and {len(diagnostics['helix_conflicts']) - 10} more (see merge_report.json)")

    if args.dry_run:
        print("\n--dry-run: not writing files.")
        return

    out_dir = root / args.out if not Path(args.out).is_absolute() else Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    write_combined(out_dir, {"nodes": merged_nodes, "edges": merged_edges})
    # Strip the non-serializable internal set from diagnostics before writing.
    report_diagnostics = {k: v for k, v in diagnostics.items() if not k.startswith("_")}

    (out_dir / "merge_report.json").write_text(
        json.dumps({
            "source_count": len(pairs),
            "sources": [label for _, _, label in pairs],
            "input_node_records": len(all_nodes),
            "input_edge_records": len(all_edges),
            "output_unique_actors": len(merged_nodes),
            "output_unique_edges": len(merged_edges),
            "fixtures": fixture_diag,
            **report_diagnostics,
        }, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print(f"Wrote {out_dir / 'merge_report.json'}")

    # Publish to the UI data folder. Default target is <repo_root>/docs/data/
    # where repo_root is the parent of pipeline/. This is what the UI (both
    # local and GitHub Pages) fetches from.
    if args.no_publish:
        print("\n--no-publish: skipping copy to UI data directory.")
    else:
        if args.publish_to:
            publish_dir = Path(args.publish_to).resolve()
        else:
            repo_root = root.parent
            publish_dir = repo_root / "docs" / "data"
        print(f"\nPublishing to UI data directory: {publish_dir}")
        publish_to_ui(out_dir, publish_dir)

    print("\nDone. Open the frontend UI to explore the merged graph.")


if __name__ == "__main__":
    main()