"""Summarise a tender from its document text.

Two paths, both capped at ``summary.max_words``:

* **heuristic** (default) - bilingual IT/EN regex extraction of the fields that
  actually decide bid/no-bid, plus an extractive abstract. Deterministic and
  runs without an API key.
* **llm** (opt-in) - the same key details are passed as grounding so the model
  rewrites rather than invents; the regex result is kept as a fallback.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from ..config import SummaryOptions
from ..dates import parse_date

logger = logging.getLogger(__name__)

#: Order matters - this is also the row order of the rendered detail table.
KEY_DETAIL_LABELS: dict[str, str] = {
    "reference": "Reference / gara no.",
    "buyer": "Contracting authority",
    "subject": "Subject",
    "procedure": "Procedure",
    "deadline": "Submission deadline",
    "opening_date": "Bid opening",
    "estimated_value": "Estimated value",
    "duration": "Contract duration",
    "lots": "Lots",
    "cpv": "CPV code(s)",
    "place": "Place of performance",
    "contact": "Contact",
    "portal": "Submission portal",
}

_MONEY = r"(?:EUR|€|USD|\$|GBP|£)\s?[\d][\d.,\s]{2,}|[\d][\d.,\s]{4,}\s?(?:EUR|€|USD|\$)"
_DATE = (
    r"\d{1,2}[-/.]\w{3,10}[-/.]\d{2,4}"      # 1-July-26, 22/June/2026 (ExxonMobil)
    r"|\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}"    # 25/08/2026
    r"|\d{4}-\d{2}-\d{2}"                    # 2026-08-25
    r"|\d{1,2}\s+\w{3,10}\s+\d{2,4}"         # 15 July 2026
    r"|\w{3,10}\s+\d{1,2},?\s+\d{4}"         # July 15, 2026
)
_TIME = r"\d{1,2}[:.]\d{2}"

_PATTERNS: dict[str, list[str]] = {
    "reference": [
        r"(?:gara\s*n\.?|numero\s+gara|codice\s+gara)\s*[:\-]?\s*([A-Z0-9][\w.\-/]{3,40})",
        r"(?:tender|contract|reference|notice)\s*(?:no\.?|number|ref\.?)\s*[:\-]?\s*([A-Z0-9][\w.\-/]{3,40})",
        r"\b(\d{6}-\d{4})\b",
        r"\bCIG\s*[:\-]?\s*([A-Z0-9]{8,12})\b",
    ],
    # Anchored to a label at line start: an unanchored "nome ufficiale" happily
    # matches the activity-sector field further down a TED notice.
    "buyer": [
        r"(?:^|\n)\s*(?:denominazione\s+ufficiale|nome\s+ufficiale)\s*[:\-]\s*([^\n]{3,90})",
        r"(?:^|\n)\s*(?:stazione\s+appaltante|amministrazione\s+aggiudicatrice|ente\s+aggiudicatore|committente)\s*[:\-]\s*([^\n]{3,90})",
        r"(?:^|\n)\s*(?:contracting\s+(?:authority|entity)|official\s+name)\s*[:\-]\s*([^\n]{3,90})",
    ],
    "subject": [
        r"(?:^|\n)\s*(?:oggetto\s+(?:dell['’]appalto|della\s+gara|principale)?|titolo)\s*[:\-]\s*([^\n]{10,180})",
        r"(?:^|\n)\s*(?:title|subject|scope\s+of\s+(?:work|services))\s*[:\-]\s*([^\n]{10,180})",
    ],
    "procedure": [
        r"(procedura\s+(?:aperta|ristretta|negoziata|competitiva[^\n]{0,30}))",
        r"((?:open|restricted|negotiated|competitive\s+dialogue)\s+procedure)",
    ],
    "deadline": [
        rf"(?:termine\s+(?:ultimo\s+)?per\s+il\s+ricevimento\s+delle\s+offerte|scadenza(?:\s+offerte)?|termine\s+ricezione\s+offerte).{{0,160}}?({_DATE})(?:.{{0,12}}?({_TIME}))?",
        rf"(?:deadline|closing\s+date|time\s+limit\s+for\s+receipt\s+of\s+(?:tenders|offers)|submission\s+by|responses?\s+(?:are\s+)?due).{{0,160}}?({_DATE})(?:.{{0,12}}?({_TIME}))?",
    ],
    "opening_date": [
        rf"(?:apertura\s+(?:delle\s+)?offerte|seduta\s+pubblica).{{0,80}}?({_DATE})",
        rf"(?:bid\s+opening|opening\s+of\s+tenders).{{0,80}}?({_DATE})",
    ],
    "estimated_value": [
        rf"(?:valore\s+(?:totale\s+)?stimato|importo\s+(?:complessivo|stimato|a\s+base\s+d[i'’]\s*(?:gara|asta))).{{0,60}}?({_MONEY})",
        rf"(?:estimated\s+(?:total\s+)?value|contract\s+value).{{0,60}}?({_MONEY})",
    ],
    "duration": [
        r"(?:durata\s+(?:del\s+contratto|dell['’]appalto)?).{0,40}?(\d{1,3}\s*(?:mesi|anni|giorni))",
        r"(?:duration|contract\s+period).{0,40}?(\d{1,3}\s*(?:months|years|days))",
    ],
    "lots": [
        r"(?:numero\s+(?:massimo\s+)?di\s+lotti|suddivis.{0,20}lotti).{0,30}?(\d{1,3})",
        r"(?:number\s+of\s+lots|divided\s+into\s+lots).{0,30}?(\d{1,3})",
    ],
    "cpv": [r"\b(\d{8}(?:-\d)?)\b(?=[^\n]{0,40}(?:CPV|cpv))", r"CPV[^\n]{0,20}?(\d{8}(?:-\d)?)"],
    "place": [
        r"(?:^|\n)\s*(?:luogo\s+(?:principale\s+)?di\s+(?:esecuzione|prestazione)|localit[àa]|citt[àa])\s*[:\-]\s*([^\n]{3,70})",
        r"(?:^|\n)\s*(?:place\s+of\s+performance|main\s+site|town)\s*[:\-]\s*([^\n]{3,70})",
    ],
    "contact": [
        r"([\w.+-]+@[\w-]+\.[\w.]{2,12})",
        r"(?:PEC|pec)\s*[:\-]?\s*([\w.+-]+@[\w-]+\.[\w.]{2,12})",
    ],
    "portal": [
        r"(https?://[^\s)>\]]{10,120})",
    ],
}

_SUBJECT_HINTS = (
    "oggetto", "fornitura", "servizi di", "provision of", "scope of work",
    "expression of interest", "bando di gara", "supply of",
)
_NOISE = re.compile(r"^[\W_]+|[\W_]+$")

#: Free-text fields must look like a name/title, not a clause lifted mid-sentence.
_NAME_LIKE_FIELDS = frozenset({"buyer", "subject", "place"})
_CLAUSE_START = re.compile(
    r"^(?:all|del|della|dell|degli|delle|nel|nella|con|per|che|se|si|e|o|di|da|il|la|le|i|gli|un|una|"
    r"the|of|to|for|and|or|in|on|at|by|as|is|are)\b",
    re.IGNORECASE,
)
_HAS_DIGIT = re.compile(r"\d")

#: These labels and their values routinely wrap across lines and PDF columns, so
#: they are matched against whitespace-flattened text. The rest stay line-anchored
#: because a label at line start is what makes them reliable.
_FLAT_FIELDS = frozenset({
    "reference", "procedure", "deadline", "opening_date", "estimated_value",
    "duration", "lots", "cpv", "contact", "portal",
})


def _plausible(field: str, value: str) -> bool:
    stripped = value.strip()
    if len(stripped) < 3:
        return False
    # Patterns run case-insensitively, so an ID class like [A-Z0-9] also matches
    # lowercase prose; require a digit to weed out captured words.
    if field in ("reference", "cpv", "lots") and not _HAS_DIGIT.search(stripped):
        return False
    if field not in _NAME_LIKE_FIELDS:
        return True
    if _CLAUSE_START.match(stripped):
        return False
    first = next((c for c in stripped if c.isalpha()), "")
    return bool(first) and first.isupper()


def _balance(value: str) -> str:
    if value.count("(") > value.count(")"):
        value = value[: value.rfind("(")].strip() or value
    return value.rstrip(" ,;:-")


def _first_match(text: str, patterns: list[str], field: str = "") -> str | None:
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE | re.MULTILINE):
            groups = [g for g in match.groups() if g]
            if not groups:
                continue
            value = " ".join(g.strip() for g in groups)
            value = _NOISE.sub("", re.sub(r"\s+", " ", value))
            value = _balance(value)
            if len(value) >= 2 and _plausible(field, value):
                return value[:200]
    return None


def extract_key_details(text: str, tender: dict[str, Any] | None = None) -> dict[str, str]:
    """Pull bid/no-bid decision fields out of raw document text."""
    flattened = re.sub(r"\s+", " ", text)
    details: dict[str, str] = {}
    for field, patterns in _PATTERNS.items():
        source = flattened if field in _FLAT_FIELDS else text
        value = _first_match(source, patterns, field)
        if value:
            details[field] = value

    # The portal listing is more trustworthy than mid-document prose.
    if tender:
        if tender.get("title"):
            details.setdefault("subject", str(tender["title"]))
        if tender.get("issuing_entity"):
            details.setdefault("buyer", str(tender["issuing_entity"]))

    if "deadline" in details:
        parsed = parse_date(re.split(r"\s+(?=\d{1,2}[:.]\d{2}$)", details["deadline"])[0])
        if parsed:
            details["deadline_iso"] = parsed.isoformat()
    return details


def _sentences(text: str) -> list[str]:
    cleaned = re.sub(r"\s+", " ", text)
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9À-Ý])", cleaned) if s.strip()]


def _extractive_abstract(text: str, budget: int) -> str:
    """Pick the sentences most likely to describe the opportunity."""
    scored: list[tuple[int, int, str]] = []
    for index, sentence in enumerate(_sentences(text)[:400]):
        if not 40 <= len(sentence) <= 400:
            continue
        lowered = sentence.lower()
        score = sum(3 for hint in _SUBJECT_HINTS if hint in lowered)
        score += sum(1 for word in ("appalto", "contract", "tender", "gara", "services",
                                    "supply", "works", "requirements") if word in lowered)
        if score:
            scored.append((-score, index, sentence))

    chosen, used = [], 0
    for _, _, sentence in sorted(scored)[:8]:
        words = len(sentence.split())
        if used + words > budget:
            continue
        chosen.append(sentence)
        used += words
    return " ".join(chosen)


def _render_table(details: dict[str, str]) -> str:
    rows = [f"| {label} | {details[key]} |"
            for key, label in KEY_DETAIL_LABELS.items() if details.get(key)]
    if not rows:
        return ""
    return "\n".join(["| Field | Value |", "| --- | --- |", *rows])


def _truncate_words(text: str, limit: int) -> tuple[str, int]:
    words = text.split()
    if len(words) <= limit:
        return text, len(words)
    if limit <= 0:
        return "", 0
    # Attach the ellipsis to the last word so it does not cost a token.
    return " ".join(words[:limit]).rstrip(" ,;:") + "…", limit


def _enforce_budget(summary: str, max_words: int) -> tuple[str, int]:
    """Cap the whole summary at ``max_words``.

    The key-detail table gets first claim on the budget - it is the part a bid
    team actually reads - while keeping its original position in the document.
    """
    lines = summary.splitlines()
    flags = [line.startswith("|") for line in lines]

    keep, used = [], 0
    for line, is_table in zip(lines, flags):
        if not is_table:
            keep.append(False)
            continue
        words = len(line.split())
        if used + words > max_words:
            keep.append(False)
            continue
        used += words
        keep.append(True)

    remaining = max_words - used
    rendered: list[str] = []
    for index, line in enumerate(lines):
        if flags[index]:
            if keep[index]:
                rendered.append(line)
            continue
        if not line.strip():
            rendered.append("")
            continue
        truncated, words = _truncate_words(line, remaining)
        if truncated:
            rendered.append(truncated)
            remaining -= words

    text = re.sub(r"\n{3,}", "\n\n", "\n".join(rendered)).strip()
    return text, max_words - remaining


def _heuristic_summary(
    tender: dict[str, Any], text: str, details: dict[str, str], max_words: int
) -> str:
    header_bits = [f"**{tender.get('title') or 'Untitled tender'}**"]
    if tender.get("issuing_entity"):
        header_bits.append(f"Issued by {tender['issuing_entity']}.")
    if tender.get("closing_date"):
        header_bits.append(f"Portal closing date: {tender['closing_date']}.")
    header = " ".join(header_bits)

    table = _render_table(details)
    spent = len(header.split()) + sum(len(v.split()) for v in details.values())
    abstract = _extractive_abstract(text, max(40, max_words - spent))

    parts = [header]
    if table:
        parts.append(table)
    if abstract:
        parts.append(f"**Scope extract:** {abstract}")
    return "\n\n".join(parts)


def _llm_summary(
    tender: dict[str, Any], text: str, details: dict[str, str], options: SummaryOptions
) -> str | None:
    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        from langchain_openai import ChatOpenAI

        model = ChatOpenAI(model=options.llm.model, temperature=0)
        system = (
            "You summarise public procurement tender documents for a bid team. "
            f"Write at most {options.max_words} words of Markdown. Start with a Markdown "
            "table of key details (reference, buyer, deadline, estimated value, scope, "
            "eligibility, submission method), then a short 'Why it matters' paragraph. "
            "Use only facts present in the input. Write 'not stated' for anything missing. "
            "Never invent dates, values or reference numbers. Reply in English."
        )
        payload = (
            f"Tender title: {tender.get('title')}\n"
            f"Issuing entity: {tender.get('issuing_entity')}\n"
            f"Portal closing date: {tender.get('closing_date')}\n"
            f"Regex-extracted key details: {details}\n\n"
            f"Document text (truncated):\n{text[:24000]}"
        )
        response = model.invoke([SystemMessage(content=system), HumanMessage(content=payload)])
        return str(response.content).strip() or None
    except Exception as exc:  # noqa: BLE001 - fall back to the deterministic path
        logger.warning("LLM summary failed, using heuristic: %s", exc)
        return None


def summarize_tender(
    tender: dict[str, Any],
    documents: list[tuple[str, str]],
    options: SummaryOptions,
) -> dict[str, Any]:
    """Build a <=max_words summary plus a key-detail table for one tender."""
    corpus = "\n\n".join(body for _, body in documents if body)
    if not corpus.strip():
        return {
            "summary_md": "_No readable document text was extracted for this tender._",
            "key_details": {}, "word_count": 0, "method": "empty",
            "doc_count": len(documents),
        }

    details = extract_key_details(corpus, tender)
    method = "heuristic"
    summary = None

    if options.llm.enabled:
        summary = _llm_summary(tender, corpus, details, options)
        if summary:
            method = f"llm:{options.llm.model}"

    if not summary:
        summary = _heuristic_summary(tender, corpus, details, options.max_words)

    summary, word_count = _enforce_budget(summary, options.max_words)

    return {
        "summary_md": summary,
        "key_details": details,
        "word_count": word_count,
        "method": method,
        "doc_count": len(documents),
    }
