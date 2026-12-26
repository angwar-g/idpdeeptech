"""Edge check: keys, applying stored verdicts, asking only what is missing."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import clean_interactions  # noqa: E402
import edge_verdicts as ev  # noqa: E402
import pipeline_resume  # noqa: E402
import verify_edges as ve  # noqa: E402
from llm_client import LLMFatalError  # noqa: E402

SENTENCE = "Alpha GmbH and Beta University signed a cooperation agreement in Berlin."


def edge(a="Alpha GmbH", b="Beta University", sentence=SENTENCE, label="networking"):
    return {"source_actor": a, "target_actor": b, "interaction_phrase": "signed a cooperation agreement",
            "occurrence_sentence": sentence, "relation_label": label, "source_document": "x.pdf", "page": 1}


def folder(path, edges):
    path.mkdir(parents=True, exist_ok=True)
    (path / "4_edges.json").write_text(json.dumps(edges), encoding="utf-8")
    return path


def fake_llm(verdict, log):
    async def complete(prompt, max_tokens=None):
        n = prompt.split("<items>")[1].count("\nA: ")
        log.append(n)
        return json.dumps([{"id": i, "v": verdict, "r": "place"} for i in range(1, n + 1)])
    return complete


def test_key_ignores_direction_label_and_punctuation():
    assert ev.edge_key(edge()) == ev.edge_key(edge("Beta University", "alpha  GmbH.", label="substitution"))
    assert ev.edge_key(edge()) != ev.edge_key(edge(b="Gamma AG"))
    assert ev.edge_key(edge()) != ev.edge_key(edge(sentence="Another sentence."))


def test_apply_drops_list_and_no_and_keeps_unknown():
    edges = [edge(), edge(b="Gamma AG"), edge(b="Delta AG"), edge(b="Epsilon AG")]
    verdicts = {ev.edge_key(e): {"v": v} for e, v in zip(edges, ("yes", "list", "no"))}
    assert ev.apply_verdicts(edges, verdicts) == [edges[0], edges[3]]


def test_parse_answer_skips_unusable_records():
    text = '```json\n[{"id":1,"v":"yes","r":"x"},{"id":"2","v":"NO","r":"place"},{"id":9,"v":"no"},{"id":3,"v":"maybe"}]\n```'
    assert ve.parse_answer(text, 3) == {1: {"v": "yes"}, 2: {"v": "no", "r": "place"}}


def test_check_asks_once_and_only_missing(tmp_path):
    a = folder(tmp_path / "a", [edge(), edge(label="technology_transfer"), edge(b="Gamma AG")])
    b = folder(tmp_path / "b", [edge()])
    log = []
    asyncio.run(ve.check([ve.Folder(a), ve.Folder(b)], 2, complete=fake_llm("no", log)))
    assert sum(log) == 2  # the shared sentence is asked once
    for p in (a, b):
        rec = ev.load_verdict_file(p)["verdicts"][ev.edge_key(edge())]
        assert rec["v"] == "no" and rec["r"] == "place"
    assert not ve.Folder(a).missing


def test_refresh_keeps_manual_records(tmp_path):
    p = folder(tmp_path / "a", [edge(), edge(b="Gamma AG")])
    (p / ev.VERDICTS_FILE).write_text(json.dumps({"verdicts": {
        ev.edge_key(edge()): {"v": "yes", "by": "manual"},
        ev.edge_key(edge(b="Gamma AG")): {"v": "yes"}}}), encoding="utf-8")
    assert not ve.Folder(p).missing
    assert list(ve.Folder(p, refresh=True).missing) == [ev.edge_key(edge(b="Gamma AG"))]


def test_unanswered_edges_are_kept_and_pending(tmp_path):
    p = folder(tmp_path / "a", [edge()])

    async def broken(prompt, max_tokens=None):
        raise RuntimeError("boom")

    asyncio.run(ve.check([ve.Folder(p)], 1, complete=broken))
    data = ev.load_verdict_file(p)
    assert ev.apply_verdicts([edge()], data["verdicts"]) == [edge()]
    assert data["unanswered"] == 1 and pipeline_resume.pending_failures(p) == 1


def test_fatal_error_saves_and_raises(tmp_path):
    p = folder(tmp_path / "a", [edge()])

    async def fatal(prompt, max_tokens=None):
        raise LLMFatalError("no credit")

    with pytest.raises(LLMFatalError):
        asyncio.run(ve.check([ve.Folder(p)], 1, complete=fatal))
    assert ev.unanswered(p) == 1


def test_clean_interactions_applies_stored_verdicts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("3_interaction_results.json").write_text(json.dumps([edge()]), encoding="utf-8")
    clean_interactions.main()
    assert len(json.loads(Path("4_edges.json").read_text())) == 1
    Path(ev.VERDICTS_FILE).write_text(json.dumps({"verdicts": {ev.edge_key(edge()): {"v": "list"}}}))
    clean_interactions.main()
    assert json.loads(Path("4_edges.json").read_text()) == []


def test_context_comes_from_the_page():
    text = "x" * 600 + " Before. " + SENTENCE + " After. " + "y" * 600
    ctx = ve.context_of(edge(), text)
    assert "Before." in ctx and "After." in ctx and len(ctx) < 900
    assert ve.context_of(edge(), "") == ""


@pytest.mark.parametrize("message, fatal", [
    ("You have reached your specified API usage limits. You will regain access on 2027-01-01.", True),
    ("Your credit balance is too low to access the Anthropic API.", True),
    ("messages: at least one message is required", False),
])
def test_spending_limits_abort_the_run(monkeypatch, message, fatal):
    """Both limits arrive as HTTP 400 and hit every further call."""
    anthropic = pytest.importorskip("anthropic")
    import httpx
    import llm_client
    response = httpx.Response(400, request=httpx.Request("POST", "https://example.invalid"))

    async def refuse(*_args):
        raise anthropic.BadRequestError(message, response=response, body=None)

    monkeypatch.setattr(llm_client, "_get_anthropic_client", lambda: None)
    monkeypatch.setattr(llm_client, "_anthropic_create_counted", refuse)
    with pytest.raises(RuntimeError) as error:
        asyncio.run(llm_client._complete_anthropic("x", "claude-haiku-5-5", None))
    assert isinstance(error.value, LLMFatalError) is fatal
