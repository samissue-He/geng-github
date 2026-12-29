"""Capability-aware GitHub REST/GraphQL/raw fetcher and offline fixture loader."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from geng_github.cache import ApiBudget, SqliteEtagCache, build_ssl_context
from geng_github.fetchers.catalysts import (
    fetch_external_catalysts,
    normalize_catalyst_date,
    normalize_catalyst_dates,
)
from geng_github.fetchers.gh_archive import fetch_gh_archive_watch_timestamps
from geng_github.fetchers.registries import fetch_package_telemetry
from geng_github.models import (
    ActorProfile,
    AuditMode,
    ChannelStatus,
    CommitRecord,
    DailyCount,
    PackageTelemetry,
    ReleaseRecord,
    RepoSnapshot,
)

_API_BASE = "https://api.github.com"
_GRAPHQL_URL = "https://api.github.com/graphql"
_RAW_BASE = "https://raw.githubusercontent.com"
_TIMEOUT_SECONDS = 10.0
_GRAPHQL_TIMEOUT_SECONDS = 15.0
_GRAPHQL_FALLBACK_CHUNK_SIZE = 5
_MAX_RETRY_SECONDS = 3.0
_MAX_ERROR_DETAIL_LEN = 120
_VALID_LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_MAX_RAW_FILES = 15
_MAX_RAW_BYTES_TOTAL = 512_000
_LOCAL_MAX_FILES = 150
_LOCAL_MAX_BYTES_PER_FILE = 200_000
_IGNORED_LOCAL_DIRS = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".pytest_cache",
})
_STATIC_CANDIDATES = (
    "SKILL.md",
    "mcp.json",
    ".mcp.json",
    "package.json",
    "pyproject.toml",
    "setup.py",
    "Makefile",
    "install.sh",
    "install.ps1",
    "README.md",
)


class RepoUnreachableError(RuntimeError):
    """Raised when the target repository cannot be loaded (e.g., HTTP 404)."""


def resolve_github_token(explicit_token: str | None = None) -> str | None:
    """Resolve GitHub token: explicit flag -> GITHUB_TOKEN -> GH_TOKEN -> gh auth token."""
    if explicit_token:
        return explicit_token.strip()
    for env_key in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(env_key, "").strip()
        if val:
            return val
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    token = proc.stdout.strip()
    return token if proc.returncode == 0 and token else None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _default_budget_for_mode(mode: AuditMode, owner_access: bool = False) -> int:
    return 100 if (mode == "owner-selfcheck" or owner_access) else 30


def _build_headers(token: str | None, accept: str, etag: str | None = None) -> dict[str, str]:
    headers = {
        "Accept": accept,
        "User-Agent": "geng-github/0.1",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if etag:
        headers["If-None-Match"] = etag
    return headers


def _retry_sleep_seconds(headers: Any, attempt: int, elapsed: float) -> float | None:
    if attempt >= 2 or elapsed >= _MAX_RETRY_SECONDS:
        return None
    raw_after = headers.get("Retry-After") if headers else None
    delay = 0.5 * (2 ** attempt)
    if raw_after is not None:
        try:
            delay = max(delay, float(raw_after))
        except ValueError:
            pass
    remaining = _MAX_RETRY_SECONDS - elapsed
    return min(delay, remaining) if remaining > 0 else None


def _is_valid_actor_login(login: str) -> bool:
    if not isinstance(login, str):
        return False
    stripped = login.strip()
    if not stripped or stripped.lower().endswith("[bot]"):
        return False
    return bool(_VALID_LOGIN_RE.match(stripped))


def _format_network_error(exc: BaseException) -> str:
    reason = getattr(exc, "reason", None)
    raw = f"{type(exc).__name__}: {reason}" if reason is not None else f"{type(exc).__name__}: {exc}"
    compact = " ".join(raw.split())
    return compact[:_MAX_ERROR_DETAIL_LEN]


def _http_request(
    url: str,
    *,
    budget: ApiBudget,
    token: str | None,
    cache: SqliteEtagCache | None,
    accept: str = "application/vnd.github+json",
    payload: bytes | None = None,
    should_cache: Callable[[str], bool] | None = None,
    timeout: float = _TIMEOUT_SECONDS,
) -> tuple[int, str, str]:
    """Execute a budgeted HTTP request with ETag/TTL cache and capped retry backoff."""
    cache_key = url if payload is None else f"{url}#{hashlib.sha256(payload).hexdigest()}"
    if cache is not None:
        fresh = cache.get(cache_key)
        if fresh is not None:
            return fresh.status_code, fresh.body, "cache_fresh"

    if budget.remaining <= 0:
        return 0, "", "budget_exhausted"

    stale = cache.get_stale(cache_key) if (cache is not None and payload is None) else None
    etag_header = stale.etag if stale is not None else None
    headers = _build_headers(token, accept, etag=etag_header)
    if payload is not None:
        headers["Content-Type"] = "application/json"

    start = time.monotonic()
    for attempt in range(3):
        req = Request(url, data=payload, headers=headers, method="POST" if payload is not None else "GET")
        try:
            with urlopen(req, timeout=timeout, context=build_ssl_context()) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                status_code = int(resp.status)
                budget.consume(1)
                if cache is not None and status_code == 200:
                    if should_cache is None or should_cache(body):
                        cache.put(cache_key, resp.headers.get("ETag"), status_code, body)
                return status_code, body, "ok"
        except HTTPError as exc:
            if exc.code == 304 and stale is not None:
                if cache is not None:
                    cache.put(cache_key, stale.etag, stale.status_code, stale.body)
                return stale.status_code, stale.body, "cache_304"
            if exc.code in (429, 503) or (
                exc.code == 403 and exc.headers.get("X-RateLimit-Remaining") == "0"
            ):
                sleep_for = _retry_sleep_seconds(exc.headers, attempt, time.monotonic() - start)
                if sleep_for is not None:
                    time.sleep(sleep_for)
                    continue
            budget.consume(1)
            return exc.code, "", f"http_{exc.code}"
        except (URLError, TimeoutError, OSError) as exc:
            budget.consume(1)
            return 0, _format_network_error(exc), "error"
    budget.consume(1)
    return 0, "", "error"


def _fetch_one_raw_url(url: str, max_bytes: int) -> tuple[int, bytes]:
    req = Request(url, headers={"User-Agent": "geng-github/0.1"})
    try:
        with urlopen(req, timeout=_TIMEOUT_SECONDS, context=build_ssl_context()) as resp:
            return int(resp.status), resp.read(max_bytes + 1)
    except HTTPError as exc:
        return int(exc.code), b""
    except (URLError, TimeoutError, OSError):
        return 0, b""


def _fetch_static_raw_files(
    repo: str,
    branch: str,
    file_paths: list[str],
    *,
    cache: SqliteEtagCache | None = None,
) -> tuple[dict[str, str], bool, ChannelStatus]:
    """Fetch static files in parallel via raw.githubusercontent.com outside ApiBudget."""
    candidates: list[str] = []
    available = set(file_paths)
    for name in _STATIC_CANDIDATES:
        if not available or name in available:
            candidates.append(name)
    for path in file_paths:
        if path in candidates:
            continue
        if path.endswith((".py", ".js", ".ts", ".sh", "SKILL.md", "mcp.json")):
            candidates.append(path)

    bounded = candidates[: _MAX_RAW_FILES + 5]
    urls = [
        (rel_path, f"{_RAW_BASE}/{repo}/{branch}/" + "/".join(quote(part) for part in rel_path.split("/")))
        for rel_path in bounded
    ]

    cached_results: dict[str, tuple[int, str]] = {}
    to_fetch: list[tuple[str, str]] = []
    for rel_path, url in urls:
        entry = cache.get(url) if cache is not None else None
        if entry is not None:
            cached_results[rel_path] = (entry.status_code, entry.body)
        else:
            to_fetch.append((rel_path, url))

    live_results: dict[str, tuple[int, bytes]] = {}
    if to_fetch:
        with ThreadPoolExecutor(max_workers=min(6, len(to_fetch))) as pool:
            futures = {
                pool.submit(_fetch_one_raw_url, url, _MAX_RAW_BYTES_TOTAL): (rel_path, url)
                for rel_path, url in to_fetch
            }
            for future, (rel_path, url) in futures.items():
                code, raw = future.result()
                live_results[rel_path] = (code, raw)
                if cache is not None and code in (200, 404) and len(raw) <= _MAX_RAW_BYTES_TOTAL:
                    cache.put(url, None, code, raw.decode("utf-8", errors="replace") if code == 200 else "")

    static_files: dict[str, str] = {}
    total_bytes = 0
    truncated = len(candidates) > len(bounded)

    for rel_path, _ in urls:
        if len(static_files) >= _MAX_RAW_FILES or total_bytes >= _MAX_RAW_BYTES_TOTAL:
            truncated = True
            break
        if rel_path in cached_results:
            code, text = cached_results[rel_path]
            if code != 200:
                continue
            byte_size = len(text.encode("utf-8"))
        else:
            code, raw = live_results.get(rel_path, (0, b""))
            if code != 200:
                continue
            byte_size = len(raw)
            text = raw.decode("utf-8", errors="replace")
        if total_bytes + byte_size > _MAX_RAW_BYTES_TOTAL:
            truncated = True
            break
        total_bytes += byte_size
        static_files[rel_path] = text

    status = "ok" if static_files else "empty"
    note = "truncated at raw guard" if truncated else f"{total_bytes} bytes outside ApiBudget"
    return static_files, truncated, ChannelStatus("static_raw", status, len(static_files), note)


def _parse_graphql_error_aliases(errors: Any) -> set[str]:
    """Return user alias keys that failed with a non-NOT_FOUND GraphQL error."""
    failed: set[str] = set()
    if not isinstance(errors, list):
        return failed
    for err in errors:
        if not isinstance(err, dict):
            continue
        if err.get("type") == "NOT_FOUND":
            continue
        path = err.get("path")
        if isinstance(path, list) and path and isinstance(path[0], str):
            failed.add(path[0])
    return failed


def _build_lean_actor_query(
    chunk: list[str],
    *,
    include_contributions: bool = True,
) -> bytes:
    contrib_fragment = (
        "contributionsCollection { contributionCalendar { totalContributions } } "
        if include_contributions
        else ""
    )
    aliases = [
        f'u{idx}: user(login: "{login}") {{ '
        "login createdAt bio "
        "repositories(privacy: PUBLIC) { totalCount } "
        "orig: repositories(privacy: PUBLIC, isFork: false) { totalCount } "
        f"{contrib_fragment}"
        "starredRepositories(first: 30, orderBy: {field: STARRED_AT, direction: DESC}) { "
        "nodes { nameWithOwner stargazerCount } } }"
        for idx, login in enumerate(chunk)
    ]
    return json.dumps({"query": "{ " + " ".join(aliases) + " }"}).encode("utf-8")


def _parse_graphql_actor_node(login: str, node: dict[str, Any]) -> ActorProfile:
    starred_nodes = (node.get("starredRepositories") or {}).get("nodes") or []
    starred_repos: list[str] = []
    starred_repo_stars: dict[str, int] = {}
    for repo_node in starred_nodes:
        if not isinstance(repo_node, dict) or not repo_node.get("nameWithOwner"):
            continue
        name = str(repo_node["nameWithOwner"])
        starred_repos.append(name)
        stars = repo_node.get("stargazerCount")
        if isinstance(stars, int) and not isinstance(stars, bool):
            starred_repo_stars[name] = max(0, stars)
    contrib = ((node.get("contributionsCollection") or {}).get("contributionCalendar") or {}).get(
        "totalContributions"
    )
    raw_bio = node.get("bio")
    bio = raw_bio if isinstance(raw_bio, str) else None
    return ActorProfile(
        actor_id=login,
        created_at=node.get("createdAt"),
        public_repos=(node.get("repositories") or {}).get("totalCount"),
        original_repos=(node.get("orig") or {}).get("totalCount"),
        contributions_total=contrib,
        is_deleted=False,
        starred_repos=starred_repos,
        starred_repo_stars=starred_repo_stars,
        bio=bio,
    )


def _is_cacheable_graphql_body(body: str) -> bool:
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return False
    if not isinstance(parsed, dict) or not isinstance(parsed.get("data"), dict):
        return False
    return not _parse_graphql_error_aliases(parsed.get("errors"))


_NON_RETRYABLE_GRAPHQL_TOKENS = ("RATE_LIMITED", "FORBIDDEN", "UNAUTHORIZED")


def _extract_top_graphql_error(errors: Any) -> str | None:
    if not isinstance(errors, list) or not errors or not isinstance(errors[0], dict):
        return None
    err_type = errors[0].get("type")
    if isinstance(err_type, str) and err_type.strip():
        return err_type.strip()
    message = errors[0].get("message")
    if isinstance(message, str) and message.strip():
        compact = " ".join(message.split())
        return compact[:_MAX_ERROR_DETAIL_LEN]
    return None


def _format_graphql_failure(
    status_code: int,
    body: str,
    note: str,
    errors: Any = None,
) -> str:
    if status_code == 0 and body.strip():
        compact = " ".join(body.split())
        return f"GraphQL {compact[:_MAX_ERROR_DETAIL_LEN]}"
    top_err = _extract_top_graphql_error(errors)
    if top_err is not None:
        return f"GraphQL {top_err}"
    return f"GraphQL {note}"


def _execute_actor_graphql_chunk(
    chunk: list[str],
    *,
    include_contributions: bool,
    budget: ApiBudget,
    token: str,
    cache: SqliteEtagCache | None,
) -> tuple[dict[str, ActorProfile], bool, str | None]:
    """Run one aliased GraphQL actor batch and return (profiles, saw_partial, failure_note)."""
    payload = _build_lean_actor_query(chunk, include_contributions=include_contributions)
    status_code, body, note = _http_request(
        _GRAPHQL_URL,
        budget=budget,
        token=token,
        cache=cache,
        payload=payload,
        should_cache=_is_cacheable_graphql_body,
        timeout=_GRAPHQL_TIMEOUT_SECONDS,
    )
    if note == "budget_exhausted":
        return {}, False, "budget_exhausted"
    if status_code == 0:
        return {}, False, _format_graphql_failure(status_code, body, note)

    try:
        parsed = json.loads(body) if body else {}
    except json.JSONDecodeError:
        if status_code != 200:
            return {}, False, f"GraphQL {note}"
        return {}, False, "Invalid GraphQL JSON"

    data = parsed.get("data") if isinstance(parsed, dict) else None
    errors = parsed.get("errors") if isinstance(parsed, dict) else None
    if not isinstance(data, dict) or (
        status_code != 200 and not any(data.get(f"u{i}") is not None for i in range(len(chunk)))
    ):
        return {}, False, _format_graphql_failure(status_code, body, note, errors)

    saw_partial = bool(errors)
    transient_aliases = _parse_graphql_error_aliases(errors)
    chunk_profiles: dict[str, ActorProfile] = {}
    for idx, login in enumerate(chunk):
        alias = f"u{idx}"
        node = data.get(alias)
        if node is None:
            if alias in transient_aliases:
                continue
            chunk_profiles[login] = ActorProfile(actor_id=login, is_deleted=True)
            continue
        if isinstance(node, dict):
            chunk_profiles[login] = _parse_graphql_actor_node(login, node)
    return chunk_profiles, saw_partial, None


def _is_retryable_graphql_error(err_note: str | None) -> bool:
    """Avoid wasting API budget retrying deterministic 4xx, auth, or rate-limit GraphQL failures."""
    if not err_note or err_note == "budget_exhausted":
        return False
    if err_note.startswith("GraphQL http_4"):
        return False
    upper_note = err_note.upper()
    return not any(token in upper_note for token in _NON_RETRYABLE_GRAPHQL_TOKENS)


def _fetch_actor_subchunks(
    chunk: list[str],
    *,
    budget: ApiBudget,
    token: str,
    cache: SqliteEtagCache | None,
) -> tuple[dict[str, ActorProfile], bool, bool, str | None]:
    """Split a failing chunk into small lean queries so one slow user cannot poison the batch."""
    profiles: dict[str, ActorProfile] = {}
    saw_partial = False
    used_lean = False
    last_err: str | None = None

    for offset in range(0, len(chunk), _GRAPHQL_FALLBACK_CHUNK_SIZE):
        sub = chunk[offset : offset + _GRAPHQL_FALLBACK_CHUNK_SIZE]
        sub_profiles, sub_partial, sub_err = _execute_actor_graphql_chunk(
            sub,
            include_contributions=False,
            budget=budget,
            token=token,
            cache=cache,
        )
        if sub_err is None:
            profiles.update(sub_profiles)
            saw_partial |= sub_partial
            used_lean = True
            continue
        last_err = sub_err
        if not _is_retryable_graphql_error(sub_err):
            break

    return profiles, saw_partial, used_lean, last_err


def _fetch_actor_chunk_with_fallback(
    chunk: list[str],
    *,
    budget: ApiBudget,
    token: str,
    cache: SqliteEtagCache | None,
) -> tuple[dict[str, ActorProfile], bool, bool, str | None]:
    """Fetch one actor chunk, falling back to lean query then 5-actor sub-chunks on retryable errors."""
    full_profiles, partial, err_note = _execute_actor_graphql_chunk(
        chunk,
        include_contributions=True,
        budget=budget,
        token=token,
        cache=cache,
    )
    if err_note is None:
        return full_profiles, partial, False, None
    if not _is_retryable_graphql_error(err_note):
        return {}, False, False, err_note

    # Retry without contributionsCollection (primary 502/timeout trigger).
    lean_profiles, lean_partial, lean_err = _execute_actor_graphql_chunk(
        chunk,
        include_contributions=False,
        budget=budget,
        token=token,
        cache=cache,
    )
    if lean_err is None:
        return lean_profiles, lean_partial, True, None
    if len(chunk) <= _GRAPHQL_FALLBACK_CHUNK_SIZE or not _is_retryable_graphql_error(lean_err):
        return {}, False, False, lean_err

    return _fetch_actor_subchunks(chunk, budget=budget, token=token, cache=cache)


def _build_graphql_actor_status(
    profiles: dict[str, ActorProfile],
    *,
    used_lean_fallback: bool,
    saw_partial_errors: bool,
    last_error_note: str | None,
) -> ChannelStatus:
    if not profiles:
        return ChannelStatus("reverse_starred", "error", 0, last_error_note or "GraphQL error")
    if used_lean_fallback:
        note = "GraphQL batch (lean fallback)"
    elif saw_partial_errors:
        note = "2-query GraphQL batch (partial errors)"
    else:
        note = "2-query GraphQL batch"
    return ChannelStatus("reverse_starred", "ok", len(profiles), note)


def _fetch_batched_graphql_actors(
    logins: list[str],
    *,
    budget: ApiBudget,
    token: str,
    cache: SqliteEtagCache | None,
) -> tuple[dict[str, ActorProfile], ChannelStatus]:
    """Batch up to 30 valid non-bot actor profiles into 2 lean aliased GraphQL queries."""
    unique_logins = [login for login in dict.fromkeys(logins) if _is_valid_actor_login(login)][:30]
    if not unique_logins:
        return {}, ChannelStatus("reverse_starred", "empty", 0, "No actor handles to query.")

    chunks = [unique_logins[:15], unique_logins[15:30]]
    profiles: dict[str, ActorProfile] = {}
    saw_partial_errors = False
    used_lean_fallback = False
    last_error_note: str | None = None

    for chunk in chunks:
        if not chunk:
            continue
        chunk_profiles, partial, used_lean, err_note = _fetch_actor_chunk_with_fallback(
            chunk,
            budget=budget,
            token=token,
            cache=cache,
        )
        profiles.update(chunk_profiles)
        saw_partial_errors |= partial
        used_lean_fallback |= used_lean
        if err_note is None:
            continue
        last_error_note = err_note
        if err_note == "budget_exhausted":
            return profiles, ChannelStatus("reverse_starred", "budget_exhausted", len(profiles), err_note)
        if not _is_retryable_graphql_error(err_note):
            break

    return profiles, _build_graphql_actor_status(
        profiles,
        used_lean_fallback=used_lean_fallback,
        saw_partial_errors=saw_partial_errors,
        last_error_note=last_error_note,
    )


def _expand_weekly_bucket_row(
    row: dict[str, Any],
    effective_today: dt.date,
    totals: dict[str, int],
) -> bool:
    week = row.get("week")
    days = row.get("days")
    if isinstance(week, bool) or not isinstance(week, (int, float)) or not isinstance(days, list):
        return False
    saw_numeric_day = False
    for idx, raw_count in enumerate(days):
        if isinstance(raw_count, bool) or not isinstance(raw_count, (int, float)):
            continue
        saw_numeric_day = True
        day_date = dt.datetime.fromtimestamp(week + idx * 86400, tz=timezone.utc).date()
        if day_date > effective_today:
            continue
        key = day_date.isoformat()
        totals[key] = totals.get(key, 0) + max(0, int(raw_count))
    return saw_numeric_day


def _trim_leading_zeros(entries: list[DailyCount]) -> list[DailyCount]:
    first_nonzero = next((i for i, entry in enumerate(entries) if entry.count > 0), None)
    return [] if first_nonzero is None else entries[first_nonzero:]


def _parse_history_response(
    body: str,
    today_utc: dt.date | None = None,
) -> tuple[list[DailyCount], str, str]:
    """Parse weekly-bucket or flat stars_history JSON; return (daily, state, note)."""
    try:
        rows = json.loads(body)
    except json.JSONDecodeError:
        return [], "error", "unrecognized_history_schema"
    if not isinstance(rows, list):
        return [], "error", "unrecognized_history_schema"
    if not rows:
        return [], "empty", "empty_history"

    effective_today = dt.datetime.now(timezone.utc).date() if today_utc is None else today_utc
    weekly_totals: dict[str, int] = {}
    flat_entries: list[DailyCount] = []
    matched_weekly = False
    matched_flat = False

    for row in rows:
        if not isinstance(row, dict):
            continue
        if "week" in row and "days" in row:
            if _expand_weekly_bucket_row(row, effective_today, weekly_totals):
                matched_weekly = True
            continue
        date_str = str(row.get("date") or row.get("day") or "")[:10]
        count = row.get("count", row.get("stars"))
        if len(date_str) == 10 and isinstance(count, (int, float)) and not isinstance(count, bool):
            matched_flat = True
            flat_entries.append(DailyCount(date=date_str, count=max(0, int(count))))

    if matched_weekly:
        ordered = [DailyCount(date=d, count=weekly_totals[d]) for d in sorted(weekly_totals)]
        trimmed = _trim_leading_zeros(ordered)
        return (trimmed, "ok", "weekly_buckets") if trimmed else ([], "empty", "empty_history")
    if matched_flat:
        flat_entries.sort(key=lambda entry: entry.date)
        return flat_entries, "ok", "ok"
    return [], "error", "unrecognized_history_schema"


def _parse_daily_history(body: str, today_utc: dt.date | None = None) -> list[DailyCount]:
    daily, _, _ = _parse_history_response(body, today_utc=today_utc)
    return daily


def _parse_owner_stargazers_items(body: str) -> tuple[list[str], list[ActorProfile], bool]:
    try:
        items = json.loads(body)
    except json.JSONDecodeError:
        return [], [], False
    timestamps: list[str] = []
    actors: list[ActorProfile] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        ts = item.get("starred_at")
        login = (item.get("user") or {}).get("login")
        if isinstance(ts, str):
            timestamps.append(ts)
        if isinstance(login, str):
            actors.append(ActorProfile(actor_id=login, starred_at=ts, source="owner"))
    return timestamps, actors, True


def _windowed_stargazer_pages(stars_total: int, per_page: int = 100) -> list[int]:
    last_page = max(1, (stars_total + per_page - 1) // per_page)
    return sorted({*range(1, min(4, last_page + 1)), *range(max(1, last_page - 2), last_page + 1)})


def _fetch_owner_stargazers_windowed(
    repo: str,
    stars_total: int,
    *,
    budget: ApiBudget,
    token: str,
    cache: SqliteEtagCache | None,
    skip_pages: set[int] | None = None,
) -> tuple[list[str], list[ActorProfile], ChannelStatus]:
    """Fetch first 3 + last 3 pages of /stargazers for owner-selfcheck or owner-access mode."""
    per_page = 100
    skipped = skip_pages or set()
    pages = [p for p in _windowed_stargazer_pages(stars_total, per_page) if p not in skipped]
    timestamps: list[str] = []
    actors: list[ActorProfile] = []

    for page in pages:
        url = f"{_API_BASE}/repos/{repo}/stargazers?per_page={per_page}&page={page}"
        code, body, note = _http_request(
            url,
            budget=budget,
            token=token,
            cache=cache,
            accept="application/vnd.github.star+json",
        )
        if note == "budget_exhausted":
            return timestamps, actors, ChannelStatus("owner_stargazers", "budget_exhausted", len(actors), note)
        if code in (403, 404):
            return timestamps, actors, ChannelStatus("owner_stargazers", "restricted", len(actors), f"HTTP {code}")
        if code != 200:
            return timestamps, actors, ChannelStatus("owner_stargazers", "error", len(actors), note)
        page_ts, page_actors, valid = _parse_owner_stargazers_items(body)
        if not valid:
            return timestamps, actors, ChannelStatus("owner_stargazers", "error", len(actors), "invalid JSON")
        timestamps.extend(page_ts)
        actors.extend(page_actors)

    state = "ok" if actors else "empty"
    return timestamps, actors, ChannelStatus("owner_stargazers", state, len(actors), f"{len(pages)} pages")


def _try_fetch_owner_stargazers(
    repo: str,
    stars_total: int,
    mode: AuditMode,
    *,
    owner_access: bool,
    budget: ApiBudget,
    token: str | None,
    cache: SqliteEtagCache | None,
) -> tuple[list[str], list[ActorProfile], ChannelStatus]:
    if not token:
        return [], [], ChannelStatus("owner_stargazers", "skipped", 0, "owner-selfcheck + token only")
    if mode == "owner-selfcheck" or owner_access:
        return _fetch_owner_stargazers_windowed(repo, stars_total, budget=budget, token=token, cache=cache)
    if mode != "unified":
        return [], [], ChannelStatus("owner_stargazers", "skipped", 0, "owner-selfcheck + token only")

    # Auto-probe page 1 in unified mode (1 API call); gracefully degrade if 403/404.
    probe_url = f"{_API_BASE}/repos/{repo}/stargazers?per_page=100&page=1"
    code, body, note = _http_request(
        probe_url,
        budget=budget,
        token=token,
        cache=cache,
        accept="application/vnd.github.star+json",
    )
    if note == "budget_exhausted":
        return [], [], ChannelStatus("owner_stargazers", "budget_exhausted", 0, note)
    if code in (403, 404):
        return [], [], ChannelStatus("owner_stargazers", "restricted", 0, f"HTTP {code}")
    if code != 200:
        return [], [], ChannelStatus("owner_stargazers", "error", 0, note)
    p1_ts, p1_actors, valid = _parse_owner_stargazers_items(body)
    if not valid:
        return [], [], ChannelStatus("owner_stargazers", "error", 0, "invalid JSON")
    if stars_total <= 100:
        return p1_ts, p1_actors, ChannelStatus("owner_stargazers", "ok" if p1_actors else "empty", len(p1_actors), "1 page")
    rest_ts, rest_actors, rest_ch = _fetch_owner_stargazers_windowed(
        repo, stars_total, budget=budget, token=token, cache=cache, skip_pages={1}
    )
    all_ts = [*p1_ts, *rest_ts]
    all_actors = [*p1_actors, *rest_actors]
    total_pages = len(_windowed_stargazer_pages(stars_total))
    final_state = "ok" if all_actors else rest_ch.status
    return all_ts, all_actors, ChannelStatus("owner_stargazers", final_state, len(all_actors), f"{total_pages} pages")


def _load_local_static_files(
    local_path: Path,
    *,
    max_files: int = _LOCAL_MAX_FILES,
    max_bytes_per_file: int = _LOCAL_MAX_BYTES_PER_FILE,
) -> tuple[dict[str, str], list[str], bool]:
    static_files: dict[str, str] = {}
    file_paths: list[str] = []
    truncated = False
    root_resolved = local_path.resolve()

    for dirpath, dirnames, filenames in os.walk(local_path, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _IGNORED_LOCAL_DIRS)
        dir_path = Path(dirpath)
        for filename in sorted(filenames):
            path = dir_path / filename
            if path.is_symlink():
                continue
            try:
                resolved = path.resolve()
                resolved.relative_to(root_resolved)
            except (OSError, ValueError):
                continue
            rel = path.relative_to(local_path).as_posix()
            file_paths.append(rel)
            if path.name not in _STATIC_CANDIDATES and path.suffix not in (".py", ".js", ".ts", ".sh", ".md", ".json"):
                continue
            if len(static_files) >= max_files:
                truncated = True
                continue
            try:
                size = path.stat().st_size
                if size > max_bytes_per_file:
                    truncated = True
                    continue
                content = path.read_bytes()
            except OSError:
                continue
            static_files[rel] = content.decode("utf-8", errors="replace")
    return static_files, file_paths, truncated


def _fetch_events_actors(
    repo: str,
    *,
    budget: ApiBudget,
    token: str | None,
    cache: SqliteEtagCache | None,
) -> tuple[list[str], dict[str, str], ChannelStatus]:
    url = f"{_API_BASE}/repos/{repo}/events?per_page=100"
    code, body, note = _http_request(url, budget=budget, token=token, cache=cache)
    if note == "budget_exhausted":
        return [], {}, ChannelStatus("events", "budget_exhausted", 0, note)
    if code != 200:
        state = "restricted" if code in (403, 404) else "error"
        return [], {}, ChannelStatus("events", state, 0, note)
    try:
        rows = json.loads(body)
    except json.JSONDecodeError:
        return [], {}, ChannelStatus("events", "error", 0, "invalid JSON")
    timestamps: list[str] = []
    actor_ts: dict[str, str] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get("type") != "WatchEvent":
            continue
        ts = row.get("created_at")
        login = (row.get("actor") or {}).get("login")
        if isinstance(ts, str):
            timestamps.append(ts)
            if isinstance(login, str) and _is_valid_actor_login(login) and login not in actor_ts:
                actor_ts[login] = ts
    return timestamps, actor_ts, ChannelStatus("events", "ok" if timestamps else "empty", len(timestamps))


def _fetch_forks_actors(
    repo: str,
    *,
    budget: ApiBudget,
    token: str | None,
    cache: SqliteEtagCache | None,
) -> tuple[list[str], ChannelStatus]:
    """Fetch oldest fork owner logins for historical actor coverage beyond /events."""
    url = f"{_API_BASE}/repos/{repo}/forks?per_page=30&sort=oldest"
    code, body, note = _http_request(url, budget=budget, token=token, cache=cache)
    if note == "budget_exhausted":
        return [], ChannelStatus("forks", "budget_exhausted", 0, note)
    if code != 200:
        state = "restricted" if code in (403, 404) else "error"
        return [], ChannelStatus("forks", state, 0, note)
    try:
        rows = json.loads(body)
    except json.JSONDecodeError:
        return [], ChannelStatus("forks", "error", 0, "invalid JSON")
    logins: list[str] = []
    seen: set[str] = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        login = (row.get("owner") or {}).get("login")
        if isinstance(login, str) and _is_valid_actor_login(login) and login not in seen:
            seen.add(login)
            logins.append(login)
    return logins, ChannelStatus("forks", "ok" if logins else "empty", len(logins))


def _fetch_graphql_watcher_logins(
    repo: str,
    *,
    budget: ApiBudget,
    token: str | None,
    cache: SqliteEtagCache | None,
) -> tuple[list[str], ChannelStatus]:
    """Fetch up to 15 watcher logins via one tiny authenticated GraphQL query."""
    if not token or "/" not in repo:
        return [], ChannelStatus("watchers", "skipped", 0, "unauthenticated or invalid repo")
    owner, name = repo.split("/", 1)
    safe_owner = json.dumps(owner)
    safe_name = json.dumps(name)
    query = f"{{ repository(owner: {safe_owner}, name: {safe_name}) {{ watchers(last: 15) {{ nodes {{ login }} }} }} }}"
    payload = json.dumps({"query": query}).encode("utf-8")
    code, body, note = _http_request(
        _GRAPHQL_URL,
        budget=budget,
        token=token,
        cache=cache,
        payload=payload,
        should_cache=_is_cacheable_graphql_body,
    )
    if note == "budget_exhausted":
        return [], ChannelStatus("watchers", "budget_exhausted", 0, note)
    if code != 200:
        return [], ChannelStatus("watchers", "error", 0, note)
    try:
        parsed = json.loads(body)
        nodes = (((parsed.get("data") or {}).get("repository") or {}).get("watchers") or {}).get("nodes") or []
    except (json.JSONDecodeError, AttributeError):
        return [], ChannelStatus("watchers", "error", 0, "invalid JSON")
    logins: list[str] = []
    seen: set[str] = set()
    for node in nodes:
        if not isinstance(node, dict):
            continue
        login = node.get("login")
        if isinstance(login, str) and _is_valid_actor_login(login) and login not in seen:
            seen.add(login)
            logins.append(login)
    return logins, ChannelStatus("watchers", "ok" if logins else "empty", len(logins))


def _sample_equidistant(items: Sequence[str], limit: int) -> list[str]:
    """Return up to limit valid logins spaced evenly across the deduplicated input."""
    if limit <= 0:
        return []
    deduped = list(dict.fromkeys(login for login in items if _is_valid_actor_login(login)))
    n = len(deduped)
    if n <= limit:
        return deduped
    return [deduped[int((m + 0.5) * n / limit)] for m in range(limit)]


def _merge_stratified_logins(
    event_logins: list[str],
    fork_logins: list[str],
    watcher_logins: list[str],
    *,
    cap: int = 30,
) -> list[str]:
    """Merge stratified actor handles (events<=15 equidistant, forks<=10, watchers<=10) up to cap."""
    merged: list[str] = []
    seen: set[str] = set()

    def _add(source: Sequence[str], limit: int | None = None) -> None:
        added = 0
        for login in source:
            if len(merged) >= cap or (limit is not None and added >= limit):
                return
            if not _is_valid_actor_login(login) or login in seen:
                continue
            seen.add(login)
            merged.append(login)
            added += 1

    _add(_sample_equidistant(event_logins, min(15, cap)), 15)
    _add(fork_logins, 10)
    _add(watcher_logins, 10)
    remaining_events = [login for login in event_logins if login not in seen]
    _add(_sample_equidistant(remaining_events, max(0, cap - len(merged))))
    _add(fork_logins)
    _add(watcher_logins)
    return merged


def _aggregate_timestamps_to_daily(timestamps: list[str]) -> list[DailyCount]:
    counts: Counter[str] = Counter()
    for ts in timestamps:
        if isinstance(ts, str) and len(ts) >= 10:
            day = ts[:10]
            if len(day) == 10 and day[4] == "-" and day[7] == "-":
                counts[day] += 1
    return [DailyCount(date=day, count=counts[day]) for day in sorted(counts)]


def _fetch_commits(
    repo: str,
    *,
    budget: ApiBudget,
    token: str | None,
    cache: SqliteEtagCache | None,
) -> tuple[list[CommitRecord], ChannelStatus]:
    url = f"{_API_BASE}/repos/{repo}/commits?per_page=30"
    code, body, note = _http_request(url, budget=budget, token=token, cache=cache)
    if note == "budget_exhausted":
        return [], ChannelStatus("commits", "budget_exhausted", 0, note)
    if code != 200:
        return [], ChannelStatus("commits", "error", 0, note)
    try:
        rows = json.loads(body)
    except json.JSONDecodeError:
        return [], ChannelStatus("commits", "error", 0, "invalid JSON")
    commits: list[CommitRecord] = []
    for row in rows if isinstance(rows, list) else []:
        commit_obj = row.get("commit") or {}
        author_obj = commit_obj.get("author") or {}
        login = (row.get("author") or {}).get("login") or author_obj.get("name") or "unknown"
        commits.append(
            CommitRecord(
                sha=str(row.get("sha") or ""),
                authored_at=str(author_obj.get("date") or ""),
                author_id=str(login),
                message=str(commit_obj.get("message") or ""),
            )
        )
    return commits, ChannelStatus("commits", "ok" if commits else "empty", len(commits))


def _fetch_releases(
    repo: str,
    *,
    budget: ApiBudget,
    token: str | None,
    cache: SqliteEtagCache | None,
) -> tuple[list[ReleaseRecord], ChannelStatus]:
    url = f"{_API_BASE}/repos/{repo}/releases?per_page=20"
    code, body, note = _http_request(url, budget=budget, token=token, cache=cache)
    if note == "budget_exhausted":
        return [], ChannelStatus("releases", "budget_exhausted", 0, note)
    if code != 200:
        return [], ChannelStatus("releases", "error", 0, note)
    try:
        rows = json.loads(body)
    except json.JSONDecodeError:
        return [], ChannelStatus("releases", "error", 0, "invalid JSON")
    releases: list[ReleaseRecord] = []
    for row in rows if isinstance(rows, list) else []:
        assets = row.get("assets") or []
        downloads = sum(int(a.get("download_count", 0)) for a in assets if isinstance(a, dict))
        releases.append(
            ReleaseRecord(
                tag_name=str(row.get("tag_name") or ""),
                published_at=str(row.get("published_at") or ""),
                asset_downloads=downloads,
            )
        )
    return releases, ChannelStatus("releases", "ok" if releases else "empty", len(releases))


def _build_actor_source_map(
    event_logins: Sequence[str],
    fork_logins: Sequence[str],
    watcher_logins: Sequence[str],
    owner_logins: Sequence[str] = (),
) -> dict[str, str]:
    """Assign each actor its primary stratum (precedence: owner > event > fork > watcher)."""
    sources: dict[str, str] = {}
    for label, group in (
        ("watcher", watcher_logins),
        ("fork", fork_logins),
        ("event", event_logins),
        ("owner", owner_logins),
    ):
        for login in group:
            if _is_valid_actor_login(login):
                sources[login] = label
    return sources


def _resolve_actor_profiles(
    logins: list[str],
    actor_ts: dict[str, str],
    *,
    budget: ApiBudget,
    token: str | None,
    cache: SqliteEtagCache | None,
    actor_sources: dict[str, str] | None = None,
) -> tuple[list[ActorProfile], ChannelStatus]:
    if not token or not logins:
        return [], ChannelStatus("reverse_starred", "skipped", 0, "unauthenticated or no handles")
    profile_map, gql_ch = _fetch_batched_graphql_actors(
        logins, budget=budget, token=token, cache=cache
    )
    enriched: list[ActorProfile] = []
    for login in logins[:30]:
        source = actor_sources.get(login, "event") if actor_sources else "event"
        prof = profile_map.get(login) or ActorProfile(actor_id=login, source=source)
        prof.source = source
        if not prof.starred_at and login in actor_ts:
            prof.starred_at = actor_ts[login]
        enriched.append(prof)
    return enriched, gql_ch


def _fetch_issues_and_forks(
    repo: str,
    *,
    budget: ApiBudget,
    token: str | None,
    cache: SqliteEtagCache | None,
) -> tuple[int | None, int | None, int | None, ChannelStatus]:
    url = f"{_API_BASE}/repos/{repo}/issues?state=all&per_page=100"
    code, body, note = _http_request(url, budget=budget, token=token, cache=cache)
    if note == "budget_exhausted":
        return None, None, None, ChannelStatus("issues_prs_forks", "budget_exhausted", 0, note)
    if code != 200:
        state = "restricted" if code in (403, 404) else "error"
        return None, None, None, ChannelStatus("issues_prs_forks", state, 0, note)
    try:
        rows = json.loads(body)
    except json.JSONDecodeError:
        return None, None, None, ChannelStatus("issues_prs_forks", "error", 0, "invalid JSON")
    owner_lower = repo.split("/", 1)[0].lower()
    issue_authors: set[str] = set()
    pr_authors: set[str] = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        login = (row.get("user") or {}).get("login")
        if not isinstance(login, str) or login.lower() == owner_lower:
            continue
        if "pull_request" in row:
            pr_authors.add(login)
        else:
            issue_authors.add(login)
    total = len(issue_authors) + len(pr_authors)
    return len(issue_authors), len(pr_authors), None, ChannelStatus("issues_prs_forks", "ok", total)


def _has_uncovered_spike_wave(
    daily_stars: list[DailyCount],
    stars_total: int,
    releases: list[ReleaseRecord],
    known_catalysts: list[str],
) -> bool:
    """Return True if daily_stars has a non-drip spike wave not already covered by a release/catalyst."""
    from geng_github.signals.temporal import segment_star_waves

    if len(daily_stars) < 7 or stars_total < 30:
        return False
    mad_mult = 6.0 if stars_total >= 25_000 else 3.5
    waves = segment_star_waves(daily_stars, mad_multiplier=mad_mult)
    spike_waves = [w for w in waves if w.get("kind") != "drip_plateau"]
    if not spike_waves:
        return False

    covered_dates: list[dt.date] = []
    for rel in releases:
        day = normalize_catalyst_date(rel.published_at)
        if day is not None:
            covered_dates.append(dt.date.fromisoformat(day))
    for raw in known_catalysts:
        day = normalize_catalyst_date(raw)
        if day is not None:
            covered_dates.append(dt.date.fromisoformat(day))

    for wave in spike_waves:
        w_start = dt.date.fromisoformat(str(wave["start_date"]))
        w_end = dt.date.fromisoformat(str(wave["end_date"]))
        overlaps = any(
            not (w_end < (cat - dt.timedelta(days=1)) or w_start > (cat + dt.timedelta(days=4)))
            for cat in covered_dates
        )
        if not overlaps:
            return True
    return False


def _should_discover_catalysts(
    snapshot: RepoSnapshot,
    *,
    discover_catalysts: bool,
) -> bool:
    """Gate public post search so steady repos and clear actor botnets pay 0ms overhead."""
    if not discover_catalysts:
        return False
    if not _has_uncovered_spike_wave(
        snapshot.daily_stars,
        snapshot.stars_total,
        snapshot.releases,
        snapshot.external_catalysts,
    ):
        return False
    from geng_github.signals.actors import evaluate_actors

    actor_res = evaluate_actors(snapshot)
    if actor_res.score is not None and actor_res.score >= 0.50:
        return False
    return True


def fetch_repo_snapshot(
    repo: str,
    mode: AuditMode,
    *,
    token: str | None = None,
    max_api_calls: int | None = None,
    cache: SqliteEtagCache | None = None,
    local_path: Path | None = None,
    use_gh_archive: bool = False,
    package_override: str | None = None,
    owner_access: bool = False,
    external_catalysts: Sequence[str] | None = None,
    discover_catalysts: bool = True,
) -> RepoSnapshot:
    """Fetch a capability-aware RepoSnapshot within ApiBudget and raw static guards."""
    effective_budget = _default_budget_for_mode(mode, owner_access=owner_access) if max_api_calls is None else max_api_calls
    budget = ApiBudget(max_calls=effective_budget)
    resolved_token = resolve_github_token(token)
    channels: list[ChannelStatus] = []

    meta_code, meta_body, meta_note = _http_request(
        f"{_API_BASE}/repos/{repo}",
        budget=budget,
        token=resolved_token,
        cache=cache,
    )
    if meta_code != 200:
        detail = (meta_body or meta_note)[:_MAX_ERROR_DETAIL_LEN] if meta_code == 0 else meta_note
        raise RepoUnreachableError(f"Repository {repo} unreachable ({detail}, HTTP {meta_code}).")
    meta = json.loads(meta_body)
    channels.append(ChannelStatus("repo_meta", "ok", 1, meta_note))

    stars_total = int(meta.get("stargazers_count") or 0)
    branch = str(meta.get("default_branch") or "main")

    hist_code, hist_body, hist_note = _http_request(
        f"{_API_BASE}/repos/{repo}/stargazers/history",
        budget=budget,
        token=resolved_token,
        cache=cache,
        should_cache=lambda body: _parse_history_response(body)[1] != "error",
    )
    if hist_code == 200:
        daily_stars, hist_state, hist_parse_note = _parse_history_response(hist_body)
        hist_detail = hist_parse_note if hist_state != "ok" else hist_note
    else:
        daily_stars = []
        hist_state = "restricted" if hist_code in (403, 404) else "error"
        hist_detail = (hist_body or hist_note)[:_MAX_ERROR_DETAIL_LEN] if hist_code == 0 else hist_note
    channels.append(ChannelStatus("stars_history", hist_state, len(daily_stars), hist_detail))

    star_timestamps, actor_ts, events_ch = _fetch_events_actors(
        repo, budget=budget, token=resolved_token, cache=cache
    )
    channels.append(events_ch)

    fork_logins, forks_ch = _fetch_forks_actors(
        repo, budget=budget, token=resolved_token, cache=cache
    )
    channels.append(forks_ch)

    watcher_logins, watchers_ch = _fetch_graphql_watcher_logins(
        repo, budget=budget, token=resolved_token, cache=cache
    )
    channels.append(watchers_ch)

    ext_issues, ext_prs, div_forks, coupling_ch = _fetch_issues_and_forks(
        repo, budget=budget, token=resolved_token, cache=cache
    )
    channels.append(coupling_ch)

    commits, commits_ch = _fetch_commits(repo, budget=budget, token=resolved_token, cache=cache)
    channels.append(commits_ch)

    releases, releases_ch = _fetch_releases(repo, budget=budget, token=resolved_token, cache=cache)
    channels.append(releases_ch)

    event_logins = list(actor_ts.keys())
    actors: list[ActorProfile] = []
    owner_ts, owner_actors, owner_ch = _try_fetch_owner_stargazers(
        repo,
        stars_total,
        mode,
        owner_access=owner_access,
        budget=budget,
        token=resolved_token,
        cache=cache,
    )
    channels.append(owner_ch)
    if owner_ts:
        star_timestamps = owner_ts
        actors = owner_actors
        for actor in actors:
            if actor.starred_at and actor.actor_id not in actor_ts:
                actor_ts[actor.actor_id] = actor.starred_at

    owner_logins = [a.actor_id for a in actors]
    primary_logins = owner_logins if owner_logins else event_logins
    candidate_logins = _merge_stratified_logins(primary_logins, fork_logins, watcher_logins, cap=30)
    actor_sources = _build_actor_source_map(event_logins, fork_logins, watcher_logins, owner_logins)
    enriched, gql_ch = _resolve_actor_profiles(
        candidate_logins,
        actor_ts,
        budget=budget,
        token=resolved_token,
        cache=cache,
        actor_sources=actor_sources,
    )
    channels.append(gql_ch)
    if enriched:
        actors = enriched

    timestamps_from_archive_only = False
    if use_gh_archive:
        had_prior_ts = bool(star_timestamps)
        archive_ts, arch_ch = fetch_gh_archive_watch_timestamps(repo, budget=budget, cache=cache)
        channels.append(arch_ch)
        if archive_ts:
            star_timestamps = list(dict.fromkeys([*star_timestamps, *archive_ts]))
            timestamps_from_archive_only = not had_prior_ts
            if not daily_stars:
                daily_stars = _aggregate_timestamps_to_daily(archive_ts)

    if local_path is not None:
        static_files, file_paths, static_truncated = _load_local_static_files(local_path)
        channels.append(ChannelStatus("static_raw", "ok", len(static_files), "local-dir"))
    else:
        static_files, static_truncated, static_ch = _fetch_static_raw_files(
            repo, branch, [], cache=cache
        )
        file_paths = list(static_files.keys())
        channels.append(static_ch)

    packages, pkg_channels = fetch_package_telemetry(
        repo,
        static_files,
        releases,
        budget=budget,
        cache=cache,
        override=package_override,
    )
    channels.extend(pkg_channels)

    manual_catalysts = normalize_catalyst_dates(external_catalysts)
    snapshot = RepoSnapshot(
        repo=repo,
        fetched_at=_utc_now_iso(),
        mode=mode,
        stars_total=stars_total,
        forks_count=int(meta.get("forks_count") or 0),
        subscribers_count=meta.get("subscribers_count"),
        created_at=meta.get("created_at"),
        pushed_at=meta.get("pushed_at"),
        description=str(meta.get("description") or ""),
        topics=list(meta.get("topics") or []),
        file_paths=file_paths,
        daily_stars=daily_stars,
        star_timestamps=star_timestamps,
        timestamps_from_archive_only=timestamps_from_archive_only,
        actors=actors,
        commits=commits,
        releases=releases,
        external_issue_authors=ext_issues,
        external_pr_authors=ext_prs,
        diverged_forks=div_forks,
        external_catalysts=manual_catalysts,
        packages=packages,
        static_files=static_files,
        static_truncated=static_truncated,
        channels=channels,
        api_calls_used=budget.used,
        api_calls_budget=budget.max_calls,
    )
    if _should_discover_catalysts(snapshot, discover_catalysts=discover_catalysts):
        auto_dates, cat_ch = fetch_external_catalysts(repo, cache=cache)
        merged_catalysts = normalize_catalyst_dates([*manual_catalysts, *auto_dates])
        snapshot.external_catalysts = merged_catalysts
        if manual_catalysts and cat_ch.status != "ok":
            cat_ch = ChannelStatus(
                "external_catalysts",
                "ok",
                len(merged_catalysts),
                "verified external catalyst(s)",
            )
        snapshot.channels.append(cat_ch)
    elif manual_catalysts:
        snapshot.channels.append(
            ChannelStatus(
                "external_catalysts",
                "ok",
                len(manual_catalysts),
                "verified external catalyst(s)",
            )
        )
    else:
        snapshot.channels.append(
            ChannelStatus("external_catalysts", "skipped", 0, "not triggered")
        )
    return snapshot


def _deserialize_daily(items: list[dict[str, Any]]) -> list[DailyCount]:
    return [DailyCount(date=str(i["date"]), count=int(i["count"])) for i in items]


def _deserialize_packages(items: list[dict[str, Any]]) -> list[PackageTelemetry]:
    return [
        PackageTelemetry(
            ecosystem=i["ecosystem"],
            package_name=str(i["package_name"]),
            daily_downloads=_deserialize_daily(i.get("daily_downloads") or []),
            peer_daily_median=_deserialize_daily(i.get("peer_daily_median") or []),
            release_dates=list(i.get("release_dates") or []),
            top_version_share=i.get("top_version_share"),
            dependents_count=int(i.get("dependents_count", 0)),
            mirrors_excluded=bool(i.get("mirrors_excluded", False)),
            status=i.get("status", "ok"),
        )
        for i in items
    ]


def load_snapshot_fixture(path: Path, mode_override: AuditMode | None = None) -> RepoSnapshot:
    """Deserialize an offline JSON snapshot fixture into a RepoSnapshot."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Fixture {path} must contain a JSON object.")

    mode: AuditMode = mode_override if mode_override is not None else payload.get("mode", "unified")
    return RepoSnapshot(
        repo=str(payload["repo"]),
        fetched_at=str(payload.get("fetched_at") or _utc_now_iso()),
        mode=mode,
        stars_total=int(payload["stars_total"]),
        forks_count=int(payload.get("forks_count", 0)),
        subscribers_count=payload.get("subscribers_count"),
        created_at=payload.get("created_at"),
        pushed_at=payload.get("pushed_at"),
        description=str(payload.get("description") or ""),
        topics=list(payload.get("topics") or []),
        file_paths=list(payload.get("file_paths") or []),
        daily_stars=_deserialize_daily(payload.get("daily_stars") or []),
        star_timestamps=list(payload.get("star_timestamps") or []),
        timestamps_from_archive_only=bool(payload.get("timestamps_from_archive_only", False)),
        actors=[ActorProfile(**a) for a in (payload.get("actors") or [])],
        commits=[CommitRecord(**c) for c in (payload.get("commits") or [])],
        releases=[ReleaseRecord(**r) for r in (payload.get("releases") or [])],
        external_issue_authors=payload.get("external_issue_authors"),
        external_pr_authors=payload.get("external_pr_authors"),
        diverged_forks=payload.get("diverged_forks"),
        workflow_matrix_jobs=int(payload.get("workflow_matrix_jobs", 0)),
        external_catalysts=list(payload.get("external_catalysts") or []),
        packages=_deserialize_packages(payload.get("packages") or []),
        static_files=dict(payload.get("static_files") or {}),
        static_truncated=bool(payload.get("static_truncated", False)),
        channels=[ChannelStatus(**ch) for ch in (payload.get("channels") or [])],
        api_calls_used=int(payload.get("api_calls_used", 0)),
        api_calls_budget=int(payload.get("api_calls_budget", _default_budget_for_mode(mode))),
    )
