import io
import zipfile

import pytest

from tender_radar.config import DocumentOptions, SummaryOptions
from tender_radar.documents.extract import extract_documents
from tender_radar.documents.fetch import FetchedFile, safe_filename
from tender_radar.documents.summarize import extract_key_details, summarize_tender

TED_NOTICE = """
Bando di gara o di concessione - regime ordinario
1 Committente
1.1 Committente
Nome ufficiale: Eni S.p.a.
Attivita del committente: Estrazione di gas o petrolio
Oggetto: Servizi di ingegneria ambientale finalizzati agli iter autorizzativi
Procedura aperta ai sensi del decreto legislativo
Termine per il ricevimento delle offerte: 25/08/2026 12:00
Valore totale stimato: 6 500 000 EUR
Durata del contratto: 24 mesi
Codice CPV principale: 71313000
Localita: Ravenna
Indirizzo email: alessandro.stefani@enirewind.com
Le offerte vanno inviate tramite https://ted.europa.eu/TED
si applica all'accordo sugli appalti pubblici (AAP): si
a partire dal soggetto che ha formulato la prima migliore offerta
"""


def _fetched(name: str, data: bytes) -> FetchedFile:
    return FetchedFile(url=f"https://example.test/{name}", filename=name,
                       content_type=None, data=data, sha256="x", cache_path=None)


def test_key_details_extracted_from_ted_notice():
    details = extract_key_details(TED_NOTICE)
    assert details["buyer"] == "Eni S.p.a"
    assert details["deadline"].startswith("25/08/2026")
    assert details["deadline_iso"] == "2026-08-25"
    assert details["estimated_value"].replace(" ", "").startswith("6500000")
    assert details["cpv"] == "71313000"
    assert details["place"] == "Ravenna"
    assert details["contact"] == "alessandro.stefani@enirewind.com"
    assert details["duration"] == "24 mesi"


def test_activity_field_is_not_mistaken_for_the_buyer():
    # "Attivita del committente: Estrazione di gas o petrolio" sits right below
    # the real buyer and used to win the match.
    assert extract_key_details(TED_NOTICE)["buyer"] != "Estrazione di gas o petrolio"


def test_garbage_reference_is_rejected():
    # Patterns run case-insensitively, so "a partire" once produced ref="tire".
    assert "reference" not in extract_key_details("a partire dal soggetto che ha")


def test_mid_sentence_clause_is_not_used_as_subject():
    details = extract_key_details("si applica all'accordo sugli appalti pubblici (AAP): si")
    assert details.get("subject") is None


def test_portal_metadata_seeds_subject_and_buyer():
    tender = {"title": "Marine Logistics Services", "issuing_entity": "MRV S.p.A"}
    details = extract_key_details("no structured labels here", tender)
    assert details["subject"] == "Marine Logistics Services"
    assert details["buyer"] == "MRV S.p.A"


@pytest.mark.parametrize("max_words", [40, 120, 300])
def test_summary_never_exceeds_the_word_budget(max_words):
    tender = {"title": "Fornitura di materiali elettrici", "issuing_entity": "Eni SpA",
              "closing_date": "2026-09-30"}
    corpus = TED_NOTICE + " Servizi di ingegneria ambientale per il contratto. " * 200
    result = summarize_tender(tender, [("notice.pdf", corpus)],
                              SummaryOptions(max_words=max_words))
    assert result["word_count"] <= max_words
    assert len(result["summary_md"].split()) <= max_words
    # The key-detail table outranks the prose extract when the budget is tight.
    assert "| Submission deadline | 25/08/2026 12:00 |" in result["summary_md"]


def test_summary_reports_when_no_text_was_extracted():
    result = summarize_tender({"title": "x"}, [("scan.pdf", "")], SummaryOptions())
    assert result["method"] == "empty"
    assert result["key_details"] == {}


def test_archive_expansion_skips_unsupported_and_respects_member_cap():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("notice.txt", "Termine per il ricevimento delle offerte: 01/02/2027")
        archive.writestr("thumbnail.exe", b"MZ\x00\x00")
        archive.writestr("readme.txt", "second file")

    documents = extract_documents(_fetched("bundle.zip", buffer.getvalue()),
                                  DocumentOptions(max_archive_members=10))
    names = {d.filename for d in documents}
    assert names == {"notice.txt", "readme.txt"}       # .exe filtered out
    assert any("01/02/2027" in d.text for d in documents)


def test_unsupported_standalone_file_is_reported_not_raised():
    documents = extract_documents(_fetched("weird.bin", b"\x00\x01\x02"), DocumentOptions())
    assert documents[0].extraction == "unsupported"
    assert "unsupported file type" in documents[0].error


def test_safe_filename_strips_path_and_unsafe_characters():
    assert safe_filename("https://x.test/a/b/../Bando%20di%20Gara.zip") == "Bando_di_Gara.zip"
