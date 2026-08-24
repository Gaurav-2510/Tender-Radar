# Tender Radar

A LangGraph agent that monitors tender / procurement / customer portals on a
schedule, extracts opportunities, tracks every change, and keeps a searchable
historical database.

PoC sources (see [docs/POC_PLAN.md](docs/POC_PLAN.md)):

| Source | Adapter | Why |
|---|---|---|
| ExxonMobil Mozambique — Expressions of Interest | `http` | Static HTML table, robots.txt-allowed |
| eniSpace — Bandi di Gara | `browser` | JS-rendered behind F5/Volterra bot defence; needs a real Chromium session |

## Install

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m playwright install chromium
```

## Use

```powershell
$py = ".\.venv\Scripts\python.exe"

& $py -m tender_radar.cli init-db                     # create schema
& $py -m tender_radar.cli list-sources                # show configured portals
& $py -m tender_radar.cli scan                        # scan every enabled source
& $py -m tender_radar.cli scan -s enispace_bandi_gara --show
& $py -m tender_radar.cli search "drilling OR logistics" --status ACTIVE
& $py -m tender_radar.cli history                     # tender update audit trail
& $py -m tender_radar.cli export tenders.csv
& $py -m tender_radar.cli run-scheduler --run-now     # cron loop (blocking)
& $py -m tender_radar.cli dashboard                   # Streamlit UI on :8501
```

## Documents, OCR and summaries

```powershell
& $py -m tender_radar.cli docs --status ACTIVE -n 10  # fetch, OCR and summarise
& $py -m tender_radar.cli docs --uid 5062e581 --force # one tender, re-process
& $py -m tender_radar.cli summary 5062e581            # 300-word summary + table
& $py -m tender_radar.cli search-docs "cauzione"      # search inside documents
```

The pipeline downloads each tender's attachment, expands archives in memory,
reads PDFs via their native text layer, and **falls back to OCR only for pages
with no extractable text**. OCR uses RapidOCR (ONNX Runtime) — pip-installable
with no external binary, unlike Tesseract.

Output per tender is a Markdown summary capped at `documents.summary.max_words`
(default 300) with a key-detail table that gets first claim on the word budget:
reference, buyer, subject, procedure, deadline, estimated value, duration, lots,
CPV, place, contact, submission portal.

Extracted document text is indexed in FTS5, so `search-docs` finds terms that
appear only inside attachments — including text recovered by OCR.

Tuning lives under `app.documents` in [config/sources.yaml](config/sources.yaml):
download/page caps, `ocr.min_chars_per_page` (the scanned-page threshold),
`ocr.max_pages` (cost cap — OCR runs ~10-20s per page on CPU), and an optional
LLM summariser (`summary.llm.enabled`, needs `OPENAI_API_KEY`). Without it the
summariser is fully deterministic.

## Italian → English

eniSpace publishes in Italian. Titles and summaries can be translated so the
whole portfolio reads in English:

```powershell
& $py -m tender_radar.cli install-translation   # one-time ~95 MB model download
& $py -m tender_radar.cli translate -n 100      # backfill titles + summaries
& $py -m tender_radar.cli search --english
& $py -m tender_radar.cli summary <uid> --english
```

In the dashboard, the sidebar **Show English** toggle swaps titles and
summaries wherever a translation exists; the detail view still shows the
original underneath.

Backends (`app.translation.backend`):

| Backend | Needs | Notes |
|---|---|---|
| `none` | — | Passthrough |
| `glossary` | — | Procurement-term substitution only; deterministic, instant |
| `argos` (default) | one-time model download | Fully offline neural MT |
| `llm` | `OPENAI_API_KEY` | Best quality, sends text to the provider |

The implementation handles three things generic MT gets wrong on this corpus:
domain vocabulary (a glossary runs first — otherwise *bando di gara* becomes
"race call"), ALL-CAPS titles (case-normalised first, since caps input produced
wholly wrong output), and English notices published on the Italian portal (left
untouched — the model turned *"surplus assets sale"* into *"salt"*).
Translations are cached in SQLite, so re-runs are free.

## Dashboard

`tender-radar dashboard` opens a Streamlit UI at <http://localhost:8501> with
four tabs:

- **Tenders** — filterable table (full-text, status, source, portal type,
  category, document type, closing-date range) with direct links to tender
  documents and a CSV download. **Select a row** to open its detail view:
  Summary / Key details / Files.
- **Updates** — the `tender_events` audit trail: what changed, from what, to
  what, and when.
- **Documents** — search inside document contents, review processed tenders
  (select a row for the same detail view), and trigger document processing.
- **Portals & health** — the source registry plus per-run scan history. Flags
  runs that succeeded while extracting **0 items**, which is the signature of a
  parser broken by a site redesign.
- **Analytics** — breakdowns by category, document type, source, issuing entity,
  and publications per month.

Summaries are shown only for the tender you select, not up front.

A "Run scan now" button in the sidebar triggers a scan on demand.

## How it works

```
config/sources.yaml
        │
        ▼
   LangGraph scan graph
   load_sources ──Send fan-out──▶ [ fetch → parse → normalize → enrich → emit ]
                                                 │
                                    persist_and_diff ──▶ SQLite (+ FTS5)
                                                 │
                                              report
```

- **Adapters** (`adapters/`) decide *how* to fetch: `HttpAdapter` (requests +
  robots.txt + retries) or `BrowserAdapter` (Playwright; in-page XHR, response
  capture, or click-driven rendered DOM).
- **Parsers** (`parsers/`) decide *how to read* a payload. `generic_table`
  handles most static listings with only a YAML `column_map`.
- **Normalization** (`models.py`, `dates.py`) produces typed records with
  tolerant date parsing (`22-June-26`, `1-July-26`, `10 Ago 2026 23:59 CAT`).
- **Store** (`db.py`) never deletes: it writes field-level `tender_events`
  (`NEW` / `UPDATED` / `STATUS_CHANGED` / `DELISTED`) plus a `scan_runs` log.
- **Scheduler** (`scheduler.py`) gives each source its own cron job.

## Adding a portal

Add a block to [config/sources.yaml](config/sources.yaml). No code is needed
unless the site's markup needs a bespoke parser:

```yaml
- id: my_portal
  name: "Some e-Procurement Portal"
  url: "https://example.gov/tenders"
  adapter: http              # or: browser
  parser: generic_table
  org_type: government       # government | semi_government | public_sector |
                             # private_sector | epc | corporate
  schedule: "0 */6 * * *"
  parse:
    column_map:
      "Tender Title": title
      "Department": issuing_entity
      "Last Date": closing_date
```

For a bespoke parser, subclass `Parser` and call `register_parser()`.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## Notes

- `respect_robots` is honoured per source; eniSpace publishes no `robots.txt`.
- Raw payloads are snapshotted to `snapshots/<source>/<run_id>.{html,json}` so a
  parser regression can be replayed offline.
- LLM enrichment is optional and off by default
  (`app.enrichment.llm.enabled` + `OPENAI_API_KEY`).
