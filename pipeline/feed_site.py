"""Extract named actors from crawled website pages.

Parallel to feed_pdf.py. Reads markdown from crawl_output/*.json files.
Uses the same LLM prompt as feed_pdf.py; only the SOURCE block differs
(source_type=website, source_document=URL).

Writes to 1_actor_results.json so the existing clean_actors.py picks it up
without modification. Saves incrementally after each URL.

Boilerplate (site navigation, footers, related-article lists) is stripped
before chunking by boilerplate.load_crawl_pages(); interactions_site.py uses
the same function, so both stages see identical text and chunk indices.
"""

import argparse
import json
import re
import asyncio
import sys
import warnings
from pathlib import Path

from dotenv import load_dotenv
from llm_client import complete, LLMFatalError
from json_repair import repair_json

from boilerplate import load_crawl_pages
from pipeline_resume import Progress, all_complete_message

load_dotenv()

warnings.filterwarnings("ignore", category=UserWarning)
warnings.filterwarnings("ignore", message="Pydantic serializer warnings:*")


CRAWL_DIR = Path("crawl_output")
OUTPUT_JSON = Path("1_actor_results.json")

# Explicit output cap (same as feed_pdf.ACTOR_MAX_TOKENS): Cloudflare's default
# is small enough to truncate the JSON array. anthropic floors this at 16000.
ACTOR_MAX_TOKENS = 4096


def split_oversized_paragraph(paragraph: str, max_chars: int) -> list[str]:
    """Cut a single oversized paragraph into pieces no larger than max_chars.

    Tries sentence boundaries first, then falls back to hard char-boundary splits.
    Used to tame web-markdown blobs (nav bars, footer link soup) that arrive as
    one giant "paragraph" with no internal blank lines.
    """
    if len(paragraph) <= max_chars:
        return [paragraph]

    # Try splitting on sentence-ish boundaries.
    sentences = re.split(r"(?<=[.!?])\s+", paragraph)

    pieces: list[str] = []
    buf = ""

    for sentence in sentences:
        if len(sentence) > max_chars:
            # Even one sentence is too big — flush buf, then hard-split sentence.
            if buf:
                pieces.append(buf)
                buf = ""
            for i in range(0, len(sentence), max_chars):
                pieces.append(sentence[i:i + max_chars])
            continue

        if len(buf) + len(sentence) + 1 > max_chars and buf:
            pieces.append(buf)
            buf = sentence
        else:
            buf = f"{buf} {sentence}".strip() if buf else sentence

    if buf:
        pieces.append(buf)

    return pieces


def paragraph_chunks(text: str, max_chars: int = 1500, overlap_paragraphs: int = 1) -> list[str]:
    raw_paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]

    # Pre-split any paragraph that is on its own larger than max_chars.
    paragraphs: list[str] = []
    for p in raw_paragraphs:
        paragraphs.extend(split_oversized_paragraph(p, max_chars))

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for p in paragraphs:
        if current_len + len(p) > max_chars and current:
            chunks.append("\n\n".join(current))
            current = current[-overlap_paragraphs:] if overlap_paragraphs > 0 else []
            current_len = sum(len(x) for x in current)

        current.append(p)
        current_len += len(p)

    if current:
        chunks.append("\n\n".join(current))

    return chunks


def clean_json(raw: str) -> str:
    raw = raw.strip()
    raw = raw.replace("```json", "").replace("```", "").strip()

    # Do NOT replace curly double quotes. They may appear inside evidence text.
    raw = raw.replace("‘", "'").replace("’", "'")

    start = raw.find("[")
    end = raw.rfind("]")

    if start != -1 and end != -1:
        return raw[start:end + 1]

    return raw


def parse_actor_json(raw: str, where: str, progress: Progress | None = None) -> list:
    """Parse the model's JSON array; repair it if needed (and say so).

    Same as feed_pdf.parse_actor_json (duplicated so importing this module does
    not import feed_pdf, which creates pdf_input/ in the cwd on import).
    Raises ValueError if it cannot be parsed even after repair.
    """
    cleaned = clean_json(raw)
    try:
        parsed = json.loads(cleaned)
    except Exception:
        try:
            parsed = json.loads(repair_json(cleaned))
        except Exception as e:
            raise ValueError(f"unparseable JSON ({len(str(raw))} chars): {str(raw)[:200]!r}") from e
        if progress is not None:
            progress.repaired_json += 1
        print(f"Repaired malformed JSON ({where}; {len(str(raw))} chars, "
              f"ends with {str(raw)[-60:]!r}).")
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list):
        raise ValueError(f"JSON is not an array: {type(parsed).__name__}")
    return parsed


async def extract_chunk(source_url: str, chunk_idx: int, chunk: str) -> str:
    """Same prompt as feed_pdf.py, with source_type='website'."""
    prompt = f"""
    You are extracting named actors from quantum and deep-tech ecosystem texts.

    SOURCE
    source_type: "website"
    source_document: "{source_url}"
    page: {chunk_idx}

    TEXT
    {chunk}

    TASK
    Extract explicitly named actors and actor-like entity mentions from the text.

    Return only a valid JSON array. Each object must have exactly these fields:

    {{
    "entity": "...",
    "status": "entity | not_actor | not_specific | uncertain",
    "excluded_reason": "Null | not_actor | not_specific | program_or_initiative | technology | event | location_only | generic_group | bad_extraction | insufficient_context | other",
    "category": "universities | research institutes | vocational training institutions | small and medium-sized enterprises | large enterprises | corporate labs | national government institutions | sub-national government institutions | supranational government institutions | media and cultural institutions | user communities | non-governmental and non-profit organizations | joint research centers | business support institutions | financial support institutions | entrepreneurial scientist | innovation organizer | individual | country | other | unknown | Null",
    "role_in_text": "...",
    "technology_area": "quantum computing | quantum communication | quantum sensing | quantum materials | quantum simulation | quantum cryptography | semiconductors | photonics | AI | robotics | fusion | deep tech general | other | unknown",
    "occurrence_sentence": "...",
    "source_document": "{source_url}",
    "page": {chunk_idx},
    "confidence": "high | medium | low"
    }}

    WHAT COUNTS AS AN ACTOR
    Extract explicitly named:
    - universities and higher education institutions
    - research institutes, laboratories, centres, research groups
    - companies, startups, SMEs, large corporations, corporate labs
    - ministries, agencies, national/regional/local government bodies
    - supranational bodies and international organisations
    - business support institutions, clusters, incubators, accelerators, technology transfer offices
    - financial support institutions, venture capital firms, funds, angel networks
    - NGOs, foundations, civil society organisations, media/cultural institutions, user communities
    - named individuals
    - countries only when they act as policy, geopolitical, funding, strategic, or ecosystem actors

    NON-ACTORS
    If a named mention is not really an actor, include it only when it looks actor-like, but mark it correctly:
    - strategies, programmes, projects, grants, missions, laws, events → status "not_actor"
    - vague groups like "companies", "researchers", "stakeholders" → status "not_specific"
    - technologies, products, infrastructures, methods → status "not_actor"
    - broken OCR fragments → status "not_actor", excluded_reason "bad_extraction"
    - locations with no institutional actor role → status "not_actor", excluded_reason "location_only"

    CATEGORY RULES
    - Choose only one category.
    - Use "universities" for higher education institutions.
    - Use "research institutes" for research-primary institutions.
    - Use "small and medium-sized enterprises" for companies described as startups, SMEs, spin-offs, or small firms.
    - Use "large enterprises" for large companies, multinationals, or corporations.
    - Use "corporate labs" only for named R&D divisions/labs of companies.
    - Use "national government institutions" for ministries, national agencies, national councils, and national public authorities.
    - Use "sub-national government institutions" for regional, state, provincial, municipal, or local government bodies.
    - Use "supranational government institutions" for EU-level or transnational public bodies.
    - Use "business support institutions" for clusters, hubs, incubators, accelerators, science parks, technology transfer offices, and ecosystem platforms.
    - Use "financial support institutions" for investors, VC firms, public/private investment funds, angel networks, and seed funds.
    - Use "non-governmental and non-profit organizations" for NGOs, charities, foundations, and non-profit associations.
    - Use "innovation organizer" for named individuals who coordinate actors across academia, industry, government, or civil society.
    - Use "entrepreneurial scientist" for named individuals combining academic research with company founding or commercial innovation.
    - Use "individual" for named people who do not clearly fit entrepreneurial scientist or innovation organizer.

    GENERAL RULES
    - Use only the provided text.
    - Do not invent actors, websites, countries, abbreviations, or affiliations.
    - occurrence_sentence must be copied from the text and must contain the actor.
    - Do not extract page headers, footers, page titles, or repeated author names unless the surrounding sentence describes their role or affiliation.
    - When multiple named actors appear in one sentence, extract each named actor separately even if only one performs the main action.
    - Do not extract combined mentions like "Actor A and Actor B" as one actor. Extract them separately.
    - Use "Null" where a field does not apply.
    - Return [] only if there are no named actors or actor-like mentions.
    - Return only JSON. No markdown. No explanation.

    NAMING FORMAT (CRITICAL)
    When an entity has both a full name and an abbreviation, always emit it as "Full Name (ABBR)" in the entity field, even if the current page or section only shows one of the two forms.
    - If the site's About page introduced "National Research Foundation (NRF)" and a press release only says "NRF", emit "National Research Foundation (NRF)" — not just "NRF".
    - Only use the abbreviation alone if the full form is genuinely not present anywhere in this page.
    - Only use the full name alone if no abbreviation is given.
    - Do not invent an abbreviation or a full name that the text does not contain.
    This consistency is required so that the same organisation can be merged across multiple mentions.
    """

    return await complete(prompt, max_tokens=ACTOR_MAX_TOKENS)


def parse_args():
    parser = argparse.ArgumentParser(
        description="Actor extraction from crawled website pages.",
    )
    parser.add_argument(
        "--start-page", "-p", type=int, default=None,
        help="Force start at this URL ordinal (1-indexed, in sorted order). "
             "Overrides auto-resume; earlier URLs are skipped regardless of "
             "the progress sidecar.",
    )
    return parser.parse_args()


async def main():
    args = parse_args()

    if not CRAWL_DIR.exists():
        print(f"No {CRAWL_DIR}/ directory found. Run crawl_site.py first.")
        return 0

    total_files = len(list(CRAWL_DIR.glob("*.json")))

    if not total_files:
        print(f"No JSON files in {CRAWL_DIR}/. Nothing to extract.")
        return 0

    # Auto-resume (done URLs + previously failed chunks).
    progress = Progress(OUTPUT_JSON)
    done = progress.done

    if OUTPUT_JSON.exists():
        try:
            all_results = json.loads(OUTPUT_JSON.read_text(encoding="utf-8"))
            if not isinstance(all_results, list):
                all_results = []
        except Exception:
            all_results = []
    else:
        all_results = []

    if args.start_page is not None:
        print(f"--start-page {args.start_page}: skipping URLs before ordinal {args.start_page} (ignoring sidecar).")
    elif done or progress.failures:
        print(f"Auto-resume: {len(done)} (url, ordinal) pairs already done, skipping them; "
              f"{progress.failed_chunk_count()} previously failed chunk(s) will be retried.")

    # Read + boilerplate-strip the whole crawl up front (same call as
    # interactions_site.py, so both stages chunk identical text).
    pages = load_crawl_pages(CRAWL_DIR)

    expected = [(p["url"], p["ordinal"]) for p in pages]
    msg = all_complete_message(OUTPUT_JSON, done, expected)
    if msg and args.start_page is None:
        print(msg)
        return 0

    def save_results() -> None:
        OUTPUT_JSON.write_text(
            json.dumps(all_results, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    for page in pages:
        file_idx, url, markdown = page["ordinal"], page["url"], page["markdown"]

        chunks = paragraph_chunks(
            markdown,
            max_chars=1500,
            overlap_paragraphs=1,
        ) if markdown.strip() else []
        total_chunks = len(chunks)

        todo = progress.chunks_to_run(url, file_idx, total_chunks, args.start_page)
        if not todo:
            if total_chunks == 0 and (url, file_idx) not in done and (
                    args.start_page is None or file_idx >= args.start_page):
                # Empty page: mark done so we don't reconsider it next run.
                progress.mark_done(url, file_idx)
            else:
                print(f"Skipping URL ({file_idx}/{total_files}): {url} (already done)")
            continue

        print(f"Reading page ({file_idx}/{total_files}): {url}")

        failed: dict[int, dict] = {}
        for pos, chunk_idx in enumerate(todo):
            chunk = chunks[chunk_idx - 1]
            print(
                f"Extracting actors: {url} "
                f"({file_idx}/{total_files}), "
                f"chunk {chunk_idx}/{total_chunks}"
            )

            try:
                raw = await extract_chunk(url, chunk_idx, chunk)
            except Exception as e:
                print(f"Model call failed for {url} chunk {chunk_idx}: {e}")
                failed[chunk_idx] = Progress.failure(e)
                if isinstance(e, LLMFatalError):
                    progress.fatal_error = str(e)
                    for rest in todo[pos + 1:]:
                        failed[rest] = Progress.failure("run aborted before this chunk", "not_attempted")
                    break
                continue

            await asyncio.sleep(1)

            try:
                parsed = parse_actor_json(raw, f"{url} chunk {chunk_idx}", progress)
            except ValueError as e:
                print(f"Could not parse JSON for {url} chunk {chunk_idx}:")
                print(str(raw)[:1000])
                failed[chunk_idx] = Progress.failure(e, "parse")
                continue

            for item in parsed:
                if isinstance(item, dict):
                    item["source_document"] = url
                    item["page"] = chunk_idx

            all_results.extend(parsed)

        # Incremental save, then progress: URL done only if all chunks succeeded.
        save_results()
        progress.record_page(url, file_idx, total_chunks, failed)

        if progress.fatal_error:
            break

    # Final save.
    save_results()

    print(f"Saved {OUTPUT_JSON} with {len(all_results)} extracted records")
    if progress.repaired_json:
        print(f"Note: {progress.repaired_json} response(s) needed JSON repair this run.")
    print(progress.summary())
    return progress.exit_code()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
