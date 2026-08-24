"""Canonical data structures shared by adapters, parsers and the store."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from .dates import parse_date, to_iso

_WS_RE = re.compile(r"\s+")


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_text(value: object) -> str | None:
    if value is None:
        return None
    text = _WS_RE.sub(" ", str(value)).strip()
    return text or None


class TenderStatus(str, Enum):
    ACTIVE = "ACTIVE"
    CLOSED = "CLOSED"
    UNKNOWN = "UNKNOWN"


class EventType(str, Enum):
    NEW = "NEW"
    UPDATED = "UPDATED"
    STATUS_CHANGED = "STATUS_CHANGED"
    DELISTED = "DELISTED"


class RawRecord(BaseModel):
    """Whatever a parser managed to pull out, before normalization."""

    source_id: str
    fields: dict[str, Any] = Field(default_factory=dict)
    raw: dict[str, Any] = Field(default_factory=dict)


class Tender(BaseModel):
    uid: str
    source_id: str
    source_name: str | None = None
    reference: str | None = None
    title: str
    doc_type: str | None = None
    issuing_entity: str | None = None
    category: str | None = None
    description: str | None = None
    detail_url: str | None = None
    attachment_url: str | None = None
    published_date: str | None = None
    closing_date: str | None = None
    status: TenderStatus = TenderStatus.UNKNOWN
    location: str | None = None
    language: str = "en"
    content_hash: str = ""
    raw: dict[str, Any] = Field(default_factory=dict)
    scraped_at: str = Field(default_factory=utcnow_iso)


#: Fields whose change constitutes a "tender update" worth recording.
TRACKED_FIELDS = (
    "reference",
    "title",
    "doc_type",
    "issuing_entity",
    "category",
    "description",
    "detail_url",
    "attachment_url",
    "published_date",
    "closing_date",
    "status",
    "location",
)

_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("drilling_wells", ("drilling", "well", "rig", "perforazione", "pozzi")),
    ("subsea_marine", ("subsea", "offshore", "marine", "vessel", "navale", "sottomarin")),
    ("construction_epc", ("construction", "epc", "civil", "fabrication", "costruzion", "montaggi")),
    ("engineering", ("engineering", "design", "fee ", "ingegneria", "progettazione")),
    ("logistics", ("logistic", "transport", "freight", "warehouse", "logistica", "trasporto")),
    ("maintenance", ("maintenance", "inspection", "repair", "manutenzione", "ispezione")),
    ("it_digital", ("software", "digital", "it services", "cyber", "informatic", "digitale")),
    ("facilities_services", ("catering", "cleaning", "security", "accommodation", "mensa", "pulizi")),
    ("hr_training", ("training", "recruitment", "manpower", "formazione", "personale")),
    ("supply_materials", ("supply of", "procurement of", "materials", "equipment", "fornitura")),
)


def classify_category(*texts: str | None) -> str | None:
    blob = " ".join(t.lower() for t in texts if t)
    if not blob:
        return None
    for label, keywords in _CATEGORY_KEYWORDS:
        if any(k in blob for k in keywords):
            return label
    return None


def derive_status(closing: date | None, today: date | None = None) -> TenderStatus:
    if closing is None:
        return TenderStatus.UNKNOWN
    today = today or datetime.now(timezone.utc).date()
    return TenderStatus.ACTIVE if closing >= today else TenderStatus.CLOSED


def make_uid(
    source_id: str,
    reference: str | None,
    title: str,
    closing_date: str | None,
    doc_type: str | None = None,
) -> str:
    """Stable identity.

    Several monitored portals (ExxonMobil Mozambique among them) publish no
    reference number, so identity falls back to a hash of title + closing date.
    ``doc_type`` keeps a Bando distinct from its Rettifica/Chiarimenti, which
    eniSpace publishes under the same gara number.
    """
    key = reference.strip().lower() if reference else f"{title.strip().lower()}|{closing_date or ''}"
    if doc_type:
        key = f"{key}|{doc_type.strip().lower()}"
    return hashlib.sha1(f"{source_id}|{key}".encode("utf-8")).hexdigest()[:20]


def compute_content_hash(payload: dict[str, Any]) -> str:
    subset = {f: payload.get(f) for f in TRACKED_FIELDS}
    blob = json.dumps(subset, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def normalize_record(
    record: RawRecord,
    *,
    source_name: str | None = None,
    language: str = "en",
    today: date | None = None,
) -> Tender | None:
    """Turn a parser's loose dict into a typed, hashed :class:`Tender`."""
    fields = record.fields
    title = clean_text(fields.get("title"))
    if not title:
        return None

    closing = parse_date(fields.get("closing_date"))
    published = parse_date(fields.get("published_date"))
    description = clean_text(fields.get("description"))
    issuing = clean_text(fields.get("issuing_entity"))
    reference = clean_text(fields.get("reference"))

    payload: dict[str, Any] = {
        "reference": reference,
        "title": title,
        "doc_type": clean_text(fields.get("doc_type")),
        "issuing_entity": issuing,
        "category": clean_text(fields.get("category")) or classify_category(title, description),
        "description": description,
        "detail_url": clean_text(fields.get("detail_url")),
        "attachment_url": clean_text(fields.get("attachment_url")),
        "published_date": to_iso(published),
        "closing_date": to_iso(closing),
        "status": derive_status(closing, today).value,
        "location": clean_text(fields.get("location")),
    }

    tender = Tender(
        uid=make_uid(record.source_id, reference, title, payload["closing_date"], payload["doc_type"]),
        source_id=record.source_id,
        source_name=source_name,
        language=language,
        raw=record.raw,
        content_hash=compute_content_hash(payload),
        **{k: v for k, v in payload.items() if k != "status"},
        status=TenderStatus(payload["status"]),
    )
    return tender
