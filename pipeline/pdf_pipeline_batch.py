#!/usr/bin/env python3
"""Batch driver: run pdf_pipeline.py for every PDF in pdf_input/.

Mirrors site_pipeline_batch.py. Walks pdf_input/ for *.pdf files, runs
pdf_pipeline.py on each, with optional parallelism. Already-completed PDFs
(those with an existing pdf_outputs/<stem>/network.html) are skipped by
default; pass --force to redo them.

Usage:
    python3 pdf_pipeline_batch.py                       # all not-yet-done PDFs, sequential
    python3 pdf_pipeline_batch.py --workers 4           # 4 in parallel
    python3 pdf_pipeline_batch.py --only china25.pdf japan25.pdf
    python3 pdf_pipeline_batch.py --force               # redo every PDF from scratch
"""
import argparse
import subprocess
import sys
import threading
import time
from pathlib import Path

from pipeline_resume import EXIT_INCOMPLETE, EXIT_FATAL, pending_failures

PDF_DIR = Path("pdf_input")
PDF_OUTPUTS = Path("pdf_outputs")


def main():
    parser = argparse.ArgumentParser(
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=__doc__,
    )
    parser.add_argument(
        "--only", nargs="+", default=None,
        help="Restrict to these filenames (matched against pdf_input/). "
             "Example: --only China25.pdf Japan25.pdf",
    )
    parser.add_argument(
        "--resume", action="store_true",
        help="(Default behavior, kept for explicitness.) Skip PDFs whose "
             "pdf_outputs/<stem>/network.html already exists.",
    )
    parser.add_argument(
        "--force", "-f", action="store_true",
        help="Redo every PDF from scratch, clearing raw LLM outputs and progress "
             "sidecars. Forwarded to each per-PDF pipeline run. Cannot combine "
             "with --resume.",
    )
    parser.add_argument(
        "--workers", "-w", type=int, default=1,
        help="Number of PDFs to process in parallel (default 1, sequential). "
             "Each worker runs an independent pdf_pipeline.py subprocess chain. "
             "Cloudflare Workers AI can handle ~4-8 cheaply; with local Ollama on "
             "a laptop, keep this at 1 unless you have a beefy GPU.",
    )
    parser.add_argument(
        "--allow-incomplete", action="store_true",
        help="Forwarded to pdf_pipeline.py: continue to interactions even if "
             "some actor chunks failed.",
    )
    args = parser.parse_args()

    if args.resume and args.force:
        sys.exit("Error: --resume and --force are mutually exclusive. "
                 "--resume skips completed PDFs; --force redoes them.")

    root = Path(__file__).parent.resolve()
    pdf_dir = root / PDF_DIR

    if not pdf_dir.exists():
        sys.exit(f"Error: {pdf_dir} not found. Drop PDFs into pdf_input/ first.")

    all_pdfs = sorted(pdf_dir.glob("*.pdf"))
    if not all_pdfs:
        sys.exit(f"No *.pdf files in {pdf_dir}.")

    # Optional name filter.
    if args.only:
        wanted = {name.strip() for name in args.only}
        # Allow user to pass with or without .pdf suffix.
        all_pdfs = [
            p for p in all_pdfs
            if p.name in wanted or p.stem in wanted
        ]
        if not all_pdfs:
            sys.exit(f"--only matched no PDFs. Got: {sorted(p.name for p in pdf_dir.glob('*.pdf'))}")

    total = len(all_pdfs)
    succeeded: list[str] = []
    skipped_existing: list[str] = []
    failed: list[tuple[str, str]] = []

    # Mirror all subsequent stdout/stderr to a batch log so we can review the
    # full terminal output later. New file per run (timestamped).
    batch_logs_dir = root / "pdf_outputs" / "batch_logs"
    batch_logs_dir.mkdir(parents=True, exist_ok=True)
    batch_log_path = batch_logs_dir / f"batch_{time.strftime('%Y%m%d_%H%M%S')}.log"

    class _Tee:
        def __init__(self, *streams):
            self._streams = streams
        def write(self, data):
            for s in self._streams:
                try:
                    s.write(data)
                    s.flush()
                except Exception:
                    pass
        def flush(self):
            for s in self._streams:
                try:
                    s.flush()
                except Exception:
                    pass

    _batch_log_fh = batch_log_path.open("w", encoding="utf-8", buffering=1)
    sys.stdout = _Tee(sys.__stdout__, _batch_log_fh)
    sys.stderr = _Tee(sys.__stderr__, _batch_log_fh)

    # Startup banner.
    print()
    print("=" * 72)
    print(f"PDF BATCH RUN  {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 72)
    print(f"  PDF directory:  {pdf_dir}")
    print(f"  Documents:      {total}")
    print(f"  Workers:        {args.workers}")
    print(f"  Force redo:     {args.force}")
    if args.only:
        print(f"  Filter --only:  {args.only}")
    print(f"  Batch log:      {batch_log_path}")
    print("=" * 72)
    print()

    failures_log = root / "pdf_outputs" / "batch_failures.log"
    failures_log.parent.mkdir(parents=True, exist_ok=True)
    with failures_log.open("a", encoding="utf-8") as f:
        f.write(f"\n=== Batch run started {time.strftime('%Y-%m-%d %H:%M:%S')} "
                f"(workers={args.workers}) ===\n")

    plan: list[dict] = []
    for idx, pdf_path in enumerate(all_pdfs, start=1):
        out_dir = root / "pdf_outputs" / pdf_path.stem
        # Default behavior: skip already-completed PDFs. --force overrides.
        # --resume is now redundant (it's the default) but kept for explicitness.
        # A run with failed chunks still writes network.html; it is only
        # "done" when no failures are recorded in its progress sidecars.
        already_done = (out_dir / "network.html").exists() and not pending_failures(out_dir)
        if already_done and not args.force:
            print(f"[{idx}/{total}] {pdf_path.name}: skipping (already done; pass --force to redo)")
            skipped_existing.append(pdf_path.name)
            continue
        plan.append({
            "idx": idx,
            "name": pdf_path.name,
            "stem": pdf_path.stem,
        })

    # Set when a job aborts on a fatal LLM error (quota used up, bad
    # credentials): every later job would fail the same way, so stop
    # scheduling new ones.
    abort_batch = threading.Event()

    def run_one(job: dict) -> tuple[str, str | None]:
        if abort_batch.is_set():
            return job["name"], "SKIPPED: batch stopped after a fatal LLM error"
        cmd = [
            sys.executable,
            str(root / "pdf_pipeline.py"),
            job["name"],
        ]
        if args.force:
            cmd.append("--force")
        if args.allow_incomplete:
            cmd.append("--allow-incomplete")
        try:
            subprocess.run(cmd, check=True)
            return job["name"], None
        except subprocess.CalledProcessError as e:
            out_dir = root / "pdf_outputs" / job["stem"]
            if e.returncode == EXIT_FATAL:
                abort_batch.set()
                return job["name"], (
                    f"ABORTED: fatal LLM error (quota/auth); "
                    f"{pending_failures(out_dir)} chunk(s) recorded; batch stopped"
                )
            if e.returncode == EXIT_INCOMPLETE:
                return job["name"], (
                    f"INCOMPLETE: {pending_failures(out_dir)} failed chunk(s) recorded "
                    "in the progress sidecars; rerun the batch to retry them"
                )
            return job["name"], f"pdf_pipeline exited with code {e.returncode}"
        except Exception as e:
            return job["name"], f"unexpected error: {type(e).__name__}: {e}"

    if not plan:
        print("\nNothing to run (all PDFs skipped).")
    elif args.workers <= 1:
        print(f"\nRunning {len(plan)} PDF(s) sequentially...\n")
        for job in plan:
            print(f"\n========== [{job['idx']}/{total}] {job['name']} ==========")
            try:
                name, err = run_one(job)
            except KeyboardInterrupt:
                print("\nInterrupted by user. Stopping batch.")
                failed.append((job["name"], "KeyboardInterrupt"))
                break
            if err is None:
                succeeded.append(name)
            else:
                print(f"  FAILED: {err}")
                failed.append((name, err))
                with failures_log.open("a", encoding="utf-8") as f:
                    f.write(f"{name}\t{job['stem']}\t{err}\n")
                if abort_batch.is_set():
                    print("\nFatal LLM error (quota/auth): stopping the batch.")
                    break
    else:
        import concurrent.futures as cf
        print(f"\nRunning {len(plan)} PDF(s) with {args.workers} workers...")
        print("Note: parallel terminal output interleaves. Each PDF's clean "
              "trace is in its own pdf_outputs/<stem>/run.log\n")

        with cf.ThreadPoolExecutor(max_workers=args.workers) as pool:
            future_to_job = {pool.submit(run_one, job): job for job in plan}
            try:
                for fut in cf.as_completed(future_to_job):
                    job = future_to_job[fut]
                    name, err = fut.result()
                    tag = f"[{job['idx']}/{total}] {name}"
                    if err is None:
                        print(f"  DONE: {tag}")
                        succeeded.append(name)
                    else:
                        print(f"  FAILED: {tag} -- {err}")
                        failed.append((name, err))
                        with failures_log.open("a", encoding="utf-8") as f:
                            f.write(f"{name}\t{job['stem']}\t{err}\n")
            except KeyboardInterrupt:
                print("\nInterrupted by user. Stopping batch "
                      "(in-flight workers will finish their current PDF).")

    print("\n" + "=" * 60)
    print("BATCH SUMMARY")
    print("=" * 60)
    print(f"Total PDFs (after --only filter):  {total}")
    print(f"Succeeded:                          {len(succeeded)}")
    print(f"Skipped (already done):             {len(skipped_existing)}")
    print(f"Failed:                             {len(failed)}")
    n_incomplete = sum(1 for _, r in failed if str(r).startswith("INCOMPLETE"))
    if n_incomplete:
        print(f"  of which INCOMPLETE (rerun retries the failed chunks): {n_incomplete}")
    if abort_batch.is_set():
        print("Batch stopped early on a fatal LLM error (quota/auth).")

    if failed:
        print("\nFailures:")
        for name, reason in failed:
            print(f"  - {name}: {reason}")
        print(f"\nFull failure log: {failures_log}")


if __name__ == "__main__":
    main()