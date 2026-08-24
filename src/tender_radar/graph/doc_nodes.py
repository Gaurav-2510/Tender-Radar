"""LangGraph nodes for the document pipeline: download -> extract/OCR -> summarise."""

from __future__ import annotations

import hashlib
import logging
import time
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import Send

from .. import db
from ..documents import extract_documents, fetch_document, summarize_tender
from ..models import utcnow_iso
from .nodes import _app_config
from .state import DocumentScanState, DocumentState

logger = logging.getLogger(__name__)


def _doc_id(uid: str, url: str, member_path: str | None) -> str:
    return hashlib.sha1(f"{uid}|{url}|{member_path or ''}".encode("utf-8")).hexdigest()[:24]


def select_tenders(state: DocumentScanState, config: RunnableConfig) -> dict[str, Any]:
    app_config = _app_config(config)
    with db.session(app_config.app.database_path) as conn:
        rows = db.tenders_needing_documents(
            conn,
            status=state.get("status"),
            source_id=state.get("source_id"),
            uid=state.get("uid"),
            force=state.get("force", False),
            limit=state.get("limit", 20),
        )
    targets = [dict(row) for row in rows]
    logger.info("Doc run %s: %d tender(s) with documents to process",
                state["run_id"], len(targets))
    return {"targets": targets}


def route_targets(state: DocumentScanState) -> list[Send] | str:
    targets = state.get("targets") or []
    if not targets:
        return "report_documents"
    return [
        Send("process_tender_docs", {"run_id": state["run_id"], "tender": target})
        for target in targets
    ]


def download_docs(state: DocumentState, config: RunnableConfig) -> dict[str, Any]:
    app_config = _app_config(config)
    tender = state["tender"]
    started = time.perf_counter()
    try:
        fetched = fetch_document(tender["doc_url"], app_config.app)
    except Exception as exc:  # noqa: BLE001 - one bad attachment must not stop the run
        logger.error("[%s] download failed: %s", tender["uid"][:10], exc)
        return {"error": f"download: {exc}", "documents": []}
    return {
        "fetched": {
            "url": fetched.url, "filename": fetched.filename,
            "content_type": fetched.content_type, "sha256": fetched.sha256,
            "cache_path": fetched.cache_path, "byte_size": len(fetched.data),
        },
        "blob": fetched.data,
        "duration_s": round(time.perf_counter() - started, 2),
    }


def extract_docs(state: DocumentState, config: RunnableConfig) -> dict[str, Any]:
    if state.get("error"):
        return {}
    app_config = _app_config(config)
    tender = state["tender"]
    fetched_meta = state["fetched"]

    from ..documents.fetch import FetchedFile

    fetched = FetchedFile(
        url=fetched_meta["url"], filename=fetched_meta["filename"],
        content_type=fetched_meta["content_type"], data=state["blob"],
        sha256=fetched_meta["sha256"], cache_path=fetched_meta["cache_path"],
    )

    started = time.perf_counter()
    try:
        extracted = extract_documents(fetched, app_config.app.documents)
    except Exception as exc:  # noqa: BLE001
        logger.error("[%s] extraction failed: %s", tender["uid"][:10], exc)
        return {"error": f"extract: {exc}", "documents": []}

    documents = [
        {
            "doc_id": _doc_id(tender["uid"], fetched.url, item.member_path),
            "uid": tender["uid"],
            "source_id": tender.get("source_id"),
            "url": fetched.url,
            "filename": item.filename,
            "member_path": item.member_path,
            "content_type": fetched.content_type,
            "byte_size": item.byte_size or fetched_meta["byte_size"],
            "sha256": fetched.sha256,
            "page_count": item.page_count,
            "char_count": item.char_count,
            "ocr_pages": item.ocr_pages,
            "extraction": item.extraction,
            "body": item.text,
            "cache_path": fetched.cache_path,
            "error": item.error,
            "fetched_at": utcnow_iso(),
        }
        for item in extracted
    ]
    ocr_pages = sum(d["ocr_pages"] for d in documents)
    logger.info(
        "[%s] %s -> %d file(s), %d chars, %d OCR page(s) in %.1fs",
        tender["uid"][:10], fetched.filename, len(documents),
        sum(d["char_count"] for d in documents), ocr_pages,
        time.perf_counter() - started,
    )
    return {"documents": documents, "blob": b""}


def summarize_docs(state: DocumentState, config: RunnableConfig) -> dict[str, Any]:
    if state.get("error"):
        return {}
    app_config = _app_config(config)
    tender = state["tender"]
    bodies = [(d["member_path"] or d["filename"], d["body"] or "")
              for d in state.get("documents", [])]
    try:
        summary = summarize_tender(tender, bodies, app_config.app.documents.summary)
    except Exception as exc:  # noqa: BLE001
        logger.error("[%s] summarisation failed: %s", tender["uid"][:10], exc)
        return {"error": f"summarize: {exc}"}
    summary["ocr_pages"] = sum(d["ocr_pages"] for d in state.get("documents", []))
    return {"summary": summary}


def emit_document_result(state: DocumentState) -> dict[str, Any]:
    tender = state["tender"]
    documents = state.get("documents", [])
    return {
        "results": [{
            "uid": tender["uid"],
            "title": tender.get("title"),
            "source_id": tender.get("source_id"),
            "url": tender.get("doc_url"),
            "status": "failed" if state.get("error") else "ok",
            "error": state.get("error"),
            "documents": documents,
            "summary": state.get("summary"),
            "char_count": sum(d["char_count"] for d in documents),
            "ocr_pages": sum(d["ocr_pages"] for d in documents),
            "duration_s": state.get("duration_s"),
        }]
    }


def persist_documents(state: DocumentScanState, config: RunnableConfig) -> dict[str, Any]:
    app_config = _app_config(config)
    results = state.get("results") or []
    totals = {"documents": 0, "summaries": 0, "ocr_pages": 0, "failed": 0}

    with db.session(app_config.app.database_path) as conn:
        for result in results:
            if result["status"] != "ok":
                totals["failed"] += 1
            for document in result.get("documents", []):
                db.upsert_document(conn, document)
                totals["documents"] += 1
            totals["ocr_pages"] += result.get("ocr_pages", 0)
            if result.get("summary"):
                db.save_summary(conn, result["uid"], result["summary"])
                totals["summaries"] += 1
    return {"persistence": totals}


def report_documents(state: DocumentScanState) -> dict[str, Any]:
    results = state.get("results") or []
    return {"summary": {
        "run_id": state["run_id"],
        "finished_at": utcnow_iso(),
        "tenders_processed": len(results),
        "tenders_failed": sum(1 for r in results if r["status"] != "ok"),
        "documents": sum(len(r.get("documents", [])) for r in results),
        "ocr_pages": sum(r.get("ocr_pages", 0) for r in results),
        "characters": sum(r.get("char_count", 0) for r in results),
        "persistence": state.get("persistence", {}),
        "items": [
            {
                "uid": r["uid"], "title": r.get("title"), "status": r["status"],
                "documents": len(r.get("documents", [])), "ocr_pages": r.get("ocr_pages", 0),
                "chars": r.get("char_count", 0),
                "method": (r.get("summary") or {}).get("method"),
                "words": (r.get("summary") or {}).get("word_count"),
                "error": r.get("error"),
            }
            for r in results
        ],
    }}
