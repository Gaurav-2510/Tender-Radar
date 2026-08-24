"""Tender Radar command line interface."""

from __future__ import annotations

import csv
import json
import logging
import os
import sys
from pathlib import Path
from typing import Optional

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from . import db
from .config import DEFAULT_CONFIG_PATH, load_config
from .pipeline import run_scan
from .search import search_tenders

app = typer.Typer(help="Monitor tender / procurement portals and keep a searchable history.")
console = Console()

ConfigOption = typer.Option(str(DEFAULT_CONFIG_PATH), "--config", "-c", help="Path to sources.yaml")


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)


@app.callback()
def main(verbose: bool = typer.Option(False, "--verbose", "-v", help="Debug logging")) -> None:
    load_dotenv()
    _setup_logging(verbose)


@app.command("list-sources")
def list_sources(config: str = ConfigOption) -> None:
    """Show every configured portal."""
    cfg = load_config(config)
    table = Table(title=f"Configured sources ({cfg.config_path})")
    for column in ("id", "name", "adapter", "parser", "org type", "country", "schedule", "enabled"):
        table.add_column(column, overflow="fold")
    for source in cfg.sources:
        table.add_row(
            source.id, source.name, source.adapter, source.parser, source.org_type,
            source.country or "-", source.schedule, "yes" if source.enabled else "no",
        )
    console.print(table)


@app.command("init-db")
def init_db(config: str = ConfigOption) -> None:
    """Create the database schema and register configured sources."""
    cfg = load_config(config)
    with db.session(cfg.app.database_path) as conn:
        db.register_sources(conn, cfg.select(include_disabled=True))
    console.print(f"[green]Database ready:[/green] {Path(cfg.app.database_path).resolve()}")


@app.command()
def scan(
    config: str = ConfigOption,
    source: Optional[list[str]] = typer.Option(None, "--source", "-s", help="Limit to source id(s)"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Scan without writing to the database"),
    show: bool = typer.Option(False, "--show", help="Print the tenders found in this run"),
) -> None:
    """Run one scan across the configured portals."""
    cfg = load_config(config)
    summary = run_scan(cfg, list(source) if source else None, dry_run=dry_run)

    table = Table(title=f"Scan {summary.get('run_id')}")
    for column in ("source", "status", "items", "active", "new", "updated", "unchanged", "strategy", "sec"):
        table.add_column(column, overflow="fold")
    for row in summary.get("sources", []):
        counts = row.get("counts", {})
        status_style = "green" if row["status"] == "ok" else "red"
        table.add_row(
            row["source_id"],
            f"[{status_style}]{row['status']}[/{status_style}]",
            str(row["items"]), str(row["active"]),
            str(counts.get("new", "-")), str(counts.get("updated", "-")), str(counts.get("unchanged", "-")),
            row.get("strategy") or "-",
            f"{row.get('duration_s') or 0:.1f}",
        )
    console.print(table)

    for row in summary.get("sources", []):
        if row.get("error"):
            console.print(f"[red]{row['source_id']}[/red]: {row['error']}")

    if show and not dry_run:
        _print_results(cfg.app.database_path, summary)

    if summary.get("sources_failed"):
        raise typer.Exit(code=1)


def _print_results(db_path: str, summary: dict) -> None:
    with db.session(db_path) as conn:
        for row in summary.get("sources", []):
            rows = search_tenders(conn, source_id=row["source_id"], limit=200)
            if not rows:
                continue
            table = Table(title=row["source_id"])
            for column in ("title", "issuing entity", "published", "closing", "status"):
                table.add_column(column, overflow="fold")
            for item in rows:
                style = "green" if item["status"] == "ACTIVE" else "dim"
                table.add_row(
                    item["title"][:90], item["issuing_entity"] or "-",
                    item["published_date"] or "-", item["closing_date"] or "-",
                    f"[{style}]{item['status']}[/{style}]",
                )
            console.print(table)


@app.command()
def search(
    query: Optional[str] = typer.Argument(None, help="Full-text query (FTS5 syntax)"),
    config: str = ConfigOption,
    source: Optional[str] = typer.Option(None, "--source", "-s"),
    status: Optional[str] = typer.Option(None, "--status", help="ACTIVE | CLOSED | UNKNOWN"),
    category: Optional[str] = typer.Option(None, "--category"),
    closing_after: Optional[str] = typer.Option(None, "--closing-after", help="YYYY-MM-DD"),
    closing_before: Optional[str] = typer.Option(None, "--closing-before", help="YYYY-MM-DD"),
    english: bool = typer.Option(False, "--english", "-e", help="Show English titles where available"),
    limit: int = typer.Option(25, "--limit", "-n"),
) -> None:
    """Search the historical tender database."""
    cfg = load_config(config)
    with db.session(cfg.app.database_path) as conn:
        rows = search_tenders(
            conn, query, source_id=source, status=status, category=category,
            closing_after=closing_after, closing_before=closing_before, limit=limit,
        )
    if not rows:
        console.print("[yellow]No matching tenders.[/yellow]")
        return
    table = Table(title=f"{len(rows)} result(s)")
    for column in ("uid", "source", "title", "issuing entity", "closing", "status", "category"):
        table.add_column(column, overflow="fold")
    for row in rows:
        title = (row.get("title_en") or row["title"]) if english else row["title"]
        table.add_row(
            row["uid"][:10], row["source_id"], title[:80],
            row["issuing_entity"] or "-", row["closing_date"] or "-",
            row["status"], row["category"] or "-",
        )
    console.print(table)


@app.command()
def history(
    uid: Optional[str] = typer.Option(None, "--uid", help="Limit to one tender"),
    config: str = ConfigOption,
    limit: int = typer.Option(30, "--limit", "-n"),
) -> None:
    """Show the tender update audit trail."""
    cfg = load_config(config)
    with db.session(cfg.app.database_path) as conn:
        rows = db.fetch_events(conn, uid, limit)
    if not rows:
        console.print("[yellow]No events recorded yet.[/yellow]")
        return
    table = Table(title="Tender events")
    for column in ("detected", "event", "source", "title", "field", "old", "new"):
        table.add_column(column, overflow="fold")
    for row in rows:
        table.add_row(
            row["detected_at"], row["event_type"], row["source_id"] or "-",
            (row["title"] or "")[:50], row["field"] or "-",
            (row["old_value"] or "-")[:40], (row["new_value"] or "-")[:40],
        )
    console.print(table)


@app.command()
def stats(config: str = ConfigOption) -> None:
    """Database summary."""
    cfg = load_config(config)
    with db.session(cfg.app.database_path) as conn:
        info = db.stats(conn)
    console.print_json(data=info)


@app.command()
def export(
    output: Path = typer.Argument(..., help="Target .csv or .json file"),
    config: str = ConfigOption,
    source: Optional[str] = typer.Option(None, "--source", "-s"),
    status: Optional[str] = typer.Option(None, "--status"),
    limit: int = typer.Option(10000, "--limit", "-n"),
) -> None:
    """Export tenders to CSV or JSON."""
    cfg = load_config(config)
    with db.session(cfg.app.database_path) as conn:
        rows = search_tenders(conn, source_id=source, status=status, limit=limit)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.suffix.lower() == ".json":
        output.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    else:
        with output.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()) if rows else ["uid"])
            writer.writeheader()
            writer.writerows(rows)
    console.print(f"[green]Wrote {len(rows)} row(s) to {output.resolve()}[/green]")


@app.command()
def docs(
    config: str = ConfigOption,
    source: Optional[str] = typer.Option(None, "--source", "-s"),
    uid: Optional[str] = typer.Option(None, "--uid", help="Process one tender by uid prefix"),
    status: Optional[str] = typer.Option("ACTIVE", "--status", help="ACTIVE | CLOSED | UNKNOWN | all"),
    limit: int = typer.Option(10, "--limit", "-n", help="Max tenders to process"),
    force: bool = typer.Option(False, "--force", help="Re-process tenders already summarised"),
) -> None:
    """Download tender documents, OCR scanned pages, and summarise them."""
    from .pipeline import run_document_scan

    cfg = load_config(config)
    summary = run_document_scan(
        cfg,
        status=None if (status or "").lower() == "all" or uid else status,
        source_id=source,
        uid=uid,
        limit=limit,
        force=force,
    )

    table = Table(title=f"Document run {summary.get('run_id')}")
    for column in ("tender", "status", "files", "OCR pages", "chars", "words", "method"):
        table.add_column(column, overflow="fold")
    for item in summary.get("items", []):
        style = "green" if item["status"] == "ok" else "red"
        table.add_row(
            (item.get("title") or item["uid"])[:60],
            f"[{style}]{item['status']}[/{style}]",
            str(item["documents"]), str(item["ocr_pages"]), f"{item['chars']:,}",
            str(item.get("words") or "-"), item.get("method") or "-",
        )
    console.print(table)
    console.print(
        f"[bold]{summary.get('documents', 0)} file(s), "
        f"{summary.get('ocr_pages', 0)} OCR page(s), "
        f"{summary.get('characters', 0):,} characters extracted[/bold]"
    )
    for item in summary.get("items", []):
        if item.get("error"):
            console.print(f"[red]{item['uid'][:10]}[/red]: {item['error']}")


@app.command()
def summary(
    uid: str = typer.Argument(..., help="Tender uid (see 'search' output)"),
    config: str = ConfigOption,
    english: bool = typer.Option(False, "--english", "-e", help="Show the English translation"),
) -> None:
    """Show the stored document summary and key details for one tender."""
    from rich.markdown import Markdown

    cfg = load_config(config)
    with db.session(cfg.app.database_path) as conn:
        row = conn.execute(
            "SELECT uid, title, title_en, issuing_entity, closing_date, status,"
            " attachment_url, detail_url FROM tenders WHERE uid LIKE ?", (f"{uid}%",),
        ).fetchone()
        if not row:
            console.print(f"[red]No tender matching uid {uid!r}[/red]")
            raise typer.Exit(code=1)
        stored = db.fetch_summary(conn, row["uid"])
        documents = db.fetch_documents(conn, row["uid"])

    heading = (row["title_en"] or row["title"]) if english else row["title"]
    console.print(f"[bold]{heading}[/bold]")
    console.print(f"{row['issuing_entity'] or '-'} · closes {row['closing_date'] or '-'}"
                  f" · {row['status']}\n")

    if not stored:
        console.print("[yellow]No summary yet. Run: tender-radar docs --force -n 1[/yellow]")
        raise typer.Exit(code=1)

    body = stored["summary_md"]
    if english:
        if stored["summary_en"]:
            body = stored["summary_en"]
        else:
            console.print("[yellow]No English summary stored. Run: tender-radar translate"
                          "[/yellow]\n")
    console.print(Markdown(body or ""))
    console.print(f"\n[dim]{stored['word_count']} words · method={stored['method']}"
                  f" · {stored['doc_count']} file(s) · {stored['ocr_pages']} OCR page(s)[/dim]")

    if documents:
        table = Table(title="Source documents")
        for column in ("file", "pages", "chars", "OCR", "extraction"):
            table.add_column(column, overflow="fold")
        for document in documents:
            table.add_row(
                (document["member_path"] or document["filename"] or "-")[-60:],
                str(document["page_count"] or "-"), f"{document['char_count'] or 0:,}",
                str(document["ocr_pages"] or 0), document["extraction"] or "-",
            )
        console.print(table)


@app.command("search-docs")
def search_docs(
    query: str = typer.Argument(..., help="Full-text query across document contents"),
    config: str = ConfigOption,
    limit: int = typer.Option(15, "--limit", "-n"),
) -> None:
    """Search inside downloaded tender documents, not just listing metadata."""
    cfg = load_config(config)
    with db.session(cfg.app.database_path) as conn:
        rows = db.search_documents(conn, query, limit)
    if not rows:
        console.print("[yellow]No document matches.[/yellow]")
        return
    table = Table(title=f"{len(rows)} document match(es)")
    for column in ("uid", "tender", "file", "match"):
        table.add_column(column, overflow="fold")
    for row in rows:
        table.add_row(
            (row["uid"] or "")[:10], (row["title"] or "-")[:45],
            (row["member_path"] or row["filename"] or "-")[-40:],
            (row["snippet"] or "").replace("\n", " ")[:120],
        )
    console.print(table)


@app.command()
def translate(
    config: str = ConfigOption,
    source: Optional[str] = typer.Option(None, "--source", "-s"),
    limit: int = typer.Option(200, "--limit", "-n"),
    force: bool = typer.Option(False, "--force", help="Re-translate rows already done"),
) -> None:
    """Translate Italian tender titles and summaries into English."""
    from . import translate as translator

    cfg = load_config(config)
    options = cfg.app.translation
    if not options.enabled or options.backend == "none":
        console.print("[yellow]Translation is disabled in config (app.translation).[/yellow]")
        raise typer.Exit(code=1)

    with db.session(cfg.app.database_path) as conn:
        rows = db.rows_needing_translation(
            conn, source_lang=options.source_lang, source_id=source,
            force=force, limit=limit,
        )
        if not rows:
            console.print("[green]Nothing to translate.[/green]")
            return

        titles = summaries = unchanged = 0
        with console.status(f"Translating {len(rows)} tender(s) via {options.backend}…"):
            for row in rows:
                try:
                    english = translator.translate_cached(
                        conn, row["title"], options, refresh=force)
                except translator.TranslationUnavailable as exc:
                    console.print(f"[red]{exc}[/red]")
                    raise typer.Exit(code=1)
                if english:
                    # Always write, so a re-run overwrites earlier, worse output.
                    db.set_title_translation(conn, row["uid"], english)
                    if english == row["title"]:
                        unchanged += 1
                    else:
                        titles += 1
                if row["summary_md"]:
                    rendered = translator.translate_cached(
                        conn, row["summary_md"], options, markdown=True, refresh=force)
                    if rendered:
                        db.set_summary_translation(conn, row["uid"], rendered)
                        summaries += 1

    console.print(f"[green]Translated {titles} title(s) and {summaries} summary(ies)"
                  f" using backend '{options.backend}'.[/green]")
    if unchanged:
        console.print(f"[dim]{unchanged} title(s) were already English, left unchanged.[/dim]")


@app.command("install-translation")
def install_translation(config: str = ConfigOption) -> None:
    """Download the offline translation model (~95 MB, one time)."""
    cfg = load_config(config)
    options = cfg.app.translation
    try:
        import argostranslate.package as packages
    except ImportError:
        console.print("[red]Run: pip install argostranslate[/red]")
        raise typer.Exit(code=1)

    installed = [p for p in packages.get_installed_packages()
                 if p.from_code == options.source_lang and p.to_code == options.target_lang]
    if installed:
        console.print(f"[green]{options.source_lang}->{options.target_lang} model "
                      f"already installed.[/green]")
        return

    with console.status("Downloading translation model…"):
        packages.update_package_index()
        match = next(
            (p for p in packages.get_available_packages()
             if p.from_code == options.source_lang and p.to_code == options.target_lang),
            None,
        )
        if match is None:
            console.print(f"[red]No {options.source_lang}->{options.target_lang} "
                          "package available.[/red]")
            raise typer.Exit(code=1)
        packages.install_from_path(match.download())
    console.print("[green]Translation model installed.[/green]")


@app.command("run-scheduler")
def run_scheduler(
    config: str = ConfigOption,
    run_now: bool = typer.Option(False, "--run-now", help="Scan once immediately, then follow the cron schedule"),
) -> None:
    """Start the cron scheduler (blocking)."""
    from .scheduler import build_scheduler

    cfg = load_config(config)
    with db.session(cfg.app.database_path) as conn:
        db.register_sources(conn, cfg.select(include_disabled=True))
    scheduler = build_scheduler(cfg, run_now=run_now)
    console.print("[green]Scheduler started.[/green] Press Ctrl+C to stop.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        console.print("[yellow]Scheduler stopped.[/yellow]")


@app.command()
def dashboard(
    config: str = ConfigOption,
    port: int = typer.Option(8501, "--port", "-p"),
) -> None:
    """Launch the Streamlit dashboard."""
    import subprocess

    script = Path(__file__).with_name("dashboard.py")
    env = {**os.environ, "TENDER_RADAR_CONFIG": str(Path(config).resolve())}
    console.print(f"[green]Starting dashboard on http://localhost:{port}[/green]")
    result = subprocess.run(
        [sys.executable, "-m", "streamlit", "run", str(script),
         "--server.port", str(port), "--server.headless", "true"],
        env=env,
        check=False,
    )
    raise typer.Exit(code=result.returncode)


@app.command("install-browsers")
def install_browsers() -> None:
    """Download the Chromium build used by the browser adapter."""
    import subprocess

    result = subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=False)
    raise typer.Exit(code=result.returncode)


if __name__ == "__main__":
    app()
