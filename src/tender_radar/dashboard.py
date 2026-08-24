"""Streamlit dashboard over the tender history database.

Launch with ``tender-radar dashboard`` (or ``streamlit run dashboard.py``).
Read-only apart from the explicit "Run scan now" button.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from tender_radar import db
from tender_radar.config import load_config
from tender_radar.documents import KEY_DETAIL_LABELS
from tender_radar.search import search_tenders

CONFIG_PATH = os.environ.get("TENDER_RADAR_CONFIG", "config/sources.yaml")
ANY = "— any —"

st.set_page_config(page_title="Tender Radar", page_icon="📡", layout="wide")


# --------------------------------------------------------------------------- #
# Data access
# --------------------------------------------------------------------------- #

@st.cache_resource
def get_config():
    return load_config(CONFIG_PATH)


def _db_path() -> str:
    return get_config().app.database_path


def _stamp() -> float:
    """Cache key that changes whenever the database is written."""
    path = Path(_db_path())
    return path.stat().st_mtime if path.exists() else 0.0


def _query(sql: str, params: tuple[Any, ...] = ()) -> pd.DataFrame:
    with sqlite3.connect(f"file:{_db_path()}?mode=ro", uri=True) as conn:
        return pd.read_sql_query(sql, conn, params=params)


@st.cache_data(show_spinner=False)
def load_tenders(_stamp: float, **filters: Any) -> pd.DataFrame:
    with db.session(_db_path()) as conn:
        rows = search_tenders(conn, **filters)
    return pd.DataFrame(rows)


@st.cache_data(show_spinner=False)
def load_events(_stamp: float, limit: int = 500) -> pd.DataFrame:
    return _query(
        "SELECT e.detected_at, e.event_type, e.source_id, t.title, e.field,"
        "       e.old_value, e.new_value, e.uid, e.run_id"
        " FROM tender_events e LEFT JOIN tenders t ON t.uid = e.uid"
        " ORDER BY e.id DESC LIMIT ?",
        (limit,),
    )


@st.cache_data(show_spinner=False)
def load_runs(_stamp: float, limit: int = 100) -> pd.DataFrame:
    return _query(
        "SELECT run_id, source_id, started_at, finished_at, status, items_found,"
        "       new_count, updated_count, unchanged_count, active_count, error"
        " FROM scan_runs ORDER BY started_at DESC LIMIT ?",
        (limit,),
    )


@st.cache_data(show_spinner=False)
def load_summaries(_stamp: float, limit: int = 200) -> pd.DataFrame:
    return _query(
        "SELECT s.uid, t.title, t.source_id, t.status, t.closing_date, t.issuing_entity,"
        "       t.reference, t.doc_type, t.attachment_url, t.detail_url, t.language,"
        "       t.title_en, s.summary_md, s.summary_en, s.key_details_json, s.word_count,"
        "       s.method, s.doc_count, s.ocr_pages, s.created_at"
        " FROM tender_summaries s LEFT JOIN tenders t ON t.uid = s.uid"
        " ORDER BY s.created_at DESC LIMIT ?",
        (limit,),
    )


@st.cache_data(show_spinner=False)
def load_tender_documents(_stamp: float, uid: str) -> pd.DataFrame:
    return _query(
        "SELECT filename, member_path, page_count, char_count, ocr_pages, extraction,"
        "       byte_size, error FROM tender_documents WHERE uid = ? ORDER BY filename",
        (uid,),
    )


@st.cache_data(show_spinner=False)
def load_facets(_stamp: float) -> dict[str, list[str]]:
    def column(sql: str) -> list[str]:
        frame = _query(sql)
        return [v for v in frame.iloc[:, 0].dropna().tolist() if v != ""]

    return {
        "source": column("SELECT DISTINCT source_id FROM tenders ORDER BY 1"),
        "status": column("SELECT DISTINCT status FROM tenders ORDER BY 1"),
        "category": column("SELECT DISTINCT category FROM tenders ORDER BY 1"),
        "doc_type": column("SELECT DISTINCT doc_type FROM tenders ORDER BY 1"),
        "org_type": column("SELECT DISTINCT org_type FROM sources ORDER BY 1"),
    }


# --------------------------------------------------------------------------- #
# Sidebar
# --------------------------------------------------------------------------- #

def sidebar(facets: dict[str, list[str]]) -> dict[str, Any]:
    st.sidebar.title("📡 Tender Radar")

    if not Path(_db_path()).exists():
        st.sidebar.error("No database yet. Run a scan first.")
        st.stop()

    query = st.sidebar.text_input(
        "Full-text search",
        placeholder="drilling OR logistics",
        help="SQLite FTS5 syntax: AND, OR, NOT, \"exact phrase\", prefix*",
    )

    def pick(label: str, key: str) -> str | None:
        options = [ANY, *facets[key]]
        chosen = st.sidebar.selectbox(label, options, key=f"f_{key}")
        return None if chosen == ANY else chosen

    status = pick("Status", "status")
    source_id = pick("Source", "source")
    org_type = pick("Portal type", "org_type")
    category = pick("Category", "category")
    doc_type = pick("Document type", "doc_type")

    st.sidebar.divider()
    use_dates = st.sidebar.checkbox("Filter by closing date")
    closing_after = closing_before = None
    if use_dates:
        today = date.today()
        span = st.sidebar.date_input(
            "Closing between",
            value=(today, today + timedelta(days=90)),
            format="YYYY-MM-DD",
        )
        if isinstance(span, tuple) and len(span) == 2:
            closing_after, closing_before = span[0].isoformat(), span[1].isoformat()

    limit = st.sidebar.slider("Max rows", 50, 2000, 500, step=50)

    st.sidebar.divider()
    st.session_state["show_english"] = st.sidebar.toggle(
        "🇬🇧 Show English", value=st.session_state.get("show_english", True),
        help="Swap Italian titles and summaries for their English translation "
             "where one has been generated (tender-radar translate).",
    )

    st.sidebar.divider()
    if st.sidebar.button("🔄 Run scan now", use_container_width=True):
        run_scan_ui()

    return {
        "query": query or None,
        "status": status,
        "source_id": source_id,
        "org_type": org_type,
        "category": category,
        "doc_type": doc_type,
        "closing_after": closing_after,
        "closing_before": closing_before,
        "limit": limit,
    }


def run_scan_ui() -> None:
    from tender_radar.pipeline import run_scan

    with st.spinner("Scanning configured portals… (the browser source takes ~30s)"):
        try:
            summary = run_scan(get_config())
        except Exception as exc:  # noqa: BLE001 - surface failures in the UI
            st.sidebar.error(f"Scan failed: {exc}")
            return
    st.cache_data.clear()
    failed = summary.get("sources_failed", 0)
    message = (f"Scan {summary.get('run_id')}: {summary.get('tenders_found')} items, "
               f"{summary.get('active_found')} active")
    (st.sidebar.warning if failed else st.sidebar.success)(
        message + (f" — {failed} source(s) failed" if failed else "")
    )


# --------------------------------------------------------------------------- #
# Views
# --------------------------------------------------------------------------- #

def kpis(stamp: float) -> None:
    totals = _query(
        "SELECT COUNT(*) total,"
        " SUM(status='ACTIVE') active,"
        " SUM(status='CLOSED') closed,"
        " SUM(closing_date IS NULL) undated,"
        " COUNT(DISTINCT source_id) sources FROM tenders"
    ).iloc[0]
    soon = _query(
        "SELECT COUNT(*) c FROM tenders WHERE status='ACTIVE' AND closing_date <= ?",
        ((date.today() + timedelta(days=14)).isoformat(),),
    ).iloc[0]["c"]
    last_run = _query("SELECT MAX(finished_at) f FROM scan_runs").iloc[0]["f"]

    columns = st.columns(6)
    columns[0].metric("Tenders tracked", int(totals["total"] or 0))
    columns[1].metric("Active", int(totals["active"] or 0))
    columns[2].metric("Closing ≤14 days", int(soon or 0))
    columns[3].metric("Closed", int(totals["closed"] or 0))
    columns[4].metric("Portals", int(totals["sources"] or 0))
    columns[5].metric("Last scan", (last_run or "—")[:16].replace("T", " "))


def tenders_tab(stamp: float, frame: pd.DataFrame) -> None:
    if frame.empty:
        st.info("No tenders match these filters.")
        return

    display = frame.copy()
    display["link"] = display["attachment_url"].fillna(display["detail_url"])
    if _english() and "title_en" in display:
        display["title"] = display["title_en"].fillna(display["title"])
    columns = ["status", "title", "issuing_entity", "doc_type", "reference",
               "published_date", "closing_date", "category", "source_id", "link"]

    st.caption("Select a row to see the document summary and extracted details.")
    event = st.dataframe(
        display[columns],
        use_container_width=True,
        hide_index=True,
        on_select="rerun",
        selection_mode="single-row",
        key="tender_table",
        column_config={
            "status": st.column_config.TextColumn("Status", width="small"),
            "title": st.column_config.TextColumn("Title", width="large"),
            "issuing_entity": "Issuing entity",
            "doc_type": st.column_config.TextColumn("Doc", width="small"),
            "reference": "Reference",
            "published_date": st.column_config.TextColumn("Published", width="small"),
            "closing_date": st.column_config.TextColumn("Closing", width="small"),
            "category": "Category",
            "source_id": "Source",
            "link": st.column_config.LinkColumn("Docs", display_text="open"),
        },
    )
    st.download_button(
        "⬇ Download CSV",
        frame.to_csv(index=False).encode("utf-8-sig"),
        file_name=f"tenders_{datetime.now():%Y%m%d_%H%M}.csv",
        mime="text/csv",
    )

    rows = event.selection.rows if event and event.selection else []
    if not rows:
        return
    st.divider()
    render_tender_detail(stamp, frame.iloc[rows[0]])


def _cell(row: pd.Series, key: str) -> Any | None:
    """Missing values arrive as pandas NaN, which is truthy - normalise to None."""
    value = row.get(key)
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    return value


def _english() -> bool:
    return bool(st.session_state.get("show_english", True))


def _display_title(row: pd.Series) -> str:
    if _english():
        return str(_cell(row, "title_en") or row["title"])
    return str(row["title"])


def render_tender_detail(stamp: float, tender: pd.Series) -> None:
    """Full detail view for one selected tender."""
    st.subheader(_display_title(tender))
    if _english() and _cell(tender, "title_en"):
        st.caption(f"Original ({_cell(tender, 'language') or 'it'}): {tender['title']}")
    meta = " · ".join(str(v) for v in [
        _cell(tender, "issuing_entity"), _cell(tender, "reference"), _cell(tender, "doc_type"),
        f"closes {_cell(tender, 'closing_date')}" if _cell(tender, "closing_date") else None,
        _cell(tender, "status"),
    ] if v)
    st.caption(meta)

    link = _cell(tender, "attachment_url") or _cell(tender, "detail_url")
    if link:
        # Markdown link syntax breaks on the spaces these portals put in paths.
        st.link_button("📎 Open tender documents", str(link))

    with db.session(_db_path()) as conn:
        stored = db.fetch_summary(conn, tender["uid"])
    documents = load_tender_documents(stamp, tender["uid"])

    if stored is None:
        st.info("No document summary yet for this tender.")
        if link and st.button("📄 Fetch, OCR & summarise now", key=f"go_{tender['uid']}"):
            run_documents_ui(uid=tender["uid"])
        return

    summary_tab, details_tab, files_tab = st.tabs(
        ["Summary", "Key details", f"Files ({len(documents)})"]
    )
    with summary_tab:
        body = stored["summary_md"]
        if _english() and stored["summary_en"]:
            body = stored["summary_en"]
        elif _english() and (tender.get("language") or "") == "it":
            st.info("No English summary stored yet — run `tender-radar translate`.")
        st.markdown(body or "_empty_")
        st.caption(
            f"{stored['word_count']} words · method={stored['method']} · "
            f"{stored['doc_count']} file(s) · {stored['ocr_pages']} OCR page(s)"
        )
    with details_tab:
        found = json.loads(stored["key_details_json"] or "{}")
        rows = [
            {"Field": label, "Value": found.get(key, "— not stated —")}
            for key, label in KEY_DETAIL_LABELS.items()
        ]
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
        st.caption("Fields are extracted from the tender documents; blanks mean the "
                   "documents did not state them.")
    with files_tab:
        if documents.empty:
            st.info("No files recorded.")
        else:
            st.dataframe(documents, use_container_width=True, hide_index=True)

    if st.button("🔄 Re-process documents", key=f"redo_{tender['uid']}"):
        run_documents_ui(uid=tender["uid"])


def updates_tab(events: pd.DataFrame) -> None:
    if events.empty:
        st.info("No events recorded yet.")
        return

    kinds = st.multiselect(
        "Event types", sorted(events["event_type"].unique()),
        default=[k for k in ("NEW", "UPDATED", "STATUS_CHANGED", "DELISTED")
                 if k in set(events["event_type"])],
    )
    filtered = events[events["event_type"].isin(kinds)] if kinds else events

    counts = filtered["event_type"].value_counts()
    for column, (kind, count) in zip(st.columns(max(len(counts), 1)), counts.items()):
        column.metric(kind, int(count))

    st.dataframe(
        filtered[["detected_at", "event_type", "source_id", "title", "field",
                  "old_value", "new_value"]],
        use_container_width=True,
        hide_index=True,
        column_config={
            "detected_at": st.column_config.TextColumn("Detected", width="small"),
            "event_type": st.column_config.TextColumn("Event", width="small"),
            "source_id": "Source",
            "title": st.column_config.TextColumn("Tender", width="large"),
            "field": "Field",
            "old_value": "Was",
            "new_value": "Now",
        },
    )


def portals_tab(runs: pd.DataFrame) -> None:
    config = get_config()
    st.subheader("Configured portals")
    st.dataframe(
        pd.DataFrame([
            {
                "id": s.id, "name": s.name, "enabled": s.enabled,
                "adapter": s.adapter, "parser": s.parser, "org_type": s.org_type,
                "country": s.country, "schedule": s.schedule, "url": s.url,
            }
            for s in config.sources
        ]),
        use_container_width=True,
        hide_index=True,
        column_config={"url": st.column_config.LinkColumn("URL", display_text="open")},
    )

    st.subheader("Scan history")
    if runs.empty:
        st.info("No scans recorded yet.")
        return

    # A source returning zero items while reporting "ok" is the signature of a
    # parser broken by a site redesign, not of an empty portal.
    silent = runs[(runs["status"] == "ok") & (runs["items_found"] == 0)]
    if not silent.empty:
        st.warning(
            f"{len(silent)} run(s) succeeded but extracted 0 items — likely a broken "
            "parser after a site change: " + ", ".join(sorted(silent["source_id"].unique()))
        )
    if (runs["status"] != "ok").any():
        st.error(f"{int((runs['status'] != 'ok').sum())} failed run(s) recorded.")

    st.dataframe(runs, use_container_width=True, hide_index=True)


def documents_tab(stamp: float, frame: pd.DataFrame) -> None:
    st.caption(
        "Attachments are downloaded, expanded from archives, read via the PDF text "
        "layer, and OCR'd only where a page has no extractable text."
    )

    summaries = load_summaries(stamp)
    metrics = st.columns(3)
    metrics[0].metric("Tenders summarised", len(summaries))
    metrics[1].metric("OCR pages", int(summaries["ocr_pages"].sum()) if not summaries.empty else 0)
    metrics[2].metric("Files stored", int(summaries["doc_count"].sum()) if not summaries.empty else 0)

    with st.expander("🔍 Search inside document contents", expanded=False):
        query = st.text_input("Document full-text search", key="doc_query",
                              placeholder="cauzione OR bid bond")
        if query:
            with db.session(_db_path()) as conn:
                hits = db.search_documents(conn, query, limit=25)
            if hits:
                st.dataframe(
                    pd.DataFrame(hits)[["uid", "title", "member_path", "snippet"]],
                    use_container_width=True, hide_index=True,
                )
            else:
                st.info("No document matches.")

    st.divider()
    st.markdown("**Processed tenders** — select a row for its summary and details.")
    if summaries.empty:
        st.info("Nothing processed yet. Use the controls below, or run "
                "`tender-radar docs --status ACTIVE`.")
    else:
        listing = summaries[["title", "status", "closing_date", "doc_count",
                             "ocr_pages", "word_count", "method", "created_at"]]
        event = st.dataframe(
            listing, use_container_width=True, hide_index=True,
            on_select="rerun", selection_mode="single-row", key="doc_table",
        )
        rows = event.selection.rows if event and event.selection else []
        if rows:
            st.divider()
            render_tender_detail(stamp, summaries.iloc[rows[0]])

    st.divider()
    count = st.slider("Tenders to process", 1, 25, 5, key="doc_count")
    only_active = st.checkbox("Active tenders only", value=True, key="doc_active")
    if st.button("📄 Fetch & summarise documents", use_container_width=True):
        run_documents_ui(limit=count, only_active=only_active)


def run_documents_ui(limit: int = 5, only_active: bool = True, uid: str | None = None) -> None:
    from tender_radar.pipeline import run_document_scan

    with st.spinner("Downloading, OCR'ing and summarising… OCR is ~15s per scanned page."):
        try:
            summary = run_document_scan(
                get_config(),
                status=None if uid else ("ACTIVE" if only_active else None),
                uid=uid,
                limit=1 if uid else limit,
                force=bool(uid),
            )
        except Exception as exc:  # noqa: BLE001 - surface failures in the UI
            st.error(f"Document run failed: {exc}")
            return
    st.cache_data.clear()
    st.success(
        f"Processed {summary.get('tenders_processed', 0)} tender(s): "
        f"{summary.get('documents', 0)} file(s), {summary.get('ocr_pages', 0)} OCR page(s), "
        f"{summary.get('characters', 0):,} characters."
    )
    st.rerun()


def run_documents_ui(limit: int, only_active: bool) -> None:
    from tender_radar.pipeline import run_document_scan

    with st.spinner("Downloading, OCR'ing and summarising… OCR is ~15s per scanned page."):
        try:
            summary = run_document_scan(
                get_config(), status="ACTIVE" if only_active else None, limit=limit,
            )
        except Exception as exc:  # noqa: BLE001 - surface failures in the UI
            st.error(f"Document run failed: {exc}")
            return
    st.cache_data.clear()
    st.success(
        f"Processed {summary.get('tenders_processed', 0)} tender(s): "
        f"{summary.get('documents', 0)} file(s), {summary.get('ocr_pages', 0)} OCR page(s), "
        f"{summary.get('characters', 0):,} characters."
    )


def analytics_tab(frame: pd.DataFrame) -> None:
    if frame.empty:
        st.info("No data for the current filters.")
        return

    left, right = st.columns(2)
    with left:
        st.caption("Tenders by category")
        st.bar_chart(frame["category"].fillna("unclassified").value_counts())
        st.caption("Tenders by document type")
        st.bar_chart(frame["doc_type"].fillna("n/a").value_counts())
    with right:
        st.caption("Tenders by source")
        st.bar_chart(frame["source_id"].value_counts())
        st.caption("Top issuing entities")
        st.bar_chart(frame["issuing_entity"].fillna("unknown").value_counts().head(10))

    st.caption("Publications per month")
    published = pd.to_datetime(frame["published_date"], errors="coerce").dropna()
    if published.empty:
        st.info("No parsable publication dates in this selection.")
    else:
        st.bar_chart(published.dt.to_period("M").astype(str).value_counts().sort_index())


# --------------------------------------------------------------------------- #

def main() -> None:
    facets = load_facets(_stamp())
    filters = sidebar(facets)
    stamp = _stamp()

    st.title("Tender Radar")
    st.caption(f"Source registry: `{CONFIG_PATH}` · database: `{_db_path()}`")
    kpis(stamp)
    st.divider()

    try:
        frame = load_tenders(stamp, **filters)
    except sqlite3.OperationalError as exc:
        st.error(f"Invalid search syntax: {exc}")
        return

    tabs = st.tabs([
        f"📋 Tenders ({len(frame)})",
        "🔔 Updates",
        "� Documents",
        "🛰 Portals & health",
        "📊 Analytics",
    ])
    with tabs[0]:
        tenders_tab(stamp, frame)
    with tabs[1]:
        updates_tab(load_events(stamp))
    with tabs[2]:
        documents_tab(stamp, frame)
    with tabs[3]:
        portals_tab(load_runs(stamp))
    with tabs[4]:
        analytics_tab(frame)


main()
