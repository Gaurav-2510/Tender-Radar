"""Adapter contract.

The two PoC sources need fundamentally different transports (plain HTTP vs a
real browser to get past bot defence), so the transport is abstracted here and
selected per source by config. Parsers never know how the bytes arrived.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field

from ..config import AppOptions, SourceConfig
from ..models import utcnow_iso


class FetchError(RuntimeError):
    """Raised when a source could not be retrieved."""


class FetchResult(BaseModel):
    source_id: str
    url: str
    status_code: int | None = None
    content_type: str | None = None
    text: str = ""
    fetched_at: str = Field(default_factory=utcnow_iso)
    meta: dict[str, Any] = Field(default_factory=dict)

    def json_data(self) -> Any | None:
        """Parse ``text`` as JSON, tolerating a wrong/missing content-type."""
        body = self.text.strip()
        if not body or body[0] not in "[{":
            return None
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return None


class Adapter(ABC):
    name: str = "base"

    def __init__(self, app: AppOptions) -> None:
        self.app = app

    @abstractmethod
    def fetch(self, source: SourceConfig) -> FetchResult:
        """Retrieve the raw listing payload for ``source``."""

    def close(self) -> None:  # pragma: no cover - optional hook
        return None
