"""Phase 2: failed LLM calls must not be marked done, and are retried on resume.

No network: the LLM call is monkeypatched.
"""

import asyncio
import json
import sys
from pathlib import Path

import pytest

PIPELINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PIPELINE))

import feed_site  # noqa: E402
import interactions_site  # noqa: E402
import llm_client  # noqa: E402
import pipeline_resume  # noqa: E402
from pipeline_resume import EXIT_FATAL, EXIT_INCOMPLETE, Progress  # noqa: E402


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def _sleep(_s):
        return None
    monkeypatch.setattr(asyncio, "sleep", _sleep)
    monkeypatch.setenv("PIPELINE_STRIP_BOILERPLATE", "0")


def _write_crawl(tmp: Path, pages: dict[str, str]) -> None:
    crawl = tmp / "crawl_output"
    crawl.mkdir()
    for i, (url, md) in enumerate(pages.items()):
        (crawl / f"{i:02d}.json").write_text(json.dumps({"url": url, "markdown": md}), encoding="utf-8")


def _paragraphs(n: int, tag: str) -> str:
    # Each paragraph ~600 chars so a page splits into several 1500-char chunks.
    return "\n\n".join(f"{tag} paragraph {i}. " + ("Lorem ipsum dolor sit amet. " * 20) for i in range(n))


def _run(module, argv=()):
    old = sys.argv
    sys.argv = [module.__name__, *argv]
    try:
        return asyncio.run(module.main())
    finally:
        sys.argv = old


# ---------------------------------------------------------------------------
# Progress (pipeline_resume) unit behaviour
# ---------------------------------------------------------------------------

def test_progress_records_failures_and_retries_only_failed_chunks(tmp_path):
    data = tmp_path / "1_actor_results.json"
    p = Progress(data)
    assert p.chunks_to_run("doc", 1, 4) == [1, 2, 3, 4]
    p.record_page("doc", 1, 4, {2: Progress.failure(RuntimeError("boom")), 4: Progress.failure("x", "parse")})
    assert ("doc", 1) not in p.done
    assert p.exit_code() == EXIT_INCOMPLETE

    # Durable: a fresh Progress (= next run) sees the failures, retries 2 and 4 only.
    p2 = Progress(data)
    assert p2.chunks_to_run("doc", 1, 4) == [2, 4]
    assert pipeline_resume.pending_failures(tmp_path) == 2
    sidecar = json.loads((tmp_path / "1_actor_results.progress.json").read_text())
    kinds = {c["chunk"]: c["kind"] for c in sidecar["failures"][0]["chunks"]}
    assert kinds == {2: "error", 4: "parse"}

    # Chunk 2 now succeeds, chunk 4 fails again -> attempts counted, still not done.
    p2.record_page("doc", 1, 4, {4: Progress.failure("x", "parse")})
    p3 = Progress(data)
    assert p3.chunks_to_run("doc", 1, 4) == [4]
    assert p3.failures[("doc", 1)]["chunks"][4]["attempts"] == 2

    # All good -> done, failure record removed, nothing left to run.
    p3.record_page("doc", 1, 4, {})
    p4 = Progress(data)
    assert ("doc", 1) in p4.done and not p4.failures
    assert p4.chunks_to_run("doc", 1, 4) == []
    assert p4.exit_code() == 0


def test_progress_redoes_whole_page_when_chunking_changed(tmp_path):
    p = Progress(tmp_path / "x.json")
    p.record_page("doc", 3, 4, {2: Progress.failure("boom")})
    assert Progress(tmp_path / "x.json").chunks_to_run("doc", 3, 5) == [1, 2, 3, 4, 5]


def test_start_page_override_forces_all_chunks(tmp_path):
    p = Progress(tmp_path / "x.json")
    p.record_page("doc", 2, 3, {})
    assert p.chunks_to_run("doc", 2, 3, start_page=2) == [1, 2, 3]
    assert p.chunks_to_run("doc", 1, 3, start_page=2) == []


def test_legacy_sidecar_without_failures_still_loads(tmp_path):
    data = tmp_path / "1_actor_results.json"
    (tmp_path / "1_actor_results.progress.json").write_text(
        json.dumps({"done": [{"source": "a.pdf", "page": 1}]}), encoding="utf-8")
    p = Progress(data)
    assert p.done == {("a.pdf", 1)} and p.failures == {}
    pipeline_resume.mark_done(p.done, "a.pdf", 2, data)  # legacy helper keeps working
    assert Progress(data).done == {("a.pdf", 1), ("a.pdf", 2)}


def test_classify_error():
    assert pipeline_resume.classify_error(llm_client.LLMFatalError("quota")) == "fatal"
    assert pipeline_resume.classify_error(llm_client.LLMTransientError("503")) == "transient"
    assert pipeline_resume.classify_error(RuntimeError("other")) == "error"


def test_cloudflare_error_classification():
    c = llm_client._cf_classify
    assert c(429, {4006}, "you have used up your daily free allocation of 10,000 neurons") == "fatal"
    assert c(401, set(), "Authentication error") == "fatal"
    assert c(429, set(), "Too many requests") == "transient"
    assert c(500, {5030}, "Internal Error") == "transient"
    assert c(200, {3040}, "Capacity temporarily exceeded") == "transient"
    assert c(400, set(), "bad input") == "error"


# ---------------------------------------------------------------------------
# End-to-end through feed_site.main(): failure -> not done -> retried
# ---------------------------------------------------------------------------

def test_feed_site_failed_chunk_not_done_and_retried(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_crawl(tmp_path, {"https://a.example/x": _paragraphs(6, "A"), "https://a.example/y": _paragraphs(2, "B")})

    calls: list[tuple[str, int]] = []
    fail_once = {("https://a.example/x", 2)}

    async def fake_extract(url, chunk_idx, chunk):
        calls.append((url, chunk_idx))
        if (url, chunk_idx) in fail_once:
            fail_once.discard((url, chunk_idx))
            raise llm_client.LLMTransientError("HTTP 503 after retries")
        return json.dumps([{"entity": f"Org {chunk_idx}", "status": "entity", "category": "universities",
                            "occurrence_sentence": "s", "source_document": url, "page": chunk_idx}])

    monkeypatch.setattr(feed_site, "extract_chunk", fake_extract)

    rc = _run(feed_site)
    assert rc == EXIT_INCOMPLETE
    first_calls = list(calls)
    side = json.loads(Path("1_actor_results.progress.json").read_text())
    done = {(d["source"], d["page"]) for d in side["done"]}
    assert ("https://a.example/x", 1) not in done          # failed URL is NOT done
    assert ("https://a.example/y", 2) in done              # the other URL is
    assert side["failures"][0]["chunks"][0]["chunk"] == 2
    assert side["failures"][0]["chunks"][0]["kind"] == "transient"
    n_records = len(json.loads(Path("1_actor_results.json").read_text()))

    calls.clear()
    rc = _run(feed_site)
    assert rc == 0
    assert calls == [("https://a.example/x", 2)]           # only the failed chunk is re-sent
    side = json.loads(Path("1_actor_results.progress.json").read_text())
    assert side["failures"] == []
    assert len(json.loads(Path("1_actor_results.json").read_text())) == n_records + 1
    assert len(first_calls) > 2

    calls.clear()
    assert _run(feed_site) == 0 and calls == []            # nothing left to do


def test_feed_site_fatal_error_aborts_early(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_crawl(tmp_path, {f"https://a.example/{i}": _paragraphs(4, str(i)) for i in range(3)})
    calls = []

    async def fake_extract(url, chunk_idx, chunk):
        calls.append((url, chunk_idx))
        raise llm_client.LLMFatalError("Cloudflare API error (HTTP 429): [4006] daily free allocation")

    monkeypatch.setattr(feed_site, "extract_chunk", fake_extract)
    rc = _run(feed_site)
    assert rc == EXIT_FATAL
    assert len(calls) == 1                                  # stopped at the first fatal error
    side = json.loads(Path("1_actor_results.progress.json").read_text())
    assert side["done"] == []
    kinds = [c["kind"] for c in side["failures"][0]["chunks"]]
    assert kinds[0] == "fatal" and set(kinds[1:]) == {"not_attempted"}

    # Next run (provider fixed) retries the aborted URL and processes the rest.
    async def ok_extract(url, chunk_idx, chunk):
        calls.append((url, chunk_idx))
        return "[]"
    monkeypatch.setattr(feed_site, "extract_chunk", ok_extract)
    calls.clear()
    assert _run(feed_site) == 0
    assert {u for u, _ in calls} == {f"https://a.example/{i}" for i in range(3)}


def test_feed_site_unparseable_json_counts_as_failure(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_crawl(tmp_path, {"https://a.example/x": "Short page about Org A and Org B."})

    async def garbage(url, chunk_idx, chunk):
        return "I cannot help with that"

    monkeypatch.setattr(feed_site, "extract_chunk", garbage)
    assert _run(feed_site) == EXIT_INCOMPLETE
    side = json.loads(Path("1_actor_results.progress.json").read_text())
    assert side["failures"][0]["chunks"][0]["kind"] == "parse"


def test_interactions_site_failed_chunk_retried(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    md = "Alpha Corp partnered with Beta University on quantum sensing.\n\n" + _paragraphs(3, "Alpha Corp and Beta University")
    _write_crawl(tmp_path, {"https://a.example/x": md})
    Path("2_actor_nodes.json").write_text(json.dumps([
        {"entity": "Alpha Corp", "status": "entity", "category": "large enterprises", "aliases": ["Alpha Corp"]},
        {"entity": "Beta University", "status": "entity", "category": "universities", "aliases": ["Beta University"]},
    ]), encoding="utf-8")
    calls = []
    state = {"fail": True}

    async def fake(source_url, chunk_idx, chunk, actor_names):
        calls.append(chunk_idx)
        if state["fail"] and chunk_idx == 1:
            raise RuntimeError("connection reset")
        return "[]"

    monkeypatch.setattr(interactions_site, "extract_interactions_from_chunk", fake)
    assert _run(interactions_site) == EXIT_INCOMPLETE
    state["fail"] = False
    calls.clear()
    assert _run(interactions_site) == 0
    assert calls == [1]
