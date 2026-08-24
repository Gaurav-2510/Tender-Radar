"""Tender document acquisition, text extraction, OCR and summarisation."""

from .fetch import DocumentFetchError, fetch_document
from .extract import ExtractedDocument, extract_documents
from .summarize import KEY_DETAIL_LABELS, summarize_tender

__all__ = [
    "DocumentFetchError",
    "fetch_document",
    "ExtractedDocument",
    "extract_documents",
    "summarize_tender",
    "KEY_DETAIL_LABELS",
]
