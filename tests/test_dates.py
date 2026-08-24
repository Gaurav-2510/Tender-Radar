from datetime import date

import pytest

from tender_radar.dates import parse_date


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("22-June-26", date(2026, 6, 22)),      # ExxonMobil Mozambique, full month name
        ("1-July-26", date(2026, 7, 1)),        # unpadded day
        ("22-Jun-2026", date(2026, 6, 22)),
        ("1st August 2026", date(2026, 8, 1)),  # ordinal suffix
        ("15-Sept-26", date(2026, 9, 15)),      # abbreviation %b rejects
        ("31/12/2026", date(2026, 12, 31)),     # day-first, not US order
        ("05/06/2026", date(2026, 6, 5)),
        ("2026-03-09", date(2026, 3, 9)),
        ("30 settembre 2026", date(2026, 9, 30)),  # eniSpace, Italian month
        ("Closing date: 22-June-26", date(2026, 6, 22)),
        (1782777600000, date(2026, 6, 30)),     # epoch milliseconds
    ],
)
def test_parses_messy_dates(raw, expected):
    assert parse_date(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "   ", "-", "TBD", "n/a", "not a date at all"])
def test_returns_none_for_unusable_values(raw):
    assert parse_date(raw) is None
