"""Rules added after the manual review of the merged network:

1. speaker line-ups are not person -> person relations (clean_interactions);
2. mirror duplicates A -> B / B -> A from one sentence keep one edge
   (clean_interactions.dedupe_edges);
3. generic class names ("startups", "the office") are not actors
   (clean_actors.generic_class_reason, also used for edge endpoints);
4. aliases in another script ("日本", "대한민국") no longer merge different
   countries (clean_actors.should_merge).

Examples are taken from the existing outputs. No network, no LLM.
"""

import json
import os
import sys
from pathlib import Path

import pytest

PIPELINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PIPELINE))

import clean_actors as ca  # noqa: E402
import clean_interactions as ci  # noqa: E402


def edge(src, tgt, sentence, phrase=None, label=None, page=1, doc="doc.pdf"):
    e = {
        "source_actor": src, "target_actor": tgt,
        "interaction_phrase": phrase or sentence,
        "occurrence_sentence": sentence,
        "source_document": doc, "page": page,
    }
    if label:
        e["relation_label"] = label
    return e


def kept(e, alias_index=None, category_index=None):
    e = ci.clean_edge_fields(e)
    if ci.should_drop(e, alias_index, category_index):
        return None
    e = ci.infer_relation_label(e)
    return None if ci.should_drop(e, alias_index, category_index) else e


def node(entity, category):
    return {"entity": entity, "category": category, "aliases": [entity]}


# ---- 4: aliases in another script ------------------------------------------

def test_country_dropdown_names_do_not_merge():
    records = [
        {"entity": "Afghanistan (‫افغانستان‬‎)", "status": "entity", "category": "country"},
        {"entity": "Japan (日本)", "status": "entity", "category": "country"},
        {"entity": "South Korea (대한민국)", "status": "entity", "category": "country"},
        {"entity": "Russia (Россия)", "status": "entity", "category": "country"},
    ]
    nodes = ca.canonicalize(records)
    assert len(nodes) == 4
    japan = next(n for n in nodes if n["entity"].startswith("Japan"))
    assert "South Korea" not in japan["aliases"] and "Afghanistan" not in japan["aliases"]


def test_same_country_with_name_in_other_script_still_merges():
    records = [
        {"entity": "Japan (日本)", "status": "entity", "category": "country"},
        {"entity": "Japan", "status": "entity", "category": "country"},
    ]
    nodes = ca.canonicalize(records)
    assert len(nodes) == 1
    assert "日本" in nodes[0]["aliases"]


@pytest.mark.parametrize("entity,not_alias", [
    ("Kipu Quantum (Germany)", "Germany"),
    ("Royal Navy (UK)", "UK"),
    ("aQuantum (Spain)", "Spain"),
    ("United Kingdom (UK Research and Innovation)", "UK Research and Innovation"),
])
def test_country_in_brackets_is_not_an_alias(entity, not_alias):
    aliases = ca.extract_aliases(entity)
    assert not_alias not in aliases
    assert entity in aliases


@pytest.mark.parametrize("entity,alias", [
    ("United States of America (US)", "US"),
    ("United Kingdom (UK)", "UK"),
    ("Amazon Web Services (AWS)", "AWS"),
    ("Parity Quantum Computing GmbH (ParityQC)", "ParityQC"),
])
def test_abbreviation_in_brackets_is_still_an_alias(entity, alias):
    assert alias in ca.extract_aliases(entity)


def test_company_with_country_in_brackets_does_not_swallow_the_country():
    records = [
        {"entity": "Kipu Quantum (Germany)", "status": "entity", "category": "small and medium-sized enterprises"},
        {"entity": "Germany", "status": "entity", "category": "country"},
    ]
    assert len(ca.canonicalize(records)) == 2


def test_alias_match_key():
    assert ca.alias_match_key("Japan (日本)") == "japan"
    assert ca.alias_match_key("日本") == "日本"
    assert ca.alias_match_key("‫افغانستان‬‎") == "افغانستان"
    assert ca.alias_match_key("—") == ""
    assert not ca.should_merge("日本", "대한민국", {"日本"}, {"대한민국"})
