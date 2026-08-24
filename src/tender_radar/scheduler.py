"""Per-source cron scheduling.

Each source gets its own job so a slow browser-driven portal never delays a
cheap HTTP one.
"""

from __future__ import annotations

import logging

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from .config import AppConfig
from .pipeline import run_scan

logger = logging.getLogger(__name__)


def _job(app_config: AppConfig, source_id: str) -> None:
    logger.info("Scheduled scan starting for %s", source_id)
    try:
        summary = run_scan(app_config, [source_id])
        logger.info("Scheduled scan for %s finished: %s", source_id, summary.get("persistence"))
    except Exception:  # noqa: BLE001 - keep the scheduler alive
        logger.exception("Scheduled scan for %s crashed", source_id)


def build_scheduler(app_config: AppConfig, run_now: bool = False) -> BlockingScheduler:
    scheduler = BlockingScheduler(timezone=app_config.app.timezone)
    for source in app_config.select():
        scheduler.add_job(
            _job,
            trigger=CronTrigger.from_crontab(source.schedule, timezone=app_config.app.timezone),
            args=[app_config, source.id],
            id=f"scan::{source.id}",
            name=source.name,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
        logger.info("Scheduled %s (%s) with cron '%s'", source.id, source.name, source.schedule)
    if run_now:
        for source in app_config.select():
            scheduler.add_job(_job, args=[app_config, source.id], id=f"initial::{source.id}")
    return scheduler
