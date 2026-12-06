"""Tests for the composite-name rule in clean_actors.py (Phase 2, fix 2).

The old filter dropped every entity whose name contained " and " or "&",
which deleted real organisations. The new rule keeps single organisations
and still rejects concatenations of two actors and generic phrases.
No network, no LLM.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import clean_actors as ca  # noqa: E402


SINGLE_ORGANISATIONS = [
    "Science and Technology Facilities Council (STFC)",
    "Science and Technology Facilities Council",
    "UK Research and Innovation (UKRI)",
    "UK Research and Innovation",
    "UK Research & Innovation",
    "Engineering and Physical Sciences Research Council",
    "Ministry of Science and ICT",
    "Korea Research Institute of Standards and Science (KRISS)",
    "Korea Research Institute of Standards and Science",
    "Skolkovo Institute of Science and Technology (Skoltech)",
    "Skolkovo Institute of Science and Technology",
    "AT&T",
    "AT&T Bell Labs",
    "Johnson & Johnson",
    "Johnson and Johnson",
    "Ernst & Young",
    "McKinsey & Company",
    "Mitsui & Co. Ltd.",
    "Rigetti & Co, Inc.",
    "Alice & Bob",
    "Alice&Bob",
    "Texas A&M University",
    "Honda R&D Co., Ltd.",
    "National Institute of Standards and Technology (NIST)",
    "Department of Industry, Science, Energy and Resources",
    "Innovation, Science and Economic Development Canada",
    "Ministry for Digital Transformation and the Civil Service",
    "Ministry of Science, Innovation and Universities (MICIU)",
    "European Innovation Council and SMEs Executive Agency",
    "Center for Applied Mathematics and Theoretical Physics, University of Maribor (CAMTP)",
    "Institute of Mathematics and Computer Science of the University of Latvia",
    "School of Physics and Astronomy at Tel Aviv University (TAU)",
    "Knut and Alice Wallenberg Foundation",
    "The Gordon and Betty Moore Foundation",
    "The Globe and Mail",
    "Niccolo de Masi (Chairman and CEO)",
    "William Hurley, Founder and CEO - Strangeworks",
]

PAIRS_OR_GENERIC = [
    "Google and IBM",
    "IBM & Google",
    "MIT and Harvard",
    "University of Oxford and University of Cambridge",
    "the University of Oxford and the University of Cambridge",
    "State of Illinois and the City of Chicago",
    "France and Germany",
    "England & Wales",
    "IonQ in collaboration with Microsoft",
    "X in collaboration with Y",
    "Robert Phaal, Clare Farrukh and David Probert",
    "Benedetti, Garcia-Pintos, Perdomo, Leyton-Ortega, Nam & Perdomo-Ortiz",
    "small and medium-sized enterprises (SMEs)",
    "Small and Medium-Sized Enterprises (SMEs)",
    "relevant ministries and agencies",
    "companies and other organizations",
    "Federal Departments and Agencies",
    "Media & Entertainment",
]


@pytest.mark.parametrize("name", SINGLE_ORGANISATIONS)
def test_single_organisations_are_kept(name):
    assert not ca.is_composite_actor(name), ca.composite_analysis(name)


@pytest.mark.parametrize("name", PAIRS_OR_GENERIC)
def test_pairs_and_generic_phrases_are_rejected(name):
    assert ca.is_composite_actor(name), ca.composite_analysis(name)


def test_person_category_makes_ampersand_pair():
    # "X & Y" with two bare names is a firm name by default, but not when the
    # record says it is a person.
    assert not ca.is_composite_actor("Kurt & Peter")
    assert ca.is_composite_actor("Kurt & Peter", "individual")


def test_names_without_conjunction_untouched():
    for name in ["IonQ", "Quantinuum", "R&D Canada", "Defence R&D Canada"]:
        assert ca.composite_analysis(name)[0] == "single"


def _record(entity, category="national government institutions"):
    return {
        "entity": entity,
        "status": "entity",
        "category": category,
        "occurrence_sentence": f"{entity} funds quantum research.",
        "source_document": "doc.pdf",
        "page": 1,
        "confidence": "high",
    }


def test_canonicalize_keeps_single_org_and_drops_pair():
    records = [
        _record("Science and Technology Facilities Council (STFC)"),
        _record("UK Research and Innovation (UKRI)"),
        _record("Google and IBM", "large enterprises"),
        _record("relevant ministries and agencies"),
    ]
    nodes = ca.canonicalize(records)
    names = {n["entity"] for n in nodes}
    assert names == {
        "Science and Technology Facilities Council (STFC)",
        "UK Research and Innovation (UKRI)",
    }
    stfc = next(n for n in nodes if n["entity"].startswith("Science"))
    assert "STFC" in stfc["aliases"]
    # Kept single organisations are no longer all flagged as composites.
    assert stfc["review_reason"] != "possible_composite_actor"
    assert stfc["needs_review"] is False


def test_review_flag_only_for_ambiguous_names():
    flagged, reason = ca.review_flags(_record("Knut and Alice Wallenberg Foundation",
                                              "non-governmental and non-profit organizations"))
    assert flagged and reason == "possible_composite_actor"
    flagged, reason = ca.review_flags(_record("Ministry of Science and ICT"))
    assert not flagged
