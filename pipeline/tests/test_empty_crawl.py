"""An empty crawl (no text, "None", an error page) must fail and be recrawled.

No network and no crawler: the crawl step and every later step of
site_pipeline are replaced by a fake that records what would have run.
"""

import json
import sys
from pathlib import Path

import pytest

PIPELINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PIPELINE))

import boilerplate  # noqa: E402
import site_pipeline  # noqa: E402
from pipeline_resume import EXIT_NO_CONTENT  # noqa: E402

ARTICLE = (
    "# Beta Labs opens a quantum test bed\n\n"
    "Beta Labs has opened a small quantum test bed in Lyon. The facility will be "
    "available to start-ups from the region, which can book time on two trapped-ion "
    "machines and a cryogenic probe station from next spring onwards."
)


@pytest.fixture(autouse=True)
def no_strip(monkeypatch):
    monkeypatch.setenv("PIPELINE_STRIP_BOILERPLATE", "0")


def write_crawl(out_dir: Path, pages: list[str]) -> None:
    crawl = out_dir / "crawl_output"
    crawl.mkdir(parents=True, exist_ok=True)
    for i, md in enumerate(pages):
        (crawl / f"{i:02d}.json").write_text(
            json.dumps({"url": f"https://example.org/p{i}", "markdown": md}), encoding="utf-8")


# ---------------------------------------------------------------------------
# page_text_problem / crawl_content_problem
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "", "   \n", "None", "# Error establishing a database connection\n",
    "404 Page not found. The page you are looking for does not exist.",
    "Just a moment...\nChecking your browser before accessing example.org.",
    "Seite nicht gefunden",
    "[Home](https://example.org) [About](https://example.org/about) Menu",
])
def test_unusable_pages(text):
    assert boilerplate.page_text_problem(text)


@pytest.mark.parametrize("text", [
    ARTICLE,
    # A short but real post (about 25 words) is usable.
    "Episode 12 of our podcast: Anna Weber of Gamma Quantum talks about building "
    "photonic chips in Munich, hiring her first engineers and raising a seed round.",
    # An article that quotes an error message is not an error page.
    ARTICLE + "\n\nUsers saw the message 'access denied' when the test bed was offline. " * 5,
    # German
    "Die Delta GmbH hat in Stuttgart ein neues Labor für Quantensensorik eröffnet. "
    "Dort arbeiten künftig zwölf Forschende gemeinsam mit der Universität an "
    "Magnetfeldsensoren für die Medizintechnik und für die Industrie.",
])
def test_usable_pages(text):
    assert boilerplate.page_text_problem(text) is None


def test_site_fails_only_when_no_page_is_usable(tmp_path):
    write_crawl(tmp_path / "a", ["None", "", ARTICLE])
    assert boilerplate.crawl_content_problem(tmp_path / "a" / "crawl_output") is None
    write_crawl(tmp_path / "b", ["None", "", "# Error establishing a database connection"])
    assert "none of 3 pages" in boilerplate.crawl_content_problem(tmp_path / "b" / "crawl_output")
    write_crawl(tmp_path / "c", ["None"])
    assert boilerplate.crawl_content_problem(tmp_path / "c" / "crawl_output") == "empty page"
    assert boilerplate.crawl_content_problem(tmp_path / "missing" / "crawl_output")


# ---------------------------------------------------------------------------
# site_pipeline: FAILED on an empty crawl, recrawl on rerun
# ---------------------------------------------------------------------------

def run_pipeline(monkeypatch, out_dir: Path, crawl_pages: list[str], *extra):
    """Run site_pipeline.main with fake steps; return (exit code, steps run)."""
    steps: list[str] = []

    def fake_run(label, cmd, cwd, log):
        steps.append(label)
        if label == "0 crawl site":
            # The real crawl_site.py wipes crawl_output first.
            for f in (out_dir / "crawl_output").glob("*.json"):
                f.unlink()
            write_crawl(out_dir, crawl_pages)
        if label == "6 network visualisation":
            (out_dir / "quantum_network.html").write_text("<html></html>")

    def fake_llm(label, cmd, cwd, log):
        steps.append(label)
        name = "1_actor_results.json" if label.startswith("1") else "3_interaction_results.json"
        (out_dir / name).write_text("[]")
        return 0

    monkeypatch.setattr(site_pipeline, "run", fake_run)
    monkeypatch.setattr(site_pipeline, "run_llm", fake_llm)
    monkeypatch.setattr(sys, "argv", ["site_pipeline.py", "https://example.org/a",
                                      "--out-dir", str(out_dir), *extra])
    try:
        site_pipeline.main()
        code = 0
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 1
    return code, steps


def test_empty_crawl_fails_and_stops_after_crawl(tmp_path, monkeypatch):
    out = tmp_path / "doc"
    code, steps = run_pipeline(monkeypatch, out, ["None"])
    assert code == EXIT_NO_CONTENT
    assert steps == ["0 crawl site"]
    assert not (out / "network.html").exists()
    assert "FAILED" in (out / "run.log").read_text(encoding="utf-8")


def test_good_crawl_runs_all_steps(tmp_path, monkeypatch):
    out = tmp_path / "doc"
    code, steps = run_pipeline(monkeypatch, out, [ARTICLE])
    assert code == 0
    assert steps[0] == "0 crawl site" and steps[-1] == "6 network visualisation"
    assert (out / "network.html").exists()


def test_rerun_recrawls_a_done_document_with_an_empty_crawl(tmp_path, monkeypatch):
    # State of the 13 affected articles: a finished run (network.html, LLM
    # results, progress sidecar) built from an empty or error page.
    out = tmp_path / "doc"
    write_crawl(out, ["# Error establishing a database connection"])
    for name in ("network.html", "1_actor_results.json", "1_actor_results.progress.json",
                 "3_interaction_results.json", "3_interaction_results.progress.json"):
        (out / name).write_text("{}")
    code, steps = run_pipeline(monkeypatch, out, [ARTICLE])
    assert code == 0
    assert steps[0] == "0 crawl site"                      # crawled again, not skipped
    assert "1 actor extraction" in steps
    assert not (out / "1_actor_results.progress.json").exists()  # stale sidecars cleared


def test_done_document_with_usable_crawl_is_still_skipped(tmp_path, monkeypatch):
    out = tmp_path / "doc"
    write_crawl(out, [ARTICLE])
    for name in ("network.html", "1_actor_results.json"):
        (out / name).write_text("{}")
    code, steps = run_pipeline(monkeypatch, out, [ARTICLE])
    assert code != 0 and steps == []                       # "already exists" early exit


def test_batch_treats_empty_crawl_as_not_done(tmp_path):
    import site_pipeline_batch as batch

    good, bad, fresh = tmp_path / "good", tmp_path / "bad", tmp_path / "fresh"
    write_crawl(good, [ARTICLE])
    write_crawl(bad, ["None"])
    fresh.mkdir()
    for d in (good, bad):
        (d / "network.html").write_text("<html></html>")
    assert batch.run_is_done(good) == (True, None)
    done, why = batch.run_is_done(bad)
    assert not done and "no usable text" in why
    assert batch.run_is_done(fresh) == (False, None)
