"""Graph nodes: fetch -> parse -> normalize -> enrich -> emit, then persist/report."""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import Send

from .. import db
from ..adapters import get_adapter
from ..adapters.base import FetchResult
from ..config import AppConfig, SourceConfig
from ..models import RawRecord, Tender, TenderStatus, normalize_record, utcnow_iso
from ..parsers import get_parser
from .state import ScanState, SourceState

logger = logging.getLogger(__name__)

_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")


def _app_config(config: RunnableConfig) -> AppConfig:
    app_config = (config or {}).get("configurable", {}).get("app_config")
    if app_config is None:
        raise RuntimeError("app_config missing from RunnableConfig['configurable']")
    return app_config


def _source_of(state: SourceState) -> SourceConfig:
    return SourceConfig.model_validate(state["source"])


def _write_snapshot(app_config: AppConfig, run_id: str, fetch: FetchResult) -> str | None:
    if not app_config.app.keep_raw_snapshots:
        return None
    directory = Path(app_config.app.snapshot_dir) / _SAFE_NAME.sub("_", fetch.source_id)
    directory.mkdir(parents=True, exist_ok=True)
    suffix = "json" if "json" in (fetch.content_type or "") else "html"
    path = directory / f"{run_id}.{suffix}"
    path.write_text(fetch.text, encoding="utf-8")
    return str(path)


# --------------------------------------------------------------------------- #
# Parent graph
# --------------------------------------------------------------------------- #

def load_sources(state: ScanState, config: RunnableConfig) -> dict[str, Any]:
    app_config = _app_config(config)
    selected = app_config.select(state.get("source_ids"))
    logger.info("Run %s: %d source(s) selected", state["run_id"], len(selected))
    return {
        "sources": [s.model_dump() for s in selected],
        "started_at": state.get("started_at") or utcnow_iso(),
    }


def route_sources(state: ScanState) -> list[Send] | str:
    sources = state.get("sources") or []
    if not sources:
        return "persist"
    return [
        Send(
            "scan_source",
            {
                "run_id": state["run_id"],
                "source": source,
                "dry_run": state.get("dry_run", False),
                "raw_records": [],
                "tenders": [],
                "error": None,
            },
        )
        for source in sources
    ]


def persist(state: ScanState, config: RunnableConfig) -> dict[str, Any]:
    app_config = _app_config(config)
    results = state.get("results") or []
    run_id = state["run_id"]

    if state.get("dry_run"):
        logger.info("Run %s: dry-run, skipping persistence", run_id)
        return {"persistence": {"skipped": True}}

    totals = {"new": 0, "updated": 0, "unchanged": 0, "delisted": 0}
    with db.session(app_config.app.database_path) as conn:
        db.register_sources(conn, app_config.select(include_disabled=True))
        for result in results:
            source_id = result["source_id"]
            counts = {"new": 0, "updated": 0, "unchanged": 0}
            seen_uids: set[str] = set()

            for payload in result.get("tenders", []):
                tender = Tender.model_validate(payload)
                seen_uids.add(tender.uid)
                counts[db.upsert_tender(conn, tender, run_id)] += 1

            delisted = 0
            if result.get("status") == "ok" and seen_uids:
                delisted = db.mark_missing(conn, source_id, seen_uids, run_id)

            for key in counts:
                totals[key] += counts[key]
            totals["delisted"] += delisted
            result["counts"] = {**counts, "delisted": delisted}

            db.record_run(
                conn,
                run_id,
                source_id,
                started_at=result.get("started_at"),
                finished_at=result.get("finished_at"),
                status=result.get("status"),
                items_found=len(result.get("tenders", [])),
                new_count=counts["new"],
                updated_count=counts["updated"],
                unchanged_count=counts["unchanged"],
                active_count=result.get("active_count", 0),
                error=result.get("error"),
            )

    logger.info("Run %s persisted: %s", run_id, totals)
    return {"persistence": totals}


def report(state: ScanState) -> dict[str, Any]:
    results = state.get("results") or []
    summary = {
        "run_id": state["run_id"],
        "started_at": state.get("started_at"),
        "finished_at": utcnow_iso(),
        "sources_scanned": len(results),
        "sources_failed": sum(1 for r in results if r.get("status") != "ok"),
        "tenders_found": sum(len(r.get("tenders", [])) for r in results),
        "active_found": sum(r.get("active_count", 0) for r in results),
        "persistence": state.get("persistence", {}),
        "sources": [
            {
                "source_id": r["source_id"],
                "source_name": r.get("source_name"),
                "status": r.get("status"),
                "items": len(r.get("tenders", [])),
                "active": r.get("active_count", 0),
                "counts": r.get("counts", {}),
                "duration_s": r.get("duration_s"),
                "strategy": r.get("strategy"),
                "error": r.get("error"),
            }
            for r in results
        ],
    }
    return {"summary": summary}


# --------------------------------------------------------------------------- #
# Per-source subgraph
# --------------------------------------------------------------------------- #

def fetch_source(state: SourceState, config: RunnableConfig) -> dict[str, Any]:
    app_config = _app_config(config)
    source = _source_of(state)
    started_at = utcnow_iso()
    started = time.perf_counter()
    adapter = None
    try:
        adapter = get_adapter(source.adapter, app_config.app)
        result = adapter.fetch(source)
        snapshot = _write_snapshot(app_config, state["run_id"], result)
        logger.info(
            "[%s] fetched %d chars via %s (%.1fs)",
            source.id, len(result.text), result.meta.get("strategy", source.adapter),
            time.perf_counter() - started,
        )
        payload = result.model_dump()
        payload["meta"] = {**result.meta, "snapshot": snapshot}
        return {"fetch": payload, "stage": "fetched", "started_at": started_at,
                "duration_s": round(time.perf_counter() - started, 2)}
    except Exception as exc:  # noqa: BLE001 - one bad source must not kill the run
        logger.error("[%s] fetch failed: %s", source.id, exc)
        return {"fetch": None, "error": f"fetch: {exc}", "stage": "fetch_failed",
                "started_at": started_at, "duration_s": round(time.perf_counter() - started, 2)}
    finally:
        if adapter is not None:
            adapter.close()


def parse_source(state: SourceState) -> dict[str, Any]:
    if state.get("error"):
        return {}
    source = _source_of(state)
    try:
        fetch = FetchResult.model_validate(state["fetch"])
        records = get_parser(source.parser).parse(fetch, source)
        logger.info("[%s] parsed %d record(s)", source.id, len(records))
        return {"raw_records": [r.model_dump() for r in records], "stage": "parsed"}
    except Exception as exc:  # noqa: BLE001
        logger.error("[%s] parse failed: %s", source.id, exc)
        return {"error": f"parse: {exc}", "stage": "parse_failed"}


def normalize_source(state: SourceState) -> dict[str, Any]:
    if state.get("error"):
        return {}
    source = _source_of(state)
    today = datetime.now(timezone.utc).date()
    tenders: list[dict[str, Any]] = []
    seen: set[str] = set()
    dropped = 0

    for payload in state.get("raw_records", []):
        tender = normalize_record(
            RawRecord.model_validate(payload),
            source_name=source.name,
            language=source.language,
            today=today,
        )
        if tender is None:
            dropped += 1
            continue
        if tender.uid in seen:
            continue  # same tender listed twice on the page
        seen.add(tender.uid)
        tenders.append(tender.model_dump(mode="json"))

    if dropped:
        logger.warning("[%s] dropped %d record(s) without a usable title", source.id, dropped)
    return {"tenders": tenders, "stage": "normalized"}


def enrich_source(state: SourceState, config: RunnableConfig) -> dict[str, Any]:
    """Optional LLM pass for tenders the keyword classifier could not categorise."""
    if state.get("error"):
        return {}
    app_config = _app_config(config)
    llm_options = app_config.app.enrichment.llm
    tenders = state.get("tenders", [])
    pending = [t for t in tenders if not t.get("category")]
    if not llm_options.enabled or not pending:
        return {}

    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        from langchain_openai import ChatOpenAI

        model = ChatOpenAI(model=llm_options.model, temperature=0)
        labels = (
            "drilling_wells, subsea_marine, construction_epc, engineering, logistics, "
            "maintenance, it_digital, facilities_services, hr_training, supply_materials, other"
        )
        for tender in pending:
            response = model.invoke([
                SystemMessage(content=f"Classify the procurement opportunity into exactly one of: {labels}. Reply with the label only."),
                HumanMessage(content=f"{tender['title']}\n{tender.get('description') or ''}"),
            ])
            label = str(response.content).strip().lower()
            if label and label != "other":
                tender["category"] = label
    except Exception as exc:  # noqa: BLE001 - enrichment is best-effort
        logger.warning("[%s] LLM enrichment skipped: %s", state["source"].get("id"), exc)
        return {}
    return {"tenders": tenders, "stage": "enriched"}


def emit_result(state: SourceState) -> dict[str, Any]:
    source = _source_of(state)
    tenders = state.get("tenders", [])
    fetch_meta = (state.get("fetch") or {}).get("meta", {})
    result = {
        "source_id": source.id,
        "source_name": source.name,
        "adapter": source.adapter,
        "parser": source.parser,
        "status": "failed" if state.get("error") else "ok",
        "error": state.get("error"),
        "stage": state.get("stage"),
        "strategy": fetch_meta.get("strategy"),
        "snapshot": fetch_meta.get("snapshot"),
        "tenders": tenders,
        "active_count": sum(1 for t in tenders if t.get("status") == TenderStatus.ACTIVE.value),
        "started_at": state.get("started_at"),
        "duration_s": state.get("duration_s"),
        "finished_at": utcnow_iso(),
    }
    return {"results": [result]}
