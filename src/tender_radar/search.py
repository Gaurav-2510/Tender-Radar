"""Search / export over the historical tender database."""

from __future__ import annotations

import sqlite3
from typing import Any

_SELECT = """
SELECT t.uid, t.source_id, t.source_name, t.reference, t.title, t.title_en, t.doc_type,
       t.issuing_entity, t.category, t.description, t.detail_url, t.attachment_url,
       t.published_date, t.closing_date, t.status, t.location, t.language,
       t.first_seen_at, t.last_seen_at, t.last_changed_at, t.seen_count,
       s.org_type, s.sector, s.country
"""

_JOIN_SOURCES = " LEFT JOIN sources s ON s.id = t.source_id"


def search_tenders(
    conn: sqlite3.Connection,
    query: str | None = None,
    *,
    source_id: str | None = None,
    status: str | None = None,
    category: str | None = None,
    org_type: str | None = None,
    doc_type: str | None = None,
    closing_after: str | None = None,
    closing_before: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    params: list[Any] = []
    if query:
        sql = (f"{_SELECT} FROM tenders_fts JOIN tenders t ON t.uid = tenders_fts.uid"
               f"{_JOIN_SOURCES} WHERE tenders_fts MATCH ?")
        params.append(query)
        order = "ORDER BY rank"
    else:
        sql = f"{_SELECT} FROM tenders t{_JOIN_SOURCES} WHERE 1=1"
        order = "ORDER BY (t.closing_date IS NULL), t.closing_date DESC"

    if source_id:
        sql += " AND t.source_id = ?"
        params.append(source_id)
    if status:
        sql += " AND t.status = ?"
        params.append(status.upper())
    if category:
        sql += " AND t.category = ?"
        params.append(category)
    if org_type:
        sql += " AND s.org_type = ?"
        params.append(org_type)
    if doc_type:
        sql += " AND t.doc_type = ?"
        params.append(doc_type)
    if closing_after:
        sql += " AND t.closing_date >= ?"
        params.append(closing_after)
    if closing_before:
        sql += " AND t.closing_date <= ?"
        params.append(closing_before)

    sql += f" {order} LIMIT ?"
    params.append(limit)
    return [dict(row) for row in conn.execute(sql, params).fetchall()]
