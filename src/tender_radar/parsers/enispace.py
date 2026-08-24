"""eniSpace "Bandi di Gara" parser.

The portal (``/it_IT/bandidigara.page``) renders results server-side after its
search form is submitted. Each tender is an ``.aq-card``::

    <div class="aq-card">
      <div><b>EOI FOR THE PROVISION OF ...</b></div>
      <p>Societa: CORAL FLNG S.A</p>
      <p>Tipologia: <a href="/assets/.../BANDO.zip">Bando</a></p>
      <p>Data Pubblicazione: 27 Lug 2026</p>
      <p>Data Scadenza: 10 Ago 2026 23:59 CAT</p>
      <div class="txt-slim-g">Gara n. CORAL FLNG.PA.26</div>
      <a href="..."><button>Scarica Bando</button></a>
    </div>

A JSON branch is kept for the ``*.ajax?operazione=ricercaBandi`` payload shape,
which the bot defence currently blocks but which the adapter still attempts.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from bs4.element import Tag

from ..adapters.base import FetchResult
from ..config import SourceConfig
from ..models import RawRecord
from .base import Parser, ParseError, map_field

logger = logging.getLogger(__name__)

SITE_ROOT = "https://enispace.eni.com/"
LIST_KEYS = ("listaBandi", "listaGare", "lista", "results", "items", "data")

#: Italian labels rendered inside each card.
LABEL_MAP = {
    "societ": "issuing_entity",
    "tipologia": "doc_type",
    "datapubblicazione": "published_date",
    "datascadenza": "closing_date",
    "identificativo": "reference",
}

_LABEL_KEY = re.compile(r"[^a-z]+")
_GARA_PREFIX = re.compile(r"^\s*gara\s*n\.?\s*", re.IGNORECASE)


def _find_record_list(payload: Any) -> list[dict[str, Any]] | None:
    if isinstance(payload, list):
        dicts = [item for item in payload if isinstance(item, dict)]
        return dicts or None
    if not isinstance(payload, dict):
        return None
    for key in LIST_KEYS:
        value = payload.get(key)
        found = _find_record_list(value) if value is not None else None
        if found:
            return found
    for value in payload.values():
        found = _find_record_list(value)
        if found:
            return found
    return None


def _flatten(item: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in item.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(_flatten(value, prefix=f"{name}_"))
        elif isinstance(value, list):
            flat[name] = ", ".join(str(v) for v in value if not isinstance(v, (dict, list)))
        else:
            flat[name] = value
    return flat


def _absolute(url: str | None, base: str) -> str | None:
    if not url:
        return None
    return url if url.startswith(("http://", "https://")) else urljoin(base, url)


class EniSpaceParser(Parser):
    name = "enispace"

    def parse(self, fetch: FetchResult, source: SourceConfig) -> list[RawRecord]:
        payload = fetch.json_data()
        if payload is not None:
            return self._parse_json(payload, fetch, source)
        return self._parse_cards(fetch, source)

    # -- rendered HTML (primary path) --------------------------------------- #

    def _parse_cards(self, fetch: FetchResult, source: SourceConfig) -> list[RawRecord]:
        base = fetch.url or SITE_ROOT
        soup = BeautifulSoup(fetch.text, "lxml")
        selector = (source.parse or {}).get("card_selector", ".aq-card")
        cards = soup.select(selector)
        if not cards:
            raise ParseError(
                f"No '{selector}' elements on {base}. Either the search was never submitted "
                "(check browser.click_selectors) or the page layout changed."
            )

        heading = soup.select_one(".aq-title-result")
        if heading:
            logger.info("[%s] portal reports: %s", source.id, heading.get_text(" ", strip=True))

        records: list[RawRecord] = []
        for card in cards:
            fields = self._card_fields(card, base)
            if not fields.get("title"):
                continue
            records.append(RawRecord(source_id=source.id, fields=fields, raw=dict(fields)))
        return records

    @staticmethod
    def _card_fields(card: Tag, base: str) -> dict[str, Any]:
        fields: dict[str, Any] = {"location": "Italy"}

        bold = card.find("b")
        if bold:
            fields["title"] = bold.get_text(" ", strip=True)

        for paragraph in card.find_all("p"):
            text = paragraph.get_text(" ", strip=True)
            if ":" not in text:
                continue
            label, _, value = text.partition(":")
            field = LABEL_MAP.get(_LABEL_KEY.sub("", label.lower()))
            value = value.strip()
            if not field or not value:
                continue
            fields.setdefault(field, value)
            link = paragraph.find("a", href=True)
            if link:
                fields.setdefault("attachment_url", _absolute(str(link["href"]), base))

        reference_node = card.select_one(".txt-slim-g")
        if reference_node:
            reference = _GARA_PREFIX.sub("", reference_node.get_text(" ", strip=True)).strip()
            if reference:
                fields["reference"] = reference

        download = card.select_one("a[href]:has(button)")
        if download:
            fields["attachment_url"] = _absolute(str(download["href"]), base)

        fields.setdefault("issuing_entity", "Eni")
        return {key: value for key, value in fields.items() if value}

    # -- JSON payload (kept for the AJAX endpoint shape) --------------------- #

    def _parse_json(self, payload: Any, fetch: FetchResult, source: SourceConfig) -> list[RawRecord]:
        items = _find_record_list(payload)
        if items is None:
            raise ParseError(
                "eniSpace JSON payload had no tender list (top-level keys: "
                f"{list(payload)[:10] if isinstance(payload, dict) else type(payload).__name__})"
            )

        base = fetch.url or SITE_ROOT
        records: list[RawRecord] = []
        for item in items:
            flat = _flatten(item)
            fields: dict[str, Any] = {}
            for key, value in flat.items():
                if value in (None, "", []):
                    continue
                field = map_field(key)
                if field and field not in fields:
                    fields[field] = value
            if not fields.get("title"):
                continue
            for url_field in ("attachment_url", "detail_url"):
                if isinstance(fields.get(url_field), str):
                    fields[url_field] = _absolute(fields[url_field], base)
            fields.setdefault("issuing_entity", "Eni")
            fields.setdefault("location", "Italy")
            records.append(RawRecord(source_id=source.id, fields=fields, raw=flat))

        if not records:
            logger.warning("[%s] payload had %d item(s) but none had a title", source.id, len(items))
        return records
