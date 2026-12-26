# HelixNet project handover

HelixNet creates an interactive map of organisations and relationships in the
quantum ecosystem. It gathers information from PDFs, company websites, and
news articles, then displays the combined results as a network.

Public website: <https://angwar-g.github.io/idpdeeptech/>

The project has two parts:

1. **UI** - the website that anyone can use to explore the combined network.
2. **Pipeline** - the process that reads sources and prepares the network data.

## Project folders

```text
docs/                    All for the public website lives here
docs/data/               The data currently shown on the website
pipeline/pdf_input/      PDFs that the pipeline will process
pipeline/site_input/     Lists of websites and news articles
pipeline/pdf_outputs/    Results from PDFs
pipeline/site_outputs/   Results from company websites
pipeline/news_outputs/   Results from news articles
pipeline/merged_outputs/ The final combined data and quality report
research/                Supporting research tools
```

# UI section

## What the UI does

The UI is the public-facing network explorer in `docs/`.

It allows people to:

- filter the network by source, actor, and year;
- search for a particular actor;
- choose how many levels of neighbouring actors to display;
- click actors to see their classification and sources;
- click relationships to see their type, sources, and supporting evidence;
- see how actors are distributed across the following Helix categories: Government, Industry, Academia,
  Intermediary, Civil Society, and Unknown.

The main UI files are:

```text
docs/index.html   Page content
docs/app.js       Search, filters, and network behavior
docs/style.css    Colors and visual appearance
docs/logo.png     Project logo
docs/data/        Data displayed on the website
```

## Viewing the UI locally

Open a terminal in the main project folder and run:

```bash
python -m http.server 8000
```

Then open in your browser the following:

<http://localhost:8000/docs/>

## How the filters work

- **Source document:** filters by a PDF or website.
- **Actor:** filters by an organisation or other actor.
- **Year:** filters by the year associated with the source.
- **Neighbour depth:** controls how far the network expands from a selected
  actor.
- **Reset filters:** returns to the main network.

The opening view shows the largest connected part of the network. Smaller
groups and actors without relationships are hidden until they are searched for
or selected.

## Updating the public UI data

The UI reads these files:

```text
docs/data/combined_manifest.json
docs/data/combined_nodes.json   (or combined_nodes.part1.json, .part2.json, ...)
docs/data/combined_edges.json   (or combined_edges.part1.json, ...)
```

GitHub rejects files over 100 MB, so `merge_all.py` splits a list whose JSON
is larger than about 80 MB (`MAX_COMBINED_FILE_BYTES`) into numbered parts.
`combined_manifest.json` lists the files in order and the UI reads them all.

They are created automatically when the final merge is run:

```bash
cd pipeline
python merge_all.py
```

After this command, test the UI locally before publishing it.

## UI checks before publishing

Check that:

- the page loads without an error;
- the network appears;
- source, actor, and year filters work;
- reset works;
- actor and relationship details open;
- the visible node and edge counts change when filtering;
- the website still works on a smaller browser window.

## Common UI problems

### The page is empty or shows a loading error

Make sure:

- the local server was started from the main project folder;
- the address is `http://localhost:8000/docs/`;
- `combined_manifest.json` and every file it lists exist in `docs/data/`.

### New pipeline results are not visible

Run:

```bash
cd pipeline
python merge_all.py
```

Then refresh the page. If necessary, use a hard refresh. This only updates the
version running on localhost. The public UI link will not change until the
updated files are committed and pushed. Check that everything looks correct
on localhost before pushing.

### Some actors seem to be missing

The opening view only shows the largest connected group. Search for the actor
using the Actor filter.

# Pipeline section

## What the pipeline does

The pipeline:

1. reads a PDF or website;
2. identifies actors such as companies, universities, governments, and
   research organisations;
3. identifies relationships between those actors;
4. removes duplicate or low-quality results;
5. classifies actors;
6. creates a network for checking each source;
7. combines all completed sources into the public network.

The overall flow is:

```text
PDFs, websites, and news articles
               ↓
     Actor and relationship extraction
               ↓
       Cleaning and classification
               ↓
       Individual source networks
               ↓
          Final combined network
               ↓
            Public website
```

## First-time setup

Python 3.10 or newer is recommended.

From the main project folder:

```bash
python -m venv .venv
```

Activate the environment.

Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

macOS/Linux:

```bash
source .venv/bin/activate
```

Install the required packages:

```bash
python -m pip install -r requirements.txt
playwright install chromium
```

The pipeline also needs access to an AI model. It supports:

- **Ollama** for a model running on the same computer;
- **Cloudflare Workers AI** to call a remote model;
- **Anthropic (Claude API)** to call a Claude model such as `claude-haiku-5-5`.

The connection settings belong in a private `.env` file in the main project
folder. Do not commit this file because it may contain an API token.

Refer to `.env.example` for the required settings and use it as a template
when creating the private `.env` file.

Test the connection before processing data:

```bash
cd pipeline
python test_llm.py
```

Each AI step writes one `LLM usage: provider=... calls=... input_tokens=...
output_tokens=...` line to the document's `run.log` when it finishes
(set `LLM_USAGE_LOG=0` to turn it off). List them with
`grep -h "LLM usage:" pipeline/*_outputs/*/run.log`, or total them (with an
optional cost estimate) with
`python pipeline/tools/sum_llm_usage.py pipeline/pdf_outputs --price-in 1 --price-out 5`
(prices in USD per million tokens).

## Processing one PDF

1. Put the PDF in `pipeline/pdf_input/`.
2. Open a terminal in `pipeline/`.
3. Run:

```bash
python pdf_pipeline.py China25.pdf
```

Replace `China25.pdf` with the real filename.

The results will be saved under:

```text
pipeline/pdf_outputs/China25/
```

Pages that have no text layer (scans, or text saved as vector outlines such as
`TexasBill25.pdf`) are read with OCR instead; `run.log` shows one `OCR:` line
per such page. This needs the `tesseract` program (macOS:
`brew install tesseract`); without it the pipeline prints a warning and treats
those pages as empty. Set `PDF_OCR=0` in `.env` to turn OCR off.

## Processing several PDFs

From `pipeline/`:

```bash
python pdf_pipeline_batch.py --workers 4
```

This processes unfinished PDFs in `pdf_input/`. Completed PDFs are skipped.

If running the AI model locally with Ollama, use one worker:

```bash
python pdf_pipeline_batch.py --workers 1
```

To process only selected PDFs:

```bash
python pdf_pipeline_batch.py --only China25.pdf Japan25.pdf
```

## Processing one company website

From `pipeline/`:

```bash
python site_pipeline.py https://www.example.com/ --crawl 3 --max-pages 20
```

The results will be saved under `pipeline/site_outputs/`.

The command normally visits up to 20 pages of the website. This process is
called **crawling**: it starts at the given web address and automatically
follows links to other pages on the same website so their content can also be
collected. `--crawl 3` controls how many levels of links it follows, while
`--max-pages 20` limits the total number of pages collected.

## Processing one news article

From `pipeline/`:

```bash
python site_pipeline.py https://example.com/article \
  --news --crawl 0 --max-pages 1
```

News results are saved under `pipeline/news_outputs/`.

## Processing a list of websites

Website lists are JSON files under `pipeline/site_input/`. Their format is:

```json
{
  "IonQ": {
    "website_link": "https://ionq.com/"
  },
  "PsiQuantum": {
    "website_link": "https://www.psiquantum.com/"
  }
}
```

Process the standard company list:

```bash
cd pipeline
python site_pipeline_batch.py companies.json --workers 4
```

For a local Ollama model, use `--workers 1`.

To process selected entries only:

```bash
python site_pipeline_batch.py companies.json --only IonQ PsiQuantum
```

## Processing a list of news articles

From `pipeline/`:

```bash
python site_pipeline_batch.py news.json \
  --news --crawl 0 --max-pages 1 --workers 4
```

For news articles, `--max-pages` should be `1` because each article is treated
as a single page. If the news batch is accidentally started with a different
page limit or crawl setting, the code displays a warning and pauses briefly
before continuing, giving you time to stop it and rerun the correct command.

Use `--workers 1` for a typical local Ollama setup.

## Output from each source

Each processed source has its own output folder. The most useful files are:

```text
1_actor_results.json       Actors identified by the AI
2_actor_nodes.json         Cleaned actors
3_interaction_results.json Relationships identified by the AI
4_verdicts.json            Edge check: AI verdict per actor pair and sentence
4_edges.json               Cleaned and checked relationships
5_nodes.json               Final classified actors
5_edges.json               Final classified relationships
network.html               Network for checking this source
run.log                    Record of what happened during processing
```

There are also `.progress.json` files. These allow an interrupted run to
continue without starting over. They also record every AI call that failed
(page/URL, chunk, kind of error), so a later run can retry exactly those.
Do not delete them unless a full restart is intended.

## Checking a completed source

Before adding a source to the final network:

1. Open its `network.html`.
2. Check that the main actors are present.
3. Check that actor names do not contain obvious errors.
4. Check that relationships make sense.
5. Read `run.log` if the result looks incomplete.

The extraction uses AI, so results should be reviewed rather than assumed to
be correct.

## Restarting interrupted work

Usually, run the same command again. The pipeline saves progress and continues
from completed pages.

Do not use `--force` unless the existing results should be replaced.

Useful options:

```text
--skip-crawl          Reuse an existing website crawl
--skip-actors         Reuse actor extraction
--skip-interactions   Reuse actor and relationship extraction
--force               Replace the stages that are being rerun
```

Examples:

```bash
# Redo a website without downloading its pages again
python site_pipeline.py URL --force --skip-crawl

# Keep actors but redo relationships
python pdf_pipeline.py Document.pdf --force --skip-actors

# Keep AI results but redo cleaning and classification
python pdf_pipeline.py Document.pdf --force --skip-interactions
```

If unsure, first copy the source's output folder before using `--force`.

### Incomplete runs (failed AI calls)

A page or URL is only marked as finished when every AI call for it succeeded.
Failed calls are written to the `.progress.json` files and the run ends with a
clear status instead of silently skipping them:

| Status in `run.log` | Exit code | Meaning |
|---|---|---|
| `OK` | 0 | Everything was processed. |
| `INCOMPLETE` | 3 | Some calls failed (after automatic retries) or returned unreadable output. Run the same command again: only the failed parts are sent to the AI again. |
| `ABORTED` | 4 | A hard quota or login error (for example the Cloudflare daily free allocation, or a wrong API key). The run stops at once instead of failing every remaining page. Fix the provider, then run the same command again. |
| `FAILED` | 5 | Website and news pipelines only: the crawl has no usable text (empty page, "None", an error page such as "Error establishing a database connection", or fewer than 20 words). Nothing after the crawl runs. Run the same command again to crawl the source again. A company site fails only when none of its pages is usable. |

If actor extraction is incomplete, the pipeline stops before relationship
extraction, so relationships are not extracted against a partial actor list.
Pass `--allow-incomplete` to continue anyway. A source that is incomplete
still gets a `network.html`, but it is not treated as finished: the single and
batch pipelines resume it on the next run instead of skipping it.

A finished source whose crawl has no usable text is not treated as done
either: the next single or batch run crawls it again (and drops the AI results
made from the empty page).

Batch runs write `INCOMPLETE: N failed chunk(s) ...`, `FAILED: the crawl has no
usable text ...` or `ABORTED: ...` lines to `batch_failures.log`. After an `ABORTED` item the batch stops starting new
items.

Cloudflare calls are retried automatically (3 times, with increasing waits) on
temporary errors such as rate limits or server errors. Settings:
`CLOUDFLARE_MAX_RETRIES` and `LLM_TIMEOUT` (seconds per call) in `.env`.

## Website and news boilerplate

Before website and news pages are sent to the AI, repeated page furniture
(menus, footers, cookie text, "related articles" lists) is removed by
`pipeline/boilerplate.py`. Actor and relationship extraction use exactly the
same cleaned text.

- News articles (one page per crawl): the article body is kept; lines known to
  be site furniture for that website are removed. The list of such lines is
  stored per website in `pipeline/boilerplate_data/<website>.json` and can be
  rebuilt from the existing news crawls with
  `python tools/build_boilerplate_chrome.py`. Websites without such a file get
  a generic rule.
- Company websites (several pages per crawl): lines repeated on most pages of
  the same crawl are kept only once.
- If removing furniture would leave almost nothing, the original text is used
  and `run.log` says `FALLBACK`.
- Set `PIPELINE_STRIP_BOILERPLATE=0` to switch it off.

Do not rebuild the boilerplate files between the actor step and the
relationship step of the same source.

## Checking cleaning changes without AI calls

The cleaning steps can be replayed on copies of existing outputs, without any
AI calls, to compare old and new rules:

```bash
cd pipeline
python tools/replay_clean.py --out /some/scratch/folder          # all PDFs, 100 news, 20 sites
python -m pytest -q tests                                        # unit tests, no network
```

Without `--apply`, `replay_clean.py` never writes into the `*_outputs` folders.

## Applying cleaning changes to existing outputs

After a change to `clean_actors.py`, `clean_interactions.py` or `helix.py`,
the existing outputs can be re-cleaned in place, again without AI calls, and
then merged:

```bash
cd pipeline
python tools/replay_clean.py --apply     # all PDFs, news and sites; a few minutes
python merge_all.py
```

`--apply` rewrites `2_actor_nodes.json`, `4_edges.json`, `5_nodes.json` and
`5_edges.json` of every document folder that has `1_actor_results.json`
(the AI results `1_*` and `3_*` are not touched, `network.html` is not
regenerated) and adds one line to its `run.log`. Do not run it while a
pipeline run is writing into the same folders.

Note: most news and site outputs were cleaned before the cleaning code was
hardened in December 2026, so the first `--apply` also brings in those older
cleaning changes, not only the newest rules. Run `replay_clean.py --out ...`
first to see the difference per document.

Restored records: in 16 PDF folders, 47 relations and 13 actors that the
earlier extraction (the version on `main`) had found and the Haiku rerun did
not find again were appended to `3_interaction_results.json` and
`1_actor_results.json`. They carry the field `restored_from`. A full rerun of
such a PDF replaces these files, so the restored records are lost then.

## Edge check (AI)

Word rules cannot tell a place from a government, a product from its maker or
a plan from a fact. After the cleaning rules, `verify_edges.py` (pipeline step
4b) therefore shows the AI each actor pair with its sentence and, for web
pages, the text around it. The answers are stored in `4_verdicts.json`:

- `yes`: the text states a relation. The edge is kept.
- `list`: both actors are only named in the same list, consortium or event.
- `no`: no relation, or one side is not an actor. The field `r` gives the reason.

`list` and `no` edges are dropped by `clean_interactions.py`, so re-cleaning
needs no new AI calls. Edges without a record are kept. To keep or drop an
edge by hand, set `"v"` in its record and add `"by": "manual"`; such records
are never asked again.

```bash
cd pipeline
python verify_edges.py --all --dry-run   # how many questions are open
python verify_edges.py --all             # ask them (about 3 USD for 32,000 with Haiku 5.5)
python tools/replay_clean.py --apply     # apply the verdicts to 4_ and 5_
python merge_all.py
```

After changing the prompt in `verify_edges.py`, raise `PROMPT_VERSION` and run
with `--refresh`.

Known limits (December 2026): in a blind sample of 80 kept edges per source
type, news were 100%, company sites 96% and PDFs 76% correct. PDFs still
contain links between an institution and its own country, and plans read as
facts. The check is also a little too strict: of 684 edges from the original
`main` data that it dropped, 119 were correct. 111 of these are back as manual
records; edges from newer sources were not reviewed one by one.

## Cleaning rules (summary)

Besides the older rules (vague endpoints such as "researchers" or "we",
self-relations, country comparisons, media coverage, composite names):

- **Generic class names** (`clean_actors.generic_class_reason`): names of a
  class of actors are not actors and edges to them are dropped. Matched: a
  single plural class noun in any case ("Partners", "SMBs"), an all-lower-case
  name whose head noun is a plural class noun ("member states", "institutions
  of higher education") or a singular one without an "of ..." tail ("the
  office", "the executive committee"), and the phrases in
  `GENERIC_CLASS_NAMES`. Capitalised multi-word names ("Legislative Budget
  Board", "EQT Partners") are kept.
- **Speaker line-ups** (`clean_interactions.is_speaker_list_pair`): two people
  who are only listed together in a speaker / panel / talk line-up get no
  edge. Person-to-own-organisation edges from the list stay. Organisations
  listed as sponsors or attendees are not filtered (no safe rule).
- **Mirror duplicates** (`clean_interactions.dedupe_edges`): A -> B and B -> A
  with the same label from the same sentence (same document and page) become
  one edge. Kept direction: the actor introduced by "by" ("set up by X") is
  the source; otherwise the actor mentioned first in the sentence.
- **Relation evidence** (`clean_interactions.should_drop`): an edge is kept
  when the sentence has a relation word (agreements, deals, supply/delivery,
  customers, investors and rounds, membership, "part of", "based at",
  "operated by", subsidiaries; English and German) or states a position of a
  person at an organisation (`affiliation_role`: "X, CEO of Y", "Y CTO X",
  "said X, a professor at Y", former roles, board seats), or a unit of a
  parent organisation (`unit_of_parent`: "Y's X lab", "X, a division of Y").
  Being quoted by, speaking at or publishing in an outlet is not a position.
  Both actors must be named in the sentence by full name, alias, a known
  abbreviation or a distinctive short form ("Rigetti", a surname), or one by
  a pronoun / "the company" of the right kind (person or organisation).
- **Co-listed items** (`is_long_list_pair`): two items of one enumeration of
  4 or more actors with no relation stated between them get no edge (on the
  reviewed sample, 3-item lists were mostly correct pairs, 4+ items mostly
  weak or wrong). Kept: lead-to-member pairs ("led by X, includes A, B, C"),
  and all pairs of a list of up to 6 that is introduced as a partnership,
  agreement or collaboration "between/among" them or followed by a joint verb
  ("signed", "jointly", "announced", "launched", ...).
- **Non-relations** (`non_relation_context`): rivalry, comparison and race
  sentences, publication in a journal, a newspaper being told something, a
  pure talk venue, and a relation a bill or proposal would only create are
  dropped, unless the sentence also states a position of a person at the
  organisation.
- **Labels** (`infer_relation_label`): a stated position is
  `collaborative_leadership` for founding, leading, chairing or directing
  and `networking` for employment, membership and board seats; a unit of a
  parent is `networking`; otherwise the first specific word in the relation
  phrase decides (funding and organising: leadership; supply, delivery,
  licensing, deployment, customers: `technology_transfer`; membership and
  agreements: `networking`).
- **Aliases** (`clean_actors.extract_aliases`, `should_merge`): a country in
  brackets ("Kipu Quantum (Germany)") is not an alias of the actor, and
  aliases in another script ("日本", "대한민국") are compared as written. Both
  used to merge different actors and countries.

## Combining all completed sources

Preview the merge:

```bash
cd pipeline
python merge_all.py --dry-run
```

If the preview looks reasonable, run:

```bash
python merge_all.py
```

This creates:

```text
pipeline/merged_outputs/combined_manifest.json
pipeline/merged_outputs/combined_nodes.json  (or .part1.json, .part2.json, ... above ~80 MB)
pipeline/merged_outputs/combined_edges.json  (or .part1.json, ... above ~80 MB)
pipeline/merged_outputs/merge_report.json
```

It also copies the manifest and the combined nodes and edges files into
`docs/data/` for the UI, and removes old combined files that are no longer
listed in the manifest.

News article dates are taken from the `/YYYY/MM/DD/` part of the article URL
when there is one, otherwise from the date at the start of the `news.json`
entry name. To re-derive the dates stored in `news_outputs/manifest.json`
without crawling anything:

```bash
python site_pipeline_batch.py --fix-manifest-dates
```

Node layout coordinates (`x`, `y`) change on every merge run, even when the
input is unchanged, because Python randomises string hashing between runs.
Prefix the command with `PYTHONHASHSEED=0` if you need identical output.

## Source countries

Every relationship mention carries `source_country` (the country of the PDF,
article or company site it came from) and every actor and relationship
carries `source_countries` (all of them combined). Codes are ISO two-letter
codes; the United Kingdom is `GB`. The lookup is made without AI:

| File | Purpose |
|---|---|
| `pipeline/pdf_metadata.json` | Checked by hand: country, level (national, subnational, supranational), region and, where the file name has none, year of each PDF |
| `pipeline/country_keywords.json` | Country names, demonyms and unambiguous city/agency cues used to tag news articles; display names for the codes |
| `pipeline/site_countries.json` | Company-site country by hostname; filled only from clear country web endings (`.de`, `.co.uk`, ...); add others by hand with `"method": "manual"` |
| `pipeline/source_countries.json` | Generated lookup used by the merge; do not edit by hand |

News articles are tagged from their title and, when the article page was
downloaded, from the country that clearly dominates the article text.

After adding PDFs, articles or companies, or editing one of the first three
files, regenerate the lookup and rerun the merge:

```bash
python tag_countries.py
python merge_all.py --dry-run
python merge_all.py
```

The lookup also covers every URL in `site_input/news.json` and the company
lists, so those lists can be filtered by country before they are processed.

Tests for these steps: `python -m pytest tests/test_merge_phase1.py` (from
`pipeline/`).

## Correcting names and adding manual records

`pipeline/merge_rewrites.json` contains source-specific name corrections. Use
it when one source refers to the same actor in an unusual way.

For example, a country report might use “we” to mean that country. Corrections
should be limited to the affected source so unrelated actors are not combined.

After changing either file, preview and rerun the merge.

## Reviewing the final merge

After every merge, open:

```text
pipeline/merged_outputs/merge_report.json
```

Check:

- how many sources were included;
- the number of actors and relationships before and after merging;
- warnings about conflicting actor classifications;
- skipped records;
- applied name corrections;
- manual records that were added or skipped.

Large or unexpected changes should be investigated before publishing.

## Logs and failed runs

Each source has a `run.log`.

Batch runs also create:

```text
pdf_outputs/batch_logs/
site_outputs/batch_logs/
news_outputs/batch_logs/
```

Failed batch items are listed in `batch_failures.log` under the relevant output
folder.

If a run fails:

1. Open the source's `run.log` and read the last entries.
2. Check the internet connection and AI connection.
3. Check that there is enough disk space.
4. Run `python test_llm.py`.
5. Run the same pipeline command again to continue.
6. Use `--force` only if the existing partial results should be replaced.

## Publishing a data update

After processing and checking the sources:

1. Run `python merge_all.py --dry-run`.
2. Review the preview.
3. Run `python merge_all.py`.
4. Review `merged_outputs/merge_report.json`.
5. Start the local UI and check the network.
6. Confirm the new files under `docs/data/` are included in the changes.
7. Commit and push the changes.
8. Check the public website after GitHub Pages updates.

## Routine update checklist

- [ ] Activate the Python environment.
- [ ] Run `python test_llm.py` from `pipeline/`.
- [ ] Add or update the source files/lists.
- [ ] Run the correct PDF, website, or news pipeline.
- [ ] Review failures and logs.
- [ ] Check a sample of the individual `network.html` files.
- [ ] Run `python merge_all.py --dry-run`.
- [ ] Run `python merge_all.py`.
- [ ] Review `merge_report.json`.
- [ ] Test the UI locally.
- [ ] Commit and push both merged data and `docs/data/`.
- [ ] Check the public website.

## Where to look when something needs changing

| Need | File or folder |
|---|---|
| Change the page appearance | `docs/style.css` |
| Change page text or structure | `docs/index.html` |
| Change filters or graph behavior | `docs/app.js` |
| Add PDFs | `pipeline/pdf_input/` |
| Change the company/news lists | `pipeline/site_input/` |
| Correct actor names during merging | `pipeline/merge_rewrites.json` |
| Correct the country of a PDF or company site | `pipeline/pdf_metadata.json`, `pipeline/site_countries.json` |
| Add an intentional manual record | `pipeline/merge_fixtures.json` |
| Review a failed source | Its `run.log` and `*.progress.json` (failed calls) |
| Website/news furniture lists | `pipeline/boilerplate_data/`, rebuilt by `pipeline/tools/build_boilerplate_chrome.py` |
| Replay cleaning on existing outputs (compare, or `--apply` in place) | `pipeline/tools/replay_clean.py` |
| See why an edge was dropped by the AI check | `4_verdicts.json` in the document folder |
| Review the final data quality | `pipeline/merged_outputs/merge_report.json` |

## Contact

We hope you have fun using and developing this project! If you have any
questions, feel free to contact us:

- **Name:** `Amishi Gangwar`
  - **Email:** `gangwaramishi@gmail.com`
- **Name:** `Lourenço Vieira`
  - **Email:** `lourenco.vieira.munich@gmail.com`
