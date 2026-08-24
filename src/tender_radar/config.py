"""YAML-backed configuration.

Adding a new portal means adding a block to ``config/sources.yaml`` - the
adapter and parser are looked up by name at runtime.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

DEFAULT_CONFIG_PATH = Path("config/sources.yaml")


class HttpOptions(BaseModel):
    method: str = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    params: dict[str, str] = Field(default_factory=dict)
    timeout: int = 30
    verify_tls: bool = True
    max_retries: int = 3


class BrowserOptions(BaseModel):
    headless: bool = True
    locale: str = "en-US"
    #: Bot defences fingerprint the UA against the real browser build, so this
    #: defaults to a realistic Chrome UA rather than the app's crawler UA.
    user_agent: str | None = None
    wait_until: Literal["load", "domcontentloaded", "networkidle", "commit"] = "networkidle"
    wait_for_selector: str | None = None
    wait_ms: int = 2000
    timeout_ms: int = 60000
    accept_cookies_selectors: list[str] = Field(default_factory=list)
    #: Clicked in order after load, e.g. the portal's own "Search" button. This
    #: lets the site issue its own guarded request instead of us forging one.
    click_selectors: list[str] = Field(default_factory=list)
    wait_after_click_ms: int = 6000
    #: Replayed from inside the page context once the page has loaded. This is
    #: what defeats bot defences that reject out-of-browser HTTP clients.
    xhr_url: str | None = None
    xhr_method: str = "GET"
    xhr_headers: dict[str, str] = Field(default_factory=dict)
    #: Substring matched against response URLs to opportunistically capture the
    #: payload from normal page traffic, used as a fallback for ``xhr_url``.
    capture_url_pattern: str | None = None


class SourceConfig(BaseModel):
    id: str
    name: str
    url: str
    adapter: Literal["http", "browser"] = "http"
    parser: str = "generic_table"
    enabled: bool = True
    org_type: str = "corporate"
    sector: str | None = None
    country: str | None = None
    language: str = "en"
    schedule: str = "0 6 * * *"
    respect_robots: bool = True
    tags: list[str] = Field(default_factory=list)
    http: HttpOptions = Field(default_factory=HttpOptions)
    browser: BrowserOptions = Field(default_factory=BrowserOptions)
    #: Free-form options handed to the parser (column hints, selectors, ...).
    parse: dict[str, Any] = Field(default_factory=dict)


class LLMOptions(BaseModel):
    enabled: bool = False
    model: str = "gpt-4o-mini"


class EnrichmentOptions(BaseModel):
    llm: LLMOptions = Field(default_factory=LLMOptions)


class OcrOptions(BaseModel):
    enabled: bool = True
    engine: str = "rapidocr"
    #: Pages with less native text than this are treated as scanned and OCR'd.
    min_chars_per_page: int = 100
    #: OCR runs at roughly 10-20s per page on CPU, so cap the work per document.
    max_pages: int = 8
    dpi: int = 200


class SummaryOptions(BaseModel):
    max_words: int = 300
    llm: LLMOptions = Field(default_factory=LLMOptions)


class DocumentOptions(BaseModel):
    enabled: bool = True
    cache_dir: str = "data/documents"
    max_download_mb: int = 40
    max_pages_per_pdf: int = 60
    max_archive_members: int = 40
    max_uncompressed_mb: int = 200
    allowed_extensions: list[str] = Field(
        default_factory=lambda: [
            ".pdf", ".docx", ".zip", ".txt", ".png", ".jpg", ".jpeg", ".tif", ".tiff",
        ]
    )
    ocr: OcrOptions = Field(default_factory=OcrOptions)
    summary: SummaryOptions = Field(default_factory=SummaryOptions)


class TranslationOptions(BaseModel):
    enabled: bool = True
    #: none | glossary (deterministic only) | argos (offline model) | llm
    backend: Literal["none", "glossary", "argos", "llm"] = "argos"
    source_lang: str = "it"
    target_lang: str = "en"
    model: str = "gpt-4o-mini"


class AppOptions(BaseModel):
    database_path: str = "data/tenders.db"
    user_agent: str = "TenderRadarBot/0.1"
    timezone: str = "UTC"
    request_delay_seconds: float = 1.0
    snapshot_dir: str = "snapshots"
    keep_raw_snapshots: bool = True
    enrichment: EnrichmentOptions = Field(default_factory=EnrichmentOptions)
    documents: DocumentOptions = Field(default_factory=DocumentOptions)
    translation: TranslationOptions = Field(default_factory=TranslationOptions)


class AppConfig(BaseModel):
    app: AppOptions = Field(default_factory=AppOptions)
    sources: list[SourceConfig] = Field(default_factory=list)
    config_path: str = str(DEFAULT_CONFIG_PATH)

    def source(self, source_id: str) -> SourceConfig:
        for src in self.sources:
            if src.id == source_id:
                return src
        raise KeyError(f"Unknown source id: {source_id}")

    def select(self, source_ids: list[str] | None = None, include_disabled: bool = False) -> list[SourceConfig]:
        chosen = self.sources
        if source_ids:
            wanted = set(source_ids)
            chosen = [s for s in chosen if s.id in wanted]
            missing = wanted - {s.id for s in chosen}
            if missing:
                raise KeyError(f"Unknown source id(s): {', '.join(sorted(missing))}")
        if not include_disabled:
            chosen = [s for s in chosen if s.enabled]
        return chosen


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path.resolve()}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    data["config_path"] = str(path)
    config = AppConfig.model_validate(data)

    seen: set[str] = set()
    for src in config.sources:
        if src.id in seen:
            raise ValueError(f"Duplicate source id in {path}: {src.id}")
        seen.add(src.id)
    return config
