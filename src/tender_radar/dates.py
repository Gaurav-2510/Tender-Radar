"""Tolerant date parsing.

Portals are wildly inconsistent: ExxonMobil Mozambique publishes ``22-June-26``
and ``1-July-26`` on the same page, eniSpace uses ``dd/mm/yyyy`` and epoch
milliseconds. Strict ``strptime`` is not viable, so try known formats first and
fall back to dateutil with ``dayfirst=True`` (both sources are non-US).
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone

from dateutil import parser as dateutil_parser

_ORDINAL_RE = re.compile(r"(?<=\d)(st|nd|rd|th)\b", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")
#: eniSpace renders "10 Ago 2026 23:59 CAT" - drop the clock and timezone.
_TIME_RE = re.compile(r"\s+\d{1,2}:\d{2}(:\d{2})?(\s*[A-Za-z]{1,5})?$")
_NOISE_RE = re.compile(
    r"^(closing|release|published|deadline|data|scadenza|pubblicazione)\s*(date)?\s*[:\-]\s*",
    re.IGNORECASE,
)

# Abbreviations that Python's %b does not accept.
_MONTH_FIXES = {
    "sept": "sep",
    "septembre": "september",
    "gennaio": "january",
    "febbraio": "february",
    "marzo": "march",
    "aprile": "april",
    "maggio": "may",
    "giugno": "june",
    "luglio": "july",
    "agosto": "august",
    "settembre": "september",
    "ottobre": "october",
    "novembre": "november",
    "dicembre": "december",
    # Italian abbreviations as rendered by eniSpace ("27 Lug 2026").
    "gen": "january",
    "mag": "may",
    "giu": "june",
    "lug": "july",
    "ago": "august",
    "set": "september",
    "ott": "october",
    "dic": "december",
}

_FORMATS = (
    "%d-%B-%Y",
    "%d-%B-%y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%d %B %Y",
    "%d %b %Y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%d/%m/%Y",
    "%d/%m/%y",
    "%d.%m.%Y",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d-%m-%Y",
)


def _clean(raw: str) -> str:
    text = _WS_RE.sub(" ", raw).strip().strip(".,;")
    text = _NOISE_RE.sub("", text)
    text = _TIME_RE.sub("", text)
    text = _ORDINAL_RE.sub("", text)
    # Normalise separators around the month token but keep the original layout.
    lowered = text.lower()
    for bad, good in _MONTH_FIXES.items():
        lowered = re.sub(rf"\b{bad}\b", good, lowered)
    return lowered.strip()


def parse_date(value: object) -> date | None:
    """Best-effort conversion of anything date-ish into a ``date``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)):
        # eniSpace-style epoch values; seconds vs milliseconds.
        seconds = float(value) / 1000.0 if abs(value) > 1e11 else float(value)
        try:
            return datetime.fromtimestamp(seconds, tz=timezone.utc).date()
        except (OverflowError, OSError, ValueError):
            return None

    text = _clean(str(value))
    if not text or text in {"-", "n/a", "na", "tbd", "tba"}:
        return None

    if re.fullmatch(r"\d{10,13}", text):
        return parse_date(int(text))

    for fmt in _FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue

    try:
        return dateutil_parser.parse(text, dayfirst=True, fuzzy=True).date()
    except (ValueError, OverflowError, TypeError):
        return None


def to_iso(value: date | None) -> str | None:
    return value.isoformat() if value else None
