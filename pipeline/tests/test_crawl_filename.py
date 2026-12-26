"""Tests for crawl_site.filename_for_url. Pure Python, no network.

    python -m pytest pipeline/tests/test_crawl_filename.py
"""
import hashlib
import importlib
import sys
import types
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))


def _import_crawl_site():
    """Import crawl_site; stub crawl4ai if it is not installed."""
    try:
        import crawl4ai  # noqa: F401
        import crawl4ai.deep_crawling  # noqa: F401
    except ImportError:
        stub = types.ModuleType("crawl4ai")
        for name in ("AsyncWebCrawler", "BrowserConfig", "CrawlerRunConfig", "CacheMode"):
            setattr(stub, name, object)
        deep = types.ModuleType("crawl4ai.deep_crawling")
        deep.BFSDeepCrawlStrategy = object
        stub.deep_crawling = deep
        sys.modules.setdefault("crawl4ai", stub)
        sys.modules.setdefault("crawl4ai.deep_crawling", deep)
    return importlib.import_module("crawl_site")


C = _import_crawl_site()

LONG_URL = (
    "https://www.insidequantumtechnology.com/news-archive/quantum-news-briefs-november-3-"
    "universal-quantum-wins-66m-contract-from-dlr-to-build-a-fully-scalable-trapped-ion-"
    "quantum-computer-pqshield-and-riscure-collaborate-on-post-quantum-cryptography-"
    "and-more/"
)


def _old_name(url):
    url = C.normalize_url(url)
    digest = hashlib.md5(url.encode()).hexdigest()[:10]
    readable = url.replace("https://", "").replace("http://", "").replace("/", "_")
    return f"{digest}_{readable}.json"


def test_short_url_name_unchanged():
    url = "https://thequantuminsider.com/2024/02/19/south-korea-sets-stage/"
    name = C.filename_for_url(url)
    assert name == _old_name(url)
    assert name.endswith("_thequantuminsider.com_2024_02_19_south-korea-sets-stage.json")


def test_name_at_exact_limit_unchanged():
    base = _old_name("https://example.com/")
    # Build a URL whose old name is exactly MAX_FILENAME_BYTES long.
    extra = C.MAX_FILENAME_BYTES - len(base.encode()) - 1
    url = "https://example.com/" + "a" * extra
    assert len(_old_name(url).encode()) == C.MAX_FILENAME_BYTES
    assert C.filename_for_url(url) == _old_name(url)


def test_long_url_within_limit():
    name = C.filename_for_url(LONG_URL)
    assert len(_old_name(LONG_URL).encode()) > 255
    assert len(name.encode("utf-8")) <= C.MAX_FILENAME_BYTES
    assert name.endswith(".json")
    digest = hashlib.md5(C.normalize_url(LONG_URL).encode()).hexdigest()[:10]
    assert name.startswith(f"{digest}_www.insidequantumtechnology.com_news-archive_")


def test_long_urls_with_shared_prefix_get_different_names():
    prefix = "https://news.example/" + "x" * 300
    a = C.filename_for_url(prefix + "/first-story")
    b = C.filename_for_url(prefix + "/second-story")
    assert a != b
    assert len(a.encode()) <= C.MAX_FILENAME_BYTES
    assert len(b.encode()) <= C.MAX_FILENAME_BYTES


def test_non_ascii_url_not_cut_inside_a_character():
    url = "https://news.example/記事/" + "量子コンピュータ" * 40
    name = C.filename_for_url(url)
    encoded = name.encode("utf-8")
    assert len(encoded) <= C.MAX_FILENAME_BYTES
    assert encoded.decode("utf-8") == name  # valid UTF-8
    assert "�" not in name
    assert name.endswith("コ.json") or name.endswith("ン.json") or name[-6] in "量子コンピュータ"


def test_short_non_ascii_url_unchanged():
    url = "https://news.example/記事/量子"
    assert C.filename_for_url(url) == _old_name(url)
