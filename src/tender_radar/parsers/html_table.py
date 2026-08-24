"""Config-driven HTML table parser.

Most static procurement listings are a single `<table>`, so this parser covers
new portals without new code: point ``parse.column_map`` at the site's headers
in ``sources.yaml``. Falls back to fuzzy header matching when no map is given.
"""

from __future__ import annotations

import logging
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from bs4.element import Tag

from ..adapters.base import FetchResult
from ..config import SourceConfig
from ..models import RawRecord
from .base import Parser, ParseError, map_field, normalize_key

logger = logging.getLogger(__name__)


def _cell_text(cell: Tag) -> str:
    return cell.get_text(" ", strip=True)


def _first_href(cell: Tag, base_url: str) -> str | None:
    link = cell.find("a", href=True)
    if not link:
        return None
    href = str(link["href"]).strip()
    if not href or href.startswith(("javascript:", "#")):
        return None
    return urljoin(base_url, href)


class GenericTableParser(Parser):
    name = "generic_table"

    def parse(self, fetch: FetchResult, source: SourceConfig) -> list[RawRecord]:
        opts = source.parse or {}
        base_url = fetch.url or source.url
        soup = BeautifulSoup(fetch.text, "lxml")
        tables = soup.select(opts.get("table_selector", "table"))
        if not tables:
            raise ParseError(f"No table matched on {base_url}; the page layout may have changed")

        explicit = {normalize_key(k): v for k, v in (opts.get("column_map") or {}).items()}
        records: list[RawRecord] = []

        for table in tables:
            headers = self._headers(table)
            if not headers:
                continue
            mapping: dict[int, str] = {}
            for index, header in enumerate(headers):
                field = explicit.get(normalize_key(header)) or map_field(header)
                if field:
                    mapping[index] = field
            if "title" not in mapping.values():
                continue
            records.extend(self._rows(table, headers, mapping, source, base_url))

        if not records:
            raise ParseError(
                f"Found {len(tables)} table(s) on {base_url} but none had a recognisable "
                "title column; set parse.column_map for this source"
            )
        return records

    @staticmethod
    def _headers(table: Tag) -> list[str]:
        head = table.find("thead")
        if head:
            cells = head.find_all(["th", "td"])
            if cells:
                return [_cell_text(c) for c in cells]
        first_row = table.find("tr")
        if not first_row:
            return []
        cells = first_row.find_all(["th", "td"])
        return [_cell_text(c) for c in cells]

    def _rows(
        self,
        table: Tag,
        headers: list[str],
        mapping: dict[int, str],
        source: SourceConfig,
        base_url: str,
    ) -> list[RawRecord]:
        body = table.find("tbody") or table
        header_signature = [normalize_key(h) for h in headers]
        records: list[RawRecord] = []

        for row in body.find_all("tr"):
            cells = row.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            texts = [_cell_text(c) for c in cells]
            if not any(texts):
                continue
            if [normalize_key(t) for t in texts] == header_signature:
                continue  # repeated header row

            fields: dict[str, str] = {}
            raw: dict[str, str] = {}
            for index, cell in enumerate(cells):
                header = headers[index] if index < len(headers) else f"column_{index}"
                text = texts[index]
                raw[header] = text
                field = mapping.get(index)
                if field and text:
                    fields.setdefault(field, text)
                href = _first_href(cell, base_url)
                if href:
                    target = "detail_url" if field in (None, "title", "detail_url") else "attachment_url"
                    fields.setdefault(target, href)

            if not fields.get("title"):
                continue
            records.append(RawRecord(source_id=source.id, fields=fields, raw=raw))

        return records


class ExxonMobilMozambiqueParser(GenericTableParser):
    """ExxonMobil Mozambique EOI listing.

    Columns: Public announcements | Issuing company | Release date | Closing date.
    No detail pages and no reference numbers, so identity falls back to the
    title+closing-date hash in :func:`tender_radar.models.make_uid`.
    """

    name = "exxonmobil_mozambique"

    DEFAULT_COLUMN_MAP = {
        "Public announcements": "title",
        "Public announcement": "title",
        "Issuing company": "issuing_entity",
        "Release date": "published_date",
        "Closing date": "closing_date",
    }

    def parse(self, fetch: FetchResult, source: SourceConfig) -> list[RawRecord]:
        merged = source.model_copy(deep=True)
        merged.parse = {**{"column_map": self.DEFAULT_COLUMN_MAP}, **(source.parse or {})}
        if source.parse and source.parse.get("column_map"):
            merged.parse["column_map"] = {**self.DEFAULT_COLUMN_MAP, **source.parse["column_map"]}
        records = super().parse(fetch, merged)
        for record in records:
            record.fields.setdefault("location", "Mozambique")
        return records
