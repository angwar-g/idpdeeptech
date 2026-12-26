"""Resume-from-crash helper for the extraction scripts.

Each extraction script (feed_pdf, feed_site, interactions_pdf, interactions_site)
writes a progress sidecar listing (source, page) pairs that have been fully
processed. On startup the script consults the sidecar to skip already-done
work, OR an explicit --start-page N override forces a restart from page N.

Progress files live next to their data files:
    1_actor_results.json        -> 1_actor_results.progress.json
    3_interaction_results.json  -> 3_interaction_results.progress.json

Failed LLM calls
----------------
A (source, page) is only marked done when EVERY chunk of it succeeded. A chunk
whose model call failed (or whose response could not be parsed) is recorded in
the same sidecar under "failures":

    {"done": [{"source": ..., "page": N}, ...],
     "failures": [{"source": ..., "page": N, "total_chunks": T,
                   "chunks": [{"chunk": i, "kind": "transient|fatal|error|parse|not_attempted",
                               "error": "...", "attempts": k}, ...]}, ...]}

On the next run the page is not skipped, and only the recorded chunks are
re-sent (results of the chunks that did succeed were already saved). If the
page now chunks differently (total_chunks changed, e.g. after a code change),
the whole page is redone. Use the Progress class below; the older module-level
helpers are kept for compatibility.

Exit codes used by the extraction scripts and pipelines:
    0                 everything processed
    EXIT_INCOMPLETE   finished, but some chunks failed; rerun to retry them
    EXIT_FATAL        aborted early on a hard quota/auth error (LLMFatalError)
    EXIT_NO_CONTENT   the crawl has no usable text (site/news pipelines only)
"""

from __future__ import annotations

import json
from pathlib import Path


def progress_path_for(data_path: Path) -> Path:
    """E.g. Path('1_actor_results.json') -> Path('1_actor_results.progress.json')."""
    return data_path.with_suffix(".progress.json")


def load_progress(data_path: Path) -> set[tuple[str, int]]:
    """Read the (source, page) set already processed.

    If the sidecar is missing but the data file exists (e.g. from a run made
    before sidecars were introduced, or a manually-deleted sidecar), backfill
    the sidecar from the data file's (source_document, page) pairs and treat
    those as 'done'. This avoids accidentally re-doing hours of LLM work just
    because the sidecar file isn't there.

    Returns empty set if neither file exists.
    """
    sidecar = progress_path_for(data_path)

    if not sidecar.exists() and data_path.exists():
        # Backfill from the data file's records.
        try:
            records = json.loads(data_path.read_text(encoding="utf-8"))
        except Exception:
            return set()
        if not isinstance(records, list):
            return set()
        done = set()
        for rec in records:
            if not isinstance(rec, dict):
                continue
            src = rec.get("source_document")
            page = rec.get("page")
            if src is None or page is None:
                continue
            try:
                done.add((str(src), int(page)))
            except (TypeError, ValueError):
                continue
        if done:
            save_progress(data_path, done)
            print(
                f"[pipeline_resume] Backfilled {sidecar.name} from existing "
                f"{data_path.name} ({len(done)} (source, page) pairs). "
                "Run will resume from where the old data left off."
            )
        return done

    if not sidecar.exists():
        return set()

    try:
        raw = json.loads(sidecar.read_text(encoding="utf-8"))
    except Exception:
        return set()
    done = set()
    for entry in raw.get("done", []):
        try:
            done.add((str(entry["source"]), int(entry["page"])))
        except (KeyError, TypeError, ValueError):
            continue
    return done


EXIT_INCOMPLETE = 3
EXIT_FATAL = 4
# The crawl produced no usable text (empty page, "None", an error page). The
# pipeline stops after the crawl; a rerun crawls the source again.
EXIT_NO_CONTENT = 5

# Failure kinds. "not_attempted" marks the chunks of a page that were never
# sent because the run aborted on a fatal error part-way through the page.
FAILURE_KINDS = ("transient", "fatal", "error", "parse", "not_attempted")


def load_failures(data_path: Path) -> dict[tuple[str, int], dict]:
    """Read the failure records from the sidecar.

    Returns {(source, page): {"total_chunks": int, "chunks": {chunk_idx: {...}}}}.
    """
    sidecar = progress_path_for(data_path)
    if not sidecar.exists():
        return {}
    try:
        raw = json.loads(sidecar.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[tuple[str, int], dict] = {}
    for entry in raw.get("failures", []) or []:
        try:
            key = (str(entry["source"]), int(entry["page"]))
            chunks = {
                int(c["chunk"]): {
                    "kind": str(c.get("kind", "error")),
                    "error": str(c.get("error", "")),
                    "attempts": int(c.get("attempts", 1)),
                }
                for c in entry.get("chunks", [])
            }
            out[key] = {"total_chunks": int(entry.get("total_chunks", 0)), "chunks": chunks}
        except (KeyError, TypeError, ValueError):
            continue
    return out


def save_progress(
    data_path: Path,
    done: set[tuple[str, int]],
    failures: dict[tuple[str, int], dict] | None = None,
) -> None:
    """Atomic write of the progress sidecar.

    failures=None keeps whatever failure records the sidecar already holds
    (so the legacy mark_done() helper never wipes them).
    """
    sidecar = progress_path_for(data_path)
    if failures is None:
        failures = load_failures(data_path)
    payload = {
        "done": sorted(
            [{"source": s, "page": p} for s, p in done],
            key=lambda x: (x["source"], x["page"]),
        ),
        "failures": [
            {
                "source": src,
                "page": page,
                "total_chunks": rec.get("total_chunks", 0),
                "chunks": [
                    {"chunk": idx, **info}
                    for idx, info in sorted(rec.get("chunks", {}).items())
                ],
            }
            for (src, page), rec in sorted(failures.items())
            if rec.get("chunks")
        ],
    }
    tmp = sidecar.with_suffix(sidecar.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(sidecar)


def should_skip_page(
    source: str,
    page: int,
    done: set[tuple[str, int]],
    start_page: int | None,
) -> bool:
    """Skip this page if either:
      - the user passed --start-page N and this page is below N
      - auto-resume sees this (source, page) already in the progress sidecar
        AND no --start-page override is active

    --start-page wins: when set, we ignore the sidecar entirely so the user
    can force a re-run from page N onwards.
    """
    if start_page is not None:
        return page < start_page
    return (source, page) in done


def mark_done(
    done: set[tuple[str, int]],
    source: str,
    page: int,
    data_path: Path,
) -> None:
    """Add (source, page) to the done set and persist."""
    done.add((source, page))
    save_progress(data_path, done)


def all_complete_message(
    data_path: Path,
    done: set[tuple[str, int]],
    expected: list[tuple[str, int]],
) -> str | None:
    """Return a 'nothing to do' message if every expected (source, page) is done,
    else None.

    expected is the full list of pages the script would have processed in a
    fresh run.
    """
    if not expected:
        return None
    missing = [pair for pair in expected if pair not in done]
    if not missing:
        return (
            f"All {len(expected)} pages/URLs already processed (per "
            f"{progress_path_for(data_path).name}). Nothing to do.\n"
            f"Delete the progress sidecar to force a full re-run, or pass --start-page N."
        )
    return None


def _short_error(err: object, limit: int = 300) -> str:
    text = " ".join(str(err).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


class Progress:
    """Done-set plus per-chunk failure records for one extraction script.

    Typical loop:

        progress = Progress(OUTPUT_JSON)
        for (source, page, text) in pages:
            chunks = chunk(text)
            todo = progress.chunks_to_run(source, page, len(chunks), start_page)
            if not todo: continue
            failed = {}
            for idx in todo:
                try: ...call LLM...
                except Exception as e: failed[idx] = progress.failure(e)
            save data file
            progress.record_page(source, page, len(chunks), failed)
        sys.exit(progress.exit_code())
    """

    def __init__(self, data_path: Path):
        self.data_path = data_path
        self.done = load_progress(data_path)
        self.failures = load_failures(data_path)
        self.fatal_error: str | None = None
        self.repaired_json = 0

    # -- planning -----------------------------------------------------------

    def chunks_to_run(
        self,
        source: str,
        page: int,
        total_chunks: int,
        start_page: int | None = None,
    ) -> list[int]:
        """1-based chunk indices that still need an LLM call for this page.

        --start-page (start_page) forces every chunk of pages >= start_page,
        exactly like before. Otherwise: done pages -> [], pages with a
        failure record for the same chunking -> only the failed chunks,
        anything else -> all chunks.
        """
        everything = list(range(1, total_chunks + 1))
        if start_page is not None:
            return everything if page >= start_page else []
        key = (source, page)
        if key in self.done:
            return []
        rec = self.failures.get(key)
        if rec and rec.get("chunks"):
            if rec.get("total_chunks") == total_chunks:
                return sorted(i for i in rec["chunks"] if 1 <= i <= total_chunks)
            print(
                f"[pipeline_resume] {source} page {page}: chunking changed "
                f"({rec.get('total_chunks')} -> {total_chunks} chunks); redoing the whole page."
            )
        return everything

    # -- recording ----------------------------------------------------------

    @staticmethod
    def failure(err: object, kind: str | None = None) -> dict:
        """Build a failure record for an exception (or a message)."""
        if kind is None:
            kind = classify_error(err)
        return {"kind": kind, "error": _short_error(err)}

    def record_page(
        self,
        source: str,
        page: int,
        total_chunks: int,
        failed: dict[int, dict],
    ) -> None:
        """Persist the outcome of one page (call AFTER saving the data file).

        failed maps chunk index -> failure record for the chunks that failed in
        this run. Chunks that were attempted and not in `failed` succeeded.
        """
        key = (source, page)
        previous = self.failures.get(key, {})
        prev_chunks = previous.get("chunks", {}) if previous.get("total_chunks") == total_chunks else {}
        if failed:
            chunks = {}
            for idx, info in failed.items():
                kind = info.get("kind", "error")
                prev_attempts = prev_chunks.get(idx, {}).get("attempts", 0)
                chunks[idx] = {
                    "kind": kind,
                    "error": info.get("error", ""),
                    "attempts": prev_attempts + (0 if kind == "not_attempted" else 1),
                }
            self.failures[key] = {"total_chunks": total_chunks, "chunks": chunks}
            self.done.discard(key)
        else:
            self.failures.pop(key, None)
            self.done.add(key)
        save_progress(self.data_path, self.done, self.failures)

    def mark_done(self, source: str, page: int) -> None:
        """Mark a page done without chunks (e.g. empty page)."""
        self.failures.pop((source, page), None)
        self.done.add((source, page))
        save_progress(self.data_path, self.done, self.failures)

    # -- reporting ----------------------------------------------------------

    def failed_chunk_count(self) -> int:
        return sum(len(rec.get("chunks", {})) for rec in self.failures.values())

    def summary(self) -> str:
        n_pages = len([r for r in self.failures.values() if r.get("chunks")])
        n_chunks = self.failed_chunk_count()
        if not n_chunks and not self.fatal_error:
            return "COMPLETE: all pages/URLs processed without failed LLM calls."
        kinds: dict[str, int] = {}
        for rec in self.failures.values():
            for info in rec.get("chunks", {}).values():
                kinds[info.get("kind", "error")] = kinds.get(info.get("kind", "error"), 0) + 1
        kinds_text = ", ".join(f"{k}={v}" for k, v in sorted(kinds.items()))
        head = "ABORTED" if self.fatal_error else "INCOMPLETE"
        msg = (
            f"{head}: {n_chunks} chunk(s) on {n_pages} page(s)/URL(s) failed "
            f"[{kinds_text}]; they are recorded in {progress_path_for(self.data_path).name} "
            "and will be retried on the next run."
        )
        if self.fatal_error:
            msg += f"\nAborted early on a fatal LLM error: {self.fatal_error}"
        return msg

    def exit_code(self) -> int:
        if self.fatal_error:
            return EXIT_FATAL
        return EXIT_INCOMPLETE if self.failed_chunk_count() else 0


def classify_error(err: object) -> str:
    """Map an exception from llm_client.complete to a failure kind."""
    try:
        from llm_client import LLMFatalError, LLMTransientError
    except Exception:  # pragma: no cover - llm_client always importable in the pipeline
        LLMFatalError = LLMTransientError = ()  # type: ignore
    if LLMFatalError and isinstance(err, LLMFatalError):
        return "fatal"
    if LLMTransientError and isinstance(err, LLMTransientError):
        return "transient"
    return "error"


def pending_failures(out_dir: Path) -> int:
    """Number of failed chunks recorded in a source's two progress sidecars,
    plus the edges that verify_edges.py got no answer for."""
    from edge_verdicts import unanswered
    total = unanswered(out_dir)
    for name in ("1_actor_results.json", "3_interaction_results.json"):
        for rec in load_failures(Path(out_dir) / name).values():
            total += len(rec.get("chunks", {}))
    return total
