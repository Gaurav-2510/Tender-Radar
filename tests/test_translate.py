import pytest

from tender_radar.config import TranslationOptions
from tender_radar.translate import (
    _apply_phrases,
    _mostly_upper,
    _translate_table_row,
    looks_italian,
    needs_translation,
    translate_markdown,
    translate_term,
    translate_text,
)

GLOSSARY_ONLY = TranslationOptions(backend="glossary")
DISABLED = TranslationOptions(enabled=False)


@pytest.mark.parametrize(
    "value,expected",
    [("Bando", "Tender notice"), ("RETTIFICA", "Amendment"),
     ("chiarimenti", "Clarifications"), ("Aggiudicamento", "Award"),
     ("Something else", "Something else"), (None, None)],
)
def test_closed_set_terms_translate_without_a_model(value, expected):
    assert translate_term(value) == expected


def test_domain_phrases_beat_generic_wording():
    out = _apply_phrases("Bando di gara con procedura aperta e stazione appaltante Eni")
    assert "tender notice" in out
    assert "open procedure" in out
    assert "contracting authority" in out


def test_typographic_apostrophe_still_matches_glossary():
    # Portals emit U+2019; a straight-quote glossary key used to miss it and the
    # model rendered "manifestazione d'interesse" as "exhibition of interest".
    assert "expression of interest" in _apply_phrases("Manifestazione d\u2019interesse").lower()
    assert "expression of interest" in _apply_phrases("Manifestazione d'interesse").lower()


def test_longest_phrase_wins():
    assert _apply_phrases("procedura aperta") == "open procedure"


@pytest.mark.parametrize(
    "text,expected",
    [("BANDO DI GARA PER LA FORNITURA", True), ("Bando di gara", False),
     ("EOI", False), ("", False)],
)
def test_all_caps_detection(text, expected):
    assert _mostly_upper(text) is expected


def test_disabled_backend_is_a_passthrough():
    assert translate_text("Bando di gara", DISABLED) == "Bando di gara"
    assert translate_text("Bando di gara", TranslationOptions(backend="none")) == "Bando di gara"


def test_needs_translation_respects_language_and_config():
    options = TranslationOptions(backend="glossary", source_lang="it")
    assert needs_translation("it", options) is True
    assert needs_translation("en", options) is False
    assert needs_translation("it", DISABLED) is False


def test_table_rows_translate_only_the_value_cell():
    row = "| Procedure | procedura aperta |"
    assert _translate_table_row(row, GLOSSARY_ONLY) == "| Procedure | open procedure |"


@pytest.mark.parametrize("row", ["| Field | Value |", "| --- | --- |", "no pipes here"])
def test_table_header_and_separator_rows_are_left_alone(row):
    assert _translate_table_row(row, GLOSSARY_ONLY) == row


def test_markdown_urls_and_tables_survive_translation():
    source = (
        "**Titolo**\n\n"
        "| Field | Value |\n| --- | --- |\n| Procedure | procedura aperta |\n\n"
        "https://enispace.eni.com/bando.zip"
    )
    out = translate_markdown(source, GLOSSARY_ONLY)
    assert "https://enispace.eni.com/bando.zip" in out
    assert "| --- | --- |" in out
    assert "open procedure" in out


def test_bold_markers_survive_translation():
    # Translating the whole line let the model eat the ** and produce "Label:*".
    out = translate_markdown("**Scope extract:** procedura aperta", GLOSSARY_ONLY)
    assert out.startswith("**Scope extract:**")
    assert "open procedure" in out


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Servizi di gestione e manutenzione della centrale", True),
        ("Fornitura quadri azionamento motori elettrici", True),
        ("Manifestazione d\u2019interesse per attrezzature", True),
        ("Expression of Interest for surplus assets sale", False),
        ("AGRI Environmental Social Health Impact Assessments", False),
        ("EOI - PROVISION OF REMOTE OPERATING VEHICLE (ROV) SERVICES", False),
    ],
)
def test_italian_detection_guards_english_text(text, expected):
    assert looks_italian(text) is expected


def test_english_text_is_returned_untouched():
    # The model turned "surplus assets sale" into "...salt" before this guard.
    text = "Expression of Interest for surplus assets sale"
    assert translate_text(text, TranslationOptions(backend="glossary")) == text
