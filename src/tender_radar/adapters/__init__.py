"""Fetch strategies. Sources pick one by name in ``config/sources.yaml``."""

from .base import Adapter, FetchResult, FetchError
from .registry import get_adapter, register_adapter, available_adapters

__all__ = [
    "Adapter",
    "FetchResult",
    "FetchError",
    "get_adapter",
    "register_adapter",
    "available_adapters",
]
