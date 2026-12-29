"""Optional ClickHouse GH Archive WatchEvent timestamp fetcher (down-weighted downstream)."""

from __future__ import annotations

import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from geng_github.cache import ApiBudget, SqliteEtagCache, build_ssl_context
from geng_github.models import ChannelStatus

_CLICKHOUSE_PLAYGROUND_URL = "https://play.clickhouse.com/"
_VALID_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_TIMEOUT_SECONDS = 8.0


def _build_query_url(repo: str, limit: int) -> str:
    safe_limit = max(1, min(1000, int(limit)))
    sql = (
        "SELECT created_at FROM github_events "
        f"WHERE event_type = 'WatchEvent' AND repo_name = '{repo}' "
        f"ORDER BY created_at DESC LIMIT {safe_limit} FORMAT JSONEachRow"
    )
    return f"{_CLICKHOUSE_PLAYGROUND_URL}?{urlencode({'user': 'play', 'query': sql})}"


def _parse_timestamps(body: str) -> list[str]:
    timestamps: list[str] = []
    for line in body.splitlines():
        text = line.strip()
        if not text:
            continue
        row = json.loads(text)
        raw_ts = row.get("created_at")
        if isinstance(raw_ts, str) and raw_ts:
            normalized = raw_ts.replace(" ", "T")
            if not normalized.endswith("Z") and "+" not in normalized:
                normalized += "Z"
            timestamps.append(normalized)
    return timestamps


def fetch_gh_archive_watch_timestamps(
    repo: str,
    *,
    budget: ApiBudget,
    cache: SqliteEtagCache | None = None,
    limit: int = 500,
) -> tuple[list[str], ChannelStatus]:
    """Fetch historical WatchEvent timestamps from GH Archive ClickHouse if enabled."""
    if not _VALID_REPO_RE.match(repo):
        return [], ChannelStatus("gh_archive", "error", 0, "Invalid owner/repo identifier.")

    url = _build_query_url(repo, limit)
    if cache is not None:
        cached = cache.get(url)
        if cached is not None and cached.status_code == 200:
            try:
                timestamps = _parse_timestamps(cached.body)
            except (json.JSONDecodeError, ValueError) as exc:
                return [], ChannelStatus("gh_archive", "error", 0, f"Malformed cache payload: {exc}")
            state = "ok" if timestamps else "empty"
            return timestamps, ChannelStatus("gh_archive", state, len(timestamps), "cache hit")

    if not budget.consume(1):
        return [], ChannelStatus("gh_archive", "budget_exhausted", 0, "API budget exhausted.")

    req = Request(url, headers={"User-Agent": "geng-github/0.1"})
    try:
        with urlopen(req, timeout=_TIMEOUT_SECONDS, context=build_ssl_context()) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            status_code = int(resp.status)
            etag = resp.headers.get("ETag")
    except HTTPError as exc:
        return [], ChannelStatus("gh_archive", "error", 0, f"HTTP {exc.code}")
    except (URLError, TimeoutError, OSError) as exc:
        return [], ChannelStatus("gh_archive", "error", 0, str(exc))

    if cache is not None and status_code == 200:
        cache.put(url, etag, status_code, body)

    try:
        timestamps = _parse_timestamps(body)
    except (json.JSONDecodeError, ValueError) as exc:
        return [], ChannelStatus("gh_archive", "error", 0, f"Malformed response: {exc}")

    state = "ok" if timestamps else "empty"
    return timestamps, ChannelStatus("gh_archive", state, len(timestamps), "down-weighted (0.50)")
