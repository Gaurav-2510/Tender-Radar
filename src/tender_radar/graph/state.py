"""Graph state channels.

``results`` is shared between the per-source subgraph and the parent graph and
uses an additive reducer, which is what lets the fan-out branches merge safely.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class SourceState(TypedDict, total=False):
    run_id: str
    source: dict[str, Any]          # serialized SourceConfig
    dry_run: bool
    started_at: str
    duration_s: float
    fetch: dict[str, Any] | None
    raw_records: list[dict[str, Any]]
    tenders: list[dict[str, Any]]
    error: str | None
    stage: str
    results: Annotated[list[dict[str, Any]], operator.add]


class SourceOutput(TypedDict):
    """Only channel the subgraph publishes upward.

    Without this, every parallel branch would also write back ``run_id``,
    ``dry_run`` and ``started_at``, which LangGraph rejects as concurrent
    updates to a non-reducer channel.
    """

    results: Annotated[list[dict[str, Any]], operator.add]


class ScanState(TypedDict, total=False):
    run_id: str
    started_at: str
    source_ids: list[str] | None
    dry_run: bool
    sources: list[dict[str, Any]]
    results: Annotated[list[dict[str, Any]], operator.add]
    persistence: dict[str, Any]
    summary: dict[str, Any]


class DocumentState(TypedDict, total=False):
    run_id: str
    tender: dict[str, Any]
    fetched: dict[str, Any] | None
    blob: bytes
    documents: list[dict[str, Any]]
    summary: dict[str, Any] | None
    error: str | None
    duration_s: float
    results: Annotated[list[dict[str, Any]], operator.add]


class DocumentOutput(TypedDict):
    results: Annotated[list[dict[str, Any]], operator.add]


class DocumentScanState(TypedDict, total=False):
    run_id: str
    status: str | None
    source_id: str | None
    uid: str | None
    force: bool
    limit: int
    targets: list[dict[str, Any]]
    results: Annotated[list[dict[str, Any]], operator.add]
    persistence: dict[str, Any]
    summary: dict[str, Any]
