"""API call budgeter and SQLite ETag cache (stdlib only)."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import ssl
import time
from dataclasses import dataclass
from pathlib import Path

_CA_BUNDLE_CANDIDATES = (
    "/etc/ssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
)


def build_ssl_context() -> ssl.SSLContext:
    """Create a default SSL context with system CA bundle fallback when cafile is unset."""
    ctx = ssl.create_default_context()
    if ssl.get_default_verify_paths().cafile is None and not os.environ.get("SSL_CERT_FILE"):
        for candidate in _CA_BUNDLE_CANDIDATES:
            if Path(candidate).is_file():
                ctx.load_verify_locations(cafile=candidate)
                break
    return ctx

_CREATE_CACHE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS http_cache (
    url_hash TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    etag TEXT,
    status_code INTEGER NOT NULL,
    body TEXT NOT NULL,
    fetched_at REAL NOT NULL
)
"""


@dataclass(frozen=True)
class CachedResponse:
    url: str
    etag: str | None
    status_code: int
    body: str
    fetched_at: float


class ApiBudget:
    """Hard cap on live external API calls; cache hits do not consume budget."""

    def __init__(self, max_calls: int = 30) -> None:
        if max_calls < 0:
            raise ValueError(f"max_calls must be non-negative, got {max_calls}")
        self._max_calls = int(max_calls)
        self._used = 0

    @property
    def max_calls(self) -> int:
        return self._max_calls

    @property
    def used(self) -> int:
        return self._used

    @property
    def remaining(self) -> int:
        return self._max_calls - self._used

    def consume(self, cost: int = 1) -> bool:
        if cost < 0:
            raise ValueError(f"cost must be non-negative, got {cost}")
        if self._used + cost > self._max_calls:
            return False
        self._used += cost
        return True


def _hash_url(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def _connect_cache_db(db_path: str | Path) -> sqlite3.Connection:
    target = str(db_path)
    if target != ":memory:":
        path = Path(target).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        target = str(path)
    conn = sqlite3.connect(target)
    conn.execute(_CREATE_CACHE_TABLE_SQL)
    conn.commit()
    return conn


class SqliteEtagCache:
    """Persistent SQLite cache storing HTTP bodies and ETags keyed by URL hash."""

    def __init__(self, db_path: str | Path) -> None:
        self._conn = _connect_cache_db(db_path)

    def _fetch_row(self, url: str) -> CachedResponse | None:
        cursor = self._conn.execute(
            "SELECT url, etag, status_code, body, fetched_at FROM http_cache WHERE url_hash = ?",
            (_hash_url(url),),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        return CachedResponse(
            url=str(row[0]),
            etag=None if row[1] is None else str(row[1]),
            status_code=int(row[2]),
            body=str(row[3]),
            fetched_at=float(row[4]),
        )

    def get(self, url: str, ttl_seconds: int = 3600) -> CachedResponse | None:
        entry = self._fetch_row(url)
        if entry is None:
            return None
        if (time.time() - entry.fetched_at) > ttl_seconds:
            return None
        return entry

    def get_stale(self, url: str) -> CachedResponse | None:
        """Return cached entry regardless of TTL for conditional ETag revalidation."""
        return self._fetch_row(url)

    def put(self, url: str, etag: str | None, status_code: int, body: str) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO http_cache (url_hash, url, etag, status_code, body, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (_hash_url(url), url, etag, int(status_code), body, time.time()),
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> SqliteEtagCache:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
