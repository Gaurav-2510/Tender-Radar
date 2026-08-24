import json
from pathlib import Path

import pytest

from tender_radar.adapters.base import FetchResult
from tender_radar.config import SourceConfig
from tender_radar.models import TenderStatus, normalize_record
from tender_radar.parsers import get_parser

FIXTURES = Path(__file__).parent / "fixtures"


def _fetch(name: str, source_id: str, url: str, content_type: str) -> FetchResult:
    return FetchResult(
        source_id=source_id,
        url=url,
        status_code=200,
        content_type=content_type,
        text=(FIXTURES / name).read_text(encoding="utf-8"),
    )


@pytest.fixture
def exxon_source() -> SourceConfig:
    return SourceConfig(
        id="exxonmobil_mozambique_eoi",
        name="ExxonMobil Mozambique - Expressions of Interest",
        url="https://corporate.exxonmobil.com/locations/mozambique/expressions-of-interest",
        adapter="http",
        parser="exxonmobil_mozambique",
    )


def _enispace_source() -> SourceConfig:
    return SourceConfig(
        id="enispace_bandi_gara",
        name="eniSpace - Bandi di Gara",
        url="https://enispace.eni.com/it_IT/bandidigara.page",
        adapter="browser",
        parser="enispace",
        language="it",
        browser={"xhr_url": "https://enispace.eni.com/it_IT/collabora/1580137771893.ajax"},
    )


def test_exxon_table_is_parsed_into_records(exxon_source):
    fetch = _fetch("exxon_eoi.html", exxon_source.id, exxon_source.url, "text/html")
    records = get_parser(exxon_source.parser).parse(fetch, exxon_source)

    assert len(records) == 3
    first = records[0].fields
    assert first["title"] == "EOI for Marine Logistics Support Services"
    assert first["issuing_entity"] == "ExxonMobil Moçambique Limitada"
    assert first["closing_date"] == "22-June-26"
    assert first["detail_url"].endswith("/docs/eoi-marine-logistics.pdf")
    assert first["location"] == "Mozambique"


def test_normalization_derives_status_and_stable_uid(exxon_source):
    fetch = _fetch("exxon_eoi.html", exxon_source.id, exxon_source.url, "text/html")
    records = get_parser(exxon_source.parser).parse(fetch, exxon_source)
    tenders = [normalize_record(r, source_name=exxon_source.name) for r in records]

    assert [t.closing_date for t in tenders] == ["2026-06-22", "2026-07-01", "2040-09-15"]
    assert tenders[0].status is TenderStatus.CLOSED
    assert tenders[2].status is TenderStatus.ACTIVE
    assert tenders[1].category == "facilities_services"

    # No reference numbers on this portal -> identity must still be deterministic.
    again = [normalize_record(r, source_name=exxon_source.name) for r in records]
    assert [t.uid for t in tenders] == [t.uid for t in again]
    assert len({t.uid for t in tenders}) == 3


def test_enispace_json_payload_is_mapped(tmp_path):
    source = _enispace_source()
    payload = {
        "rc": 0,
        "listaBandi": [
            {
                "titolo": "Fornitura di servizi di manutenzione impianti",
                "urlAllegato": "/it_IT/allegati/bando-123.pdf",
                "dataPubblicazione": "01/06/2026",
                "dataScadenza": "30/09/2040",
                "societa": "Eni S.p.A.",
                "codiceBando": "ENI-2026-123",
            },
            {"titolo": "", "urlAllegato": "/it_IT/allegati/empty.pdf"},
        ],
    }
    fetch = FetchResult(
        source_id=source.id,
        url=source.browser.xhr_url or source.url,
        status_code=200,
        content_type="application/json",
        text=json.dumps(payload),
    )

    records = get_parser(source.parser).parse(fetch, source)
    assert len(records) == 1  # the untitled entry is dropped

    tender = normalize_record(records[0], source_name=source.name, language="it")
    assert tender.reference == "ENI-2026-123"
    assert tender.closing_date == "2040-09-30"
    assert tender.published_date == "2026-06-01"
    assert tender.attachment_url == "https://enispace.eni.com/it_IT/allegati/bando-123.pdf"
    assert tender.status is TenderStatus.ACTIVE
    assert tender.category == "maintenance"


def test_enispace_rendered_cards_are_parsed():
    source = _enispace_source()
    fetch = _fetch("enispace_cards.html", source.id,
                   "https://enispace.eni.com/it_IT/bandidigara.page", "text/html")
    records = get_parser(source.parser).parse(fetch, source)
    tenders = [normalize_record(r, source_name=source.name, language="it") for r in records]

    assert len(tenders) == 2
    bando, rettifica = tenders

    assert bando.title == "SERVIZI DI MANUTENZIONE IMPIANTI ONSHORE"
    assert bando.issuing_entity == "Eni SpA"
    assert bando.reference == "ENI.PA.4001"
    assert bando.doc_type == "Bando"
    assert bando.published_date == "2040-07-27"        # "27 Lug 2040"
    assert bando.closing_date == "2040-08-10"          # "10 Ago 2040 23:59 CAT"
    assert bando.status is TenderStatus.ACTIVE
    assert bando.attachment_url.startswith("https://enispace.eni.com/assets/")

    # Same gara number, different document type -> must not collide.
    assert rettifica.reference == bando.reference
    assert rettifica.doc_type == "Rettifica"
    assert rettifica.uid != bando.uid
