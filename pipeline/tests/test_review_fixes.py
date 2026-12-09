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


# ---- 1: speaker line-ups ----------------------------------------------------

QAICOFFEE = (
    "Meet these 6: Steve Yalovitser (Amazon Web Services); Joseph Wolfe (DLA Piper); "
    "Zack Shapiro (Bitcoin Policy Institute); Ton Van't Noordende (QDNL Participations); "
    "Ilana Wisby (Quantum Moth); Michael Strike (Quantum Resistant Ledger)."
)
QAICOFFEE_TITLE = (
    "MEET 6 SPEAKERS APPEARING AT QUANTUM + AI 2025 _Over 80 speakers are appearing October 19-21 "
    "at Q+AI With Quantum + Crypto in New York City. " + QAICOFFEE
)
QAICOFFEE_NODES = [
    node("Steve Yalovitser", "individual"), node("Joseph Wolfe", "individual"),
    node("Zack Shapiro", "individual"), node("Ton Van't Noordende", "individual"),
    node("Ilana Wisby", "individual"), node("Michael Strike", "individual"),
    node("Amazon Web Services", "large enterprises"), node("DLA Piper", "large enterprises"),
    node("QDNL Participations", "financial support institutions"),
    node("Quantum Moth", "small and medium-sized enterprises"),
]
QAI_ALIASES = ci.build_alias_index(QAICOFFEE_NODES)
QAI_CATEGORIES = ci.build_category_index(QAICOFFEE_NODES)


@pytest.mark.parametrize("src,tgt", [
    ("Steve Yalovitser", "Michael Strike"),
    ("Joseph Wolfe", "Zack Shapiro"),
    ("Ton Van't Noordende", "Ilana Wisby"),
])
@pytest.mark.parametrize("sentence,phrase", [
    (QAICOFFEE, "Meet these 6"),
    (QAICOFFEE_TITLE, "SPEAKERS APPEARING AT QUANTUM + AI 2025"),
])
def test_speaker_lineup_person_pairs_dropped(src, tgt, sentence, phrase):
    e = edge(src, tgt, sentence, phrase=phrase, label="networking")
    assert ci.is_speaker_list_pair(ci.clean_edge_fields(e), QAI_ALIASES, QAI_CATEGORIES)
    assert kept(e, QAI_ALIASES, QAI_CATEGORIES) is None


def test_speaker_lineup_person_to_own_organisation_kept():
    e = edge("Steve Yalovitser", "Amazon Web Services", QAICOFFEE,
             phrase="Steve Yalovitser (Amazon Web Services)", label="networking")
    assert not ci.is_speaker_list_pair(ci.clean_edge_fields(e), QAI_ALIASES, QAI_CATEGORIES)


def test_workshop_talks_from_list_dropped():
    sentence = (
        "The Quantum Energy Initiative is organizing its first international workshop in Singapore in "
        "November 20th-24th, 2023 with confirmed talks from Michel Devoret (Yale University), Peter Zoller "
        "(ICOQI, Innsbruck), Giulia Ferrini (Chalmers University), Masahito Ueda (University of Tokyo), "
        "Janet Anders (Exeter University) and Benjamin Huard (ENS Lyon) among other speakers."
    )
    nodes = [node(n, "individual") for n in ("Michel Devoret", "Peter Zoller", "Benjamin Huard")]
    e = edge("Benjamin Huard", "Peter Zoller", sentence, phrase="with confirmed talks from")
    assert kept(e, ci.build_alias_index(nodes), ci.build_category_index(nodes)) is None


@pytest.mark.parametrize("src,tgt,sentence", [
    # Co-founders: a real joint act, no speaking context.
    ("Alexia Auffèves", "Robert Whitney",
     "Its founders are Alexia Auffèves (now, Director of the CNRS International Research Lab MajuLab in "
     "Singapore), Robert Whitney (CNRS LPMMC Grenoble), Janine Splettstoesser (Chalmers University, Sweden) "
     "and Olivier Ezratty (quantum technology expert)."),
    # Co-authors of a report.
    ("Watse Castelein", "Sylwia Kostka",
     "This report was prepared by Watse Castelein (AEI), Sylwia Kostka (NCN) and Justyna Mitan-Piłat (NCN) "
     "in collaboration with all QuantERA partners."),
    # Speaking context, but the people did something together.
    ("Alice Smith", "Bob Jones",
     "Keynote speakers Alice Smith (MIT), Bob Jones (IBM) and Carol White (Google) jointly developed the "
     "new error-correction benchmark."),
])
def test_person_lists_with_a_real_relation_kept(src, tgt, sentence):
    names = [src, tgt]
    nodes = [node(n, "individual") for n in names]
    e = ci.clean_edge_fields(edge(src, tgt, sentence))
    assert not ci.is_speaker_list_pair(e, ci.build_alias_index(nodes), ci.build_category_index(nodes))


def test_organisations_in_a_panel_list_are_not_touched():
    sentence = ("A panel on quantum error correction brought together perspectives from NVIDIA, Qblox, "
                "and Riverlane, highlighting the growing importance of decoding performance.")
    nodes = [node("NVIDIA", "large enterprises"), node("Qblox", "small and medium-sized enterprises")]
    e = ci.clean_edge_fields(edge("NVIDIA", "Qblox", sentence))
    assert not ci.is_speaker_list_pair(e, ci.build_alias_index(nodes), ci.build_category_index(nodes))


def test_people_without_known_category_are_not_touched():
    e = ci.clean_edge_fields(edge("Joseph Wolfe", "Zack Shapiro", QAICOFFEE, phrase="Meet these 6"))
    assert not ci.is_speaker_list_pair(e, None, None)


def test_list_items_keep_affiliation_with_its_person():
    items = ci.list_items("Talks from Peter Zoller (ICOQI, Innsbruck), Janet Anders (Exeter) and Ben Huard (ENS).")
    assert any("Peter Zoller (ICOQI, Innsbruck)" in i for i in items)
    assert len(items) == 3


# ---- 2: mirror duplicates ---------------------------------------------------

def test_mirror_pair_same_sentence_keeps_one_edge():
    s = "SEEQC, the digital quantum computing company, today announced with HQS Quantum Simulations that it has run an algorithm."
    a = edge("HQS Quantum Simulations", "SEEQC", s, phrase="run an algorithm", label="collaborative_leadership")
    b = edge("SEEQC", "HQS Quantum Simulations", s, phrase="announced with HQS", label="collaborative_leadership")
    out = ci.dedupe_edges([a, b])
    assert len(out) == 1
    assert out[0]["source_actor"] == "SEEQC"  # mentioned first


def test_mirror_pair_keeps_passive_agent_as_source():
    s = "The ERC, set up by the European Union in 2007, is the premier European funding organisation."
    a = edge("European Research Council (ERC)", "European Union", s, label="collaborative_leadership")
    b = edge("European Union", "European Research Council (ERC)", s, label="collaborative_leadership")
    out = ci.dedupe_edges([a, b])
    assert [(e["source_actor"], e["target_actor"]) for e in out] == [
        ("European Union", "European Research Council (ERC)")]


def test_mirror_pair_co_led_by_two_investors():
    s = "Quantum Motion raised $160 million Series C co-led by DCVC and Kembara."
    a = edge("Quantum Motion", "Kembara", s, label="collaborative_leadership")
    b = edge("Kembara", "Quantum Motion", s, label="collaborative_leadership")
    assert ci.dedupe_edges([a, b])[0]["source_actor"] == "Kembara"


def test_mirror_symmetric_label_keeps_first():
    s = "Welinq and OVHCloud Partner on Networked Quantum Computing Architectures"
    a = edge("Welinq", "OVHcloud", s, label="networking")
    b = edge("OVHcloud", "Welinq", s, label="networking")
    out = ci.dedupe_edges([a, b])
    assert len(out) == 1 and out[0]["source_actor"] == "Welinq"


@pytest.mark.parametrize("b_kwargs", [
    {"sentence": "IonQ announced a collaboration with Amazon Braket to integrate its computers."},  # other sentence
    {"label": "technology_transfer"},                                                                # other label
    {"page": 2},                                                                                       # other page
    {"doc": "other.pdf"},                                                                              # other document
])
def test_mirror_rule_needs_same_sentence_label_page_and_document(b_kwargs):
    s = "IONQ and Amazon Braket announced a collaboration to provide quantum computing services."
    a = edge("IonQ", "Amazon Braket", s, label="collaborative_leadership")
    b = edge("Amazon Braket", "IonQ", b_kwargs.get("sentence", s),
             label=b_kwargs.get("label", "collaborative_leadership"),
             page=b_kwargs.get("page", 1), doc=b_kwargs.get("doc", "doc.pdf"))
    assert len(ci.dedupe_edges([a, b])) == 2


def test_exact_repeat_with_other_phrase_is_one_edge():
    s = "Riverlane today announced the appointment of Professor Barbara Terhal as a Riverlane Fellow."
    a = edge("Riverlane", "Barbara Terhal", s, phrase="appointment of", label="collaborative_leadership")
    b = edge("Riverlane", "Barbara Terhal", s, phrase="announced the appointment", label="collaborative_leadership")
    assert len(ci.dedupe_edges([a, b])) == 1


# ---- 3: generic class names -------------------------------------------------

@pytest.mark.parametrize("name", [
    "startups", "member states", "Member States", "Partners", "SMBs", "legislature", "the legislature",
    "co-legislators", "key players in the tech industry", "institutions of higher education",
    "the office", "the executive committee", "Start-ups", "venture capital firms", "research institutes",
    "the quantum community",
])
def test_generic_class_names_rejected(name):
    assert ca.is_generic_class_name(name)
    assert not ca.is_actor_node({"entity": name, "status": "entity", "category": "universities"})
    assert ci.is_vague_endpoint(name)


@pytest.mark.parametrize("name", [
    "Legislative Budget Board", "Finance Ministers", "EQT Partners", "Canaan Partners", "United Nations",
    "United States", "quantum circuits",               # lower-cased company name, head is not a class noun
    "office of science and technology policy",        # lower-cased real name with an "of" tail
    "the speaker of the house of representatives", "the governor", "planqc", "imec", "infineon",
    "Quantum Industry Canada", "Office of Science and Technology Policy", "Executive Committee of NATO",
    # merge_rewrites.json renames these per source ("government" in Japan25.pdf -> "Japan Government").
    "government", "the national government", "federal government", "ministry", "cabinet",
])
def test_named_actors_are_not_generic(name):
    assert not ca.is_generic_class_name(name)


def test_generic_endpoint_edge_dropped_and_named_kept():
    s = "The office shall coordinate with the Legislative Budget Board on the quantum initiative budget."
    assert kept(edge("the office", "Legislative Budget Board", s)) is None
    s2 = "The Legislative Budget Board will coordinate with the Texas Quantum Initiative on the budget."
    assert kept(edge("Legislative Budget Board", "Texas Quantum Initiative", s2)) is not None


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


# ---- reach: replay --apply rewrites the stages in place ----------------------

def test_replay_apply_rewrites_cleaned_files(tmp_path, monkeypatch):
    sys.path.insert(0, str(PIPELINE / "tools"))
    import replay_clean as R

    doc = tmp_path / "news_outputs" / "qaicoffee"
    doc.mkdir(parents=True)
    (tmp_path / "pdf_outputs").mkdir()
    (tmp_path / "site_outputs").mkdir()
    actors = [{"entity": n["entity"], "status": "entity", "category": n["category"],
               "occurrence_sentence": QAICOFFEE, "page": 1, "source_document": "u"} for n in QAICOFFEE_NODES]
    actors.append({"entity": "Japan (日本)", "status": "entity", "category": "country"})
    actors.append({"entity": "South Korea (대한민국)", "status": "entity", "category": "country"})
    actors.append({"entity": "startups", "status": "entity", "category": "small and medium-sized enterprises"})
    raw = [
        {"source_actor": "Joseph Wolfe", "target_actor": "Zack Shapiro", "interaction_phrase": "Meet these 6",
         "occurrence_sentence": QAICOFFEE, "source_document": "u", "page": 1, "relation_label": "networking"},
        {"source_actor": "Steve Yalovitser", "target_actor": "Amazon Web Services",
         "interaction_phrase": "Steve Yalovitser (Amazon Web Services)", "occurrence_sentence": QAICOFFEE,
         "source_document": "u", "page": 1, "relation_label": "networking"},
    ]
    (doc / "1_actor_results.json").write_text(json.dumps(actors), encoding="utf-8")
    (doc / "3_interaction_results.json").write_text(json.dumps(raw), encoding="utf-8")
    (doc / "5_edges.json").write_text("[]", encoding="utf-8")
    (doc / "run.log").write_text("old log\n", encoding="utf-8")

    args = type("A", (), {"news": 10**9, "sites": 10**9, "seed": 7, "only_pdf": None})()
    R.apply_in_place(args, outputs_root=tmp_path)

    nodes = json.loads((doc / "5_nodes.json").read_text(encoding="utf-8"))
    edges = json.loads((doc / "5_edges.json").read_text(encoding="utf-8"))
    names = {n["entity"] for n in nodes}
    assert "startups" not in names
    japan = next(n for n in nodes if n["entity"].startswith("Japan"))
    assert all("Korea" not in a for a in japan["aliases"])
    assert [(e["source_actor"], e["target_actor"]) for e in edges] == [("Steve Yalovitser", "Amazon Web Services")]
    assert "replay_clean.py --apply" in (doc / "run.log").read_text(encoding="utf-8")
    assert json.loads((doc / "1_actor_results.json").read_text(encoding="utf-8")) == actors
