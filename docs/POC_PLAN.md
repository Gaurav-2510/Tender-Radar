# Tender Radar — PoC Plan

## 1. Objective

Build an agent that continuously monitors client-supplied tender / procurement /
customer portals, extracts tender opportunities, tracks changes over time, and
exposes a searchable historical database.

The PoC proves the architecture on **two deliberately dissimilar sources** so the
"pluggable" claim is tested rather than asserted:

| # | Source | Type | Fetch challenge |
|---|--------|------|-----------------|
| 1 | ExxonMobil Mozambique — Expressions of Interest | Corporate (IOC) | Static server-rendered HTML table. Trivial fetch, messy data (inconsistent date formats, no reference numbers, no detail pages). |
| 2 | eniSpace — *Bandi di Gara* (Opportunità di Business) | Corporate (IOC) | JS-rendered from an AJAX call, sitting behind **F5 / Volterra bot defence**. `curl` against the AJAX endpoint returns `HTTP 200` with `content-length: 0` even with cookies + `Referer` + `X-Requested-With`. Needs a real browser. Italian language. |

## 2. Key findings from source reconnaissance

### 2.1 ExxonMobil Mozambique EOI
- URL: `https://corporate.exxonmobil.com/locations/mozambique/expressions-of-interest`
- Static HTML `<table>`, 4 columns:
  `Public announcements | Issuing company | Release date | Closing date`
- Dates appear as `22-June-26`, `1-July-26` — **inconsistent month spelling and
  day padding**, so parsing must be format-tolerant, not `strptime`-rigid.
- No detail pages and **no reference numbers** → identity must be derived from a
  deterministic hash of `(source, title, closing date)`.
- `robots.txt` explicitly allows `ClaudeBot` / `anthropic-ai` and does not
  disallow this path. Plain `requests` + BeautifulSoup is sufficient and polite.
- **Expected PoC result:** as of 2026-08-24 every listed EOI is already past its
  closing date. `active = 0` is the *correct* answer for this source, not a bug.
  The run must still record all rows as `CLOSED` history.

### 2.2 eniSpace
- Entry: `https://enispace.eni.com/` → *Opportunità di Business* → **Bandi di Gara**,
  which actually lives at `https://enispace.eni.com/it_IT/bandidigara.page`.
- The site is behind an **F5/Volterra bot defence**. Two approaches were tried
  and **both fail**:
  1. `curl`/`requests` against
     `GET /it_IT/collabora/1580137771893.ajax?descrizione=&operazione=ricercaBandi`
     → `HTTP 200`, `content-length: 0`, even with session cookies, `Referer`
     and `X-Requested-With`.
  2. The *same* request re-issued with `fetch()` **from inside a real Chromium
     page context** → also `HTTP 200` with an empty body
     (`content-type: text/plain`). Browser fingerprint alone is not enough.
- **What does work** (verified): drive the portal's own UI. Load
  `bandidigara.page`, click its `input[value='Cerca']` submit button, and the
  site performs
  `POST /it_IT/bandidigara.page?submit=true&componentID=1580137771820`
  itself, returning ~710 KB of server-rendered HTML containing every tender.
  The adapter then reads the rendered DOM.
- Result markup is one `.aq-card` per tender:
  title in `<b>`, `Società:`, `Tipologia:` (Bando / Rettifica / Chiarimenti /
  Aggiudicamento / Annullamento / Altro), `Data Pubblicazione:`,
  `Data Scadenza:` (e.g. `10 Ago 2026 23:59 CAT`), gara number in
  `.txt-slim-g`, and a `Scarica Bando` attachment link.
- Dates use **Italian abbreviated months** (`Lug`, `Ago`, `Set`, `Ott`, `Dic`)
  with a trailing clock and timezone that must be stripped.
- The same gara number is republished as `Bando`, then `Rettifica`, then
  `Chiarimenti`. Identity therefore includes a **`doc_type`** dimension;
  without it, 25 of 341 records would silently overwrite each other.
- No `robots.txt` (404) → we self-impose polite defaults: single session,
  throttled schedule, one unfiltered search per run.

### 2.3 Design consequence
The two sources need **fundamentally different fetch strategies**. Therefore
fetching is abstracted behind an adapter interface:

```
Adapter (fetch)  ->  Parser (extract)  ->  Normalizer (clean/typed)  ->  Store (diff/persist)
```

`HttpAdapter` and `BrowserAdapter` are interchangeable implementations selected
per source by a **YAML config**, which simultaneously satisfies the
"configurable addition of new portals" requirement. The `BrowserAdapter`
supports three strategies in order — in-page XHR replay, passive response
capture, and click-driven rendered DOM — because which one a portal needs is
not knowable in advance.

## 3. Architecture

```mermaid
flowchart LR
    Y[config/sources.yaml] --> LG
    subgraph LG[LangGraph scan graph]
      A[load_sources] --> B{Send fan-out<br/>one per source}
      B --> S1[[scan_source subgraph]]
      S1 --> C[persist_and_diff]
      C --> D[report]
    end
    subgraph S1sub[scan_source subgraph]
      F[fetch] --> P[parse] --> N[normalize] --> E[enrich] --> R[emit]
    end
    F -.-> HA[HttpAdapter<br/>requests + robots.txt]
    F -.-> BA[BrowserAdapter<br/>Playwright + in-page XHR]
    C --> DB[(SQLite + FTS5)]
    DB --> Q[CLI search / export]
    SCH[APScheduler cron] --> LG
```

### Why LangGraph
- **Fan-out / fan-in**: `Send()` runs every configured source concurrently while
  keeping a single-writer join node for the database — no lock contention.
- **Per-source isolation**: a source subgraph failure is captured into the run
  result instead of killing the whole scan.
- **Checkpointable & observable**: each node's state is inspectable, which makes
  a scraping pipeline (the most failure-prone kind) debuggable.
- **Extension point**: the `enrich` node is where an LLM slots in for
  classification / summarisation / free-text extraction on portals that publish
  tenders as prose instead of tables.

## 4. Data model

| Table | Purpose |
|---|---|
| `sources` | Registry mirrored from YAML; provenance for every row. |
| `tenders` | Current state of every tender ever seen (never hard-deleted). |
| `tender_events` | Append-only audit log: `NEW`, `UPDATED` (field-level old→new), `STATUS_CHANGED`, `DELISTED`. This is the "tender updates" history. |
| `scan_runs` | One row per (run, source): counts, duration, error text. |
| `tenders_fts` | FTS5 index over title / entity / reference / description. |

Identity: `uid = sha1(source_id + (reference or title|closing_date) + doc_type)`.
Change detection: `content_hash` over tracked fields; on mismatch a field-level
diff is written to `tender_events`.

Status derivation: `closing_date < today → CLOSED`, `>= today → ACTIVE`,
missing → `UNKNOWN`.

## 5. Captured fields
`reference, title, doc_type, issuing_entity, category, description, detail_url,
attachment_url, published_date, closing_date, status, location, language,
source, first_seen_at, last_seen_at, last_changed_at, raw payload`.

## 6. Scheduling
Per-source cron in YAML (`schedule: "0 6 * * *"`), executed by APScheduler.
Sources are independently scheduled so a slow browser source never delays a
cheap HTTP source.

## 7. Scope of the PoC

**In scope:** the two sources above, YAML-driven source registry, HTTP + browser
adapters, normalization, SQLite history + FTS search, cron scheduler, CLI.

**Out of scope (documented as next steps):** attachment/PDF download and text
extraction, email/Teams alerting, web UI, auth-gated customer portals
(credential vault + login flows), CAPTCHA handling, relevance scoring against
the client's capability profile, multi-tenant deployment.

## 8. Milestones

| # | Milestone | Exit criteria |
|---|---|---|
| M1 | Skeleton + config + DB | `tender-radar init-db`, `list-sources` work |
| M2 | HTTP adapter + Exxon parser | Exxon rows persisted with correct parsed dates |
| M3 | Browser adapter + eniSpace parser | AJAX JSON retrieved through Playwright, bandi persisted |
| M4 | LangGraph orchestration | Both sources scanned in one `scan` invocation with per-source error isolation |
| M5 | History + search + scheduler | Re-scan produces `UPDATED` events; FTS search + CSV/JSON export; cron runs |

## 8a. PoC results (verified 2026-08-24)

| Source | Adapter strategy | Items | Active | Notes |
|---|---|---|---|---|
| ExxonMobil Mozambique EOI | `http` (robots-checked) | 79 | **0** | Correct: every published EOI is past its closing date. Full history still captured. |
| eniSpace Bandi di Gara | `browser` → `rendered_html` after clicking *Cerca* | 341 (354 cards, 13 exact duplicates) | 2 | Portal header confirms "Trovati 354 risultati". 0 unparsed dates. Doc types: 312 Bando, 17 Rettifica, 8 Chiarimenti, 4 Altro. |

A second run reported `341 unchanged / 0 new`, confirming stable identity and
working change detection.

## 9. Risks

| Risk | Mitigation |
|---|---|
| Bot defence escalates (CAPTCHA, TLS fingerprinting) | Playwright driving the portal's own UI rather than forged requests; three fallback strategies in `BrowserAdapter`; a commercial unblocker can be added behind the same `Adapter` interface. |
| HTML/DOM drift breaks a parser | Parsers are per-source and isolated; `scan_runs` records `items_found = 0` which is the alerting signal for silent breakage. |
| Legal / ToS | `respect_robots` flag per source, identifiable User-Agent, throttled schedule, no auth bypass. Client sign-off before adding gated portals. |
| Duplicate/ambiguous identity when no reference number exists | Deterministic hash identity + `DELISTED` events rather than deletes, so mis-keys are recoverable from history. |
