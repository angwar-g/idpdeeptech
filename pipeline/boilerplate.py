"""Deterministic boilerplate stripping for crawled web pages.

Applied by feed_site.py and interactions_site.py to the crawl markdown BEFORE
chunking, so the LLM is not paid to read site navigation, cookie banners,
footers and "related articles" lists. Both scripts must call
strip_crawl_pages() on the same crawl in the same order: the function is pure
and deterministic, so they get identical text and identical chunk indices
(the `page` field of site/news records is the chunk index).

Public API
----------
    strip_crawl_pages(pages, *, log=print, data_dir=None) -> list[str]

    pages = [(url, markdown), ...] in sorted crawl-file order. Returns the
    stripped markdown per page (same order and length). Never raises; on an
    internal error the input is returned unchanged and the error is logged.
    Set PIPELINE_STRIP_BOILERPLATE=0 to disable stripping entirely.

Modes (chosen per crawl)
------------------------
article   A crawl with exactly one page (news batches run --max-pages 1).
          1. start at the first markdown H1 ("# Title") if the text before it
             holds little prose (< ARTICLE_MAX_PREFIX_PROSE chars), else at 0;
          2. cut at the first trailer marker after the start. With a host data
             file (boilerplate_data/<host>.json, built from existing crawls by
             tools/build_boilerplate_chrome.py) the host's learned markers are
             used; otherwise a generic list ("Related Articles", "Topics",
             "About the author", ...). A cut only happens when at
             least ARTICLE_MIN_BODY_PROSE chars and ARTICLE_MIN_BODY_SHARE of
             the region's prose lie before it (footers carry a lot of prose of
             their own: cookie text, bios, country selectors);
          3. inside the kept region drop: lines in the host's chrome set
             (lines that recur in >= min_df articles of that host), image-only
             lines and empty links.
site      A crawl with >= 2 pages (company sites). A line (whitespace-
          normalised) that appears on >= SITE_REPEAT_FRACTION of the pages
          (and on >= 2 pages) is site chrome: its first occurrence in the
          crawl is kept, every later occurrence is dropped. Nothing else is
          touched, so logo walls / partner lists that appear on one page stay.

Fail-safe: when stripping a page would leave less than FAILSAFE_MIN_PROSE
prose characters (text outside links/markup, counted on lines with >= 25 such
chars) while the original had at least twice that, the page falls back to its
unstripped markdown and a "FALLBACK" line is logged. The rule is absolute on
purpose: a short podcast/video post legitimately keeps only ~5% of a page
whose footer (cookie text, country selector, bios) is 30k chars, so a
relative threshold would undo exactly the pages where stripping helps most.

Line-based only: kept lines are emitted verbatim, in order; runs of blank
lines are collapsed to one blank line so paragraph_chunks() still sees the
same paragraph boundaries.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "boilerplate_data"

# --- thresholds (see module docstring) -------------------------------------
ARTICLE_MAX_PREFIX_PROSE = 600      # prose chars allowed before H1 for an H1 cut
ARTICLE_MIN_BODY_SHARE = 0.25       # share of region prose that must precede a trailer cut
ARTICLE_MIN_BODY_PROSE = 200        # ... and at least this many prose chars
SITE_REPEAT_FRACTION = 0.5          # line on >= 50% of a crawl's pages = chrome
FAILSAFE_MIN_PROSE = 150
PROSE_LINE_MIN = 25                 # a line counts as prose if >= this many non-link chars

# Generic trailer markers (whole line, after stripping heading/bold markup).
# Deliberately only "strong" end-of-article markers: weak ones such as
# "Share", "Read more", "Comments" or "Latest news" often sit above the body
# or in the header navigation and are not used for cutting.
GENERIC_TRAILER_MARKERS = [
    r"related (articles?|posts?|news|stories|content)",
    r"more (in|from) .{1,40}",
    r"more stories",
    r"read next",
    r"you (may|might) also (like|be interested in)",
    r"recommended for you",
    r"popular posts?",
    r"most read",
    r"topics",
    r"tags?:?",
    r"about the author",
    r"leave a (reply|comment)",
    r"mentioned in (the|this) article",
]
_GENERIC_TRAILER_RE = re.compile(
    r"^(?:" + "|".join(GENERIC_TRAILER_MARKERS) + r")$", re.IGNORECASE
)

_LINK_RE = re.compile(r"!?\[[^\]]*\]\([^)]*\)")
_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINKED_IMAGE_RE = re.compile(r"\[\s*(?:!\[[^\]]*\]\([^)]*\)\s*)+\]\([^)]*\)")
_EMPTY_LINK_RE = re.compile(r"\[\s*\]\([^)]*\)")


def normalize_line(line: str) -> str:
    """Whitespace-normalised line used as the chrome / repeat key."""
    return re.sub(r"\s+", " ", line).strip()


def line_hash(norm_line: str) -> str:
    return hashlib.sha1(norm_line.encode("utf-8")).hexdigest()[:16]


def host_of(url: str) -> str:
    host = (urlparse(url or "").netloc or "").lower()
    host = host.split("@")[-1].split(":")[0]
    return host[4:] if host.startswith("www.") else host


def prose_chars(line: str) -> int:
    """Characters of a line outside markdown links/images and markup."""
    text = _LINK_RE.sub(" ", line)
    text = re.sub(r"[#*_>|`~\-\s]+", " ", text).strip()
    return len(text)


def total_prose(lines: list[str]) -> int:
    return sum(p for p in (prose_chars(l) for l in lines) if p >= PROSE_LINE_MIN)


def is_image_only(line: str) -> bool:
    """True for lines that are nothing but (linked) images / empty links / bullets."""
    s = line.strip()
    if not s:
        return False
    rest = _LINKED_IMAGE_RE.sub(" ", s)
    rest = _IMAGE_RE.sub(" ", rest)
    rest = _EMPTY_LINK_RE.sub(" ", rest)
    rest = re.sub(r"[*\-\s|]+", "", rest)
    return rest == "" and s != rest


def _marker_key(line: str) -> str:
    """Normalise a candidate trailer line: drop heading/bold markup."""
    s = normalize_line(line)
    s = re.sub(r"^[#>*\s]+", "", s)
    s = re.sub(r"[*_]+", "", s).strip()
    return s


def load_host_data(host: str, data_dir: Path | None = None) -> dict | None:
    if not host:
        return None
    path = (data_dir or DEFAULT_DATA_DIR) / f"{host}.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    data["_chrome_hashes"] = {c["hash"] for c in data.get("chrome_lines", [])}
    data["_trailer_set"] = set(data.get("trailer_markers", []))
    return data


def _collapse_blank_runs(lines: list[str]) -> str:
    out: list[str] = []
    for line in lines:
        if not line.strip():
            if out and not out[-1].strip():
                continue
            if not out:
                continue
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out)


def strip_article(markdown: str, host_data: dict | None) -> str:
    lines = markdown.split("\n")

    # 1. Start at the first H1 if what precedes it is navigation, not prose.
    start = 0
    for i, line in enumerate(lines):
        if line.startswith("# "):
            if total_prose(lines[:i]) < ARTICLE_MAX_PREFIX_PROSE:
                start = i
            break

    # 2. Cut at the first trailer marker after the start.
    region = lines[start:]
    region_prose = total_prose(region)
    end = len(region)
    host_markers = host_data["_trailer_set"] if host_data else set()
    prose_so_far = 0
    for i, line in enumerate(region):
        if i > 0:
            norm = normalize_line(line)
            if host_data is not None:
                hit = norm in host_markers
            else:
                hit = bool(_GENERIC_TRAILER_RE.match(_marker_key(line)))
            if hit and prose_so_far >= ARTICLE_MIN_BODY_PROSE and (
                prose_so_far >= ARTICLE_MIN_BODY_SHARE * region_prose
            ):
                end = i
                break
        p = prose_chars(line)
        if p >= PROSE_LINE_MIN:
            prose_so_far += p
    region = region[:end]

    # 3. Drop chrome lines, image-only lines, empty links.
    chrome = host_data["_chrome_hashes"] if host_data else set()
    kept: list[str] = []
    for line in region:
        norm = normalize_line(line)
        if not norm:
            kept.append("")
            continue
        if chrome and line_hash(norm) in chrome:
            continue
        if is_image_only(line):
            continue
        kept.append(line)
    return _collapse_blank_runs(kept)


def strip_site(markdowns: list[str]) -> list[str]:
    n = len(markdowns)
    page_lines = [m.split("\n") for m in markdowns]
    df: dict[str, int] = {}
    for lines in page_lines:
        for norm in {normalize_line(l) for l in lines}:
            if norm:
                df[norm] = df.get(norm, 0) + 1
    min_pages = max(2, math.ceil(SITE_REPEAT_FRACTION * n))
    repeated = {k for k, c in df.items() if c >= min_pages}

    seen: set[str] = set()
    out: list[str] = []
    for lines in page_lines:
        kept: list[str] = []
        for line in lines:
            norm = normalize_line(line)
            if norm in repeated:
                if norm in seen:
                    continue
                seen.add(norm)
            kept.append(line)
        out.append(_collapse_blank_runs(kept))
    return out


def _failsafe(original: str, stripped: str) -> bool:
    """True when the stripped text should be discarded (too little left)."""
    before = total_prose(original.split("\n"))
    after = total_prose(stripped.split("\n"))
    return after < FAILSAFE_MIN_PROSE and before >= 2 * FAILSAFE_MIN_PROSE


def strip_crawl_pages(
    pages: list[tuple[str, str]],
    *,
    log=print,
    data_dir: Path | None = None,
) -> list[str]:
    """Strip boilerplate from a crawl. See the module docstring."""
    originals = [str(md or "") for _, md in pages]
    if os.environ.get("PIPELINE_STRIP_BOILERPLATE", "1").strip() == "0":
        log("[boilerplate] disabled via PIPELINE_STRIP_BOILERPLATE=0")
        return originals
    try:
        if len(pages) == 1:
            url = str(pages[0][0] or "")
            host = host_of(url)
            host_data = load_host_data(host, data_dir)
            mode = f"article/{host}" if host_data else "article/generic"
            stripped = [strip_article(originals[0], host_data)]
        else:
            mode = "site"
            stripped = strip_site(originals)

        result: list[str] = []
        for (url, _), orig, new in zip(pages, originals, stripped):
            if not orig.strip():
                result.append(orig)
                continue
            if _failsafe(orig, new):
                log(f"[boilerplate] FALLBACK {mode} {url}: stripping would leave "
                    f"{len(new)} of {len(orig)} chars; using unstripped text")
                result.append(orig)
                continue
            pct = 100.0 * (1 - len(new) / len(orig)) if orig else 0.0
            log(f"[boilerplate] {mode} {url}: {len(orig)} -> {len(new)} chars (-{pct:.0f}%)")
            result.append(new)
        return result
    except Exception as e:  # never break the pipeline over stripping
        log(f"[boilerplate] ERROR {type(e).__name__}: {e}; using unstripped text")
        return originals


def load_crawl_pages(crawl_dir: Path, *, log=print, data_dir: Path | None = None) -> list[dict]:
    """Read crawl_output/*.json in sorted order and strip boilerplate.

    The single entry point used by BOTH feed_site.py and interactions_site.py,
    so the two stages always see identical text (and identical chunk indices).
    Returns [{"ordinal": i, "url": url, "path": Path, "markdown": stripped}]
    where ordinal is the 1-based position in the sorted file list (unreadable
    files keep their ordinal slot but are left out, as before).
    """
    entries: list[dict] = []
    for ordinal, crawl_file in enumerate(sorted(Path(crawl_dir).glob("*.json")), start=1):
        try:
            data = json.loads(crawl_file.read_text(encoding="utf-8"))
        except Exception as e:
            log(f"Skipping malformed crawl file {crawl_file.name}: {e}")
            continue
        if not isinstance(data, dict):
            continue
        entries.append({
            "ordinal": ordinal,
            "url": data.get("url", crawl_file.stem),
            "path": crawl_file,
            "markdown": str(data.get("markdown", "") or ""),
        })
    stripped = strip_crawl_pages(
        [(e["url"], e["markdown"]) for e in entries], log=log, data_dir=data_dir
    )
    for entry, text in zip(entries, stripped):
        entry["markdown"] = text
    return entries


# ---------------------------------------------------------------------------
# Usable-text check for a crawl
# ---------------------------------------------------------------------------
# A crawl can "succeed" without any article text: crawl4ai writes the string
# "None" when it got no markdown, and some hosts answer with a one-line error
# page ("# Error establishing a database connection"). Such a page must not
# count as processed. The check is deliberately conservative: a page is
# unusable only when it is empty, "None", a known error/placeholder page, or
# has fewer than MIN_USABLE_WORDS words. The shortest real article in the
# news crawl has about 60 words (a podcast teaser), the longest error page 13,
# so 20 leaves room on both sides. A known error text on a long page is not a
# reason to reject it (an article may quote it).
MIN_USABLE_WORDS = 20
ERROR_PAGE_MAX_WORDS = 80
ERROR_PAGE_RE = re.compile(
    r"error establishing a database connection"
    r"|isn'?t\s+connected to a website yet"
    r"|\b(?:404|page|seite)\s+(?:not found|nicht gefunden)\b"
    r"|\b(?:403\s+)?forbidden\b|\baccess denied\b"
    r"|\b(?:502 bad gateway|503 service (?:temporarily )?unavailable|service unavailable)\b"
    r"|\bjust a moment\.\.\.|\battention required\b|\bverify(?:ing)? you are (?:a )?human\b"
    r"|\benable javascript (?:and cookies )?to continue\b",
    re.I,
)
_WORD_RE = re.compile(r"[^\W\d_]{2,}")


def page_text_problem(text: str) -> str | None:
    """Why a page's (stripped) text is unusable, or None if it is usable."""
    body = str(text or "").strip()
    if not body or body.lower() in {"none", "null"}:
        return "empty page"
    # Count words outside link targets and image URLs.
    words = len(_WORD_RE.findall(re.sub(r"\]\([^)]*\)|https?://\S+", " ", body)))
    if words <= ERROR_PAGE_MAX_WORDS and ERROR_PAGE_RE.search(body):
        return "error page: " + ERROR_PAGE_RE.search(body).group(0)
    if words < MIN_USABLE_WORDS:
        return f"almost no text ({words} words)"
    return None


def crawl_content_problem(crawl_dir: Path, *, data_dir: Path | None = None) -> str | None:
    """None if at least one crawled page has usable text, else the reason.

    A company site with many pages fails only when no page at all is usable;
    a news article (one page) fails when its page is unusable.
    """
    crawl_dir = Path(crawl_dir)
    if not crawl_dir.is_dir():
        return "no crawl_output folder"
    pages = load_crawl_pages(crawl_dir, log=lambda *_a, **_k: None, data_dir=data_dir)
    if not pages:
        return "no crawled pages"
    problems = []
    for page in pages:
        problem = page_text_problem(page["markdown"])
        if problem is None:
            return None
        problems.append(problem)
    if len(problems) == 1:
        return problems[0]
    return f"none of {len(problems)} pages has usable text (first: {problems[0]})"
