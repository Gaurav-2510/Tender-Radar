"""Italian -> English translation for tender listings and summaries.

Three findings drove this design, all verified against the live corpus:

* Argos' default pipeline downloads a ``stanza`` sentence splitter at call time,
  which is blocked on some corporate networks. We drive the packaged
  CTranslate2 model directly instead, so translation is fully offline.
* ALL-CAPS input translates terribly - one eniSpace title rendered as
  "IMPLEMENTATION OF THE EUROPEAN PARLIAMENT". Case is normalised first.
* Generic MT does not know procurement vocabulary ("bando di gara" becomes
  "race call"), so a domain glossary is applied before the model runs.
"""

from __future__ import annotations

import functools
import logging
import re
from typing import Iterable

from .config import TranslationOptions

logger = logging.getLogger(__name__)


class TranslationUnavailable(RuntimeError):
    """Raised when the requested translation backend cannot be loaded."""


#: Closed-set values translated deterministically, never sent to the model.
TERM_GLOSSARY: dict[str, str] = {
    "bando": "Tender notice",
    "rettifica": "Amendment",
    "chiarimenti": "Clarifications",
    "aggiudicamento": "Award",
    "aggiudicazione": "Award",
    "annullamento": "Cancellation",
    "altro": "Other",
    "attivo": "Active",
    "scaduto": "Expired",
    "avviso": "Notice",
    "esito": "Outcome",
}

#: Domain phrases substituted before the model sees the text. Longest first so
#: "procedura aperta" wins over "procedura".
PHRASE_GLOSSARY: dict[str, str] = {
    "termine per il ricevimento delle offerte": "deadline for receipt of tenders",
    "termine ricezione offerte": "deadline for receipt of tenders",
    "amministrazione aggiudicatrice": "contracting authority",
    "requisiti di partecipazione": "participation requirements",
    "manifestazione di interesse": "expression of interest",
    "manifestazione d'interesse": "expression of interest",
    "garanzia provvisoria": "bid bond",
    "cauzione provvisoria": "bid bond",
    "stazione appaltante": "contracting authority",
    "ente aggiudicatore": "contracting entity",
    "disciplinare di gara": "tender rules",
    "procedura negoziata": "negotiated procedure",
    "procedura ristretta": "restricted procedure",
    "procedura aperta": "open procedure",
    "luogo di esecuzione": "place of performance",
    "durata del contratto": "contract duration",
    "offerta economica": "financial offer",
    "offerta tecnica": "technical offer",
    "bando di gara": "tender notice",
    "rettifica bando": "amendment to tender notice",
    "bando gara": "tender notice",
    "valore stimato": "estimated value",
    "base d'asta": "reserve price",
    "capitolato": "specification",
    "subappalto": "subcontracting",
    "rettifica": "amendment",
    "fornitura": "supply",
    "lavori": "works",
    "gara": "tender",
}

_SENTENCE = re.compile(r"(?<=[.!?;])\s+")
_WORD = re.compile(r"[A-Za-zÀ-ÿ]{2,}")
_MARKDOWN_SKIP = re.compile(r"^\s*(\||https?://|!\[|#{1,6}\s*$)")
_LEADING_BOLD = re.compile(r"^(\s*)\*\*([^*]+)\*\*(.*)$", re.DOTALL)
_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "´": "'"})
_ALNUM = re.compile(r"[^a-z0-9]+")

#: Italian-flagged sources also publish English-only notices. Running those
#: through the model corrupts them ("surplus assets sale" -> "salt"), so text
#: with no Italian marker at all is left untouched.
_ITALIAN_MARKERS = frozenset("""
di del dello della dei degli delle da dal dalla per con su nel nella sui tra fra
il lo la le gli un una che non ai alle allo presso ed
fornitura fornitire servizi servizio lavori lavorazioni manutenzione gestione
ingegneria impianti impianto appalto gara bando rettifica chiarimenti avviso
attivita attività progettazione noleggio acquisto realizzazione centrale
subacquee offerte offerta scadenza durata importo aggiudicazione conduzione
manifestazione interesse attrezzature quadri azionamento motori elettrici
siti operativi materiali ferramenta glicole trasporto smaltimento
""".split())


def looks_italian(text: str) -> bool:
    words = {w.lower() for w in re.findall(r"[A-Za-zÀ-ÿ']+", text)}
    return bool(words & _ITALIAN_MARKERS)


def _fingerprint(text: str) -> str:
    return _ALNUM.sub("", text.lower())


def _mostly_upper(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if len(letters) < 4:
        return False
    return sum(c.isupper() for c in letters) / len(letters) > 0.7


def _apply_phrases(text: str) -> str:
    # Portals mix typographic and straight apostrophes; glossary keys use straight.
    text = text.translate(_APOSTROPHES)
    for source in sorted(PHRASE_GLOSSARY, key=len, reverse=True):
        text = re.sub(rf"\b{re.escape(source)}\b", PHRASE_GLOSSARY[source], text,
                      flags=re.IGNORECASE)
    return text


def translate_term(value: str | None) -> str | None:
    """Deterministic lookup for closed-set values such as document types."""
    if not value:
        return value
    return TERM_GLOSSARY.get(value.strip().lower(), value)


@functools.lru_cache(maxsize=1)
def _argos_engine(source: str, target: str):
    try:
        import argostranslate.package as packages
        import ctranslate2
        import sentencepiece
    except ImportError as exc:  # pragma: no cover
        raise TranslationUnavailable(
            "Translation needs argostranslate. Install with: pip install argostranslate"
        ) from exc

    from pathlib import Path

    installed = [p for p in packages.get_installed_packages()
                 if p.from_code == source and p.to_code == target]
    if not installed:
        raise TranslationUnavailable(
            f"No offline {source}->{target} model installed. "
            "Run: tender-radar install-translation"
        )
    root = Path(str(installed[0].package_path))
    processor = sentencepiece.SentencePieceProcessor(str(root / "sentencepiece.model"))
    # Driving CTranslate2 directly avoids Argos' runtime stanza download.
    translator = ctranslate2.Translator(str(root / "model"), device="cpu")
    logger.info("loaded offline %s->%s model from %s", source, target, root)
    return processor, translator


def _argos_translate(chunks: list[str], source: str, target: str) -> list[str]:
    processor, translator = _argos_engine(source, target)
    encoded = [processor.encode(chunk, out_type=str) for chunk in chunks]
    results = translator.translate_batch(encoded, max_batch_size=16, beam_size=2)
    return [processor.decode(result.hypotheses[0]) for result in results]


def _llm_translate(chunks: list[str], options: TranslationOptions) -> list[str]:
    from langchain_core.messages import HumanMessage, SystemMessage
    from langchain_openai import ChatOpenAI

    model = ChatOpenAI(model=options.model, temperature=0)
    system = (
        f"Translate {options.source_lang} public-procurement text into "
        f"{options.target_lang}. Preserve numbers, dates, currency amounts, codes and "
        "URLs exactly. Use standard procurement terminology. Reply with the "
        "translation only, one line per input line."
    )
    joined = "\n".join(chunks)
    response = model.invoke([SystemMessage(content=system), HumanMessage(content=joined)])
    lines = str(response.content).splitlines()
    return lines if len(lines) == len(chunks) else [str(response.content)] * len(chunks)


def translate_text(text: str | None, options: TranslationOptions) -> str | None:
    """Translate one string. Returns the input unchanged when disabled or empty."""
    if not text or not text.strip() or not options.enabled or options.backend == "none":
        return text

    prepared = _apply_phrases(text)
    # A glossary hit is itself evidence the text is Italian.
    if options.source_lang == "it" and prepared == text and not looks_italian(text):
        return text
    if options.backend == "glossary":
        return prepared

    # Case-normalise shouty titles; the model mistranslates ALL-CAPS badly.
    restore_upper = _mostly_upper(prepared)
    if restore_upper:
        prepared = prepared.capitalize()

    chunks = [chunk for chunk in _SENTENCE.split(prepared) if chunk.strip()]
    if not chunks:
        return text

    try:
        if options.backend == "llm":
            translated = _llm_translate(chunks, options)
        else:
            translated = _argos_translate(chunks, options.source_lang, options.target_lang)
    except TranslationUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 - never lose the original text
        logger.warning("translation failed, keeping source text: %s", exc)
        return text

    result = " ".join(part.strip() for part in translated if part.strip())
    # Italian-flagged sources also publish English titles; if the model changed
    # nothing but the casing, keep the original rather than degrade it.
    if _fingerprint(result) == _fingerprint(text):
        return text
    return result


def translate_markdown(text: str | None, options: TranslationOptions) -> str | None:
    """Translate a Markdown summary, leaving table rows and URLs intact."""
    if not text or not options.enabled or options.backend == "none":
        return text
    out: list[str] = []
    for line in text.splitlines():
        if not line.strip() or _MARKDOWN_SKIP.match(line):
            out.append(_translate_table_row(line, options))
            continue
        bold = _LEADING_BOLD.match(line)
        if bold:
            # Translating the whole line lets the model eat the ** markers.
            indent, label, rest = bold.groups()
            label_en = translate_text(label, options) or label
            rest_en = translate_text(rest.strip(), options) or rest.strip()
            out.append(f"{indent}**{label_en}** {rest_en}".rstrip())
            continue
        out.append(translate_text(line, options) or line)
    return "\n".join(out)


def _translate_table_row(line: str, options: TranslationOptions) -> str:
    """Translate only the value cell of a ``| Field | Value |`` row."""
    if not line.strip().startswith("|"):
        return line
    cells = line.split("|")
    if len(cells) < 4:
        return line
    value = cells[2].strip()
    if not value or value.startswith("---") or not _WORD.search(value):
        return line
    if value.lower() in {"field", "value"}:
        return line
    cells[2] = f" {translate_text(value, options) or value} "
    return "|".join(cells)


def needs_translation(language: str | None, options: TranslationOptions) -> bool:
    if not options.enabled or options.backend == "none":
        return False
    return (language or options.source_lang).lower().startswith(options.source_lang)


def available_backends() -> Iterable[str]:
    return ("none", "glossary", "argos", "llm")


def cache_key(text: str, options: TranslationOptions) -> str:
    import hashlib

    payload = f"{options.backend}|{options.source_lang}|{options.target_lang}|{text}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:24]


def translate_cached(conn, text: str | None, options: TranslationOptions,
                     markdown: bool = False, refresh: bool = False) -> str | None:
    """Translate with a SQLite-backed cache so re-runs cost nothing."""
    if not text or not text.strip() or not options.enabled or options.backend == "none":
        return text

    from . import db

    key = cache_key(("md:" if markdown else "") + text, options)
    if not refresh:
        hit = db.cached_translation(conn, key)
        if hit is not None:
            return hit

    result = (translate_markdown(text, options) if markdown
              else translate_text(text, options))
    if result:
        db.store_translation(
            conn, key, text, result,
            source_lang=options.source_lang, target_lang=options.target_lang,
            backend=options.backend,
        )
    return result
