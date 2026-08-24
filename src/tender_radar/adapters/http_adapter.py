"""Plain HTTP adapter (requests + retries + robots.txt check).

Sufficient for server-rendered portals such as ExxonMobil Mozambique, whose
robots.txt allows the EOI path.
"""

from __future__ import annotations

import logging
import time
import urllib.robotparser as robotparser
from urllib.parse import urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from ..config import AppOptions, SourceConfig
from .base import Adapter, FetchError, FetchResult

logger = logging.getLogger(__name__)


class HttpAdapter(Adapter):
    name = "http"

    def __init__(self, app: AppOptions) -> None:
        super().__init__(app)
        self._session = requests.Session()
        retry = Retry(
            total=3,
            backoff_factor=1.5,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET", "POST"}),
        )
        transport = HTTPAdapter(max_retries=retry)
        self._session.mount("https://", transport)
        self._session.mount("http://", transport)
        self._robots_cache: dict[str, robotparser.RobotFileParser | None] = {}

    def _robots_allows(self, url: str) -> bool:
        parsed = urlparse(url)
        root = f"{parsed.scheme}://{parsed.netloc}"
        if root not in self._robots_cache:
            parser = robotparser.RobotFileParser()
            try:
                response = self._session.get(
                    urljoin(root, "/robots.txt"),
                    timeout=15,
                    headers={"User-Agent": self.app.user_agent},
                )
                if response.status_code == 200:
                    parser.parse(response.text.splitlines())
                    self._robots_cache[root] = parser
                else:
                    # No robots.txt published (eniSpace returns 404) -> no rules.
                    self._robots_cache[root] = None
            except requests.RequestException as exc:
                logger.warning("robots.txt unreachable for %s: %s", root, exc)
                self._robots_cache[root] = None
        parser = self._robots_cache[root]
        return True if parser is None else parser.can_fetch(self.app.user_agent, url)

    def fetch(self, source: SourceConfig) -> FetchResult:
        opts = source.http
        if source.respect_robots and not self._robots_allows(source.url):
            raise FetchError(f"robots.txt disallows {source.url} for {self.app.user_agent}")

        headers = {"User-Agent": self.app.user_agent, **opts.headers}
        if self.app.request_delay_seconds:
            time.sleep(self.app.request_delay_seconds)

        try:
            response = self._session.request(
                opts.method,
                source.url,
                headers=headers,
                params=opts.params or None,
                timeout=opts.timeout,
                verify=opts.verify_tls,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise FetchError(f"HTTP fetch failed for {source.url}: {exc}") from exc

        if not response.text.strip():
            raise FetchError(
                f"Empty body from {source.url} (status {response.status_code}). "
                "This is the signature of a bot defence - switch this source to the browser adapter."
            )

        return FetchResult(
            source_id=source.id,
            url=response.url,
            status_code=response.status_code,
            content_type=response.headers.get("Content-Type"),
            text=response.text,
            meta={"adapter": self.name, "encoding": response.encoding},
        )

    def close(self) -> None:
        self._session.close()
