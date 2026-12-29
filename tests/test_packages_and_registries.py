"""Offline unit tests for registry discovery, fetching, and package signal scoring."""

from __future__ import annotations

import datetime as dt
import email.message
import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from geng_github.cache import ApiBudget, SqliteEtagCache
from geng_github.fetchers.registries import (
    _extract_pyproject_name_fallback,
    discover_package_mappings,
    fetch_package_telemetry,
)
from geng_github.models import CommitRecord, DailyCount, PackageTelemetry, ReleaseRecord, RepoSnapshot
from geng_github.signals.packages import evaluate_packages

FIXTURES_DIR = Path(__file__).parent / "fixtures"


class _FakeHttpResponse:
    def __init__(self, body: str, status: int = 200, etag: str | None = None) -> None:
        self._stream = io.BytesIO(body.encode("utf-8"))
        self.status = status
        self.headers: dict[str, str] = {}
        if etag is not None:
            self.headers["ETag"] = etag

    def read(self) -> bytes:
        return self._stream.read()

    def getcode(self) -> int:
        return self.status

    def __enter__(self) -> _FakeHttpResponse:
        return self

    def __exit__(self, *_: object) -> None:
        return None


def _make_snapshot(
    *,
    stars_total: int = 500,
    packages: list[PackageTelemetry] | None = None,
    releases: list[ReleaseRecord] | None = None,
    commits: list[CommitRecord] | None = None,
    workflow_matrix_jobs: int = 0,
    daily_stars: list[DailyCount] | None = None,
) -> RepoSnapshot:
    return RepoSnapshot(
        repo="synth-org/demo-pkg",
        fetched_at="2026-06-30T00:00:00Z",
        mode="skill-vetting",
        stars_total=stars_total,
        forks_count=40,
        packages=packages or [],
        releases=releases or [],
        commits=commits or [],
        workflow_matrix_jobs=workflow_matrix_jobs,
        daily_stars=daily_stars or [],
    )


def _load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def test_discover_package_mappings_manifests_and_private_skip() -> None:
    files = {
        "packages/sub/package.json": json.dumps({"name": "@synth/nested-pkg"}),
        "package.json": json.dumps({"name": "@synth/private-app", "private": True}),
        "pyproject.toml": '[project]\nname = "synth-demo-tool"\n',
    }
    releases = [ReleaseRecord(tag_name="v1.0.0", published_at="2026-06-01T00:00:00Z", asset_downloads=120)]
    mappings = discover_package_mappings(files, releases)
    assert ("pypi", "synth-demo-tool") in mappings
    assert ("npm", "@synth/nested-pkg") in mappings
    assert ("npm", "@synth/private-app") not in mappings
    assert ("github_releases", "releases") in mappings


def test_discover_package_mappings_poetry_setup_and_override() -> None:
    pyproject_poetry = '[tool.poetry]\nname = "synth-poetry-lib"\nversion = "0.1.0"\n'
    assert _extract_pyproject_name_fallback(pyproject_poetry) == "synth-poetry-lib"
    assert discover_package_mappings({"pyproject.toml": pyproject_poetry}, []) == [
        ("pypi", "synth-poetry-lib")
    ]
    assert discover_package_mappings({"setup.cfg": "[metadata]\nname = synth-cfg-lib\n"}, []) == [
        ("pypi", "synth-cfg-lib")
    ]
    assert discover_package_mappings({"setup.py": 'setup(name="synth-py-lib")\n'}, []) == [
        ("pypi", "synth-py-lib")
    ]
    assert discover_package_mappings({"package.json": '{"name":"ignored"}'}, [], override="npm:@synth/forced") == [
        ("npm", "@synth/forced")
    ]
    with pytest.raises(ValueError):
        discover_package_mappings({}, [], override="cargo:unsupported")


def test_fetch_npm_and_cache_etag_304_zero_budget() -> None:
    npm_fixture = _load_fixture("pkg_npm_anomalies.json")
    range_body = json.dumps({"downloads": npm_fixture["blackout_series"]})
    meta_body = json.dumps({"time": {"created": "2025-01-01T00:00:00Z", "1.0.0": "2026-06-10T00:00:00Z"}})
    calls: list[str] = []

    def fake_urlopen(req: urllib.request.Request, timeout: float = 10.0, context: object = None) -> _FakeHttpResponse:
        calls.append(req.full_url)
        if "api.npmjs.org" in req.full_url:
            if req.get_header("If-none-match") == '"npm-v1"':
                raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", email.message.Message(), None)
            return _FakeHttpResponse(range_body, status=200, etag='"npm-v1"')
        if req.get_header("If-none-match") == '"meta-v1"':
            raise urllib.error.HTTPError(req.full_url, 304, "Not Modified", email.message.Message(), None)
        return _FakeHttpResponse(meta_body, status=200, etag='"meta-v1"')

    files = {"package.json": json.dumps({"name": "@synth/demo-cli"})}
    with SqliteEtagCache(":memory:") as cache, patch("urllib.request.urlopen", side_effect=fake_urlopen):
        budget = ApiBudget(max_calls=10)
        telemetry, statuses = fetch_package_telemetry("synth-org/demo-cli", files, [], budget=budget, cache=cache)
        assert len(telemetry) == 1
        assert telemetry[0].ecosystem == "npm"
        assert telemetry[0].status == "ok"
        assert len(telemetry[0].daily_downloads) == len(npm_fixture["blackout_series"])
        assert telemetry[0].release_dates == ["2026-06-10"]
        assert statuses[0].status == "ok"
        assert budget.used == 2

        # Second call hits fresh SQLite cache with zero budget consumed.
        fetch_package_telemetry("synth-org/demo-cli", files, [], budget=budget, cache=cache)
        assert budget.used == 2
        assert len(calls) == 2

        # Expire TTL manually to exercise conditional ETag 304 revalidation (still 0 budget cost).
        cache._conn.execute("UPDATE http_cache SET fetched_at = 0")
        cache._conn.commit()
        fetch_package_telemetry("synth-org/demo-cli", files, [], budget=budget, cache=cache)
        assert budget.used == 2


def test_fetch_pypi_without_mirrors_and_error_degradation() -> None:
    pypi_fixture = _load_fixture("pkg_pypi_mirrors.json")

    def fake_urlopen(req: urllib.request.Request, timeout: float = 10.0, context: object = None) -> _FakeHttpResponse:
        if "pypistats.org" in req.full_url:
            return _FakeHttpResponse(json.dumps(pypi_fixture["pypistats_payload"]), status=200)
        if "pypi.org" in req.full_url:
            return _FakeHttpResponse(json.dumps(pypi_fixture["pypi_metadata_payload"]), status=200)
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", email.message.Message(), None)

    files = {"pyproject.toml": '[project]\nname = "synth-demo-tool"\n'}
    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        budget = ApiBudget(max_calls=5)
        telemetry, statuses = fetch_package_telemetry("synth-org/demo-tool", files, [], budget=budget)
        assert telemetry[0].ecosystem == "pypi"
        assert telemetry[0].mirrors_excluded is True
        assert telemetry[0].release_dates == ["2026-05-01", "2026-06-10"]
        assert all(d.count != 9500 for d in telemetry[0].daily_downloads)
        assert statuses[0].status == "ok"

    # HTTP 404 and exhausted budget degrade cleanly without raising.
    def fake_404(req: urllib.request.Request, timeout: float = 10.0, context: object = None) -> _FakeHttpResponse:
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", email.message.Message(), None)

    with patch("urllib.request.urlopen", side_effect=fake_404):
        tel_404, st_404 = fetch_package_telemetry("synth-org/missing", files, [], budget=ApiBudget(5))
        assert tel_404[0].status == "empty"
        assert st_404[0].status == "empty"

    empty_budget = ApiBudget(max_calls=0)
    tel_budget, st_budget = fetch_package_telemetry("synth-org/demo", files, [], budget=empty_budget)
    assert tel_budget[0].status == "budget_exhausted"
    assert st_budget[0].status == "budget_exhausted"


def test_evaluate_packages_disabled_without_data() -> None:
    snapshot = _make_snapshot(packages=[], releases=[])
    res = evaluate_packages(snapshot)
    assert res.status == "disabled"
    assert res.score is None
    assert res.coverage == 0.0


def test_evaluate_packages_npm_blackout_rebound() -> None:
    fixture = _load_fixture("pkg_npm_anomalies.json")
    daily = [DailyCount(date=row["day"], count=row["downloads"]) for row in fixture["blackout_series"]]
    pkg = PackageTelemetry(ecosystem="npm", package_name="@synth/demo-cli", daily_downloads=daily, status="ok")
    res = evaluate_packages(_make_snapshot(packages=[pkg]))
    assert res.status == "ok"
    assert res.score is not None and res.score >= 0.70
    assert "npm_blackout:2026-06-10" in res.evidence_ids
    assert res.metrics["npm_blackout_count"] == 1


def test_evaluate_packages_npm_weekend_inversion_peer_and_pinning() -> None:
    fixture = _load_fixture("pkg_npm_anomalies.json")
    daily = [DailyCount(date=row["day"], count=row["downloads"]) for row in fixture["weekend_inverted_series"]]
    peer = [DailyCount(date=row["day"], count=10) for row in fixture["weekend_inverted_series"]]
    pkg = PackageTelemetry(
        ecosystem="npm",
        package_name="@synth/demo-cli",
        daily_downloads=daily,
        peer_daily_median=peer,
        top_version_share=0.92,
        status="ok",
    )
    res = evaluate_packages(_make_snapshot(packages=[pkg]))
    assert res.score is not None and res.score >= 0.90
    assert "npm_weekend_inversion" in res.evidence_ids
    assert "npm_peer_divergence" in res.evidence_ids
    assert "npm_old_version_pin" in res.evidence_ids


def test_evaluate_packages_npm_isolated_log_mad_spike() -> None:
    # 35 days gives each weekday >= 5 observations for a tight weekday MAD.
    start = dt.date(2026, 5, 18)
    extended: list[DailyCount] = []
    for offset in range(35):
        day = start + dt.timedelta(days=offset)
        base = 300 if day.weekday() < 5 else 150
        count = base + (offset % 3) * 2
        if offset == 22:
            count = 15000
        extended.append(DailyCount(date=day.isoformat(), count=count))
    pkg = PackageTelemetry(ecosystem="npm", package_name="@synth/spike-pkg", daily_downloads=extended, status="ok")
    res = evaluate_packages(_make_snapshot(packages=[pkg]))
    assert res.metrics["npm_isolated_spike_count"] == 1
    assert res.score is not None and res.score >= 0.55

    # When the spike lands inside [0, +2] of a release date, it is masked out.
    spike_date = (start + dt.timedelta(days=22)).isoformat()
    pkg_with_rel = PackageTelemetry(
        ecosystem="npm",
        package_name="@synth/spike-pkg",
        daily_downloads=extended,
        release_dates=[spike_date],
        status="ok",
    )
    res_rel = evaluate_packages(_make_snapshot(packages=[pkg_with_rel]))
    assert res_rel.metrics["npm_isolated_spike_count"] == 0
    assert res_rel.score == 0.0


def test_evaluate_packages_pypi_release_masking_and_p10_floor() -> None:
    fixture = _load_fixture("pkg_pypi_mirrors.json")
    rows = [
        DailyCount(date=row["date"], count=row["downloads"])
        for row in fixture["pypistats_payload"]["data"]
        if row["category"] == "without_mirrors"
    ]
    pkg = PackageTelemetry(
        ecosystem="pypi",
        package_name="synth-demo-tool",
        daily_downloads=rows,
        release_dates=fixture["release_dates"],
        mirrors_excluded=True,
        status="ok",
    )
    res = evaluate_packages(_make_snapshot(packages=[pkg]))
    assert res.status == "ok"
    assert res.metrics["pypi_masked_release_days"] == 3
    assert res.metrics["pypi_blackout_count"] == 0
    assert res.score == 0.0


def test_evaluate_packages_github_releases_disconnect() -> None:
    releases = [ReleaseRecord(tag_name="v1.0.0", published_at="2026-06-01T00:00:00Z", asset_downloads=5)]
    daily_stars = [DailyCount(date=f"2026-06-{day:02d}", count=40) for day in range(1, 21)]
    res = evaluate_packages(_make_snapshot(stars_total=1000, releases=releases, daily_stars=daily_stars))
    assert res.status == "ok"
    assert res.coverage == 0.6
    assert res.score is not None and res.score >= 0.85
    assert "github_releases_disconnect" in res.evidence_ids


def test_evaluate_packages_ci_gate_blocks_bot_loop_and_exempts_legit() -> None:
    start = dt.date(2026, 6, 1)
    steady_200k = [
        DailyCount(date=(start + dt.timedelta(days=i)).isoformat(), count=6600 + (i % 5) * 40)
        for i in range(30)
    ]
    legit_pkg = PackageTelemetry(
        ecosystem="pypi",
        package_name="synth-ci-lib",
        daily_downloads=steady_200k,
        dependents_count=42,
        mirrors_excluded=True,
        status="ok",
    )
    commits = [
        CommitRecord(sha=f"abc{i:04d}", authored_at=f"2026-06-{(i % 28) + 1:02d}T10:00:00Z", author_id="dev-1", message="ci")
        for i in range(15)
    ]
    legit_snap = _make_snapshot(stars_total=45, packages=[legit_pkg], commits=commits, workflow_matrix_jobs=6)
    legit_res = evaluate_packages(legit_snap, ci_mirror_exempt=True)
    assert legit_res.metrics["ci_plausible"] is True
    assert legit_res.metrics["ci_gate_eligible"] is True
    assert legit_res.status == "exempted"
    assert legit_res.score == 0.0

    # Zero-dependent 5,000/day npm bot loop must NOT pass CI plausibility even with workflow_matrix_jobs=10.
    bot_5k = [
        DailyCount(date=(start + dt.timedelta(days=i)).isoformat(), count=5000 + (i % 2) * 10)
        for i in range(30)
    ]
    bot_pkg = PackageTelemetry(
        ecosystem="npm",
        package_name="@synth/bot-loop",
        daily_downloads=bot_5k,
        dependents_count=0,
        status="ok",
    )
    bot_snap = _make_snapshot(stars_total=50, packages=[bot_pkg], commits=commits, workflow_matrix_jobs=10)
    bot_res = evaluate_packages(bot_snap, ci_mirror_exempt=False)
    assert bot_res.metrics["ci_plausible"] is False
    assert bot_res.metrics["ci_gate_eligible"] is False
    assert bot_res.metrics["downloads_per_star"] == 100.1


def test_evaluate_packages_weekend_aware_blackout_guard() -> None:
    import ssl

    # Normal weekday developer tool: weekend dips sharply (weekend_ratio < 0.50).
    start = dt.date(2026, 6, 1)  # Monday
    weekday_tool_series: list[DailyCount] = []
    for offset in range(28):
        day = start + dt.timedelta(days=offset)
        if day.weekday() < 5:
            count = 1000
        elif day.weekday() == 5:
            count = 220
        else:
            count = 120  # isolated Sunday drop >80% vs neighbor median
        weekday_tool_series.append(DailyCount(date=day.isoformat(), count=count))

    dev_pkg = PackageTelemetry(
        ecosystem="pypi",
        package_name="synth-weekday-tool",
        daily_downloads=weekday_tool_series,
        mirrors_excluded=True,
        status="ok",
    )
    dev_res = evaluate_packages(_make_snapshot(packages=[dev_pkg]))
    assert dev_res.metrics["pypi_weekend_ratio"] is not None
    assert float(dev_res.metrics["pypi_weekend_ratio"]) < 0.50
    assert dev_res.metrics["pypi_blackout_count"] == 0

    # Flat/high-weekend npm & PyPI packages (weekend_ratio >= 0.50): isolated Sunday blackout MUST still trigger.
    npm_flat_series: list[DailyCount] = []
    pypi_varied_series: list[DailyCount] = []
    for offset in range(28):
        day = start + dt.timedelta(days=offset)
        npm_count = 10 if offset == 13 else 500
        # Two adjacent lower days set the rolling P10 floor without triggering isolated-day blackouts.
        pypi_count = 10 if offset == 13 else (300 if day.weekday() in (1, 2) else 650)
        npm_flat_series.append(DailyCount(date=day.isoformat(), count=npm_count))
        pypi_varied_series.append(DailyCount(date=day.isoformat(), count=pypi_count))

    npm_flat_pkg = PackageTelemetry(
        ecosystem="npm",
        package_name="@synth/flat-pkg",
        daily_downloads=npm_flat_series,
        status="ok",
    )
    npm_flat_res = evaluate_packages(_make_snapshot(packages=[npm_flat_pkg]))
    assert float(npm_flat_res.metrics["npm_weekend_ratio"]) >= 0.50
    assert npm_flat_res.metrics["npm_blackout_count"] == 1

    pypi_varied_pkg = PackageTelemetry(
        ecosystem="pypi",
        package_name="synth-varied-pkg",
        daily_downloads=pypi_varied_series,
        mirrors_excluded=True,
        status="ok",
    )
    pypi_varied_res = evaluate_packages(_make_snapshot(packages=[pypi_varied_pkg]))
    assert float(pypi_varied_res.metrics["pypi_weekend_ratio"]) >= 0.50
    assert pypi_varied_res.metrics["pypi_blackout_count"] == 1

    # Confirm registry fetch passes an SSLContext to urlopen.
    seen_contexts: list[object] = []

    def spy_urlopen(req: urllib.request.Request, timeout: float = 10.0, context: object = None) -> _FakeHttpResponse:
        seen_contexts.append(context)
        return _FakeHttpResponse(json.dumps({"downloads": []}), status=200)

    with patch("urllib.request.urlopen", side_effect=spy_urlopen):
        fetch_package_telemetry(
            "synth-org/ssl-check",
            {"package.json": json.dumps({"name": "@synth/ssl-check"})},
            [],
            budget=ApiBudget(5),
        )
    assert seen_contexts and isinstance(seen_contexts[0], ssl.SSLContext)
