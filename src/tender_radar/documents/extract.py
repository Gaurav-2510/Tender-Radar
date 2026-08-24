"""Turn a downloaded attachment into text.

PDFs are read via their native text layer first; only pages that come back
near-empty are rasterised and OCR'd, because OCR costs 10-20s per page on CPU.
Archives are expanded in memory with member/size caps to avoid zip bombs.
"""

from __future__ import annotations

import io
import logging
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from ..config import DocumentOptions
from .fetch import FetchedFile
from .ocr import OcrUnavailable, ocr_image

logger = logging.getLogger(__name__)

_WS = re.compile(r"[ \t]+")
_BLANK_LINES = re.compile(r"\n{3,}")


@dataclass(slots=True)
class ExtractedDocument:
    filename: str
    member_path: str | None
    text: str = ""
    page_count: int = 0
    ocr_pages: int = 0
    extraction: str = "unknown"
    byte_size: int = 0
    error: str | None = None
    meta: dict = field(default_factory=dict)

    @property
    def char_count(self) -> int:
        return len(self.text)


def _clean(text: str) -> str:
    return _BLANK_LINES.sub("\n\n", _WS.sub(" ", text)).strip()


def _extract_pdf(data: bytes, name: str, options: DocumentOptions) -> ExtractedDocument:
    import pymupdf

    document = ExtractedDocument(filename=Path(name).name, member_path=name,
                                 byte_size=len(data))
    try:
        pdf = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # noqa: BLE001 - corrupt/encrypted files are common
        document.error = f"pdf open failed: {exc}"
        document.extraction = "failed"
        return document

    if pdf.needs_pass:
        document.error = "password protected"
        document.extraction = "failed"
        return document

    ocr_options = options.ocr
    pages, native_used, ocr_budget = [], 0, ocr_options.max_pages

    for index, page in enumerate(pdf):
        if index >= options.max_pages_per_pdf:
            document.meta["truncated_at_page"] = options.max_pages_per_pdf
            break

        # sort=True restores reading order in the multi-column layouts these
        # announcements use; without it labels and values interleave.
        text = page.get_text("text", sort=True).strip()
        if len(text) >= ocr_options.min_chars_per_page:
            native_used += 1
            pages.append(text)
            continue

        if not ocr_options.enabled or ocr_budget <= 0:
            pages.append(text)
            continue

        try:
            pixmap = page.get_pixmap(dpi=ocr_options.dpi)
            recognised = ocr_image(pixmap.tobytes("png"), ocr_options.engine)
        except OcrUnavailable as exc:
            document.meta["ocr_error"] = str(exc)
            pages.append(text)
            continue
        except Exception as exc:  # noqa: BLE001
            logger.warning("OCR failed on %s page %d: %s", name, index + 1, exc)
            pages.append(text)
            continue

        ocr_budget -= 1
        if len(recognised) > len(text):
            document.ocr_pages += 1
            pages.append(recognised)
        else:
            pages.append(text)

    document.page_count = pdf.page_count
    document.text = _clean("\n\n".join(pages))
    if document.ocr_pages and native_used:
        document.extraction = "mixed"
    elif document.ocr_pages:
        document.extraction = "ocr"
    else:
        document.extraction = "native"
    return document


def _extract_docx(data: bytes, name: str) -> ExtractedDocument:
    document = ExtractedDocument(filename=Path(name).name, member_path=name,
                                 byte_size=len(data), extraction="docx")
    try:
        import docx

        parsed = docx.Document(io.BytesIO(data))
        parts = [p.text for p in parsed.paragraphs]
        for table in parsed.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text.strip() for cell in row.cells))
        document.text = _clean("\n".join(parts))
    except Exception as exc:  # noqa: BLE001
        document.error = f"docx parse failed: {exc}"
        document.extraction = "failed"
    return document


def _extract_image(data: bytes, name: str, options: DocumentOptions) -> ExtractedDocument:
    document = ExtractedDocument(filename=Path(name).name, member_path=name,
                                 byte_size=len(data), extraction="ocr", page_count=1)
    if not options.ocr.enabled:
        document.extraction = "skipped"
        return document
    try:
        document.text = _clean(ocr_image(data, options.ocr.engine))
        document.ocr_pages = 1
    except Exception as exc:  # noqa: BLE001
        document.error = f"ocr failed: {exc}"
        document.extraction = "failed"
    return document


def _extract_text(data: bytes, name: str) -> ExtractedDocument:
    return ExtractedDocument(
        filename=Path(name).name, member_path=name, byte_size=len(data),
        extraction="text", text=_clean(data.decode("utf-8", errors="replace")),
    )


def _extract_one(data: bytes, name: str, options: DocumentOptions) -> ExtractedDocument | None:
    suffix = Path(name).suffix.lower()
    if suffix == ".pdf" or data[:4] == b"%PDF":
        return _extract_pdf(data, name, options)
    if suffix == ".docx":
        return _extract_docx(data, name)
    if suffix in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
        return _extract_image(data, name, options)
    if suffix in (".txt", ".csv"):
        return _extract_text(data, name)
    return None


def _expand_archive(data: bytes, options: DocumentOptions) -> list[tuple[str, bytes]]:
    members: list[tuple[str, bytes]] = []
    budget = options.max_uncompressed_mb * 1024 * 1024
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist()[: options.max_archive_members]:
            if info.is_dir():
                continue
            if Path(info.filename).suffix.lower() not in options.allowed_extensions:
                continue
            if info.file_size > budget:
                logger.warning("skipping oversized archive member %s", info.filename)
                continue
            budget -= info.file_size
            try:
                members.append((info.filename, archive.read(info)))
            except Exception as exc:  # noqa: BLE001
                logger.warning("could not read %s: %s", info.filename, exc)
    return members


def extract_documents(fetched: FetchedFile, options: DocumentOptions) -> list[ExtractedDocument]:
    """Expand an attachment into one extracted document per readable file."""
    if fetched.data[:2] == b"PK" and Path(fetched.filename).suffix.lower() == ".zip":
        results: list[ExtractedDocument] = []
        try:
            members = _expand_archive(fetched.data, options)
        except zipfile.BadZipFile as exc:
            return [ExtractedDocument(filename=fetched.filename, member_path=None,
                                      extraction="failed", error=f"bad archive: {exc}")]
        for member_name, member_data in members:
            extracted = _extract_one(member_data, member_name, options)
            if extracted is not None:
                results.append(extracted)
        if not results:
            return [ExtractedDocument(filename=fetched.filename, member_path=None,
                                      extraction="empty",
                                      error="archive held no readable documents")]
        return results

    single = _extract_one(fetched.data, fetched.filename, options)
    if single is None:
        return [ExtractedDocument(
            filename=fetched.filename, member_path=None, extraction="unsupported",
            byte_size=len(fetched.data),
            error=f"unsupported file type: {Path(fetched.filename).suffix or 'none'}",
        )]
    return [single]
