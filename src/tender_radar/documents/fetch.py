"""Download tender attachments to a content-addressed cache.

Attachment URLs come from scraped pages, so they are treated as untrusted:
scheme is restricted to http/https and the response is size-capped while
streaming rather than after the fact.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests

from ..config import AppOptions

logger = logging.getLogger(__name__)

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


class DocumentFetchError(RuntimeError):
    """Raised when an attachment cannot be retrieved."""


@dataclass(slots=True)
class FetchedFile:
    url: str
    filename: str
    content_type: str | None
    data: bytes
    sha256: str
    cache_path: str | None


def safe_filename(url: str) -> str:
    name = unquote(Path(urlparse(url).path).name) or "download"
    return _UNSAFE.sub("_", name)[:120]


def fetch_document(url: str, app: AppOptions) -> FetchedFile:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise DocumentFetchError(f"Refusing non-http(s) document URL: {url!r}")

    options = app.documents
    limit = options.max_download_mb * 1024 * 1024

    try:
        response = requests.get(
            url,
            headers={"User-Agent": app.user_agent},
            timeout=90,
            stream=True,
        )
        response.raise_for_status()

        chunks, total = [], 0
        for chunk in response.iter_content(chunk_size=65536):
            total += len(chunk)
            if total > limit:
                raise DocumentFetchError(
                    f"Document exceeds max_download_mb={options.max_download_mb}: {url}"
                )
            chunks.append(chunk)
    except requests.RequestException as exc:
        raise DocumentFetchError(f"Download failed for {url}: {exc}") from exc

    data = b"".join(chunks)
    if not data:
        raise DocumentFetchError(f"Empty document body for {url}")

    digest = hashlib.sha256(data).hexdigest()
    cache_path = None
    if options.cache_dir:
        directory = Path(options.cache_dir) / digest[:2]
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{digest[:16]}_{safe_filename(url)}"
        if not target.exists():
            target.write_bytes(data)
        cache_path = str(target)

    logger.info("downloaded %s (%s bytes)", safe_filename(url), f"{len(data):,}")
    return FetchedFile(
        url=url,
        filename=safe_filename(url),
        content_type=response.headers.get("Content-Type"),
        data=data,
        sha256=digest,
        cache_path=cache_path,
    )
