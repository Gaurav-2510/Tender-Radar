"""Parser contract and shared field-mapping helpers."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod

from ..adapters.base import FetchResult
from ..config import SourceConfig
from ..models import RawRecord


class ParseError(RuntimeError):
    """Raised when a payload does not match the expected shape."""


class Parser(ABC):
    name: str = "base"

    @abstractmethod
    def parse(self, fetch: FetchResult, source: SourceConfig) -> list[RawRecord]:
        """Extract loose per-tender dicts from a fetched payload."""


_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def normalize_key(key: str) -> str:
    return _NON_ALNUM.sub("", key.lower())


#: Ordered so that the most specific hints win. Both English and Italian labels
#: are covered because the PoC monitors an Italian portal.
DEFAULT_FIELD_HINTS: dict[str, tuple[str, ...]] = {
    "closing_date": ("closingdate", "closing", "deadline", "duedate", "scadenza", "termine", "datascadenza"),
    "published_date": ("releasedate", "publisheddate", "publicationdate", "posteddate", "release",
                       "published", "pubblicazione", "datapubblicazione", "datainizio"),
    "issuing_entity": ("issuingcompany", "issuingentity", "issuedby", "company", "entity", "buyer",
                       "societa", "azienda", "committente", "ente"),
    "reference": ("referencenumber", "reference", "tenderno", "tenderid", "codice", "protocollo",
                  "idbando", "numerogara", "id"),
    "title": ("publicannouncements", "publicannouncement", "announcement", "tendertitle", "subject",
              "title", "titolo", "oggetto", "descrizionebreve"),
    "attachment_url": ("urlallegato", "allegato", "attachment", "document", "downloadurl", "fileurl"),
    "detail_url": ("detailurl", "link", "url", "permalink"),
    "description": ("description", "details", "scope", "descrizione", "testo", "note"),
    "location": ("location", "country", "region", "luogo", "paese"),
    "category": ("category", "sector", "categoria", "settore", "merceologica"),
}


def map_field(key: str, hints: dict[str, tuple[str, ...]] | None = None) -> str | None:
    """Map an arbitrary column header / JSON key onto a canonical field name."""
    hints = hints or DEFAULT_FIELD_HINTS
    normalized = normalize_key(key)
    if not normalized:
        return None
    for field, candidates in hints.items():
        if normalized in candidates:
            return field
    for field, candidates in hints.items():
        if any(c in normalized for c in candidates):
            return field
    return None
