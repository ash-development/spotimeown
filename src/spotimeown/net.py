"""HTTP helpers: a shared session, polite rate limiting, and retry-with-backoff for network errors."""

from __future__ import annotations

import logging
import random
import threading
import time

import requests

log = logging.getLogger(__name__)

USER_AGENT = "spotimeown/0.1 ( https://github.com/ash-development/spotimeown )"

session = requests.Session()
session.headers["User-Agent"] = USER_AGENT


class NetworkError(Exception):
    """Transient failure worth retrying (timeouts, connection resets, 429, 5xx)."""


def get_json(url: str, params: dict | None = None, timeout: float = 20) -> dict:
    try:
        r = session.get(url, params=params, timeout=timeout)
    except requests.RequestException as e:
        raise NetworkError(f"{url}: {e}") from e
    if r.status_code == 429 or r.status_code >= 500:
        raise NetworkError(f"{url}: HTTP {r.status_code}")
    if r.status_code == 404:
        return {}
    r.raise_for_status()
    return r.json()


def with_retries(fn, retries: int = 3, base_delay: float = 2.0):
    """Call fn(); retry NetworkError up to `retries` times with exponential backoff."""
    for attempt in range(retries + 1):
        try:
            return fn()
        except NetworkError as e:
            if attempt == retries:
                raise
            delay = base_delay * 2**attempt + random.uniform(0, 1)
            log.warning("network error (%s), retry %d/%d in %.1fs", e, attempt + 1, retries, delay)
            time.sleep(delay)


class Throttle:
    """At most one call per `interval` seconds, across threads (MusicBrainz asks for 1/s)."""

    def __init__(self, interval: float):
        self.interval = interval
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self) -> None:
        with self._lock:
            gap = self._last + self.interval - time.monotonic()
            if gap > 0:
                time.sleep(gap)
            self._last = time.monotonic()
