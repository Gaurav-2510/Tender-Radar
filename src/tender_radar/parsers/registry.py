"""Parser lookup by config name."""

from __future__ import annotations

from typing import Callable

from .base import Parser
from .enispace import EniSpaceParser
from .html_table import ExxonMobilMozambiqueParser, GenericTableParser

_REGISTRY: dict[str, Callable[[], Parser]] = {
    "generic_table": GenericTableParser,
    "exxonmobil_mozambique": ExxonMobilMozambiqueParser,
    "enispace": EniSpaceParser,
}


def register_parser(name: str, factory: Callable[[], Parser]) -> None:
    _REGISTRY[name] = factory


def available_parsers() -> list[str]:
    return sorted(_REGISTRY)


def get_parser(name: str) -> Parser:
    try:
        return _REGISTRY[name]()
    except KeyError as exc:
        raise KeyError(f"Unknown parser {name!r}. Available: {', '.join(available_parsers())}") from exc
