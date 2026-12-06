# like feed.py but for PDFs (doesn't require a crawled output first)

import argparse
import json
import re
import asyncio
import sys
import warnings
from pathlib import Path

from dotenv import load_dotenv
import fitz  # PyMuPDF
from llm_client import complete, LLMFatalError
from json_repair import repair_json

from pipeline_resume import Progress, all_complete_message

load_dotenv()

warnings.filterwarnings("ignore", category=UserWarning)
warnings.filterwarnings("ignore", message="Pydantic serializer warnings:*")


PDF_DIR = Path("pdf_input")
PDF_DIR.mkdir(exist_ok=True)

OUTPUT_JSON = Path("1_actor_results.json")

# Explicit output cap for the actor prompt. Without it Cloudflare Workers AI
# falls back to its small default (256 tokens for the Llama models) and the
# JSON array is cut off mid-object ("UK Research and Innovation (UK").
# For LLM_PROVIDER=anthropic llm_client raises this to its 16000 floor anyway.
ACTOR_MAX_TOKENS = 4096


def extract_pdf_text(pdf_path: Path) -> list[dict]:
    doc = fitz.open(pdf_path)
    pages = []

    for page_num, page in enumerate(doc, start=1):  # type: ignore
        pages.append({
            "page": page_num,
            "text": page.get_text("text"),
        })

    return pages


def paragraph_chunks(text: str, max_chars=1800, overlap_paragraphs=1) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks = []
    current = []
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


def normalize_text(value: str) -> str:
    value = str(value).lower().strip()
    value = re.sub(r"\([^)]*\)", "", value)
    value = re.sub(r"[^a-z0-9\s]", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def extract_aliases(entity: str) -> list[str]:
    entity = entity.strip()
    aliases = [entity]

    m = re.search(r"^(.*?)\s*\((.*?)\)$", entity)
    if m:
        full = m.group(1).strip()
        abbrev = m.group(2).strip()

        if full:
            aliases.append(full)
        if abbrev:
            aliases.append(abbrev)

    return sorted(set(a for a in aliases if a))


def normalize_status_and_category(r: dict) -> dict:
    status = str(r.get("status", "")).lower().strip()
    category = str(r.get("category", "")).strip().lower()

    if status in {
        "actor",
        "individual",
        "institutional",
        "company",
        "university",
        "research institute",
        "government body",
        "financial support institution",
        "business support institution",
    }:
        r["status"] = "entity"

    if status in {"technology", "location_only"}:
        r["status"] = "not_actor"

    if category.lower() == "individuals":
        r["category"] = "individual"

    if not r.get("excluded_reason"):
        r["excluded_reason"] = "Null"

    return r


def is_clean_actor(r: dict) -> bool:
    status = str(r.get("status", "")).lower().strip()
    category = str(r.get("category", "")).lower().strip()
    entity_key = normalize_text(r.get("entity", ""))

    if status not in {"entity", "actor", "uncertain"}:
        return False

    if category in {"", "null", "unknown"}:
        return False

    if entity_key in {
        "center", "centre", "institute", "university",
        "companies", "researchers", "scientists",
        "stakeholders", "users", "other institutions",
    }:
        return False

    return True


def better_record(existing: dict, candidate: dict) -> dict:
    existing_sentence = str(existing.get("occurrence_sentence", ""))
    candidate_sentence = str(candidate.get("occurrence_sentence", ""))

    if len(candidate_sentence) > len(existing_sentence):
        return candidate

    return existing


def dedupe_results(results: list[dict]) -> list[dict]:
    alias_to_key = {}
    key_to_record = {}

    for r in results:
        if not isinstance(r, dict):
            continue

        r = normalize_status_and_category(r)

        if not is_clean_actor(r):
            continue

        entity = str(r.get("entity", "")).strip()

        if not entity:
            continue

        aliases = extract_aliases(entity)
        alias_keys = [normalize_text(alias) for alias in aliases if normalize_text(alias)]

        if not alias_keys:
            continue

        existing_key = None
        for alias_key in alias_keys:
            if alias_key in alias_to_key:
                existing_key = alias_to_key[alias_key]
                break

        main_key = existing_key or alias_keys[0]

        for alias_key in alias_keys:
            alias_to_key[alias_key] = main_key

        r["canonical_actor_key"] = main_key
        r["aliases"] = aliases
        r["pages"] = [r.get("page")]

        if main_key not in key_to_record:
            key_to_record[main_key] = r
        else:
            existing = key_to_record[main_key]
            chosen = better_record(existing, r)

            pages = sorted(set(existing.get("pages", []) + [r.get("page")]))
            aliases_merged = sorted(set(existing.get("aliases", []) + aliases))

            chosen["canonical_actor_key"] = main_key
            chosen["aliases"] = aliases_merged
            chosen["pages"] = pages

            if chosen.get("category") in {"Null", "unknown", ""} and r.get("category") not in {"Null", "unknown", ""}:
                chosen["category"] = r.get("category")

            key_to_record[main_key] = chosen

    return list(key_to_record.values())


async def extract_chunk(pdf_name: str, page_num: int, chunk: str) -> str:
    prompt = f"""
    You are extracting named actors from quantum and deep-tech ecosystem texts.

    SOURCE
    source_type: "pdf"
    source_document: "{pdf_name}"
    page: {page_num}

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
    "source_document": "{pdf_name}",
    "page": {page_num},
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
    When an entity has both a full name and an abbreviation, always emit it as "Full Name (ABBR)" in the entity field, even if the current sentence only shows one of the two forms.
    - If a previous sentence in the text introduced "National Research Foundation (NRF)" and a later sentence only says "NRF", emit "National Research Foundation (NRF)" — not just "NRF".
    - If a previous sentence introduced "Agency for Science, Technology and Research (A*STAR)" and a later sentence says "A*STAR", emit "Agency for Science, Technology and Research (A*STAR)".
    - Only use the abbreviation alone (e.g. "NRF") if the full form is genuinely not present anywhere in the text.
    - Only use the full name alone if no abbreviation is given.
    - Do not invent an abbreviation that the text does not contain.
    - Do not invent a full name that the text does not contain.
    This consistency is required so that the same organisation can be merged across multiple mentions.
    """

    return await complete(prompt, max_tokens=ACTOR_MAX_TOKENS)


def parse_actor_json(raw: str, where: str, progress: Progress | None = None) -> list:
    """Parse the model's JSON array; repair it if needed (and say so).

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


def parse_args():
    parser = argparse.ArgumentParser(
        description="Actor extraction from PDF(s) in pdf_input/.",
    )
    parser.add_argument(
        "--start-page", "-p", type=int, default=None,
        help="Force start at this page number (1-indexed). Overrides auto-resume; "
             "earlier pages are skipped regardless of whether they are in the "
             "progress sidecar.",
    )
    return parser.parse_args()


async def main():
    args = parse_args()

    # Auto-resume: load whatever was processed in a previous run, plus the
    # chunks that failed last time (those are retried, nothing else).
    progress = Progress(OUTPUT_JSON)
    done = progress.done

    # Load existing results so we keep records from prior pages.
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
        print(f"--start-page {args.start_page}: skipping pages before {args.start_page} (ignoring sidecar).")
    elif done or progress.failures:
        print(f"Auto-resume: {len(done)} (source, page) pairs already done, skipping them; "
              f"{progress.failed_chunk_count()} previously failed chunk(s) will be retried.")

    def save_results() -> None:
        OUTPUT_JSON.write_text(
            json.dumps(all_results, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    for pdf_path in sorted(PDF_DIR.glob("*.pdf")):
        print(f"Reading PDF: {pdf_path.name}")
        pages = extract_pdf_text(pdf_path)
        total_pages = len(pages)

        # Quick "everything done" check for this PDF.
        expected = [(pdf_path.name, p["page"]) for p in pages]
        msg = all_complete_message(OUTPUT_JSON, done, expected)
        if msg and args.start_page is None:
            print(msg)
            continue

        for page in pages:
            page_num = page["page"]
            text = page["text"]

            chunks = paragraph_chunks(
                text,
                max_chars=2500,
                overlap_paragraphs=1,
            )
            total_chunks = len(chunks)

            todo = progress.chunks_to_run(pdf_path.name, page_num, total_chunks, args.start_page)
            if not todo:
                if total_chunks == 0 and (pdf_path.name, page_num) not in done and (
                        args.start_page is None or page_num >= args.start_page):
                    progress.mark_done(pdf_path.name, page_num)  # empty page
                else:
                    print(f"Skipping {pdf_path.name}, page {page_num}/{total_pages} (already done)")
                continue

            failed: dict[int, dict] = {}
            for pos, chunk_idx in enumerate(todo):
                chunk = chunks[chunk_idx - 1]
                print(
                    f"Extracting actors: {pdf_path.name}, "
                    f"page {page_num}/{total_pages}, "
                    f"chunk {chunk_idx}/{total_chunks}"
                )

                try:
                    raw = await extract_chunk(pdf_path.name, page_num, chunk)
                except Exception as e:
                    print(f"Model call failed on page {page_num} chunk {chunk_idx}: {e}")
                    failed[chunk_idx] = Progress.failure(e)
                    if isinstance(e, LLMFatalError):
                        progress.fatal_error = str(e)
                        for rest in todo[pos + 1:]:
                            failed[rest] = Progress.failure("run aborted before this chunk", "not_attempted")
                        break
                    continue

                await asyncio.sleep(1)

                try:
                    parsed = parse_actor_json(raw, f"page {page_num} chunk {chunk_idx}", progress)
                except ValueError as e:
                    print(f"Could not parse JSON on page {page_num} chunk {chunk_idx}:")
                    print(str(raw)[:1000])
                    failed[chunk_idx] = Progress.failure(e, "parse")
                    continue

                for item in parsed:
                    if isinstance(item, dict):
                        item["source_document"] = pdf_path.name
                        item["page"] = page_num

                all_results.extend(parsed)

            # Incremental save, then the progress sidecar: the page is marked
            # done only if every chunk succeeded; failed chunks are recorded.
            save_results()
            progress.record_page(pdf_path.name, page_num, total_chunks, failed)

            if progress.fatal_error:
                break
        if progress.fatal_error:
            break

    # Final save (idempotent if last page already wrote).
    save_results()

    print(f"Saved {OUTPUT_JSON} with {len(all_results)} raw actor records")
    if progress.repaired_json:
        print(f"Note: {progress.repaired_json} response(s) needed JSON repair this run.")
    print(progress.summary())
    return progress.exit_code()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
