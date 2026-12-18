"""Relation rules in clean_interactions: affiliations, units of a parent,
org-to-org relations without the old evidence words, short and pronoun
mentions, co-listed cliques, non-relation contexts and labels.

The sentences are written for these tests (invented companies and people),
not copied from the reviewed samples, so they check the general rules.
"""

import sys
from pathlib import Path

import pytest

PIPELINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PIPELINE))

import clean_interactions as ci  # noqa: E402

PEOPLE = ["Maria Lindqvist", "Tomás Herrera", "Kenji Morita", "Anna Becker",
          "Paul Okafor", "Lena Vogt", "Sara Nilsson"]
ORGS = ["Borealis Quantum", "Nordlicht Photonics GmbH", "Arcadia Instruments",
        "University of Westbrook", "Westbrook Centre for Quantum Matter",
        "National Quantum Office (NQO)", "Helios Ventures", "Cobalt Capital",
        "Meridian Bank", "Quantum Valley Alliance", "Lakeside Institute of Technology",
        "Atlas Cryogenics", "Vireo Systems", "Kestrel Labs", "Orion Computing",
        "Pemberton University", "Daily Qubit", "Journal of Applied Quantum Physics",
        "Ministry of Digital Affairs", "Technische Universität Feldberg",
        "Institut für Quantenoptik", "Republic of Avalonia", "Greenfield Bank Group"]
COUNTRIES = ["Avalonia"]
MEDIA = ["Daily Qubit", "Journal of Applied Quantum Physics"]


def _nodes():
    nodes = []
    for p in PEOPLE:
        nodes.append({"entity": p, "category": "individual", "aliases": [p]})
    for o in ORGS:
        cat = "media and cultural institutions" if o in MEDIA else "companies"
        nodes.append({"entity": o, "category": cat, "aliases": [o]})
    for c in COUNTRIES:
        nodes.append({"entity": c, "category": "national government", "aliases": [c]})
    return nodes


ALIAS = ci.build_alias_index(_nodes())
CATS = ci.build_category_index(_nodes())


def edge(src, tgt, sentence, phrase=None):
    return {
        "source_actor": src, "target_actor": tgt,
        "interaction_phrase": phrase or sentence,
        "occurrence_sentence": sentence,
        "source_document": "doc", "page": 1,
    }


def label(e):
    """Cleaned label, or None when the edge is dropped (full clean_edges path)."""
    out = ci.clean_edges([e], ALIAS, CATS)
    return out[0]["relation_label"] if out else None


# ---------------------------------------------------------------------------
# 1. Person -> organisation affiliation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt,sentence,expected", [
    ("Maria Lindqvist", "Borealis Quantum",
     "Maria Lindqvist, chief executive of Borealis Quantum, expects the first systems to ship next year.",
     "collaborative_leadership"),
    ("Tomás Herrera", "Arcadia Instruments",
     "Arcadia Instruments CTO Tomás Herrera presented the new control stack to customers.",
     "collaborative_leadership"),
    ("Kenji Morita", "University of Westbrook",
     "“The result surprised us,” said Kenji Morita, a professor of physics at the University of Westbrook.",
     "networking"),
    ("Anna Becker", "Borealis Quantum",
     "Anna Becker, who co-founded Borealis Quantum in 2019, will step back from daily operations.",
     "collaborative_leadership"),
    ("Paul Okafor", "Vireo Systems",
     "Paul Okafor, a former senior engineer at Vireo Systems, now advises several start-ups.",
     "networking"),
    # A board seat is a membership; chairing the board is a leading role.
    ("Lena Vogt", "Helios Ventures",
     "Lena Vogt has joined the board of Helios Ventures.",
     "networking"),
    ("Lena Vogt", "Cobalt Capital",
     "Lena Vogt, chair of the board of Cobalt Capital, said the fund will focus on hardware.",
     "collaborative_leadership"),
    ("Lena Vogt", "Technische Universität Feldberg",
     "Lena Vogt, Professorin für Experimentalphysik an der Technische Universität Feldberg, leitet das Projekt.",
     "networking"),
    ("Sara Nilsson", "Ministry of Digital Affairs",
     "Sara Nilsson, Minister of the Ministry of Digital Affairs, opened the new test bed.",
     "collaborative_leadership"),
])
def test_affiliation_kept_with_role_label(src, tgt, sentence, expected):
    assert label(edge(src, tgt, sentence)) == expected


def test_quoted_by_media_is_not_an_affiliation():
    e = edge("Maria Lindqvist", "Daily Qubit",
             "Maria Lindqvist told Daily Qubit that the company is not for sale.")
    assert label(e) is None


def test_person_speaking_at_event_is_not_an_affiliation():
    e = edge("Kenji Morita", "Quantum Valley Alliance",
             "Kenji Morita spoke at the annual meeting of the Quantum Valley Alliance in Oslo.")
    assert label(e) is None


def test_pronoun_refers_to_person_in_affiliation():
    e = edge("Tomás Herrera", "Kestrel Labs",
             "Before founding his own company, Tomás Herrera spent eight years at Kestrel Labs, where he led the photonics group.")
    assert label(e) is not None


# ---------------------------------------------------------------------------
# 2. Organisation -> organisation relations without the old evidence words
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt,sentence", [
    ("Borealis Quantum", "Meridian Bank",
     "Borealis Quantum has signed a three-year deal with Meridian Bank to test portfolio optimisation."),
    ("Atlas Cryogenics", "Orion Computing",
     "Atlas Cryogenics will supply dilution refrigerators to Orion Computing for its new data centre."),
    ("Helios Ventures", "Kestrel Labs",
     "The funding round for Kestrel Labs was led by Helios Ventures."),
    ("Westbrook Centre for Quantum Matter", "University of Westbrook",
     "The Westbrook Centre for Quantum Matter is part of the University of Westbrook."),
    ("Vireo Systems", "Quantum Valley Alliance",
     "Vireo Systems became a founding member of the Quantum Valley Alliance."),
    ("Kestrel Labs", "Orion Computing",
     "Kestrel Labs and Orion Computing have joined forces to build a hybrid quantum cloud."),
    ("Institut für Quantenoptik", "Technische Universität Feldberg",
     "Das Institut für Quantenoptik ist Teil der Technische Universität Feldberg."),
])
def test_org_relations_without_old_evidence_words_kept(src, tgt, sentence):
    assert label(edge(src, tgt, sentence)) is not None


def test_investor_in_country_project_kept():
    e = edge("Greenfield Bank Group", "Avalonia",
             "A $40 million loan from the Greenfield Bank Group will fund Avalonia's national quantum network.")
    assert label(e) is not None


def test_plain_co_location_still_dropped():
    e = edge("Arcadia Instruments", "Kestrel Labs",
             "Arcadia Instruments and Kestrel Labs are both based in Westbrook.")
    assert label(e) is None


# ---------------------------------------------------------------------------
# 3. Short names, abbreviations, "the company"
# ---------------------------------------------------------------------------

def test_abbreviation_counts_as_the_actor():
    e = edge("National Quantum Office (NQO)", "Kestrel Labs",
             "The NQO awarded a grant to Kestrel Labs to develop a cryogenic memory.")
    assert label(e) is not None


def test_the_company_stands_for_the_named_org():
    e = edge("Borealis Quantum", "Orion Computing",
             "Borealis Quantum said the company will deliver two systems to Orion Computing next year.")
    assert label(e) is not None


def test_absent_endpoint_still_dropped():
    e = edge("Borealis Quantum", "Meridian Bank",
             "The company signed a supply agreement with a large European bank.")
    assert label(e) is None


# ---------------------------------------------------------------------------
# 4. Co-listed items (cliques)
# ---------------------------------------------------------------------------

LONG_LIST = ("Participants include Borealis Quantum, Arcadia Instruments, Atlas Cryogenics, "
             "Vireo Systems, Kestrel Labs and Orion Computing.")


def test_pair_inside_long_enumeration_dropped():
    assert label(edge("Atlas Cryogenics", "Vireo Systems", LONG_LIST)) is None


def test_lead_to_member_pair_kept():
    s = ("The consortium, led by Pemberton University, includes Borealis Quantum, Arcadia Instruments, "
         "Atlas Cryogenics and Vireo Systems.")
    assert label(edge("Pemberton University", "Atlas Cryogenics", s)) is not None


def test_short_explicit_partnership_keeps_all_pairs():
    s = "Kestrel Labs, Vireo Systems and Orion Computing signed an agreement to share cryogenic test facilities."
    assert label(edge("Kestrel Labs", "Orion Computing", s)) is not None
    assert label(edge("Vireo Systems", "Orion Computing", s)) is not None


def test_partnership_between_four_kept_but_not_between_seven():
    four = ("The partnership between Borealis Quantum, Arcadia Instruments, Atlas Cryogenics "
            "and Vireo Systems will run for five years.")
    assert label(edge("Arcadia Instruments", "Vireo Systems", four)) is not None
    seven = ("The partnership between Borealis Quantum, Arcadia Instruments, Atlas Cryogenics, "
             "Vireo Systems, Kestrel Labs, Orion Computing and Meridian Bank will run for five years.")
    assert label(edge("Arcadia Instruments", "Kestrel Labs", seven)) is None


# ---------------------------------------------------------------------------
# 5. Non-relation contexts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt,sentence", [
    ("Borealis Quantum", "Orion Computing",
     "Borealis Quantum is racing against Orion Computing to deliver the first error-corrected machine."),
    ("Kestrel Labs", "Vireo Systems",
     "Kestrel Labs' qubits are faster than those of Vireo Systems, according to the benchmark."),
    ("Pemberton University", "Journal of Applied Quantum Physics",
     "The findings of Pemberton University were published in the Journal of Applied Quantum Physics."),
    ("Atlas Cryogenics", "Arcadia Instruments",
     "Atlas Cryogenics and Arcadia Instruments will both exhibit at the Quantum Valley trade fair."),
])
def test_non_relation_contexts_dropped(src, tgt, sentence):
    assert label(edge(src, tgt, sentence)) is None


def test_proposed_bill_without_relation_dropped():
    e = edge("Ministry of Digital Affairs", "Kestrel Labs",
             "Under the proposed Quantum Readiness Act, the Ministry of Digital Affairs could fund companies such as Kestrel Labs.")
    assert label(e) is None


def test_rivalry_word_does_not_hide_a_partnership():
    e = edge("Borealis Quantum", "Orion Computing",
             "Former rivals Borealis Quantum and Orion Computing announced a partnership on error correction.")
    assert label(e) is not None


def test_more_than_an_amount_is_not_a_comparison():
    e = edge("Helios Ventures", "Kestrel Labs",
             "Helios Ventures invested more than $20 million in Kestrel Labs.")
    assert label(e) is not None


def test_byline_still_dropped_but_by_in_text_is_fine():
    by = edge("Maria Lindqvist", "Tomás Herrera", "By Maria Lindqvist and Tomás Herrera")
    assert label(by) is None
    e = edge("Helios Ventures", "Kestrel Labs",
             "The seed round was led by Helios Ventures and Kestrel Labs will use it to hire engineers.")
    assert label(e) is not None


# ---------------------------------------------------------------------------
# 6. Labels
# ---------------------------------------------------------------------------

def test_supply_and_licensing_are_technology_transfer():
    e = edge("Atlas Cryogenics", "Orion Computing",
             "Atlas Cryogenics will supply dilution refrigerators to Orion Computing for its new data centre.")
    assert label(e) == "technology_transfer"
    e = edge("Kestrel Labs", "Vireo Systems",
             "Kestrel Labs licensed its error-mitigation software to Vireo Systems.")
    assert label(e) == "technology_transfer"


def test_funding_is_leadership_and_membership_is_networking():
    e = edge("Helios Ventures", "Kestrel Labs",
             "The funding round for Kestrel Labs was led by Helios Ventures.")
    assert label(e) == "collaborative_leadership"
    e = edge("Vireo Systems", "Quantum Valley Alliance",
             "Vireo Systems became a founding member of the Quantum Valley Alliance.")
    assert label(e) == "networking"


# ---------------------------------------------------------------------------
# Kinds from the "wrongly dropped" check (units, hosting, countries, investment)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("src,tgt,sentence,expected", [
    ("Kestrel Labs", "Pemberton University",
     "Kestrel Labs, the applied research unit of Pemberton University, will host the new cryostat.",
     "networking"),
    ("Orion Computing", "Lakeside Institute of Technology",
     "The Orion Computing system is located at the Lakeside Institute of Technology and operated by its research computing team.",
     "networking"),
    ("Avalonia", "Quantum Valley Alliance",
     "Avalonia has joined the Quantum Valley Alliance as its ninth member state.",
     "networking"),
    ("Arcadia Instruments", "Kestrel Labs",
     "Arcadia Instruments is a customer of Kestrel Labs.",
     "technology_transfer"),
])
def test_unit_location_membership_customer(src, tgt, sentence, expected):
    assert label(edge(src, tgt, sentence)) == expected


def test_foreign_investment_in_country_kept():
    e = edge("Atlas Cryogenics", "Republic of Avalonia",
             "Atlas Cryogenics will invest 50 million euros in a new plant in the Republic of Avalonia.")
    assert label(e) is not None


@pytest.mark.parametrize("src,tgt,sentence", [
    ("Borealis Quantum", "Vireo Systems", "Unlike Vireo Systems, Borealis Quantum builds its own chips."),
    ("Kenji Morita", "Paul Okafor", "Kenji Morita and Paul Okafor were among the speakers."),
])
def test_no_relation_stated_dropped(src, tgt, sentence):
    assert label(edge(src, tgt, sentence)) is None
