"""Tests for boilerplate.strip_crawl_pages. Pure Python, no network.

    python -m pytest pipeline/tests/test_boilerplate.py
"""
import json
import sys
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))

import boilerplate as B  # noqa: E402

BODY = [
    "Acme Quantum announced today that it has partnered with the University of Somewhere to build a trapped-ion testbed.",
    "The collaboration is funded by the National Quantum Office and will run for three years, according to the release.",
    "Researchers at both institutions will share equipment and staff, and the testbed will be open to start-ups.",
]
NAV = [
    "[Skip to content](https://news.example/#content)",
    "  * [News](https://news.example/category/news/)",
    "  * [About Us](https://news.example/about/)",
]
FOOTER = [
    "Topics",
    "  * [quantum](https://news.example/tag/quantum/)",
    "###### [Some Other Story About Another Company](https://news.example/2026/other/)",
    "2026 © Example Media Inc. All Rights Reserved",
    "We use cookies to make this site work properly. With your consent, we may also use optional cookies to measure traffic.",
]


def _article(extra_body=()):
    lines = NAV + ["", "# Acme Quantum Partners With University", "![](https://news.example/img.png)"]
    lines += BODY + list(extra_body) + FOOTER
    return "\n".join(lines)


def _write_host(tmp_path, host, chrome_lines, markers):
    data = {
        "host": host, "generated": "test", "n_articles": 100, "min_df": 2, "df_fraction": 0.02,
        "trailer_markers": markers,
        "chrome_lines": [{"hash": B.line_hash(B.normalize_line(l)), "df": 99, "preview": l[:80]}
                         for l in chrome_lines],
    }
    (tmp_path / f"{host}.json").write_text(json.dumps(data), encoding="utf-8")
    return tmp_path


def test_article_mode_with_host_chrome_file(tmp_path):
    chrome_in_body = "**For more market insights, check out our latest news here.**"
    data_dir = _write_host(tmp_path, "news.example", NAV + [chrome_in_body], ["Topics"])
    md = _article(extra_body=[chrome_in_body])
    logs = []
    (out,) = B.strip_crawl_pages([("https://www.news.example/2026/acme/", md)], log=logs.append, data_dir=data_dir)
    assert out.startswith("# Acme Quantum Partners With University")
    for line in BODY:
        assert line in out
    for line in NAV + FOOTER + [chrome_in_body, "![](https://news.example/img.png)"]:
        assert line not in out
    assert any("article/news.example" in l for l in logs)


def test_unknown_host_uses_generic_fallback(tmp_path):
    md = _article() + "\nRelated Articles\n###### [Another Headline](https://x.example/a)"
    (out,) = B.strip_crawl_pages([("https://never-crawled.example/2026/acme/", md)],
                                 log=lambda *_: None, data_dir=tmp_path)
    assert out.startswith("# Acme Quantum Partners With University")
    for line in BODY:
        assert line in out
    assert "Skip to content" not in out          # prefix before H1 cut
    assert "Some Other Story" not in out         # cut at generic "Topics" marker
    assert "cookies" not in out


def test_generic_marker_before_body_does_not_cut(tmp_path):
    # A "Topics" line right under the title must not cut the article.
    md = "# Title Of The Piece\nTopics\n" + "\n".join(BODY)
    (out,) = B.strip_crawl_pages([("https://unknown.example/a/b/", md)], log=lambda *_: None, data_dir=tmp_path)
    for line in BODY:
        assert line in out


def test_failsafe_falls_back_to_unstripped(tmp_path):
    # Host data that (wrongly) marks every body line as chrome.
    data_dir = _write_host(tmp_path, "news.example", NAV + BODY, ["Topics"])
    md = _article()
    logs = []
    (out,) = B.strip_crawl_pages([("https://news.example/2026/acme/", md)], log=logs.append, data_dir=data_dir)
    assert out == md
    assert any("FALLBACK" in l for l in logs)


def test_site_mode_keeps_repeated_lines_once():
    nav = "  * [Products](https://acme.example/products) [Careers](https://acme.example/careers)"
    footer = "© 2026 Acme Quantum GmbH. All rights reserved. Imprint and privacy policy apply to all pages."
    partner = "Acme Quantum partners with Big Cloud Corp on hybrid quantum workflows for chemistry."
    pages = []
    for i in range(4):
        body = f"Page {i} unique content: Acme Quantum describes product line number {i} in considerable detail here."
        lines = [nav, "", body]
        if i == 2:
            lines.append(partner)
        lines += ["", footer]
        pages.append((f"https://acme.example/p{i}", "\n".join(lines)))
    out = B.strip_crawl_pages(pages, log=lambda *_: None)
    joined = "\n".join(out)
    assert joined.count(nav) == 1 and nav in out[0]
    assert joined.count(footer) == 1 and footer in out[0]
    assert partner in out[2]
    for i in range(4):
        assert f"product line number {i}" in out[i]


def test_site_mode_two_pages():
    shared = "Acme Quantum | Home | Products | Contact"
    a = shared + "\n\nAcme Quantum builds superconducting qubits for research laboratories and industry partners."
    b = shared + "\n\nAcme Quantum was founded in 2019 as a spin-off of the Technical University of Somewhere."
    out = B.strip_crawl_pages([("https://acme.example/", a), ("https://acme.example/about", b)], log=lambda *_: None)
    assert out[0].count(shared) == 1
    assert shared not in out[1]
    assert "spin-off of the Technical University" in out[1]


def test_deterministic(tmp_path):
    pages = [("https://acme.example/p1", _article()), ("https://acme.example/p2", _article(["Extra line here."]))]
    assert B.strip_crawl_pages(pages, log=lambda *_: None) == B.strip_crawl_pages(pages, log=lambda *_: None)
    single = [("https://unknown.example/x/y/", _article())]
    assert (B.strip_crawl_pages(single, log=lambda *_: None, data_dir=tmp_path)
            == B.strip_crawl_pages(single, log=lambda *_: None, data_dir=tmp_path))


def test_env_switch_off(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPELINE_STRIP_BOILERPLATE", "0")
    pages = [("https://unknown.example/x/y/", _article())]
    assert B.strip_crawl_pages(pages, log=lambda *_: None, data_dir=tmp_path) == [pages[0][1]]


def test_never_raises_on_odd_input(tmp_path):
    assert B.strip_crawl_pages([], log=lambda *_: None) == []
    out = B.strip_crawl_pages([("", None), ("not a url", "")], log=lambda *_: None)
    assert out == ["", ""]
    assert B.strip_crawl_pages([(None, "None")], log=lambda *_: None, data_dir=tmp_path) == ["None"]


def test_shipped_host_file_loads():
    data = B.load_host_data("thequantuminsider.com")
    assert data is not None and data["trailer_markers"] and data["_chrome_hashes"]
