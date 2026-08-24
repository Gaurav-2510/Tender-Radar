"""SQLite store: current tender state, append-only update history, FTS5 search."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from .config import SourceConfig
from .models import EventType, Tender, TRACKED_FIELDS, utcnow_iso

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS sources (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    url         TEXT NOT NULL,
    adapter     TEXT,
    parser      TEXT,
    org_type    TEXT,
    sector      TEXT,
    country     TEXT,
    language    TEXT,
    schedule    TEXT,
    enabled     INTEGER DEFAULT 1,
    tags        TEXT,
    created_at  TEXT DEFAULT (datetime('now')),
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS tenders (
    uid             TEXT PRIMARY KEY,
    source_id       TEXT NOT NULL,
    source_name     TEXT,
    reference       TEXT,
    title           TEXT NOT NULL,
    title_en        TEXT,
    doc_type        TEXT,
    issuing_entity  TEXT,
    category        TEXT,
    description     TEXT,
    detail_url      TEXT,
    attachment_url  TEXT,
    published_date  TEXT,
    closing_date    TEXT,
    status          TEXT,
    location        TEXT,
    language        TEXT,
    content_hash    TEXT,
    raw_json        TEXT,
    first_seen_at   TEXT,
    last_seen_at    TEXT,
    last_changed_at TEXT,
    seen_count      INTEGER DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_tenders_source  ON tenders(source_id);
CREATE INDEX IF NOT EXISTS idx_tenders_status  ON tenders(status);
CREATE INDEX IF NOT EXISTS idx_tenders_closing ON tenders(closing_date);

CREATE TABLE IF NOT EXISTS tender_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uid         TEXT NOT NULL,
    source_id   TEXT,
    run_id      TEXT,
    event_type  TEXT NOT NULL,
    field       TEXT,
    old_value   TEXT,
    new_value   TEXT,
    detected_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_uid  ON tender_events(uid);
CREATE INDEX IF NOT EXISTS idx_events_time ON tender_events(detected_at);

CREATE TABLE IF NOT EXISTS scan_runs (
    run_id          TEXT NOT NULL,
    source_id       TEXT NOT NULL,
    started_at      TEXT,
    finished_at     TEXT,
    status          TEXT,
    items_found     INTEGER DEFAULT 0,
    new_count       INTEGER DEFAULT 0,
    updated_count   INTEGER DEFAULT 0,
    unchanged_count INTEGER DEFAULT 0,
    active_count    INTEGER DEFAULT 0,
    error           TEXT,
    PRIMARY KEY (run_id, source_id)
);

CREATE VIRTUAL TABLE IF NOT EXISTS tenders_fts USING fts5(
    uid UNINDEXED,
    title,
    issuing_entity,
    reference,
    description,
    source_name,
    tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS tender_documents (
    doc_id       TEXT PRIMARY KEY,
    uid          TEXT NOT NULL,
    source_id    TEXT,
    url          TEXT,
    filename     TEXT,
    member_path  TEXT,
    content_type TEXT,
    byte_size    INTEGER,
    sha256       TEXT,
    page_count   INTEGER,
    char_count   INTEGER,
    ocr_pages    INTEGER DEFAULT 0,
    extraction   TEXT,
    body         TEXT,
    cache_path   TEXT,
    error        TEXT,
    fetched_at   TEXT
);

CREATE INDEX IF NOT EXISTS idx_documents_uid ON tender_documents(uid);

CREATE TABLE IF NOT EXISTS tender_summaries (
    uid              TEXT PRIMARY KEY,
    summary_md       TEXT,
    summary_en       TEXT,
    key_details_json TEXT,
    word_count       INTEGER,
    method           TEXT,
    doc_count        INTEGER,
    ocr_pages        INTEGER DEFAULT 0,
    created_at       TEXT
);

CREATE TABLE IF NOT EXISTS translations (
    cache_key   TEXT PRIMARY KEY,
    source_lang TEXT,
    target_lang TEXT,
    backend     TEXT,
    source_text TEXT,
    target_text TEXT,
    created_at  TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
    doc_id UNINDEXED,
    uid UNINDEXED,
    filename,
    body,
    tokenize='unicode61'
);
"""

_INSERT_TENDER = """
INSERT INTO tenders (
    uid, source_id, source_name, reference, title, doc_type, issuing_entity, category,
    description, detail_url, attachment_url, published_date, closing_date,
    status, location, language, content_hash, raw_json,
    first_seen_at, last_seen_at, last_changed_at, seen_count
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)
"""

_UPDATE_TENDER = """
UPDATE tenders SET
    source_name=?, reference=?, title=?, doc_type=?, issuing_entity=?, category=?,
    description=?, detail_url=?, attachment_url=?, published_date=?,
    closing_date=?, status=?, location=?, language=?, content_hash=?,
    raw_json=?, last_seen_at=?, last_changed_at=?, seen_count=seen_count+1
WHERE uid=?
"""


#: Columns added after the initial schema; CREATE TABLE IF NOT EXISTS will not
#: add them to databases that already exist.
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "tenders": {"title_en": "TEXT"},
    "tender_summaries": {"summary_en": "TEXT"},
}


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in _ADDED_COLUMNS.items():
        present = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, declaration in columns.items():
            if name not in present:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")


def connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


@contextmanager
def session(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def register_sources(conn: sqlite3.Connection, sources: Iterable[SourceConfig]) -> None:
    now = utcnow_iso()
    for src in sources:
        conn.execute(
            """
            INSERT INTO sources (id, name, url, adapter, parser, org_type, sector,
                                 country, language, schedule, enabled, tags, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                name=excluded.name, url=excluded.url, adapter=excluded.adapter,
                parser=excluded.parser, org_type=excluded.org_type,
                sector=excluded.sector, country=excluded.country,
                language=excluded.language, schedule=excluded.schedule,
                enabled=excluded.enabled, tags=excluded.tags,
                updated_at=excluded.updated_at
            """,
            (
                src.id, src.name, src.url, src.adapter, src.parser, src.org_type,
                src.sector, src.country, src.language, src.schedule,
                int(src.enabled), json.dumps(src.tags), now,
            ),
        )


def _sync_fts(conn: sqlite3.Connection, tender: Tender) -> None:
    conn.execute("DELETE FROM tenders_fts WHERE uid = ?", (tender.uid,))
    conn.execute(
        "INSERT INTO tenders_fts (uid, title, issuing_entity, reference, description, source_name)"
        " VALUES (?,?,?,?,?,?)",
        (
            tender.uid, tender.title, tender.issuing_entity or "",
            tender.reference or "", tender.description or "", tender.source_name or "",
        ),
    )


def _log_event(
    conn: sqlite3.Connection,
    *,
    uid: str,
    source_id: str,
    run_id: str,
    event_type: EventType,
    field: str | None = None,
    old: Any = None,
    new: Any = None,
) -> None:
    conn.execute(
        "INSERT INTO tender_events (uid, source_id, run_id, event_type, field, old_value, new_value, detected_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (
            uid, source_id, run_id, event_type.value, field,
            None if old is None else str(old),
            None if new is None else str(new),
            utcnow_iso(),
        ),
    )


def upsert_tender(conn: sqlite3.Connection, tender: Tender, run_id: str) -> str:
    """Insert or diff-update a tender. Returns ``new`` | ``updated`` | ``unchanged``."""
    now = utcnow_iso()
    row = conn.execute("SELECT * FROM tenders WHERE uid = ?", (tender.uid,)).fetchone()
    raw_json = json.dumps(tender.raw, ensure_ascii=False, default=str)

    if row is None:
        conn.execute(
            _INSERT_TENDER,
            (
                tender.uid, tender.source_id, tender.source_name, tender.reference,
                tender.title, tender.doc_type, tender.issuing_entity, tender.category,
                tender.description, tender.detail_url, tender.attachment_url,
                tender.published_date, tender.closing_date, tender.status.value,
                tender.location, tender.language, tender.content_hash, raw_json, now, now, now,
            ),
        )
        _sync_fts(conn, tender)
        _log_event(conn, uid=tender.uid, source_id=tender.source_id, run_id=run_id,
                   event_type=EventType.NEW, new=tender.title)
        return "new"

    if row["content_hash"] == tender.content_hash:
        conn.execute(
            "UPDATE tenders SET last_seen_at=?, seen_count=seen_count+1 WHERE uid=?",
            (now, tender.uid),
        )
        return "unchanged"

    new_values = tender.model_dump()
    new_values["status"] = tender.status.value
    for field in TRACKED_FIELDS:
        old_value = row[field]
        new_value = new_values.get(field)
        if (old_value or None) == (new_value or None):
            continue
        event = EventType.STATUS_CHANGED if field == "status" else EventType.UPDATED
        _log_event(conn, uid=tender.uid, source_id=tender.source_id, run_id=run_id,
                   event_type=event, field=field, old=old_value, new=new_value)

    conn.execute(
        _UPDATE_TENDER,
        (
            tender.source_name, tender.reference, tender.title, tender.doc_type,
            tender.issuing_entity, tender.category, tender.description,
            tender.detail_url, tender.attachment_url, tender.published_date,
            tender.closing_date, tender.status.value, tender.location,
            tender.language, tender.content_hash, raw_json, now, now, tender.uid,
        ),
    )
    _sync_fts(conn, tender)
    return "updated"


def mark_missing(conn: sqlite3.Connection, source_id: str, seen_uids: set[str], run_id: str) -> int:
    """Record tenders that vanished from a source listing since the last scan."""
    rows = conn.execute(
        "SELECT uid, title FROM tenders WHERE source_id = ?",
        (source_id,),
    ).fetchall()
    delisted = 0
    for row in rows:
        if row["uid"] in seen_uids:
            continue
        already = conn.execute(
            "SELECT 1 FROM tender_events WHERE uid = ? AND event_type = ? LIMIT 1",
            (row["uid"], EventType.DELISTED.value),
        ).fetchone()
        if already:
            continue
        _log_event(conn, uid=row["uid"], source_id=source_id, run_id=run_id,
                   event_type=EventType.DELISTED, old=row["title"])
        delisted += 1
    return delisted


def record_run(conn: sqlite3.Connection, run_id: str, source_id: str, **fields: Any) -> None:
    columns = ["started_at", "finished_at", "status", "items_found", "new_count",               "updated_count", "unchanged_count", "active_count", "error"]
    values = [fields.get(c) for c in columns]
    conn.execute(
        f"INSERT OR REPLACE INTO scan_runs (run_id, source_id, {', '.join(columns)})"
        f" VALUES ({', '.join('?' * (len(columns) + 2))})",
        [run_id, source_id, *values],
    )


def fetch_events(conn: sqlite3.Connection, uid: str | None = None, limit: int = 50) -> list[sqlite3.Row]:
    if uid:
        sql = ("SELECT e.*, t.title FROM tender_events e LEFT JOIN tenders t ON t.uid = e.uid"
               " WHERE e.uid = ? ORDER BY e.id DESC LIMIT ?")
        return conn.execute(sql, (uid, limit)).fetchall()
    sql = ("SELECT e.*, t.title FROM tender_events e LEFT JOIN tenders t ON t.uid = e.uid"
           " ORDER BY e.id DESC LIMIT ?")
    return conn.execute(sql, (limit,)).fetchall()


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    total = conn.execute("SELECT COUNT(*) AS c FROM tenders").fetchone()["c"]
    by_status = {
        r["status"]: r["c"]
        for r in conn.execute("SELECT status, COUNT(*) AS c FROM tenders GROUP BY status")
    }
    by_source = {
        r["source_id"]: r["c"]
        for r in conn.execute("SELECT source_id, COUNT(*) AS c FROM tenders GROUP BY source_id")
    }
    events = conn.execute("SELECT COUNT(*) AS c FROM tender_events").fetchone()["c"]
    documents = conn.execute("SELECT COUNT(*) AS c FROM tender_documents").fetchone()["c"]
    summaries = conn.execute("SELECT COUNT(*) AS c FROM tender_summaries").fetchone()["c"]
    return {
        "total": total, "by_status": by_status, "by_source": by_source,
        "events": events, "documents": documents, "summaries": summaries,
    }


# --------------------------------------------------------------------------- #
# Tender documents and summaries
# --------------------------------------------------------------------------- #

_INSERT_DOCUMENT = """
INSERT INTO tender_documents (
    doc_id, uid, source_id, url, filename, member_path, content_type, byte_size,
    sha256, page_count, char_count, ocr_pages, extraction, body, cache_path,
    error, fetched_at
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(doc_id) DO UPDATE SET
    content_type=excluded.content_type, byte_size=excluded.byte_size,
    sha256=excluded.sha256, page_count=excluded.page_count,
    char_count=excluded.char_count, ocr_pages=excluded.ocr_pages,
    extraction=excluded.extraction, body=excluded.body,
    cache_path=excluded.cache_path, error=excluded.error,
    fetched_at=excluded.fetched_at
"""


def upsert_document(conn: sqlite3.Connection, document: dict[str, Any]) -> None:
    conn.execute(
        _INSERT_DOCUMENT,
        (
            document["doc_id"], document["uid"], document.get("source_id"),
            document.get("url"), document.get("filename"), document.get("member_path"),
            document.get("content_type"), document.get("byte_size"), document.get("sha256"),
            document.get("page_count"), document.get("char_count"),
            document.get("ocr_pages", 0), document.get("extraction"),
            document.get("body"), document.get("cache_path"), document.get("error"),
            document.get("fetched_at") or utcnow_iso(),
        ),
    )
    conn.execute("DELETE FROM documents_fts WHERE doc_id = ?", (document["doc_id"],))
    if document.get("body"):
        conn.execute(
            "INSERT INTO documents_fts (doc_id, uid, filename, body) VALUES (?,?,?,?)",
            (document["doc_id"], document["uid"], document.get("filename") or "",
             document["body"]),
        )


def save_summary(conn: sqlite3.Connection, uid: str, summary: dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO tender_summaries (uid, summary_md, key_details_json, word_count,"
        " method, doc_count, ocr_pages, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)"
        " ON CONFLICT(uid) DO UPDATE SET summary_md=excluded.summary_md,"
        " key_details_json=excluded.key_details_json, word_count=excluded.word_count,"
        " method=excluded.method, doc_count=excluded.doc_count,"
        " ocr_pages=excluded.ocr_pages, created_at=excluded.created_at",
        (
            uid, summary.get("summary_md"),
            json.dumps(summary.get("key_details", {}), ensure_ascii=False),
            summary.get("word_count"), summary.get("method"),
            summary.get("doc_count"), summary.get("ocr_pages", 0), utcnow_iso(),
        ),
    )


def fetch_documents(conn: sqlite3.Connection, uid: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT doc_id, filename, member_path, url, content_type, byte_size, page_count,"
        " char_count, ocr_pages, extraction, error, fetched_at"
        " FROM tender_documents WHERE uid = ? ORDER BY filename",
        (uid,),
    ).fetchall()


def fetch_summary(conn: sqlite3.Connection, uid: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM tender_summaries WHERE uid = ?", (uid,)).fetchone()


def document_text(conn: sqlite3.Connection, uid: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        "SELECT COALESCE(member_path, filename) name, body FROM tender_documents"
        " WHERE uid = ? AND body IS NOT NULL AND body != '' ORDER BY filename",
        (uid,),
    ).fetchall()
    return [(row["name"], row["body"]) for row in rows]


def tenders_needing_documents(
    conn: sqlite3.Connection,
    *,
    status: str | None = None,
    source_id: str | None = None,
    uid: str | None = None,
    force: bool = False,
    limit: int = 20,
) -> list[sqlite3.Row]:
    sql = [
        "SELECT t.uid, t.source_id, t.title, t.reference, t.doc_type, t.closing_date,",
        " t.issuing_entity, COALESCE(t.attachment_url, t.detail_url) doc_url",
        " FROM tenders t WHERE COALESCE(t.attachment_url, t.detail_url) IS NOT NULL",
    ]
    params: list[Any] = []
    if uid:
        sql.append(" AND t.uid LIKE ?")
        params.append(f"{uid}%")
    elif not force:
        sql.append(" AND NOT EXISTS (SELECT 1 FROM tender_summaries s WHERE s.uid = t.uid)")
    if status:
        sql.append(" AND t.status = ?")
        params.append(status.upper())
    if source_id:
        sql.append(" AND t.source_id = ?")
        params.append(source_id)
    sql.append(" ORDER BY (t.closing_date IS NULL), t.closing_date DESC LIMIT ?")
    params.append(limit)
    return conn.execute("".join(sql), params).fetchall()


def search_documents(
    conn: sqlite3.Connection, query: str, limit: int = 25
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT d.uid, d.filename, d.member_path, t.title, t.source_id, t.closing_date,"
        " t.status, snippet(documents_fts, 3, '[', ']', ' … ', 20) AS snippet"
        " FROM documents_fts JOIN tender_documents d ON d.doc_id = documents_fts.doc_id"
        " LEFT JOIN tenders t ON t.uid = d.uid"
        " WHERE documents_fts MATCH ? ORDER BY rank LIMIT ?",
        (query, limit),
    ).fetchall()
    return [dict(row) for row in rows]


# --------------------------------------------------------------------------- #
# Translation
# --------------------------------------------------------------------------- #

def cached_translation(
    conn: sqlite3.Connection, cache_key: str
) -> str | None:
    row = conn.execute(
        "SELECT target_text FROM translations WHERE cache_key = ?", (cache_key,)
    ).fetchone()
    return row["target_text"] if row else None


def store_translation(
    conn: sqlite3.Connection,
    cache_key: str,
    source_text: str,
    target_text: str,
    *,
    source_lang: str,
    target_lang: str,
    backend: str,
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO translations (cache_key, source_lang, target_lang,"
        " backend, source_text, target_text, created_at) VALUES (?,?,?,?,?,?,?)",
        (cache_key, source_lang, target_lang, backend, source_text, target_text,
         utcnow_iso()),
    )


def set_title_translation(conn: sqlite3.Connection, uid: str, title_en: str) -> None:
    conn.execute("UPDATE tenders SET title_en = ? WHERE uid = ?", (title_en, uid))


def set_summary_translation(conn: sqlite3.Connection, uid: str, summary_en: str) -> None:
    conn.execute("UPDATE tender_summaries SET summary_en = ? WHERE uid = ?",
                 (summary_en, uid))


def rows_needing_translation(
    conn: sqlite3.Connection,
    *,
    source_lang: str,
    source_id: str | None = None,
    force: bool = False,
    limit: int = 200,
) -> list[sqlite3.Row]:
    sql = [
        "SELECT t.uid, t.title, t.language, t.doc_type, s.summary_md",
        " FROM tenders t LEFT JOIN tender_summaries s ON s.uid = t.uid",
        " WHERE t.language = ?",
    ]
    params: list[Any] = [source_lang]
    if not force:
        sql.append(" AND (t.title_en IS NULL"
                   "      OR (s.summary_md IS NOT NULL AND s.summary_en IS NULL))")
    if source_id:
        sql.append(" AND t.source_id = ?")
        params.append(source_id)
    sql.append(" ORDER BY (t.closing_date IS NULL), t.closing_date DESC LIMIT ?")
    params.append(limit)
    return conn.execute("".join(sql), params).fetchall()
