"""Registry discovery and telemetry fetching for npm, PyPI, and GitHub Releases."""

from __future__ import annotations

import configparser
import datetime as dt
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from geng_github.cache import ApiBudget, SqliteEtagCache, build_ssl_context
from geng_github.models import ChannelStatus, DailyCount, PackageTelemetry, ReleaseRecord

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    tomllib = None  # type: ignore[assignment]

_USER_AGENT = "geng-github/0.1 (static-audit; stdlib)"
_HTTP_TIMEOUT_SECONDS = 10.0
_DEFAULT_CACHE_TTL_SECONDS = 3600
_NPM_LOOKBACK_DAYS = 90

_NPM_NAME_RE = re.compile(r"^(?:@[a-z0-9._-]+/)?[a-z0-9._-]+$", re.IGNORECASE)
_PYPI_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SETUP_PY_NAME_RE = re.compile(r"""\bname\s*=\s*["']([A-Za-z0-9][A-Za-z0-9._-]*)["']""")
_TOML_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_TOML_NAME_RE = re.compile(r"""^\s*name\s*=\s*["']([A-Za-z0-9][A-Za-z0-9._-]*)["']""")
_ISO_DATE_PREFIX_LEN = 10


def _parse_override(override: str) -> tuple[str, str]:
    raw = override.strip()
    if ":" not in raw:
        raise ValueError(f"Package override must use '<npm|pypi>:<name>', got {override!r}")
    ecosystem, name = raw.split(":", 1)
    eco = ecosystem.strip().lower()
    pkg = name.strip()
    if eco == "npm" and _NPM_NAME_RE.match(pkg):
        return ("npm", pkg)
    if eco == "pypi" and _PYPI_NAME_RE.match(pkg):
        return ("pypi", pkg)
    raise ValueError(f"Unsupported or invalid package override: {override!r}")


def _manifest_priority(path: str) -> tuple[int, str]:
    # Prefer repository-root manifests before nested subpackages.
    depth = path.strip("/").count("/")
    return (depth, path)


def _extract_npm_name(content: str) -> str | None:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict) or parsed.get("private") is True:
        return None
    name = parsed.get("name")
    if isinstance(name, str) and _NPM_NAME_RE.match(name.strip()):
        return name.strip()
    return None


def _extract_pyproject_name_fallback(content: str) -> str | None:
    # Fallback for Python 3.10 where stdlib tomllib is unavailable.
    section = ""
    for line in content.splitlines():
        sec_match = _TOML_SECTION_RE.match(line)
        if sec_match:
            section = sec_match.group(1).strip()
            continue
        if section in {"project", "tool.poetry"}:
            name_match = _TOML_NAME_RE.match(line)
            if name_match:
                return name_match.group(1)
    return None


def _extract_pyproject_name(content: str) -> str | None:
    if tomllib is None:
        return _extract_pyproject_name_fallback(content)
    try:
        parsed = tomllib.loads(content)
    except ValueError:
        return None
    project = parsed.get("project")
    if isinstance(project, dict) and isinstance(project.get("name"), str):
        candidate = project["name"].strip()
        if _PYPI_NAME_RE.match(candidate):
            return candidate
    poetry = parsed.get("tool", {}).get("poetry") if isinstance(parsed.get("tool"), dict) else None
    if isinstance(poetry, dict) and isinstance(poetry.get("name"), str):
        candidate = poetry["name"].strip()
        if _PYPI_NAME_RE.match(candidate):
            return candidate
    return None


def _extract_setup_cfg_name(content: str) -> str | None:
    parser = configparser.ConfigParser()
    try:
        parser.read_string(content)
    except configparser.Error:
        return None
    if not parser.has_option("metadata", "name"):
        return None
    candidate = parser.get("metadata", "name").strip()
    return candidate if _PYPI_NAME_RE.match(candidate) else None


def _extract_setup_py_name(content: str) -> str | None:
    match = _SETUP_PY_NAME_RE.search(content)
    return match.group(1) if match else None


def _add_unique_mapping(
    mappings: list[tuple[str, str]],
    seen: set[tuple[str, str]],
    entry: tuple[str, str],
) -> None:
    if entry not in seen:
        seen.add(entry)
        mappings.append(entry)


def _discover_from_manifest(path: str, content: str) -> tuple[str, str] | None:
    filename = Path(path).name
    if filename == "package.json":
        name = _extract_npm_name(content)
        return ("npm", name) if name else None
    if filename == "pyproject.toml":
        name = _extract_pyproject_name(content)
        return ("pypi", name) if name else None
    if filename == "setup.cfg":
        name = _extract_setup_cfg_name(content)
        return ("pypi", name) if name else None
    if filename == "setup.py":
        name = _extract_setup_py_name(content)
        return ("pypi", name) if name else None
    return None


def discover_package_mappings(
    static_files: dict[str, str],
    releases: list[ReleaseRecord],
    override: str | None = None,
) -> list[tuple[str, str]]:
    """Discover verified (ecosystem, package_name) mappings without executing code."""
    mappings: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    if override:
        _add_unique_mapping(mappings, seen, _parse_override(override))
    else:
        for path in sorted(static_files.keys(), key=_manifest_priority):
            found = _discover_from_manifest(path, static_files[path])
            if found is not None:
                _add_unique_mapping(mappings, seen, found)

    if releases:
        _add_unique_mapping(mappings, seen, ("github_releases", "releases"))
    return mappings


def _build_request(url: str, etag: str | None) -> urllib.request.Request:
    headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}
    if etag:
        headers["If-None-Match"] = etag
    return urllib.request.Request(url, headers=headers, method="GET")


def _cached_get_json(
    url: str,
    *,
    budget: ApiBudget,
    cache: SqliteEtagCache | None,
) -> tuple[dict[str, Any] | None, str, str]:
    """Fetch JSON via SQLite ETag cache under ApiBudget; returns (payload, state, note)."""
    stale_entry = None
    if cache is not None:
        fresh = cache.get(url, ttl_seconds=_DEFAULT_CACHE_TTL_SECONDS)
        if fresh is not None:
            return _decode_cached_body(fresh.body, fresh.status_code)
        stale_entry = cache.get_stale(url)

    if budget.remaining <= 0:
        return (None, "budget_exhausted", "API budget exhausted before registry fetch")

    request = _build_request(url, stale_entry.etag if stale_entry else None)
    try:
        with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT_SECONDS, context=build_ssl_context()) as response:
            status_code = getattr(response, "status", response.getcode())
            raw_body = response.read().decode("utf-8", errors="replace")
            response_etag = response.headers.get("ETag")
    except urllib.error.HTTPError as exc:
        if exc.code == 304 and stale_entry is not None:
            if cache is not None:
                cache.put(url, stale_entry.etag, stale_entry.status_code, stale_entry.body)
            return _decode_cached_body(stale_entry.body, stale_entry.status_code)
        budget.consume(1)
        if exc.code == 404:
            if cache is not None:
                cache.put(url, None, 404, "{}")
            return (None, "empty", "HTTP 404 package not found")
        return (None, "error", f"HTTP {exc.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        budget.consume(1)
        return (None, "error", f"network error: {type(exc).__name__}")

    budget.consume(1)
    if cache is not None:
        cache.put(url, response_etag, status_code, raw_body)
    return _decode_cached_body(raw_body, status_code)


def _decode_cached_body(body: str, status_code: int) -> tuple[dict[str, Any] | None, str, str]:
    if status_code == 404:
        return (None, "empty", "HTTP 404 (cached)")
    if status_code >= 400:
        return (None, "error", f"HTTP {status_code} (cached)")
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return (None, "error", "invalid JSON payload")
    if not isinstance(parsed, dict):
        return (None, "error", "unexpected JSON root type")
    return (parsed, "ok", "")


def _parse_npm_daily(payload: dict[str, Any]) -> list[DailyCount]:
    # Boundary: downloads missing, empty, or containing malformed rows.
    rows = payload.get("downloads")
    if not isinstance(rows, list):
        return []
    daily: list[DailyCount] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = row.get("day")
        count = row.get("downloads")
        if isinstance(day, str) and len(day) >= _ISO_DATE_PREFIX_LEN and isinstance(count, int):
            daily.append(DailyCount(date=day[:_ISO_DATE_PREFIX_LEN], count=max(0, count)))
    daily.sort(key=lambda entry: entry.date)
    return daily


def _parse_npm_release_dates(payload: dict[str, Any]) -> list[str]:
    times = payload.get("time")
    if not isinstance(times, dict):
        return []
    dates: set[str] = set()
    for key, timestamp in times.items():
        if key in {"created", "modified"}:
            continue
        if isinstance(timestamp, str) and len(timestamp) >= _ISO_DATE_PREFIX_LEN:
            dates.add(timestamp[:_ISO_DATE_PREFIX_LEN])
    return sorted(dates)


def _fetch_npm_telemetry(
    package_name: str,
    *,
    budget: ApiBudget,
    cache: SqliteEtagCache | None,
) -> tuple[PackageTelemetry, ChannelStatus]:
    end_date = dt.datetime.now(dt.timezone.utc).date()
    start_date = end_date - dt.timedelta(days=_NPM_LOOKBACK_DAYS - 1)
    encoded_name = urllib.parse.quote(package_name, safe="@/")
    range_url = f"https://api.npmjs.org/downloads/range/{start_date}:{end_date}/{encoded_name}"

    payload, state, note = _cached_get_json(range_url, budget=budget, cache=cache)
    if state != "ok" or payload is None:
        return (
            PackageTelemetry(ecosystem="npm", package_name=package_name, status=state),  # type: ignore[arg-type]
            ChannelStatus(channel="registry_npm", status=state, items=0, note=note),  # type: ignore[arg-type]
        )

    daily = _parse_npm_daily(payload)
    release_dates: list[str] = []
    if budget.remaining > 0:
        meta_url = f"https://registry.npmjs.org/{encoded_name}"
        meta_payload, meta_state, _ = _cached_get_json(meta_url, budget=budget, cache=cache)
        if meta_state == "ok" and meta_payload is not None:
            release_dates = _parse_npm_release_dates(meta_payload)

    final_state = "ok" if daily else "empty"
    return (
        PackageTelemetry(
            ecosystem="npm",
            package_name=package_name,
            daily_downloads=daily,
            release_dates=release_dates,
            status=final_state,
        ),
        ChannelStatus(
            channel="registry_npm",
            status=final_state,
            items=len(daily),
            note="" if daily else "empty npm download range",
        ),
    )


def _parse_pypi_daily_without_mirrors(payload: dict[str, Any]) -> list[DailyCount]:
    # Boundary: only sum category == "without_mirrors" to strip automated mirror syncs.
    rows = payload.get("data")
    if not isinstance(rows, list):
        return []
    totals_by_date: dict[str, int] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("category") != "without_mirrors":
            continue
        day = row.get("date")
        count = row.get("downloads")
        if isinstance(day, str) and len(day) >= _ISO_DATE_PREFIX_LEN and isinstance(count, int):
            key = day[:_ISO_DATE_PREFIX_LEN]
            totals_by_date[key] = totals_by_date.get(key, 0) + max(0, count)
    return [DailyCount(date=day, count=totals_by_date[day]) for day in sorted(totals_by_date)]


def _parse_pypi_release_dates(payload: dict[str, Any]) -> list[str]:
    releases = payload.get("releases")
    if not isinstance(releases, dict):
        return []
    dates: set[str] = set()
    for artifacts in releases.values():
        if not isinstance(artifacts, list):
            continue
        upload_dates = [
            str(entry.get("upload_time_iso_8601") or entry.get("upload_time") or "")[:_ISO_DATE_PREFIX_LEN]
            for entry in artifacts
            if isinstance(entry, dict)
        ]
        valid = [d for d in upload_dates if len(d) == _ISO_DATE_PREFIX_LEN]
        if valid:
            dates.add(min(valid))
    return sorted(dates)


def _fetch_pypi_telemetry(
    package_name: str,
    *,
    budget: ApiBudget,
    cache: SqliteEtagCache | None,
) -> tuple[PackageTelemetry, ChannelStatus]:
    encoded_name = urllib.parse.quote(package_name, safe="")
    stats_url = f"https://pypistats.org/api/packages/{encoded_name}/overall?mirrors=false"

    payload, state, note = _cached_get_json(stats_url, budget=budget, cache=cache)
    if state != "ok" or payload is None:
        return (
            PackageTelemetry(
                ecosystem="pypi",
                package_name=package_name,
                mirrors_excluded=True,
                status=state,  # type: ignore[arg-type]
            ),
            ChannelStatus(channel="registry_pypi", status=state, items=0, note=note),  # type: ignore[arg-type]
        )

    daily = _parse_pypi_daily_without_mirrors(payload)
    release_dates: list[str] = []
    meta_note = ""
    if budget.remaining > 0:
        meta_url = f"https://pypi.org/pypi/{encoded_name}/json"
        meta_payload, meta_state, meta_err = _cached_get_json(meta_url, budget=budget, cache=cache)
        if meta_state == "ok" and meta_payload is not None:
            release_dates = _parse_pypi_release_dates(meta_payload)
        elif meta_state != "ok":
            meta_note = f"releases unavailable ({meta_err})"
    else:
        meta_note = "releases skipped (budget exhausted)"

    final_state = "ok" if daily else "empty"
    return (
        PackageTelemetry(
            ecosystem="pypi",
            package_name=package_name,
            daily_downloads=daily,
            release_dates=release_dates,
            mirrors_excluded=True,
            status=final_state,
        ),
        ChannelStatus(
            channel="registry_pypi",
            status=final_state,
            items=len(daily),
            note=meta_note if daily else "empty without_mirrors series",
        ),
    )


def _build_releases_telemetry(
    repo: str,
    releases: list[ReleaseRecord],
) -> tuple[PackageTelemetry, ChannelStatus]:
    dates = sorted(
        {
            rel.published_at[:_ISO_DATE_PREFIX_LEN]
            for rel in releases
            if len(rel.published_at) >= _ISO_DATE_PREFIX_LEN
        }
    )
    return (
        PackageTelemetry(
            ecosystem="github_releases",
            package_name=repo,
            release_dates=dates,
            status="ok",
        ),
        ChannelStatus(channel="registry_github_releases", status="ok", items=len(releases)),
    )


def fetch_package_telemetry(
    repo: str,
    static_files: dict[str, str],
    releases: list[ReleaseRecord],
    *,
    budget: ApiBudget,
    cache: SqliteEtagCache | None = None,
    override: str | None = None,
) -> tuple[list[PackageTelemetry], list[ChannelStatus]]:
    """Fetch cross-ecosystem download telemetry under ApiBudget with graceful degradation."""
    mappings = discover_package_mappings(static_files, releases, override=override)
    telemetries: list[PackageTelemetry] = []
    statuses: list[ChannelStatus] = []

    for ecosystem, package_name in mappings:
        if ecosystem == "npm":
            tel, status = _fetch_npm_telemetry(package_name, budget=budget, cache=cache)
        elif ecosystem == "pypi":
            tel, status = _fetch_pypi_telemetry(package_name, budget=budget, cache=cache)
        else:
            tel, status = _build_releases_telemetry(repo, releases)
        telemetries.append(tel)
        statuses.append(status)

    return telemetries, statuses
