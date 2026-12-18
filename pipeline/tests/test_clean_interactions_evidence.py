"""Phase 2: evidence patterns (stems, new verbs, German), vague endpoints, alias-aware name check."""

import json
import sys
from pathlib import Path

import pytest

PIPELINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PIPELINE))

import clean_interactions as ci  # noqa: E402


def edge(src, tgt, sentence, phrase=""):
    return {
        "source_actor": src, "target_actor": tgt,
        "interaction_phrase": phrase or sentence[:40],
        "occurrence_sentence": sentence,
        "source_document": "doc.pdf", "page": 1,
    }


def kept(e, alias_index=None):
    e = ci.clean_edge_fields(e)
    if ci.should_drop(e, alias_index):
        return None
    e = ci.infer_relation_label(e)
    return None if ci.should_drop(e, alias_index) else e


@pytest.mark.parametrize("target,sentence", [
    ("Beta Fund", "Alpha Corp is supported by Beta Fund through a seed grant."),
    ("Beta University", "Alpha Corp has been supporting Beta University for years."),
    ("Beta Fund", "Beta Fund is funding Alpha Corp's new quantum lab."),
    ("Beta Fund", "Beta Fund invests in Alpha Corp."),
    ("Beta Fund", "Beta Fund backed Alpha Corp in its series A round."),
    ("Beta Ministry", "Beta Ministry oversees Alpha Corp's national programme."),
    ("Beta University", "Alpha Corp represents Beta University in the steering board."),
    ("Beta Ministry", "Beta Ministry commissioned Alpha Corp to build the testbed."),
    ("Beta University", "Alpha Corp signed an MoU with Beta University on quantum education."),
    ("Beta University", "Alpha Corp and Beta University signed a memorandum of understanding."),
    ("Beta Science Park", "Alpha Corp is headquartered at Beta Science Park."),
    ("Beta University", "Alpha Corp is collaborating with Beta University on sensing."),
    ("Beta University", "Alpha Corp acquires Beta University's spin-out unit."),
    ("Beta Ministry", "Beta Ministry appointed Alpha Corp as lead contractor."),
])
def test_english_inflections_and_new_verbs_are_evidence(target, sentence):
    e = kept(edge("Alpha Corp", target, sentence, phrase=sentence))
    assert e is not None, sentence
    assert e["relation_label"] != "no_explicit_relation"


@pytest.mark.parametrize("sentence,label", [
    ("Das Projekt der Alpha GmbH wird von der Beta Stiftung gefördert.", "collaborative_leadership"),
    ("Die Förderung der Alpha GmbH durch die Beta Stiftung läuft bis 2027.", "collaborative_leadership"),
    ("Die Beta Stiftung finanziert die Alpha GmbH seit 2020.", "collaborative_leadership"),
    ("Die Alpha GmbH wurde 2019 von der Beta Stiftung gegründet.", "collaborative_leadership"),
    ("Die Alpha GmbH kooperiert eng mit der Beta Stiftung.", "networking"),
    ("Die Kooperation zwischen Alpha GmbH und Beta Stiftung ist erfolgreich.", "networking"),
    ("Die Zusammenarbeit von Alpha GmbH und Beta Stiftung wird ausgebaut.", "networking"),
    ("Die Alpha GmbH arbeitet seit Jahren mit der Beta Stiftung zusammen.", "networking"),
    ("Die Alpha GmbH ist an dem Vorhaben der Beta Stiftung beteiligt.", "networking"),
    ("Die Alpha GmbH entwickelt gemeinsam mit der Beta Stiftung neue Sensoren.", "technology_transfer"),
    ("Die Alpha GmbH ist Partner der Beta Stiftung im Quantennetzwerk.", "networking"),
    ("Die Alpha GmbH wird von der Beta Stiftung unterstützt.", "collaborative_leadership"),
    ("Die Studie wurde im Auftrag der Beta Stiftung von der Alpha GmbH erstellt.", "collaborative_leadership"),
])
def test_german_evidence(sentence, label):
    e = kept(edge("Alpha GmbH", "Beta Stiftung", sentence, phrase=sentence))
    assert e is not None, sentence
    assert e["relation_label"] in {label, "collaborative_leadership", "networking", "technology_transfer"}


def test_no_evidence_still_dropped():
    assert kept(edge("Alpha Corp", "Beta University", "Alpha Corp and Beta University are both in Munich.")) is None


def test_old_exact_forms_still_work():
    assert kept(edge("Alpha Corp", "Beta Fund", "Alpha Corp was funded by Beta Fund in 2021.")) is not None
    assert kept(edge("Alpha Corp", "Beta Lab", "Alpha Corp spun off from Beta Lab.")) is not None


def test_commission_noun_and_found_are_not_evidence():
    # "European Commission" (noun) and "found" (past of find) must not count.
    assert kept(edge("Alpha Corp", "European Commission",
                     "Alpha Corp and the European Commission are mentioned in the report.")) is None
    assert kept(edge("Alpha Corp", "Beta University",
                     "Alpha Corp found that Beta University had the largest cleanroom.")) is None


def test_announced_comparison_sentence_is_not_evidence():
    s = ("Google (US) announced 1,000 logical qubits by 2029 (May 2021 announcement), IonQ (US) "
         "announced 1,024 logical qubits by 2028 (December 2020 announcement). Japan (Moonshot R&D Program) "
         "(January 2020 announcement) targets dozens to 100 logical qubits by 2030 (accelerated schedule).")
    assert kept(edge("Google", "Japan", s, phrase="announced 1,000 logical qubits by 2029")) is None


def test_announced_single_announcement_still_evidence():
    s = "PASQAL announced the appointment of Wasiq Bokhari as chairman of its board of directors."
    assert kept(edge("PASQAL", "Wasiq Bokhari", s)) is not None


def test_evidence_inside_actor_name_does_not_count():
    # "Alliance" only occurs inside the actor's own name.
    assert kept(edge("Resonance Alliance Inc.", "Resonance", "2026 © Resonance Alliance Inc. All content here.")) is None
    assert kept(edge("European Investment Fund", "Alpha Corp",
                     "The European Investment Fund and Alpha Corp are listed in Annex 2.")) is None
    # ... but a real relation word next to such a name still counts.
    assert kept(edge("European Investment Fund", "Alpha Corp",
                     "The European Investment Fund invested in Alpha Corp in 2022.")) is not None


def test_vague_word_in_sentence_no_longer_matters_only_endpoints():
    s = "Researchers at Beta University collaborate with Alpha Corp on ion traps."
    assert kept(edge("Alpha Corp", "Beta University", s)) is not None
    assert ci.is_vague_endpoint("researchers")
    assert ci.is_vague_endpoint("UK companies")
    assert not ci.is_vague_endpoint("Association of Companies")
    assert not ci.is_vague_endpoint("Beta University")


def test_alias_aware_name_check():
    nodes = [
        {"entity": "Science and Technology Facilities Council (STFC)", "canonical_actor_key": "science and technology facilities council",
         "aliases": ["STFC", "Science and Technology Facilities Council", "Science and Technology Facilities Council (STFC)"]},
        {"entity": "UK Research and Innovation (UKRI)", "canonical_actor_key": "uk research and innovation",
         "aliases": ["UKRI", "UK Research and Innovation", "UK Research and Innovation (UKRI)"]},
        {"entity": "Hartree Centre", "canonical_actor_key": "hartree centre", "aliases": ["Hartree Centre", "Hartree"]},
    ]
    idx = ci.build_alias_index(nodes)
    # LLM copied the canonical names; the sentence only uses other known aliases.
    e = edge("UK Research and Innovation (UKRI)", "Hartree Centre",
             "Funding from UKRI supports the Hartree supercomputing site.")
    assert not ci.relation_phrase_links_actors(e)            # old behaviour: names not found
    assert ci.relation_phrase_links_actors(e, idx)           # aliases make it link
    assert kept(e, idx) is not None
    # Since the relation-rules revision, an abbreviation given in the actor
    # name ("(UKRI)") and a distinctive first word ("Hartree") count as the
    # actor even without the index, so this sentence is kept either way ...
    assert kept(e) is not None
    # ... but a name that only the alias index knows still needs the index.
    nodes[2]["aliases"].append("Daresbury supercomputer")
    idx = ci.build_alias_index(nodes)
    e = edge("UK Research and Innovation (UKRI)", "Hartree Centre",
             "Funding from UKRI supports the Daresbury supercomputer.")
    assert kept(e, idx) is not None
    assert kept(e) is None


def test_main_reads_aliases_from_actor_nodes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("2_actor_nodes.json").write_text(json.dumps([
        {"entity": "Bundesministerium für Bildung und Forschung (BMBF)", "aliases": ["BMBF", "Bundesforschungsministerium"]},
        {"entity": "Walther-Meißner-Institut (WMI)", "aliases": ["WMI"]},
    ]), encoding="utf-8")
    Path("3_interaction_results.json").write_text(json.dumps([edge(
        "Bundesministerium für Bildung und Forschung (BMBF)", "Walther-Meißner-Institut (WMI)",
        "Das Bundesforschungsministerium fördert das WMI mit 10 Mio. Euro.", phrase="fördert")]), encoding="utf-8")
    ci.main()
    out = json.loads(Path("4_edges.json").read_text())
    assert len(out) == 1 and out[0]["relation_label"] == "collaborative_leadership"
