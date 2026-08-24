"""Entry point that wires config + graph into a single scan invocation."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from .config import AppConfig
from .graph import build_document_graph, build_scan_graph
from .models import utcnow_iso

logger = logging.getLogger(__name__)

_GRAPH = None
_DOC_GRAPH = None


def _graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_scan_graph()
    return _GRAPH


def _doc_graph():
    global _DOC_GRAPH
    if _DOC_GRAPH is None:
        _DOC_GRAPH = build_document_graph()
    return _DOC_GRAPH


def new_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


def run_scan(
    app_config: AppConfig,
    source_ids: list[str] | None = None,
    *,
    dry_run: bool = False,
    run_id: str | None = None,
) -> dict[str, Any]:
    run_id = run_id or new_run_id()
    state = {
        "run_id": run_id,
        "started_at": utcnow_iso(),
        "source_ids": source_ids,
        "dry_run": dry_run,
        "results": [],
    }
    final = _graph().invoke(
        state,
        config={
            "configurable": {"app_config": app_config},
            "recursion_limit": 100,
        },
    )
    return final.get("summary", {"run_id": run_id, "sources": []})


def run_document_scan(
    app_config: AppConfig,
    *,
    status: str | None = None,
    source_id: str | None = None,
    uid: str | None = None,
    limit: int = 20,
    force: bool = False,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Download, OCR and summarise documents for tenders that have attachments."""
    run_id = run_id or new_run_id()
    state = {
        "run_id": run_id,
        "status": status,
        "source_id": source_id,
        "uid": uid,
        "limit": limit,
        "force": force,
        "results": [],
    }
    final = _doc_graph().invoke(
        state,
        config={
            "configurable": {"app_config": app_config},
            "recursion_limit": 100,
        },
    )
    return final.get("summary", {"run_id": run_id, "items": []})
