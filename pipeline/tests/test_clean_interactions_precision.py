"""Phase 2, round 2: precision rules in clean_interactions (comparison,
beneficiary, self-relation, vague endpoints, media) and curly quotes in the
interaction JSON parsers. Sentences are taken from the reviewed sample."""

import json
import sys
from pathlib import Path

import pytest

PIPELINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PIPELINE))

import clean_interactions as ci  # noqa: E402
import interactions_pdf  # noqa: E402
import interactions_site  # noqa: E402


def edge(src, tgt, sentence, phrase=None):
    return {
        "source_actor": src, "target_actor": tgt,
        "interaction_phrase": phrase or sentence,
        "occurrence_sentence": sentence,
        "source_document": "doc.pdf", "page": 1,
    }


def kept(e, category_index=None):
    e = ci.clean_edge_fields(e)
    if ci.should_drop(e, None, category_index):
        return None
    e = ci.infer_relation_label(e)
    return None if ci.should_drop(e, None, category_index) else e


# ---- class 1: country-vs-country comparison / ranking --------------------

@pytest.mark.parametrize("src,tgt,sentence", [
    ("China", "U.S.", "This, of course, includes China, which has invested $15.3 billion into the technology, "
                      "around four times more than the U.S."),
    ("India", "United States of America", "India is emerging as a significant player in a field that has "
                                          "traditionally been led by countries like the US, EU and China."),
    ("United States", "China", "In terms of quantum patents, the United States and China lead in quantum "
                               "technology patents, while Europe ranks third."),
])
def test_country_comparison_dropped(src, tgt, sentence):
    assert kept(edge(src, tgt, sentence)) is None


@pytest.mark.parametrize("src,tgt,sentence", [
    ("EU", "Finland", "The amount of EU funding directed to Finland in terms of quantum technology "
                                  "has increased significantly compared to the previous program period."),
    ("Japan", "India", "Apart from Indian funding agencies, the strong presence of funding from countries/regions "
                       "like the US, Japan, China and others suggests international funding in quantum research in India."),
    ("Germany", "France", "Germany and France signed a cooperation agreement on quantum computing."),
])
def test_country_pair_with_real_relation_kept(src, tgt, sentence):
    assert kept(edge(src, tgt, sentence)) is not None


# ---- class 2: country only as beneficiary / possessive -------------------

@pytest.mark.parametrize("src,tgt,sentence", [
    ("Air Force Research Laboratory", "United States",
     "AFRL has collaborated with several industry and academic partners to help build an industrial support "
     "system that is advancing the United States' capabilities in quantum technology."),
    ("National Security Agency (NSA)", "U.S.",
     "NSA Introduces QuantumEAGLe Program to Advance U.S. Quantum Computing"),
    ("Australian government", "Australia",
     "The Australian Government will: invest in, connect and grow Australia's quantum ecosystem."),
])
def test_country_as_beneficiary_dropped(src, tgt, sentence):
    assert kept(edge(src, tgt, sentence)) is None


@pytest.mark.parametrize("country,partner,sentence", [
    ("Germany", "IQM", "Germany's funding of IQM continues through 2027."),
    ("European Union", "Single Quantum", "Single Quantum has been supported by the European Union's Horizon "
                                         "Europe Research and Innovation program under grant agreement 101."),
    ("China", "National Laboratory for Quantum Information Sciences",
     "China's 2017 commitment to spending USD 11.4 billion on the National Laboratory for Quantum "
     "Information Sciences is notable."),
    ("India", "National Quantum Mission (NQM)", "This report covers India's National Quantum Mission (NQM)."),
    ("Japan", "Quantum Technology Innovation Hubs",
     "Fundamentally enhance the headquarters function representing Japan's quantum technology innovation hub (RIKEN)"),
    ("Finland", "Alpha Corp", "Alpha Corp signed an agreement with Finland on quantum sensing."),
])
def test_country_with_relation_not_beneficiary(country, partner, sentence):
    assert not ci.country_only_beneficiary(country, sentence, partner=partner)


# ---- class 3: self-relations --------------------------------------------

@pytest.mark.parametrize("a,b", [
    ("Intel", "Intel Corporation"),
    ("IonQ, Inc.", "IonQ"),
    ("ParTec AG", "ParTec"),
    ("Horizon Quantum", "Horizon"),
    ("QuantERA network", "QuantERA"),
])
def test_self_relation(a, b):
    assert ci.is_self_relation(a, b) and ci.is_self_relation(b, a)


def test_self_relation_edge_dropped():
    s = "Intel (Nasdaq: INTC) is an industry leader, creating world-changing technology that enables global progress."
    assert kept(edge("Intel", "Intel Corporation", s)) is None


@pytest.mark.parametrize("a,b", [
    ("IBM", "IBM Research"),
    ("Maybell Quantum", "Mayq Labs"),   # different names: not handled (by design)
    ("Quantum Motion", "Quantinuum"),
])
def test_not_self_relation(a, b):
    assert not ci.is_self_relation(a, b)


# ---- class 4: vague endpoints -------------------------------------------

def test_vague_endpoints_dropped_even_with_evidence():
    s = ("Eine abgestimmte integrative Förderpolitik der bayerischen Staatsregierung kann wichtige "
         "Rahmenbedingungen für Start-ups setzen und den Technologietransfer fördern.")
    assert kept(edge("Staatsregierung", "Start-ups", s)) is None
    s = "We will support startups, etc. with innovative technologies by promoting R&D in industry and academia."
    assert kept(edge("We", "startups", s)) is None


@pytest.mark.parametrize("name", ["Start-ups", "startups", "We", "Hochschulen", "Forschungseinrichtungen", "KMU",
                                  "Unternehmen", "Bayerische Unternehmen", "industry partners", "universities"])
def test_vague_names(name):
    assert ci.is_vague_endpoint(name)


@pytest.mark.parametrize("name", ["EQT Partners", "United Nations", "Staatsregierung", "Beta University",
                                  "Association of Companies"])
def test_named_actors_not_vague(name):
    assert not ci.is_vague_endpoint(name)


# ---- class 5: media outlets ---------------------------------------------

def test_media_logo_and_feature_dropped():
    s = ("[![Forbes](https://cdn.example.com/forbes_logo.svg)IonQ Is Acquiring Two Quantum Computing "
         "Start-Ups.](https://www.forbes.com/x)")
    assert kept(edge("Forbes", "IonQ", s, phrase="IonQ Is Acquiring")) is None
    s = "Aerospace America Features BQP Founder's Journey from Student Engineer to Aerospace Innovator."
    assert kept(edge("Aerospace America", "BQP", s)) is None


def test_media_category_from_actor_nodes():
    idx = ci.build_category_index([{"entity": "TechRound", "category": "Media and Cultural Institutions"}])
    assert ci.is_media("TechRound", idx)
    s = "Originally featured in TechRound, BQP Founder and CEO Abhishek Chopra was featured in Expert Predictions."
    assert kept(edge("TechRound", "BQP", s), idx) is None


# ---- (b) curly quotes in interaction JSON --------------------------------

@pytest.mark.parametrize("mod", [interactions_pdf, interactions_site])
def test_curly_double_quotes_inside_strings_survive(mod):
    raw = ('```json\n[{"source_actor": "Alpha", "target_actor": "Beta", '
           '"occurrence_sentence": "Alpha called it a “milestone” for Beta’s lab."}]\n```')
    cleaned = mod.clean_json(raw)
    parsed = json.loads(cleaned)  # must parse without repair
    assert parsed[0]["occurrence_sentence"] == "Alpha called it a “milestone” for Beta's lab."
