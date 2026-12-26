#!/usr/bin/env python3
"""Crawl a website and save each page as JSON in crawl_output/.

Usage:
    python3 crawl_site.py https://example.com --crawl 2 --max-pages 10
"""
import argparse
import asyncio
import hashlib
import json
import shutil
from pathlib import Path
from urllib.parse import urlparse, urlunparse

from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode
from crawl4ai.deep_crawling import BFSDeepCrawlStrategy

from site_pipeline import DEFAULT_CRAWL_DEPTH, DEFAULT_MAX_PAGES

OUT_DIR = Path("crawl_output")
SKIP_PATHS = ["/cart", "/privacy", "/terms"]


def normalize_url(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    return urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))


# A file name may have at most 255 bytes on macOS and most Linux file systems.
# Stay well below that.
MAX_FILENAME_BYTES = 200


def filename_for_url(url: str) -> str:
    """Return "<md5[:10]>_<readable url>.json", at most MAX_FILENAME_BYTES long.

    Only the readable part is shortened, and only when the name is too long,
    so names that fit stay as they always were. The md5 prefix is taken from
    the full URL, so shortened names stay unique. Readers take the URL from
    the "url" field in the file, never from the name.
    """
    url = normalize_url(url)
    digest = hashlib.md5(url.encode()).hexdigest()[:10]
    readable = (
        url.replace("https://", "")
           .replace("http://", "")
           .replace("/", "_")
    )
    name = f"{digest}_{readable}.json"
    if len(name.encode("utf-8")) <= MAX_FILENAME_BYTES:
        return name
    budget = MAX_FILENAME_BYTES - len(f"{digest}_.json".encode("utf-8"))
    # Cut at a byte limit; "ignore" drops a character that was cut in half.
    readable = readable.encode("utf-8")[:budget].decode("utf-8", "ignore")
    return f"{digest}_{readable}.json"


async def crawl(seed_url: str, max_depth: int, max_pages: int) -> None:
    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
        print(f"Cleared existing {OUT_DIR}/")
    OUT_DIR.mkdir(exist_ok=True)

    run_config = CrawlerRunConfig(
        word_count_threshold=20,
        cache_mode=CacheMode.BYPASS,
        deep_crawl_strategy=BFSDeepCrawlStrategy(
            max_depth=max_depth,
            max_pages=max_pages,
            include_external=False,
        ),
    )

    seen_urls = set()

    async with AsyncWebCrawler(config=BrowserConfig(verbose=True)) as crawler:
        results = await crawler.arun(url=seed_url, config=run_config)

        for result in results:  # type: ignore
            url = normalize_url(result.url)

            if url in seen_urls:
                print("Duplicate skipped:", url)
                continue
            seen_urls.add(url)

            if any(skip in url.lower() for skip in SKIP_PATHS):
                print("Skipped:", url)
                continue

            path = OUT_DIR / filename_for_url(url)
            path.write_text(
                json.dumps({
                    "url": url,
                    # crawl4ai gives None when a page has no content; write ""
                    # rather than the string "None" (site_pipeline treats both
                    # as an empty page).
                    "markdown": str(result.markdown) if result.markdown is not None else "",
                    "html": result.html,
                }, indent=2),
                encoding="utf-8",
            )
            print("Saved:", path)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("url", help="Seed URL to crawl")
    parser.add_argument(
        "--crawl", "-c", type=int, default=DEFAULT_CRAWL_DEPTH,
        help=f"Max crawl depth (default {DEFAULT_CRAWL_DEPTH})",
    )
    parser.add_argument(
        "--max-pages", type=int, default=DEFAULT_MAX_PAGES,
        help=f"Max pages to crawl (default {DEFAULT_MAX_PAGES})",
    )
    args = parser.parse_args()

    asyncio.run(crawl(args.url, args.crawl, args.max_pages))


if __name__ == "__main__":
    main()