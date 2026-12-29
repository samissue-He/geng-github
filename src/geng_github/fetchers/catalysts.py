"""Conditional, zero-token external community post catalyst fetcher (stdlib only)."""

from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime as dt
import json
import re
from typing import Any, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from geng_github.cache import SqliteEtagCache, build_ssl_context
from geng_github.models import ChannelStatus

_CATALYST_TIMEOUT_SECONDS = 2.5
_CATALYST_CACHE_TTL = 3600
_DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_HN_SEARCH_URL = "https://hn.algolia.com/api/v1/search"
_REDDIT_SEARCH_URL = "https://www.reddit.com/search.json"
_BSKY_SEARCH_URL = "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts"
_USER_AGENT = "geng-github/0.1 (public-catalyst-audit; +https://github.com)"

_MIN_HN_POINTS = 15
_MIN_HN_COMMENTS = 5
_MIN_REDDIT_SCORE = 15
_MIN_REDDIT_COMMENTS = 5
_MIN_BSKY_ENGAGEMENT = 10
_MIN_BSKY_DISTINCT_AUTHORS = 3


def normalize_catalyst_date(raw: str) -> str | None:
    """Extract and validate a YYYY-MM-DD UTC date from 'YYYY-MM-DD', 'src:YYYY-MM-DD', or ISO-8601."""
    if not isinstance(raw, str):
        return None
    match = _DATE_RE.search(raw.strip())
    if match is None:
        return None
    candidate = match.group(1)
    try:
        dt.date.fromisoformat(candidate)
    except ValueError:
        return None
    return candidate


def normalize_catalyst_dates(values: Sequence[str] | None) -> list[str]:
    """Return sorted, deduplicated valid YYYY-MM-DD catalyst dates."""
    if not values:
        return []
    cleaned = {d for item in values if (d := normalize_catalyst_date(item)) is not None}
    return sorted(cleaned)


def _repo_mentioned(text: str, repo: str) -> bool:
    return bool(text) and repo.lower() in text.lower()


def _fetch_public_json(
    url: str,
    *,
    timeout: float = _CATALYST_TIMEOUT_SECONDS,
    cached_body: str | None = None,
) -> tuple[dict[str, Any] | None, str | None, str]:
    """Fetch JSON from a public non-GitHub API without consuming GitHub ApiBudget."""
    if cached_body is not None:
        try:
            parsed = json.loads(cached_body)
            return (parsed if isinstance(parsed, dict) else None), None, "cache_fresh"
        except json.JSONDecodeError:
            return None, None, "error"

    req = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        },
        method="GET",
    )
    try:
        with urlopen(req, timeout=timeout, context=build_ssl_context()) as resp:
            if int(resp.status) != 200:
                return None, None, f"http_{int(resp.status)}"
            body = resp.read(262_144).decode("utf-8", errors="replace")
    except HTTPError as exc:
        return None, None, f"http_{exc.code}"
    except (URLError, TimeoutError, OSError):
        return None, None, "error"

    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return None, None, "error"
    if not isinstance(parsed, dict):
        return None, None, "error"
    return parsed, body, "ok"


def _parse_hn_dates(payload: dict[str, Any], repo: str) -> set[str]:
    dates: set[str] = set()
    hits = payload.get("hits")
    if not isinstance(hits, list):
        return dates
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        blob = " ".join(
            str(hit.get(field) or "")
            for field in ("title", "url", "story_text")
        )
        if not _repo_mentioned(blob, repo):
            continue
        points = int(hit.get("points") or 0)
        comments = int(hit.get("num_comments") or 0)
        if points < _MIN_HN_POINTS and comments < _MIN_HN_COMMENTS:
            continue
        day = normalize_catalyst_date(str(hit.get("created_at") or ""))
        if day is not None:
            dates.add(day)
    return dates


def _parse_reddit_dates(payload: dict[str, Any], repo: str) -> set[str]:
    dates: set[str] = set()
    children = (payload.get("data") or {}).get("children") if isinstance(payload.get("data"), dict) else None
    if not isinstance(children, list):
        return dates
    for item in children:
        data = item.get("data") if isinstance(item, dict) else None
        if not isinstance(data, dict):
            continue
        blob = " ".join(
            str(data.get(field) or "")
            for field in ("title", "url", "selftext")
        )
        if not _repo_mentioned(blob, repo):
            continue
        score = int(data.get("score") or 0)
        comments = int(data.get("num_comments") or 0)
        if score < _MIN_REDDIT_SCORE and comments < _MIN_REDDIT_COMMENTS:
            continue
        created_utc = data.get("created_utc")
        if isinstance(created_utc, (int, float)) and not isinstance(created_utc, bool):
            day = dt.datetime.fromtimestamp(float(created_utc), tz=dt.timezone.utc).date().isoformat()
            dates.add(day)
    return dates


def _parse_bluesky_dates(payload: dict[str, Any], repo: str) -> set[str]:
    dates: set[str] = set()
    authors_by_day: dict[str, set[str]] = defaultdict(set)
    posts = payload.get("posts")
    if not isinstance(posts, list):
        return dates
    for post in posts:
        if not isinstance(post, dict):
            continue
        record = post.get("record") if isinstance(post.get("record"), dict) else {}
        text = str(record.get("text") or "")
        embed = post.get("embed") if isinstance(post.get("embed"), dict) else {}
        ext_uri = str((embed.get("external") or {}).get("uri") or "") if isinstance(embed.get("external"), dict) else ""
        if not _repo_mentioned(f"{text} {ext_uri}", repo):
            continue
        day = normalize_catalyst_date(str(record.get("createdAt") or post.get("indexedAt") or ""))
        if day is None:
            continue
        engagement = int(post.get("likeCount") or 0) + int(post.get("repostCount") or 0)
        if engagement >= _MIN_BSKY_ENGAGEMENT:
            dates.add(day)
        did = str((post.get("author") or {}).get("did") or "") if isinstance(post.get("author"), dict) else ""
        if did:
            authors_by_day[day].add(did)
    for day, dids in authors_by_day.items():
        if len(dids) >= _MIN_BSKY_DISTINCT_AUTHORS:
            dates.add(day)
    return dates


def _source_specs(repo: str) -> list[tuple[str, str, Any]]:
    quoted = quote(f'"{repo}"', safe="")
    plain = quote(repo, safe="")
    return [
        ("hn", f"{_HN_SEARCH_URL}?query={plain}&tags=story&hitsPerPage=10", _parse_hn_dates),
        ("reddit", f"{_REDDIT_SEARCH_URL}?q={quoted}&sort=relevance&limit=10", _parse_reddit_dates),
        ("bluesky", f"{_BSKY_SEARCH_URL}?q={plain}&limit=15", _parse_bluesky_dates),
    ]


def fetch_external_catalysts(
    repo: str,
    *,
    cache: SqliteEtagCache | None = None,
    timeout: float = _CATALYST_TIMEOUT_SECONDS,
) -> tuple[list[str], ChannelStatus]:
    """Query free public community APIs (HN, Reddit, Bluesky) in parallel with strict caching."""
    specs = _source_specs(repo)
    cached_bodies: dict[str, str | None] = {}
    if cache is not None:
        for name, url, _ in specs:
            entry = cache.get(url, ttl_seconds=_CATALYST_CACHE_TTL)
            cached_bodies[name] = entry.body if entry is not None else None

    found_dates: set[str] = set()
    sources_with_hits: list[str] = []
    failed_notes: list[str] = []
    any_ok = False
    fresh_writes: list[tuple[str, str]] = []

    with ThreadPoolExecutor(max_workers=len(specs)) as pool:
        future_map = {
            pool.submit(_fetch_public_json, url, timeout=timeout, cached_body=cached_bodies.get(name)): (
                name,
                url,
                parser,
            )
            for name, url, parser in specs
        }
        for future in as_completed(future_map):
            name, url, parser = future_map[future]
            payload, raw_body, note = future.result()
            if payload is None:
                failed_notes.append(f"{name}:{note}")
                continue
            any_ok = True
            if raw_body is not None and note == "ok":
                fresh_writes.append((url, raw_body))
            dates = parser(payload, repo)
            if dates:
                found_dates.update(dates)
                sources_with_hits.append(name)

    if cache is not None:
        for url, raw_body in fresh_writes:
            cache.put(url, None, 200, raw_body)

    ordered = sorted(found_dates)
    if ordered:
        src_list = ", ".join(sorted(sources_with_hits))
        return ordered, ChannelStatus("external_catalysts", "ok", len(ordered), f"public posts ({src_list})")
    if any_ok:
        note_text = "no qualifying public posts"
        if failed_notes:
            note_text = f"{note_text} (degraded: {', '.join(sorted(failed_notes))})"
        return [], ChannelStatus("external_catalysts", "empty", 0, note_text)
    err_detail = f" ({', '.join(sorted(failed_notes))})" if failed_notes else ""
    return [], ChannelStatus("external_catalysts", "error", 0, f"public post APIs unreachable{err_detail}")
