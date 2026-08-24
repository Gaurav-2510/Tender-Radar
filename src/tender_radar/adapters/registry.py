"""Adapter lookup by config name."""

from __future__ import annotations

from typing import Callable

from ..config import AppOptions
from .base import Adapter
from .browser_adapter import BrowserAdapter
from .http_adapter import HttpAdapter

_REGISTRY: dict[str, Callable[[AppOptions], Adapter]] = {
    "http": HttpAdapter,
    "browser": BrowserAdapter,
}


def register_adapter(name: str, factory: Callable[[AppOptions], Adapter]) -> None:
    _REGISTRY[name] = factory


def available_adapters() -> list[str]:
    return sorted(_REGISTRY)


def get_adapter(name: str, app: AppOptions) -> Adapter:
    try:
        return _REGISTRY[name](app)
    except KeyError as exc:
        raise KeyError(f"Unknown adapter {name!r}. Available: {', '.join(available_adapters())}") from exc
