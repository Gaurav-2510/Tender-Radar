import pytest

from tender_radar.documents.summarize import extract_key_details

# Real phrasing from an ExxonMobil/MRV EOI: the label and the date are ~100
# characters apart and wrap across lines in the source PDF.
EOI_PROSE = """
The deadline for submission of responses to Items 1-26 of the Expression of
Interest form, is set for on or before 15 July 2026 by 14:00 (Maputo Time).
"""


def test_deadline_found_when_label_and_date_are_far_apart_and_wrapped():
    details = extract_key_details(EOI_PROSE)
    assert details["deadline_iso"] == "2026-07-15"
    assert "15 July 2026" in details["deadline"]


def test_deadline_survives_column_wrapped_text():
    wrapped = "The deadline for submission\nof responses is set for on or\nbefore 15 July 2026 by 14:00"
    assert extract_key_details(wrapped)["deadline_iso"] == "2026-07-15"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Termine per il ricevimento delle offerte: 25/08/2026 12:00", "2026-08-25"),
        ("Closing date for tenders is 1-July-26", "2026-07-01"),
        ("Responses are due on or before 3 September 2026", "2026-09-03"),
    ],
)
def test_deadline_phrasings(text, expected):
    assert extract_key_details(text)["deadline_iso"] == expected


def test_unrelated_distant_date_is_not_claimed_as_a_deadline():
    assert "deadline" not in extract_key_details(
        "This notice was published under directive 2014/25/UE. " + "filler " * 60
        + "The contract was signed 01/01/2020."
    )
