"""Focused tests for the phase-1 merge fixes. Pure Python, no network.

Run either way (from the repo root or pipeline/):
    python -m pytest pipeline/tests/test_merge_phase1.py
    python pipeline/tests/test_merge_phase1.py
"""
import sys
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PIPELINE))

import merge_all as M  # noqa: E402
import tag_countries as T  # noqa: E402

# ---------------------------------------------------------------------------
# A. Source-scoped dropped keys
# ---------------------------------------------------------------------------

REWRITES = {
    "japan.pdf": [{"match": "^(the )?government$", "replace": "Japan Government"}],
    "*": [{"match": "^(the )?government$", "drop_if_unmapped": True}],
}


def _node(entity, src):
    return ({"entity": entity, "source_document": src, "helix": "Government"}, f"pdf/{src}")


def _edge(s, t, src, sentence="x"):
    return ({"source_actor": s, "target_actor": t, "source_document": src,
             "relation_label": "networking", "occurrence_sentence": sentence}, f"pdf/{src}")


def _merge(nodes, edges):
    merged_nodes, diag = M.merge_nodes(nodes, REWRITES)
    return M.merge_edges(edges, REWRITES, merged_nodes, dropped_keys=diag["_dropped_keys"])


def test_drop_in_one_source_keeps_rewritten_endpoint_in_another():
    nodes = [_node("government", "other.pdf"), _node("Industry Corp", "other.pdf"),
             _node("government", "japan.pdf"), _node("RIKEN", "japan.pdf")]
    edges = [_edge("government", "Industry Corp", "other.pdf"),
             _edge("government", "RIKEN", "japan.pdf")]
    merged = _merge(nodes, edges)
    pairs = {(e["source_actor_key"], e["target_actor_key"]) for e in merged}
    # japan.pdf's "government" was renamed -> must survive the drop in other.pdf.
    assert ("japan government", "riken") in pairs
    # other.pdf's unmapped "government" is still dropped.
    assert not any("government" == k for p in pairs for k in p)
    assert len(merged) == 1


def test_same_source_defensive_check_still_drops_variant_spelling():
    # Node "The Government" is dropped in other.pdf; its edge spells it
    # "Government." which the drop regex doesn't match -- the same-source
    # key check must still remove the edge.
    nodes = [_node("The Government", "other.pdf"), _node("Acme", "other.pdf")]
    edges = [_edge("Government.", "Acme", "other.pdf")]
    assert _merge(nodes, edges) == []


def test_variant_spelling_in_unrelated_source_is_not_dropped():
    nodes = [_node("The Government", "other.pdf"),
             _node("Government.", "third.pdf"), _node("Acme", "third.pdf")]
    edges = [_edge("Government.", "Acme", "third.pdf")]
    assert len(_merge(nodes, edges)) == 1


# ---------------------------------------------------------------------------
# C. News dates: URL /YYYY/MM/DD/ beats the news.json key date
# ---------------------------------------------------------------------------

def test_url_date_wins_over_key_date():
    url = "https://thequantuminsider.com/2019/12/02/amazon-is-primed-for-quantum-computing/"
    assert M.news_article_date(url, "2021-06-10 - Amazon Is Primed [c071d770]") == "2019-12-02"


def test_key_date_used_when_url_has_no_date():
    url = "https://www.insidequantumtechnology.com/news-archive/some-article/"
    assert M.news_article_date(url, "2023-04-05 - Some Article [abcd1234]") == "2023-04-05"
    assert M.news_article_date(url, "2023-04-05") == "2023-04-05"
    assert M.news_article_date(url, "") == ""


def test_invalid_url_date_falls_back_to_key():
    assert M.news_article_date("https://x.com/2020/13/40/a", "2022-01-01 - A") == "2022-01-01"


def test_manifest_url_joins_source_document_without_trailing_slash():
    manifest_url = "https://thequantuminsider.com/2019/07/28/quantum-industry-intelligence/"
    source_document = "https://thequantuminsider.com/2019/07/28/quantum-industry-intelligence"
    assert M.normalize_source_url(manifest_url) == M.normalize_source_url(source_document)


def test_redate_manifest_is_idempotent():
    import site_pipeline_batch as B  # stdlib-only imports; runs nothing
    manifest = {
        "https://thequantuminsider.com/2020/01/05/a/": {
            "date": "2024-01-01", "title": "2024-01-01 - A [12345678]", "slug": "a"},
        "https://www.insidequantumtechnology.com/news-archive/b/": {
            "date": "2023-02-02", "title": "2023-02-02 - B [87654321]", "slug": "b"},
    }
    assert B.redate_manifest(manifest) == 1
    assert manifest["https://thequantuminsider.com/2020/01/05/a/"]["date"] == "2020-01-05"
    assert manifest["https://www.insidequantumtechnology.com/news-archive/b/"]["date"] == "2023-02-02"
    assert B.redate_manifest(manifest) == 0


# ---------------------------------------------------------------------------
# D. Country tagger pitfalls + lookup
# ---------------------------------------------------------------------------

TAGGER = T.CountryTagger.from_file()


def codes(text):
    return T.CountryTagger.mentioned(TAGGER, text)


def test_us_pronoun_is_not_the_united_states():
    assert codes("Contact us to learn more about our roadmap") == []
    assert codes("CONTACT US") == []
    assert codes("WHY US: QUANTUM FOR EVERYONE") == []
    # Slug-style Title Case titles (news.json keys)
    assert codes("Afrl Provides Us With Robust Future Quantum Networking") == []
    assert codes("Lawrence Gasman What The Nobels Mean To Us") == []
    assert codes("The Us Air Force Enlists Qc Startup Semicyber") == ["US"]
    assert codes("The US Department of Energy funds a new centre") == ["US"]
    assert codes("U S Department Of Energy To Fund Quantum Research") == ["US"]


def test_currency_is_not_a_country():
    assert codes("The startup raised US$5 million in seed funding") == []


def test_holland_surname():
    assert codes("Professor Holland joined the advisory board") == []
    assert codes("Dutch startup QphoX raises funds in Delft") == ["NL"]


def test_cambridge_uk_vs_ma():
    assert codes("Cambridge Quantum announced a new release") == []
    assert codes("Researchers in Cambridge, MA unveiled a chip") == ["US"]
    assert codes("Riverlane is headquartered in Cambridge, UK") == ["GB"]
    assert codes("A team at the University of Cambridge") == ["GB"]


def test_georgia():
    assert codes("Georgia signs a technology agreement") == []
    assert codes("Georgia Tech researchers demonstrate qubits") == ["US"]


def test_lookalike_regions():
    assert codes("A British Columbia startup") == ["CA"]
    assert codes("Researchers in New South Wales") == ["AU"]
    assert codes("A Northern Ireland firm") == ["GB"]
    assert codes("Indiana University joins consortium") == ["US"]
    assert codes("Indian Institute of Science") == ["IN"]
    assert codes("South China Sea tensions") == []


def test_slug_possessives():
    assert codes("Asia Times Video Offers Glimpse Of Chinas Quantum Program") == ["CN"]
    assert codes("Autumn Quantum Uks Autumn Statement Presses For Qc") == ["GB"]
    assert codes("Latin Americas Quantum Future") == []


def test_conference_venue_is_stripped():
    assert codes("Iqt The Hague Update Bluefors Is A Gold Sponsor") == []


def test_dominant_country_rule():
    text = "Riverlane, London. The UK programme. Innovate UK funds it. Partner in Germany."
    assert TAGGER.dominant(text) == "GB"           # 4 GB hits vs 1 DE hit
    assert TAGGER.dominant("UK and UK and Germany and Germany") is None  # not 2x
    assert TAGGER.dominant("A London startup") is None                   # < 3 hits


def test_tag_news_combines_title_and_body_dominant():
    got = T.tag_news(TAGGER, "Startup Raises Seed Round",
                     "Entropica Labs, Singapore. Singapore funding. Singaporean team.")
    assert got == (["SG"], "body")
    assert T.tag_news(TAGGER, "Canada Uk Quantum Bid", None) == (["CA", "GB"], "title")


def test_title_from_key():
    assert T.title_from_key("2024-03-25 - Uk Germany Say Agreement [3569401a]") == \
        "Uk Germany Say Agreement"


def test_countries_for_source_lookup():
    lookup = {"docs": {"Japan25.pdf": {"countries": ["JP"]},
                       M.normalize_source_url("https://ex.com/2020/01/01/a/"): {"countries": ["US"]}},
              "hosts": {"riverlane.com": {"countries": ["GB"]}}}
    assert M.countries_for_source("Japan25.pdf", lookup) == ["JP"]
    assert M.countries_for_source("https://ex.com/2020/01/01/a", lookup) == ["US"]
    assert M.countries_for_source("https://docs.riverlane.com/x", lookup) == ["GB"]
    assert M.countries_for_source("https://unknown.io/", lookup) == []


def test_cctld_only_where_unambiguous():
    assert TAGGER.tld_country("quantumdiamonds.de") == "DE"
    assert TAGGER.tld_country("cryogenic.co.uk") == "GB"
    assert TAGGER.tld_country("qn.ag") is None      # vanity TLD
    assert TAGGER.tld_country("iqm.tech") is None
    assert TAGGER.tld_country("quantum.eu") is None


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {exc!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
