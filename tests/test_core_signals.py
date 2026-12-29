"""Offline unit tests for core models, cache, fetchers, signals, exemptions, calibration, and CLI."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from geng_github.cache import ApiBudget, SqliteEtagCache
from geng_github.cli import main as cli_main
from geng_github.fetchers import github_api
from geng_github.models import (
    ActorProfile,
    ChannelStatus,
    CommitRecord,
    DailyCount,
    PackageTelemetry,
    RepoSnapshot,
    SignalFamilyResult,
)
from geng_github.scoring.calibration import generate_hr_verification_questions, run_audit_pipeline
from geng_github.scoring.exemptions import evaluate_exemptions
from geng_github.signals.actors import evaluate_actors
from geng_github.signals.coupling import evaluate_coupling
from geng_github.signals.temporal import evaluate_temporal, segment_star_waves

FIXTURES = Path(__file__).parent / "fixtures"


def test_signal_family_result_clamps_score() -> None:
    low = SignalFamilyResult("temporal", -0.4, "ok", 1.0)
    high = SignalFamilyResult("actor", 1.7, "ok", 1.0)
    empty = SignalFamilyResult("package", None, "disabled", 0.0)
    assert low.score == 0.0
    assert high.score == 1.0
    assert empty.score is None


def test_api_budget_and_sqlite_etag_cache(tmp_path: Path) -> None:
    budget = ApiBudget(max_calls=2)
    assert budget.consume(1) is True
    assert budget.consume(1) is True
    assert budget.consume(1) is False
    assert budget.used == 2
    assert budget.remaining == 0

    db_file = tmp_path / "cache.sqlite3"
    url = "https://api.github.com/repos/synth-org/sample-tool"
    with SqliteEtagCache(db_file) as cache:
        cache.put(url, '"etag-v1"', 200, '{"stargazers_count": 42}')
        hit = cache.get(url, ttl_seconds=3600)
        assert hit is not None
        assert hit.etag == '"etag-v1"'
        assert cache.get(url, ttl_seconds=-1) is None
        stale = cache.get_stale(url)
        assert stale is not None
        assert stale.status_code == 200

    # Fresh cache hit consumes 0 API budget units.
    with SqliteEtagCache(db_file) as cache:
        fresh_budget = ApiBudget(max_calls=0)
        code, body, note = github_api._http_request(url, budget=fresh_budget, token=None, cache=cache)
        assert code == 200
        assert "42" in body
        assert note == "cache_fresh"
        assert fresh_budget.used == 0


def test_temporal_drip_feed_iat_and_overnight_skew() -> None:
    snapshot = github_api.load_snapshot_fixture(FIXTURES / "core_drip_plateau.json")
    waves = segment_star_waves(snapshot.daily_stars, mad_multiplier=3.5)
    assert len(waves) == 1
    assert waves[0]["kind"] == "drip_plateau"
    assert waves[0]["excess_stars"] == 561

    result = evaluate_temporal(snapshot)
    assert result.status == "ok"
    assert result.score is not None and result.score >= 0.85
    assert result.metrics["s_drip"] == 1.0
    assert (result.metrics["s_iat"] or 0.0) > 0.25
    assert (result.metrics["s_night"] or 0.0) > 0.50

    # GH Archive timestamps are down-weighted by 0.50.
    snapshot.timestamps_from_archive_only = True
    archived = evaluate_temporal(snapshot)
    assert archived.metrics["s_iat"] < result.metrics["s_iat"]


def test_temporal_mega_repo_mad_multiplier_and_insufficient_data() -> None:
    daily = [DailyCount(date=f"2026-09-{d:02d}", count=100 + (d % 3) * 15) for d in range(1, 21)]
    daily[10] = DailyCount(date="2026-09-11", count=230)
    assert len(segment_star_waves(daily, mad_multiplier=3.5)) == 1
    assert len(segment_star_waves(daily, mad_multiplier=6.0)) == 0

    tiny = RepoSnapshot(
        repo="synth-org/tiny-tool",
        fetched_at="2026-10-15T00:00:00Z",
        mode="skill-vetting",
        stars_total=12,
        forks_count=1,
        daily_stars=daily[:3],
    )
    res = evaluate_temporal(tiny)
    assert res.status == "insufficient_data"
    assert res.score is None


def test_actor_fork_evasion_capped_alone_and_cluster_detected() -> None:
    fork_only_actors = [
        ActorProfile(
            actor_id=f"fork-user-{i:02d}",
            created_at=f"202{i % 5}-0{(i % 8) + 1}-15T00:00:00Z",
            public_repos=5,
            original_repos=0,
            contributions_total=6,
        )
        for i in range(10)
    ]
    snap_fork_only = RepoSnapshot(
        repo="synth-org/fork-only-test",
        fetched_at="2026-10-15T00:00:00Z",
        mode="skill-vetting",
        stars_total=300,
        forks_count=5,
        created_at="2025-01-01T00:00:00Z",
        actors=fork_only_actors,
    )
    fork_res = evaluate_actors(snap_fork_only)
    assert fork_res.status == "ok"
    assert fork_res.metrics["s_fork"] == 1.0
    assert fork_res.score is not None and fork_res.score <= 0.25

    cluster_snap = github_api.load_snapshot_fixture(FIXTURES / "core_bot_cluster.json")
    cluster_res = evaluate_actors(cluster_snap)
    assert cluster_res.status == "ok"
    assert cluster_res.score is not None and cluster_res.score >= 0.70
    assert "ACTOR-COSTAR" in cluster_res.evidence_ids
    assert "ACTOR-BATCH" in cluster_res.evidence_ids

    # Mega-starrers (>500 starred repos) are excluded from co-star graph.
    for actor in cluster_snap.actors[:6]:
        actor.starred_repos = actor.starred_repos + [f"bulk-{i}/repo" for i in range(505)]
    no_mega = evaluate_actors(cluster_snap)
    assert no_mega.metrics["costar_active"] is False


def test_actor_coursework_suppression_and_coupling_overrides() -> None:
    snap = RepoSnapshot(
        repo="synth-org/sample-lib",
        fetched_at="2026-10-15T00:00:00Z",
        mode="skill-vetting",
        stars_total=800,
        forks_count=1,
        subscribers_count=1,
        created_at="2025-01-01T00:00:00Z",
        external_issue_authors=0,
        external_pr_authors=0,
        diverged_forks=0,
    )
    high = evaluate_coupling(snap)
    assert high.status == "ok"
    assert high.score is not None and high.score >= 0.90

    exempt = evaluate_coupling(snap, archetype_exempt=True)
    assert exempt.status == "exempted"
    assert exempt.score is None

    # Organic override check on lower baseline with real issues/PRs.
    snap.external_issue_authors = 15
    snap.external_pr_authors = 8
    snap.diverged_forks = 12
    snap.subscribers_count = 15
    organic = evaluate_coupling(snap, stars_override=380)
    assert organic.status == "ok"
    assert organic.score is not None and organic.score < 0.30


def test_exemptions_markdown_disqualifier_and_ci_plausibility() -> None:
    skill_md_repo = RepoSnapshot(
        repo="synth-org/doc-skill",
        fetched_at="2026-10-15T00:00:00Z",
        mode="skill-vetting",
        stars_total=500,
        forks_count=2,
        file_paths=[f"docs/page_{i}.md" for i in range(12)] + ["SKILL.md"],
    )
    ex_skill = evaluate_exemptions(skill_md_repo, [])
    assert ex_skill.archetype_exempt is False

    awesome_repo = RepoSnapshot(
        repo="synth-org/awesome-demo",
        fetched_at="2026-10-15T00:00:00Z",
        mode="skill-vetting",
        stars_total=30_000,
        forks_count=4_000,
        file_paths=[f"docs/page_{i}.md" for i in range(12)],
    )
    ex_awesome = evaluate_exemptions(awesome_repo, [])
    assert ex_awesome.archetype_exempt is True
    assert ex_awesome.mad_multiplier == 6.0

    # 24/7 zero-dependent 5,000/day npm bot loop on a 50-star repo must NOT self-exempt.
    bot_pkg = PackageTelemetry(
        ecosystem="npm",
        package_name="synth-loop-pkg",
        daily_downloads=[DailyCount(date=f"2026-09-{d:02d}", count=5000) for d in range(1, 21)],
        dependents_count=0,
    )
    bot_snap = RepoSnapshot(
        repo="synth-org/npm-loop",
        fetched_at="2026-10-15T00:00:00Z",
        mode="skill-vetting",
        stars_total=50,
        forks_count=1,
        workflow_matrix_jobs=4,
        packages=[bot_pkg],
    )
    assert evaluate_exemptions(bot_snap, []).ci_mirror_exempt is False

    # Plausible CI/mirror package with dependents > 0 is exempted.
    bot_pkg.dependents_count = 12
    assert evaluate_exemptions(bot_snap, []).ci_mirror_exempt is True


def test_calibration_historical_wave_branch_and_framing_precedence() -> None:
    daily = [DailyCount(date=f"2026-09-{d:02d}", count=2) for d in range(1, 29)]
    daily[10] = DailyCount(date="2026-09-11", count=1250)
    daily[11] = DailyCount(date="2026-09-12", count=1254)
    actors = [
        ActorProfile(
            actor_id=f"bot-wave-{i:02d}",
            created_at=f"2026-09-0{(i % 5) + 1}T00:00:00Z",
            public_repos=4,
            original_repos=0,
            contributions_total=5,
            starred_at="2026-09-11T03:00:00Z",
            starred_repos=["p1/a", "p2/b", "p3/c"],
        )
        for i in range(18)
    ]
    commits = [
        CommitRecord(sha="1111111abcdef", authored_at="2026-09-01T14:00:00Z", author_id="dev-a", message="Core init", files=["src/a.py"]),
        CommitRecord(sha="2222222abcdef", authored_at="2026-09-05T15:00:00Z", author_id="dev-b", message="Add tests", files=["tests/test_a.py"]),
    ]
    snap = RepoSnapshot(
        repo="synth-org/framed-tool",
        fetched_at="2026-10-15T00:00:00Z",
        mode="skill-vetting",
        stars_total=2880,
        forks_count=45,
        subscribers_count=20,
        created_at="2025-06-01T00:00:00Z",
        daily_stars=daily,
        actors=actors,
        commits=commits,
        external_issue_authors=14,
        external_pr_authors=6,
        diverged_forks=10,
        channels=[
            ChannelStatus("repo_meta", "ok", 1),
            ChannelStatus("stars_history", "ok", len(daily)),
            ChannelStatus("events", "ok", len(actors)),
            ChannelStatus("issues_prs_forks", "ok", 20),
            ChannelStatus("commits", "ok", len(commits)),
        ],
    )
    report = run_audit_pipeline(snap)
    est = report.activity_assessment.organic_estimate
    assert est is not None
    assert est.point_estimate is not None
    assert 340 <= est.point_estimate <= 420
    assert est.ci_90_high >= est.point_estimate
    assert report.activity_assessment.verdict == "ExternalBurstPossible"

    # Historical wave (no localized actors: c_k is None) still computes p_anom without deadlock.
    old_snap = RepoSnapshot(
        repo="synth-org/historical-wave",
        fetched_at="2026-10-15T00:00:00Z",
        mode="owner-selfcheck",
        stars_total=2880,
        forks_count=2,
        subscribers_count=1,
        created_at="2025-01-01T00:00:00Z",
        daily_stars=daily,
        actors=[
            ActorProfile(
                actor_id=f"recent-bot-{i:02d}",
                created_at="2026-09-25T00:00:00Z",
                public_repos=4,
                original_repos=0,
                contributions_total=5,
                starred_at="2026-09-28T00:00:00Z",
                starred_repos=["p1/a", "p2/b", "p3/c"],
            )
            for i in range(10)
        ],
        external_issue_authors=0,
        external_pr_authors=0,
        diverged_forks=0,
        channels=[
            ChannelStatus("repo_meta", "ok", 1),
            ChannelStatus("stars_history", "ok", len(daily)),
            ChannelStatus("owner_stargazers", "ok", 10),
            ChannelStatus("issues_prs_forks", "ok", 0),
            ChannelStatus("commits", "ok", 0),
        ],
    )
    hist_report = run_audit_pipeline(old_snap)
    hist_waves = hist_report.activity_assessment.organic_estimate.waves  # type: ignore[union-attr]
    assert len(hist_waves) == 1
    assert hist_waves[0].p_anom >= 0.75
    assert hist_waves[0].quarantined is True


def test_hr_questions_and_default_budgets() -> None:
    snap = github_api.load_snapshot_fixture(FIXTURES / "core_drip_plateau.json", mode_override="hr-audit")
    questions = generate_hr_verification_questions(snap)
    assert 3 <= len(questions) <= 5
    assert "a1b2c3d" in questions[0]
    joined = " ".join(questions).lower()
    for banned in ("hire", "no-hire", "candidate rank", "score this person"):
        assert banned not in joined

    assert github_api._default_budget_for_mode("skill-vetting") == 30
    assert github_api._default_budget_for_mode("hr-audit") == 30
    assert github_api._default_budget_for_mode("owner-selfcheck") == 100


def test_cli_fixture_audit_and_invalid_fixture(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    json_out = tmp_path / "digest.json"
    html_out = tmp_path / "report.html"
    rc = cli_main([
        "audit",
        "synth-org/drip-demo",
        "--mode",
        "hr-audit",
        "--fixture",
        str(FIXTURES / "core_drip_plateau.json"),
        "--json",
        str(json_out),
        "--html",
        str(html_out),
    ])
    assert rc == 0
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    assert payload["mode"] == "hr-audit"
    assert len(json_out.read_bytes()) <= 4096
    assert "<svg" in html_out.read_text(encoding="utf-8")

    bad_rc = cli_main(["audit", "synth-org/missing", "--fixture", str(tmp_path / "nope.json")])
    assert bad_rc == 2
    assert "error:" in capsys.readouterr().err


def test_graphql_batch_uses_two_queries_for_thirty_actors() -> None:
    calls: list[bytes] = []

    def fake_request(url: str, *, budget: ApiBudget, token: str | None, cache: object, payload: bytes | None = None, **_: object) -> tuple[int, str, str]:
        assert payload is not None
        calls.append(payload)
        budget.consume(1)
        return 200, json.dumps({"data": {}}), "ok"

    budget = ApiBudget(max_calls=30)
    logins = [f"demo-actor-{i:02d}" for i in range(30)]
    with patch.object(github_api, "_http_request", side_effect=fake_request):
        profiles, status = github_api._fetch_batched_graphql_actors(
            logins, budget=budget, token="fake-token", cache=None
        )
    assert len(calls) == 2
    assert budget.used == 2
    assert status.status == "ok"
    assert len(profiles) == 30


def test_clean_organic_repo_with_small_natural_spike_stays_organic() -> None:
    base_pattern = [2, 5, 1, 7, 3, 0, 4, 6, 2, 1, 8, 3, 0, 5]
    daily = [DailyCount(date=f"2026-09-{d:02d}", count=base_pattern[(d - 1) % len(base_pattern)]) for d in range(1, 29)]
    daily[15] = DailyCount(date="2026-09-16", count=28)
    actors = [
        ActorProfile(
            actor_id=f"org-user-{i:02d}",
            created_at=f"202{i % 5}-0{(i % 9) + 1}-12T10:00:00Z",
            public_repos=15 + i,
            original_repos=9 + (i % 5),
            contributions_total=120 + i * 35,
            starred_at=f"2026-09-{(i % 20) + 5:02d}T{(i * 3) % 24:02d}:00:00Z",
            starred_repos=[f"ind-{i}/r{j}" for j in range(3)],
        )
        for i in range(12)
    ]
    commits = [
        CommitRecord(sha="aaa1111bbbbbb", authored_at="2026-09-02T11:00:00Z", author_id="dev-1", message="Init", files=["src/a.py"]),
        CommitRecord(sha="bbb2222cccccc", authored_at="2026-09-08T16:00:00Z", author_id="dev-2", message="Tests", files=["tests/t.py"]),
    ]
    snap = RepoSnapshot(
        repo="synth-org/healthy-natural-tool",
        fetched_at="2026-10-15T00:00:00Z",
        mode="skill-vetting",
        stars_total=350,
        forks_count=30,
        subscribers_count=18,
        created_at="2025-05-01T00:00:00Z",
        daily_stars=daily,
        actors=actors,
        commits=commits,
        external_issue_authors=14,
        external_pr_authors=8,
        diverged_forks=12,
        channels=[
            ChannelStatus("repo_meta", "ok", 1),
            ChannelStatus("stars_history", "ok", len(daily)),
            ChannelStatus("events", "ok", len(actors)),
            ChannelStatus("issues_prs_forks", "ok", 22),
            ChannelStatus("commits", "ok", len(commits)),
        ],
    )
    report = run_audit_pipeline(snap)
    assert report.activity_assessment.anomaly_confidence < 0.30
    assert report.activity_assessment.verdict == "Organic"


def test_ci_gate_rejects_weekend_inverted_flat_floor() -> None:
    payload = json.loads((FIXTURES / "pkg_npm_anomalies.json").read_text(encoding="utf-8"))
    series = payload["weekend_inverted_series"]
    pkg = PackageTelemetry(
        ecosystem="npm",
        package_name="synth-weekend-pkg",
        daily_downloads=[DailyCount(date=row["day"], count=row["downloads"]) for row in series],
        dependents_count=20,
    )
    snap = RepoSnapshot(
        repo="synth-org/weekend-spike-pkg",
        fetched_at="2026-10-15T00:00:00Z",
        mode="skill-vetting",
        stars_total=500,
        forks_count=20,
        packages=[pkg],
    )
    assert evaluate_exemptions(snap, []).ci_mirror_exempt is False


def test_http_304_consumes_zero_budget(tmp_path: Path) -> None:
    from urllib.error import HTTPError

    db_file = tmp_path / "etag.sqlite3"
    url = "https://api.github.com/repos/synth-org/etag-demo"
    with SqliteEtagCache(db_file) as cache:
        cache.put(url, '"etag-old"', 200, '{"stargazers_count": 77}')
        # Force stale lookup by backdating fetched_at directly.
        cache._conn.execute("UPDATE http_cache SET fetched_at = 0")
        cache._conn.commit()
        budget = ApiBudget(max_calls=1)
        not_modified = HTTPError(url, 304, "Not Modified", hdrs=None, fp=None)  # type: ignore[arg-type]
        with patch.object(github_api, "urlopen", side_effect=not_modified):
            code, body, note = github_api._http_request(url, budget=budget, token=None, cache=cache)
        assert code == 200
        assert "77" in body
        assert note == "cache_304"
        assert budget.used == 0
        assert budget.remaining == 1


def test_load_local_static_files_limit_and_symlink_safety(tmp_path: Path) -> None:
    for i in range(20):
        (tmp_path / f"mod_{i:02d}.py").write_text(f"VAL = {i}\n", encoding="utf-8")
    ignored = tmp_path / "node_modules"
    ignored.mkdir()
    (ignored / "leak.js").write_text("console.log('ignore')\n", encoding="utf-8")
    outside = tmp_path.parent / f"{tmp_path.name}_outside_secret.py"
    outside.write_text("SECRET = 'nope'\n", encoding="utf-8")
    link = tmp_path / "escape.py"
    link.symlink_to(outside)

    try:
        static_files, file_paths, truncated = github_api._load_local_static_files(tmp_path)
    finally:
        outside.unlink(missing_ok=True)

    assert truncated is False
    assert len(static_files) == 20
    assert "escape.py" not in static_files
    assert not any("node_modules" in p for p in file_paths)


def test_fetch_issues_and_forks_excludes_repo_owner() -> None:
    rows = [
        {"user": {"login": "synth-org"}},
        {"user": {"login": "ext-user-1"}},
        {"user": {"login": "ext-user-2"}, "pull_request": {}},
        {"user": {"login": "Synth-Org"}, "pull_request": {}},
    ]
    budget = ApiBudget(max_calls=5)
    with patch.object(github_api, "_http_request", return_value=(200, json.dumps(rows), "ok")):
        issues, prs, _, status = github_api._fetch_issues_and_forks(
            "synth-org/demo-repo", budget=budget, token=None, cache=None
        )
    assert status.status == "ok"
    assert issues == 1
    assert prs == 1


def test_build_ssl_context_macos_fallback_and_env_override(tmp_path: Path) -> None:
    import ssl
    from types import SimpleNamespace
    from geng_github import cache as cache_mod

    fake_ca = tmp_path / "cert.pem"
    fake_ca.write_text("dummy", encoding="utf-8")
    loaded: list[str] = []

    class _FakeCtx:
        def load_verify_locations(self, cafile: str | None = None) -> None:
            if cafile is not None:
                loaded.append(cafile)

    with (
        patch.object(ssl, "create_default_context", return_value=_FakeCtx()),
        patch.object(ssl, "get_default_verify_paths", return_value=SimpleNamespace(cafile=None)),
        patch.object(cache_mod, "_CA_BUNDLE_CANDIDATES", (str(fake_ca),)),
        patch.dict("os.environ", {}, clear=True),
    ):
        cache_mod.build_ssl_context()
    assert loaded == [str(fake_ca)]

    loaded.clear()
    with (
        patch.object(ssl, "create_default_context", return_value=_FakeCtx()),
        patch.object(ssl, "get_default_verify_paths", return_value=SimpleNamespace(cafile=None)),
        patch.object(cache_mod, "_CA_BUNDLE_CANDIDATES", (str(fake_ca),)),
        patch.dict("os.environ", {"SSL_CERT_FILE": "/custom/ca.pem"}, clear=True),
    ):
        cache_mod.build_ssl_context()
    assert loaded == []


def test_repo_meta_network_error_surfaces_detail() -> None:
    from urllib.error import URLError

    long_reason = "SSLCertVerificationError: certificate verify failed " + ("x" * 160)
    with patch.object(github_api, "urlopen", side_effect=URLError(long_reason)):
        with pytest.raises(github_api.RepoUnreachableError) as exc_info:
            github_api.fetch_repo_snapshot("synth-org/ssl-demo", "skill-vetting", token=None)
    message = str(exc_info.value)
    assert "URLError" in message
    assert "SSLCertVerificationError" in message
    assert "HTTP 0" in message
    assert len(message) < 200


def test_parse_daily_history_weekly_buckets_and_schema_validation(tmp_path: Path) -> None:
    import datetime as dt

    # 2026-10-05 is Monday (UTC midnight epoch = 1791158400).
    week_start = int(dt.datetime(2026, 10, 5, tzinfo=dt.timezone.utc).timestamp())
    weekly_payload = json.dumps([
        {"week": week_start, "total": 26, "days": [0, 0, 3, 23, 0, 99, 88]},
    ])
    daily, state, note = github_api._parse_history_response(
        weekly_payload, today_utc=dt.date(2026, 10, 9)
    )
    assert state == "ok"
    assert note == "weekly_buckets"
    assert [(d.date, d.count) for d in daily] == [
        ("2026-10-07", 3),
        ("2026-10-08", 23),
        ("2026-10-09", 0),
    ]

    flat_daily = github_api._parse_daily_history(
        json.dumps([
            {"day": "2026-10-02", "stars": 4},
            {"date": "2026-10-01", "count": 2},
        ])
    )
    assert [(d.date, d.count) for d in flat_daily] == [
        ("2026-10-01", 2),
        ("2026-10-02", 4),
    ]

    assert github_api._parse_history_response("[]") == ([], "empty", "empty_history")
    assert github_api._parse_history_response('[{"unexpected": 1}]') == (
        [],
        "error",
        "unrecognized_history_schema",
    )

    # Unparseable history payload must NOT be written into SQLite cache.
    db_file = tmp_path / "hist.sqlite3"
    with SqliteEtagCache(db_file) as cache:
        class _FakeResp:
            status = 200
            headers: dict[str, str] = {}

            def read(self) -> bytes:
                return b'[{"unexpected": 1}]'

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *_: object) -> None:
                return None

        budget = ApiBudget(max_calls=5)
        with patch.object(github_api, "urlopen", return_value=_FakeResp()):
            code, _, _ = github_api._http_request(
                "https://api.github.com/repos/synth-org/bad-hist/stargazers/history",
                budget=budget,
                token=None,
                cache=cache,
                should_cache=lambda body: github_api._parse_history_response(body)[1] != "error",
            )
        assert code == 200
        assert cache.get("https://api.github.com/repos/synth-org/bad-hist/stargazers/history") is None


def test_stratified_actor_merge_and_lean_graphql_partial_data() -> None:
    events = [f"ev-{i:02d}" for i in range(20)] + ["dependabot[bot]", "bad login!"]
    forks = [f"fk-{i:02d}" for i in range(12)] + ["ev-00"]
    watchers = [f"wt-{i:02d}" for i in range(12)] + ["fk-00"]
    merged = github_api._merge_stratified_logins(events, forks, watchers, cap=30)
    assert len(merged) == 30
    assert not any("[bot]" in name or " " in name for name in merged)
    assert sum(1 for name in merged if name.startswith("ev-")) >= 15
    assert sum(1 for name in merged if name.startswith("fk-")) >= 10
    assert sum(1 for name in merged if name.startswith("wt-")) >= 5

    captured_queries: list[str] = []

    def fake_request(url: str, *, budget: ApiBudget, payload: bytes | None = None, **_: object) -> tuple[int, str, str]:
        assert payload is not None
        captured_queries.append(json.loads(payload.decode("utf-8"))["query"])
        budget.consume(1)
        resp = {
            "data": {
                "u0": {
                    "login": "valid-user",
                    "createdAt": "2024-01-01T00:00:00Z",
                    "bio": "Hello, I'm Alpha, an engineer. Lately exploring tools.",
                    "repositories": {"totalCount": 5},
                    "orig": {"totalCount": 2},
                    "contributionsCollection": {"contributionCalendar": {"totalContributions": 12}},
                    "starredRepositories": {"nodes": [{"nameWithOwner": "org-a/repo-1"}]},
                },
                "u1": None,
                "u2": None,
            },
            "errors": [
                {"type": "INTERNAL", "path": ["u1"], "message": "timeout"},
                {"type": "NOT_FOUND", "path": ["u2"], "message": "not found"},
            ],
        }
        return 200, json.dumps(resp), "ok"

    budget = ApiBudget(max_calls=10)
    with patch.object(github_api, "_http_request", side_effect=fake_request):
        profiles, ch = github_api._fetch_batched_graphql_actors(
            ["valid-user", "transient-user", "deleted-user", "renovate[bot]"],
            budget=budget,
            token="fake",
            cache=None,
        )
    assert ch.status == "ok"
    assert "partial errors" in ch.note
    assert "repositoryTopics" not in captured_queries[0]
    assert "starredRepositories(first: 30" in captured_queries[0]
    assert "bio" in captured_queries[0]
    assert "renovate[bot]" not in captured_queries[0]
    assert profiles["valid-user"].bio == "Hello, I'm Alpha, an engineer. Lately exploring tools."
    assert "transient-user" not in profiles
    assert profiles["deleted-user"].is_deleted is True


def test_gh_archive_merges_and_aggregates_daily_when_empty() -> None:
    def fake_request(url: str, *, budget: ApiBudget, **_: object) -> tuple[int, str, str]:
        budget.consume(1)
        if url.endswith("/repos/synth-org/arch-demo"):
            return 200, json.dumps({"stargazers_count": 40, "forks_count": 2, "default_branch": "main"}), "ok"
        if url.endswith("/stargazers/history"):
            return 200, "[]", "ok"
        if "/events?" in url:
            return 200, json.dumps([
                {"type": "WatchEvent", "created_at": "2026-10-02T10:00:00Z", "actor": {"login": "ev-user"}}
            ]), "ok"
        return 200, "[]", "ok"

    archive_ts = ["2026-10-01T01:00:00Z", "2026-10-01T02:00:00Z", "2026-10-02T10:00:00Z"]
    with (
        patch.object(github_api, "resolve_github_token", return_value=None),
        patch.object(github_api, "_http_request", side_effect=fake_request),
        patch.object(
            github_api,
            "fetch_gh_archive_watch_timestamps",
            return_value=(archive_ts, ChannelStatus("gh_archive", "ok", 3)),
        ),
        patch.object(github_api, "_fetch_static_raw_files", return_value=({}, False, ChannelStatus("static_raw", "empty", 0))),
        patch.object(github_api, "fetch_package_telemetry", return_value=([], [])),
    ):
        snap = github_api.fetch_repo_snapshot("synth-org/arch-demo", "skill-vetting", use_gh_archive=True)

    assert snap.timestamps_from_archive_only is False
    assert snap.star_timestamps == [
        "2026-10-02T10:00:00Z",
        "2026-10-01T01:00:00Z",
        "2026-10-01T02:00:00Z",
    ]
    assert [(d.date, d.count) for d in snap.daily_stars] == [
        ("2026-10-01", 2),
        ("2026-10-02", 1),
    ]


def test_actor_costar_without_topics_and_no_hardcoded_bio_overfit() -> None:
    actors = [
        ActorProfile(
            actor_id=f"tpl-user-{i:02d}",
            created_at=f"202{i % 4}-0{(i % 8) + 1}-10T00:00:00Z",
            public_repos=10,
            original_repos=8,
            contributions_total=100,
            bio=(
                "Hey, I'm Synth Dev, a builder. Lately shipping CLI tools."
                if i % 2 == 0
                else "Backend · Systems · Tooling"
            ),
        )
        for i in range(10)
    ]
    snap_bio = RepoSnapshot(
        repo="synth-org/bio-only",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=300,
        forks_count=10,
        created_at="2024-01-01T00:00:00Z",
        actors=actors,
    )
    bio_res = evaluate_actors(snap_bio)
    assert "s_bio" not in bio_res.metrics
    assert bio_res.score == 0.0

    # High-df anchor repos across 2+ owners inside a bot pool MUST still cluster without starred_topics.
    pool_actors = [
        ActorProfile(
            actor_id=f"pool-bot-{i:02d}",
            created_at=f"202{i % 4}-0{(i % 8) + 1}-10T00:00:00Z",
            public_repos=8,
            original_repos=4,
            contributions_total=40,
            starred_repos=["anchor-a/r1", "anchor-b/r2", "anchor-c/r3", "anchor-d/r4"],
        )
        for i in range(8)
    ]
    snap_pool = RepoSnapshot(
        repo="synth-org/no-topic-pool",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=500,
        forks_count=5,
        created_at="2024-01-01T00:00:00Z",
        actors=pool_actors,
    )
    pool_res = evaluate_actors(snap_pool)
    assert pool_res.metrics["costar_active"] is True
    assert pool_res.metrics["cluster_size"] == 8
    assert pool_res.metrics["s_costar"] == 1.0


def test_hr_questions_deduplicate_repetitive_chore_commits() -> None:
    snap = RepoSnapshot(
        repo="synth-org/hr-chore-dedup",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=120,
        forks_count=10,
        commits=[
            CommitRecord(sha="aaaa111", authored_at="2026-10-05T10:00:00Z", author_id="bot", message="chore: refresh metrics"),
            CommitRecord(sha="aaaa222", authored_at="2026-10-04T10:00:00Z", author_id="bot", message="chore: refresh metrics"),
            CommitRecord(sha="aaaa333", authored_at="2026-10-03T10:00:00Z", author_id="bot", message="chore: refresh metrics"),
            CommitRecord(sha="bbbb111", authored_at="2026-10-02T10:00:00Z", author_id="dev", message="feat: add wave isolation", files=["src/core.py"]),
            CommitRecord(sha="cccc111", authored_at="2026-10-01T10:00:00Z", author_id="dev", message="fix: handle empty history", files=["src/api.py"]),
        ],
    )
    questions = generate_hr_verification_questions(snap, max_questions=3)
    assert len(questions) == 3
    assert "bbbb111" in questions[0]
    assert "cccc111" in questions[1]
    assert sum("refresh metrics" in q for q in questions) == 1


def test_hr_questions_skip_merge_commits_and_vary_prompts() -> None:
    snap = RepoSnapshot(
        repo="synth-org/hr-merge-demo",
        fetched_at="2026-10-15T00:00:00Z",
        mode="hr-audit",
        stars_total=120,
        forks_count=10,
        commits=[
            CommitRecord(sha="0000000aaaa", authored_at="2026-10-01T10:00:00Z", author_id="dev", message="Merge pull request #12 from org/feat"),
            CommitRecord(sha="1111111bbbb", authored_at="2026-10-02T10:00:00Z", author_id="dev", message="Add retry backoff", files=["src/net.py"]),
            CommitRecord(sha="2222222cccc", authored_at="2026-10-03T10:00:00Z", author_id="dev", message="Merge branch 'main' into feat"),
            CommitRecord(sha="3333333dddd", authored_at="2026-10-04T10:00:00Z", author_id="dev", message="Guard empty payload", files=["src/parser.py"]),
            CommitRecord(sha="4444444eeee", authored_at="2026-10-05T10:00:00Z", author_id="dev", message="Reduce allocations", files=["src/core.py"]),
        ],
    )
    questions = generate_hr_verification_questions(snap)
    assert len(questions) == 5
    joined = " ".join(questions)
    assert "0000000" not in joined
    assert "2222222" not in joined
    assert "1111111" in questions[0] and "tradeoff" in questions[0]
    assert "3333333" in questions[1] and "failure mode" in questions[1]
    assert "4444444" in questions[2] and "backward compatibility" in questions[2]


def test_cli_png_flag_and_scale_clamping(tmp_path: Path) -> None:
    png_out = tmp_path / "out.png"
    calls: list[dict[str, object]] = []

    def fake_html(
        report: object,
        snapshot: object = None,
        *,
        static_export: bool = False,
        lang: str = "en",
    ) -> str:
        calls.append({"static_export": static_export, "lang": lang})
        return "<html><body>ok</body></html>"

    def fake_png(html_text: str, output_path: Path, *, scale: int = 2, width: int = 1400) -> Path:
        calls.append({"scale": scale, "output_path": output_path, "width": width})
        output_path.write_bytes(b"\x89PNG\r\n\x1a\n")
        return output_path

    import sys
    import types

    fake_mod = types.SimpleNamespace(render_png_report=fake_png)
    with (
        patch("geng_github.cli.render_html_report", side_effect=fake_html),
        patch.dict(sys.modules, {"geng_github.render.png_report": fake_mod}),
    ):
        rc = cli_main([
            "audit",
            "synth-org/drip-demo",
            "--fixture",
            str(FIXTURES / "core_drip_plateau.json"),
            "--png",
            str(png_out),
            "--png-scale",
            "9",
        ])
    assert rc == 0
    assert calls[0] == {"static_export": True, "lang": "en"}
    assert calls[1] == {"scale": 3, "output_path": png_out, "width": 1400}


def test_unified_default_mode_grade_rationale_and_owner_access(tmp_path: Path) -> None:
    from geng_github.render.summary_json import render_compact_json

    json_out = tmp_path / "unified.json"
    rc = cli_main([
        "audit",
        "synth-org/drip-demo",
        "--fixture",
        str(FIXTURES / "core_drip_plateau.json"),
        "--json",
        str(json_out),
    ])
    assert rc == 0
    raw = json_out.read_text(encoding="utf-8")
    assert len(raw.encode("utf-8")) <= 4096
    payload = json.loads(raw)
    assert payload["mode"] == "unified"
    assert 3 <= len(payload["hr_verification_questions"]) <= 5
    activity = payload["activity_assessment"]
    assert activity["grade"] in ("A", "B", "C", "D", "E", "U")
    assert activity["grade_label"]
    assert activity["executive_summary"]
    assert len(activity["rationale"]) >= 2

    # Ensure zero leaked internal tokens inside plain-language rationale/summary.
    prose = activity["executive_summary"] + " " + " ".join(activity["rationale"])
    for token in (
        "cache_fresh", "cache_304", "drip_plateau", "ApiBudget",
        "stars_history", "repo_meta", "owner_stargazers", "coverage_ratio",
        "ElevatedAnomaly", "ExternalBurstPossible", "MixedSignals", "HighAnomaly",
    ):
        assert token not in prose

    # Worst-case unified report still stays strictly <= 4096 UTF-8 bytes, keeping findings & notice.
    from geng_github.models import SafetyFinding
    report = run_audit_pipeline(github_api.load_snapshot_fixture(FIXTURES / "core_drip_plateau.json", mode_override="unified"))
    report.activity_assessment.executive_summary = "Summary " * 30
    report.activity_assessment.verdict_rationale = ["Rationale detail " * 25 for _ in range(5)]
    report.hr_verification_questions = ["Commit abcdef1 question " * 18 for _ in range(5)]
    report.installation_risk.findings = [
        SafetyFinding(f"SAFE-T{i}", "Test", 20, i == 0, f"f{i}.py", i + 1, "x = " + "a" * 90)
        for i in range(5)
    ]
    bounded = render_compact_json(report, max_bytes=4096)
    assert len(bounded.encode("utf-8")) <= 4096
    bounded_payload = json.loads(bounded)
    assert len(bounded_payload["installation_risk"]["findings"]) == 5
    assert bounded_payload["ethical_notice"] == report.ethical_notice

    # Budget honors owner_access=True in unified mode.
    assert github_api._default_budget_for_mode("unified", owner_access=False) == 30
    assert github_api._default_budget_for_mode("unified", owner_access=True) == 100


def test_unified_auto_probe_stargazers_graceful_403_and_200_reuse() -> None:
    budget_403 = ApiBudget(max_calls=10)

    def fake_403(url: str, *, budget: ApiBudget, **_: object) -> tuple[int, str, str]:
        budget.consume(1)
        return 403, "", "http_403"

    with patch.object(github_api, "_http_request", side_effect=fake_403):
        ts, actors, ch = github_api._try_fetch_owner_stargazers(
            "synth-org/pub-repo", 250, "unified", owner_access=False,
            budget=budget_403, token="tok", cache=None,
        )
    assert ts == [] and actors == []
    assert ch.status == "restricted"
    assert budget_403.used == 1

    requested_urls: list[str] = []

    def fake_200(url: str, *, budget: ApiBudget, **_: object) -> tuple[int, str, str]:
        requested_urls.append(url)
        budget.consume(1)
        page_num = int(url.split("&page=")[1])
        body = json.dumps([
            {"starred_at": f"2026-10-0{page_num}T00:00:00Z", "user": {"login": f"st-{page_num}"}}
        ])
        return 200, body, "ok"

    budget_200 = ApiBudget(max_calls=20)
    with patch.object(github_api, "_http_request", side_effect=fake_200):
        ts, actors, ch = github_api._try_fetch_owner_stargazers(
            "synth-org/own-repo", 250, "unified", owner_access=False,
            budget=budget_200, token="tok", cache=None,
        )
    assert ch.status == "ok"
    assert len(actors) == 3
    assert all(a.source == "owner" for a in actors)
    # Page 1 fetched exactly once (not duplicated by windowed fetcher).
    assert sum(1 for u in requested_urls if u.endswith("&page=1")) == 1
    assert ch.note == "3 pages"


def test_mad_breakdown_point_catches_multi_week_campaign() -> None:
    # 18 organic days (1-3 stars/day) + 10 campaign days (45-55 stars/day) = 36% of lifetime.
    daily = [DailyCount(date=f"2026-09-{d:02d}", count=(d % 3) + 1) for d in range(1, 19)]
    daily += [DailyCount(date=f"2026-09-{d:02d}", count=45 + (d % 6)) for d in range(19, 29)]
    assert len(daily) == 28
    waves = segment_star_waves(daily, mad_multiplier=3.5)
    assert len(waves) == 1
    assert waves[0]["start_date"] == "2026-09-19"
    assert waves[0]["end_date"] == "2026-09-28"
    assert waves[0]["excess_stars"] >= 400


def test_historical_actor_stratum_catches_past_bot_forks_and_clean_stays_low() -> None:
    source_map = github_api._build_actor_source_map(
        event_logins=["u-ev", "u-both"],
        fork_logins=["u-fk", "u-both"],
        watcher_logins=["u-wt", "u-fk"],
        owner_logins=["u-ow", "u-ev"],
    )
    assert source_map == {
        "u-ow": "owner",
        "u-ev": "owner",
        "u-both": "event",
        "u-fk": "fork",
        "u-wt": "watcher",
    }

    organic_events = [
        ActorProfile(
            actor_id=f"org-{i:02d}",
            created_at=f"202{i % 5}-0{(i % 9) + 1}-15T00:00:00Z",
            public_repos=15 + i,
            original_repos=10 + (i % 5),
            contributions_total=150 + i * 20,
            starred_repos=[f"ind-{i}/r{j}" for j in range(3)],
            source="event",
        )
        for i in range(15)
    ]
    bot_forks = [
        ActorProfile(
            actor_id=f"old-bot-{i:02d}",
            created_at=f"2026-08-0{(i % 5) + 1}T00:00:00Z",
            public_repos=5,
            original_repos=0,
            contributions_total=6,
            starred_repos=["pool-a/x1", "pool-b/x2", "pool-c/x3", "pool-d/x4"],
            source="fork" if i % 2 == 0 else "watcher",
        )
        for i in range(10)
    ]
    snap_mixed = RepoSnapshot(
        repo="synth-org/stopped-campaign",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=800,
        forks_count=30,
        created_at="2025-01-01T00:00:00Z",
        actors=organic_events + bot_forks,
    )
    res = evaluate_actors(snap_mixed)
    assert res.metrics["historical_stratum_count"] == 10
    assert (res.metrics["historical_stratum_score"] or 0.0) >= 0.85
    assert res.score is not None and res.score >= 0.75
    assert "ACTOR-HIST" in res.evidence_ids

    clean_forks = [
        ActorProfile(
            actor_id=f"clean-fk-{i:02d}",
            created_at=f"202{i % 5}-0{(i % 9) + 1}-20T00:00:00Z",
            public_repos=12 + i,
            original_repos=8 + (i % 4),
            contributions_total=90 + i * 25,
            starred_repos=[f"clean-{i}/r{j}" for j in range(2)],
            source="fork",
        )
        for i in range(10)
    ]
    snap_clean = RepoSnapshot(
        repo="synth-org/clean-stratum",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=800,
        forks_count=30,
        created_at="2025-01-01T00:00:00Z",
        actors=organic_events + clean_forks,
    )
    clean_res = evaluate_actors(snap_clean)
    assert clean_res.metrics["historical_stratum_score"] == 0.0
    assert clean_res.score == 0.0


def test_coupling_min_stars_80_and_watcher_inflation() -> None:
    snap_100 = RepoSnapshot(
        repo="synth-org/small-100",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=100,
        forks_count=1,
        subscribers_count=1,
        created_at="2025-01-01T00:00:00Z",
        external_issue_authors=0,
        external_pr_authors=0,
    )
    res_100 = evaluate_coupling(snap_100)
    assert res_100.status == "ok"
    assert res_100.score is not None and res_100.score > 0.0

    # High watcher-to-star ratio (25 watchers on 100 stars = 0.25) triggers inflation penalty.
    snap_100.subscribers_count = 25
    res_watch = evaluate_coupling(snap_100)
    assert res_watch.metrics["watch_ratio"] == 0.25
    assert res_watch.metrics["d_watch_inflation"] == 1.0
    assert "COUPLE-WATCH-INFLATION" in res_watch.evidence_ids
    assert (res_watch.score or 0.0) > (res_100.score or 0.0)


def test_clean_organic_viral_launch_stays_grade_a_organic() -> None:
    # Young healthy repo with initial launch spike, clean actors (0.0), healthy coupling (<0.35), 0 quarantined.
    daily = [DailyCount(date=f"2026-09-{d:02d}", count=2) for d in range(1, 29)]
    daily[20] = DailyCount(date="2026-09-21", count=180)
    daily[21] = DailyCount(date="2026-09-22", count=160)
    actors = [
        ActorProfile(
            actor_id=f"real-dev-{i:02d}",
            created_at=f"202{i % 5}-0{(i % 9) + 1}-10T10:00:00Z",
            public_repos=20 + i,
            original_repos=12 + (i % 5),
            contributions_total=150 + i * 30,
            starred_at=f"2026-09-21T{(i * 2) % 24:02d}:00:00Z",
            starred_repos=[f"dev-{i}/p{j}" for j in range(3)],
            source="event",
        )
        for i in range(15)
    ]
    commits = [
        CommitRecord(sha="aaa1111bbbb", authored_at="2026-09-01T10:00:00Z", author_id="maint-1", message="Init core", files=["src/a.py"]),
        CommitRecord(sha="bbb2222cccc", authored_at="2026-09-05T14:00:00Z", author_id="maint-2", message="Add tests", files=["tests/t.py"]),
    ]
    snap = RepoSnapshot(
        repo="synth-org/clean-viral-launch",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=392,
        forks_count=40,
        subscribers_count=15,
        created_at="2026-09-01T00:00:00Z",
        daily_stars=daily,
        actors=actors,
        commits=commits,
        external_issue_authors=14,
        external_pr_authors=8,
        diverged_forks=12,
        channels=[
            ChannelStatus("repo_meta", "ok", 1),
            ChannelStatus("stars_history", "ok", len(daily)),
            ChannelStatus("events", "ok", len(actors)),
            ChannelStatus("issues_prs_forks", "ok", 22),
            ChannelStatus("commits", "ok", len(commits)),
        ],
    )
    report = run_audit_pipeline(snap)
    activity = report.activity_assessment
    assert activity.families["actor"].score == 0.0
    assert (activity.families["coupling"].score or 0.0) < 0.35
    assert activity.organic_estimate is not None
    assert activity.organic_estimate.quarantined_stars == 0
    assert activity.verdict == "Organic"
    assert activity.grade == "A"
    assert activity.anomaly_confidence < 0.30


def test_actor_costar_excludes_mega_repos_while_catching_small_bot_pools() -> None:
    # Domain-aligned humans all co-starring famous >=10k-star repos must NOT form a bot cluster.
    famous_repos = ["mega-a/framework", "mega-b/runtime", "mega-c/toolkit", "mega-d/compiler"]
    famous_stars = {name: 25_000 + idx * 5_000 for idx, name in enumerate(famous_repos)}
    human_actors = [
        ActorProfile(
            actor_id=f"domain-dev-{i:02d}",
            created_at=f"202{i % 5}-0{(i % 9) + 1}-12T10:00:00Z",
            public_repos=18 + i,
            original_repos=12 + (i % 5),
            contributions_total=140 + i * 25,
            starred_repos=[*famous_repos, f"personal-{i}/niche-lib"],
            starred_repo_stars={**famous_stars, f"personal-{i}/niche-lib": 180},
            source="event",
        )
        for i in range(12)
    ]
    human_snap = RepoSnapshot(
        repo="synth-org/viral-domain-tool",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=1200,
        forks_count=60,
        created_at="2026-09-25T00:00:00Z",
        actors=human_actors,
    )
    human_res = evaluate_actors(human_snap)
    assert human_res.metrics["costar_active"] is True
    assert human_res.metrics["s_costar"] == 0.0
    assert human_res.metrics["cluster_size"] == 0
    assert human_res.score == 0.0

    # Commercial botnet co-starring obscure <10k-star client repos MUST still cluster at 1.0.
    client_repos = ["client-a/app", "client-b/cli", "client-c/agent", "client-d/tool"]
    client_stars = {name: 400 + idx * 300 for idx, name in enumerate(client_repos)}
    bot_actors = [
        ActorProfile(
            actor_id=f"pool-acct-{i:02d}",
            created_at=f"202{i % 4}-0{(i % 8) + 1}-10T00:00:00Z",
            public_repos=6,
            original_repos=2,
            contributions_total=20,
            starred_repos=client_repos,
            starred_repo_stars=client_stars,
            source="event",
        )
        for i in range(10)
    ]
    bot_snap = RepoSnapshot(
        repo="synth-org/client-target",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=600,
        forks_count=10,
        created_at="2025-01-01T00:00:00Z",
        actors=bot_actors,
    )
    bot_res = evaluate_actors(bot_snap)
    assert bot_res.metrics["costar_active"] is True
    assert bot_res.metrics["s_costar"] == 1.0
    assert bot_res.metrics["cluster_size"] == 10


def test_graphql_actor_query_requests_and_parses_stargazer_count() -> None:
    captured: list[str] = []

    def fake_request(url: str, *, budget: ApiBudget, payload: bytes | None = None, **_: object) -> tuple[int, str, str]:
        assert payload is not None
        captured.append(json.loads(payload.decode("utf-8"))["query"])
        budget.consume(1)
        resp = {
            "data": {
                "u0": {
                    "login": "star-dev",
                    "createdAt": "2023-05-01T00:00:00Z",
                    "repositories": {"totalCount": 12},
                    "orig": {"totalCount": 10},
                    "contributionsCollection": {"contributionCalendar": {"totalContributions": 90}},
                    "starredRepositories": {
                        "nodes": [
                            {"nameWithOwner": "mega-org/popular-lib", "stargazerCount": 42000},
                            {"nameWithOwner": "small-org/niche-tool", "stargazerCount": 320},
                        ]
                    },
                }
            }
        }
        return 200, json.dumps(resp), "ok"

    budget = ApiBudget(max_calls=10)
    with patch.object(github_api, "_http_request", side_effect=fake_request):
        profiles, ch = github_api._fetch_batched_graphql_actors(
            ["star-dev"], budget=budget, token="fake", cache=None
        )
    assert ch.status == "ok"
    assert "stargazerCount" in captured[0]
    assert profiles["star-dev"].starred_repo_stars == {
        "mega-org/popular-lib": 42000,
        "small-org/niche-tool": 320,
    }


def test_external_catalyst_parsers_cache_and_graceful_degradation(tmp_path: Path) -> None:
    from urllib.error import HTTPError, URLError
    from geng_github.fetchers import catalysts

    assert catalysts.normalize_catalyst_date("2026-12-13") == "2026-12-13"
    assert catalysts.normalize_catalyst_date("reddit:2026-12-14") == "2026-12-14"
    assert catalysts.normalize_catalyst_date("2026-12-15T08:30:00Z") == "2026-12-15"
    assert catalysts.normalize_catalyst_date("2026-02-31") is None
    assert catalysts.normalize_catalyst_date("not-a-date") is None

    hn_payload = {
        "hits": [
            {
                "title": "Show HN: synth-org/launch-demo",
                "url": "https://github.com/synth-org/launch-demo",
                "points": 42,
                "num_comments": 12,
                "created_at": "2026-12-13T14:22:00Z",
            },
            {
                "title": "Low engagement spam synth-org/launch-demo",
                "url": "https://github.com/synth-org/launch-demo",
                "points": 2,
                "num_comments": 0,
                "created_at": "2026-12-01T00:00:00Z",
            },
        ]
    }
    reddit_payload = {
        "data": {
            "children": [
                {
                    "data": {
                        "title": "Open-sourced synth-org/launch-demo",
                        "url": "https://github.com/synth-org/launch-demo",
                        "selftext": "",
                        "score": 85,
                        "num_comments": 19,
                        "created_utc": 1797206400,  # 2026-12-14T00:00:00Z
                    }
                }
            ]
        }
    }
    bsky_payload = {
        "posts": [
            {
                "record": {"text": f"Check out synth-org/launch-demo #{i}", "createdAt": "2026-12-15T10:00:00Z"},
                "likeCount": 2,
                "repostCount": 0,
                "author": {"did": f"did:plc:author{i}"},
            }
            for i in range(3)
        ]
    }

    calls: list[str] = []

    class _Resp:
        def __init__(self, body: str) -> None:
            self.status = 200
            self._body = body.encode("utf-8")

        def read(self, _limit: int = -1) -> bytes:
            return self._body

        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *_: object) -> None:
            return None

    def fake_urlopen(req: object, **_: object) -> _Resp:
        url = str(getattr(req, "full_url", ""))
        calls.append(url)
        if "hn.algolia.com" in url:
            return _Resp(json.dumps(hn_payload))
        if "reddit.com" in url:
            return _Resp(json.dumps(reddit_payload))
        return _Resp(json.dumps(bsky_payload))

    db_file = tmp_path / "cat.sqlite3"
    with SqliteEtagCache(db_file) as cache:
        with patch.object(catalysts, "urlopen", side_effect=fake_urlopen):
            dates, ch = catalysts.fetch_external_catalysts("synth-org/launch-demo", cache=cache)
        assert dates == ["2026-12-13", "2026-12-14", "2026-12-15"]
        assert ch.status == "ok"
        assert len(calls) == 3

        # Warm cache hit must issue 0 network requests.
        calls.clear()
        with patch.object(catalysts, "urlopen", side_effect=URLError("should not run")):
            cached_dates, cached_ch = catalysts.fetch_external_catalysts("synth-org/launch-demo", cache=cache)
        assert cached_dates == ["2026-12-13", "2026-12-14", "2026-12-15"]
        assert cached_ch.status == "ok"
        assert calls == []

    # Graceful degradation when every public API errors/403s.
    def fail_urlopen(req: object, **_: object) -> object:
        url = str(getattr(req, "full_url", ""))
        if "reddit.com" in url:
            raise HTTPError(url, 403, "Forbidden", hdrs=None, fp=None)  # type: ignore[arg-type]
        raise URLError("timeout")

    with patch.object(catalysts, "urlopen", side_effect=fail_urlopen):
        empty_dates, err_ch = catalysts.fetch_external_catalysts("synth-org/blocked-demo", cache=None)
    assert empty_dates == []
    assert err_ch.status == "error"


def test_cli_catalyst_flag_exempts_clean_launch_and_withholds_botnet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Clean viral launch with unexempted spike -> passing --catalyst exempts the wave to Grade A.
    daily = [DailyCount(date=f"2026-09-{d:02d}", count=2) for d in range(1, 29)]
    daily[12] = DailyCount(date="2026-09-13", count=260)
    daily[13] = DailyCount(date="2026-09-14", count=220)
    clean_fixture = tmp_path / "viral_no_release.json"
    clean_payload = {
        "repo": "synth-org/viral-post-demo",
        "fetched_at": "2026-10-01T00:00:00Z",
        "mode": "unified",
        "stars_total": 532,
        "forks_count": 35,
        "subscribers_count": 10,
        "created_at": "2026-09-01T00:00:00Z",
        "daily_stars": [{"date": d.date, "count": d.count} for d in daily],
        "actors": [
            {
                "actor_id": f"clean-dev-{i:02d}",
                "created_at": f"202{i % 5}-0{(i % 8) + 1}-10T00:00:00Z",
                "public_repos": 14 + i,
                "original_repos": 9 + (i % 4),
                "contributions_total": 120 + i * 20,
                "starred_at": f"2026-09-13T{(i * 2) % 24:02d}:00:00Z",
                "starred_repos": [f"ind-{i}/r{j}" for j in range(3)],
            }
            for i in range(14)
        ],
        "external_issue_authors": 6,
        "external_pr_authors": 6,
        "channels": [
            {"channel": "repo_meta", "status": "ok", "items": 1},
            {"channel": "stars_history", "status": "ok", "items": 28},
            {"channel": "events", "status": "ok", "items": 14},
            {"channel": "issues_prs_forks", "status": "ok", "items": 12},
            {"channel": "commits", "status": "ok", "items": 5},
        ],
    }
    clean_fixture.write_text(json.dumps(clean_payload), encoding="utf-8")

    out_cat = tmp_path / "viral_cat.json"
    html_cat = tmp_path / "viral_cat.html"
    rc = cli_main([
        "audit",
        "synth-org/viral-post-demo",
        "--fixture",
        str(clean_fixture),
        "--catalyst",
        "reddit:2026-09-13",
        "--json",
        str(out_cat),
        "--html",
        str(html_cat),
    ])
    assert rc == 0
    cat_data = json.loads(out_cat.read_text(encoding="utf-8"))
    assert cat_data["activity_assessment"]["grade"] == "A"
    assert cat_data["activity_assessment"]["verdict"] == "Organic"
    assert cat_data["activity_assessment"]["organic_estimate"]["waves"][0]["exemption_factor"] >= 0.80
    assert "external_catalysts" not in html_cat.read_text(encoding="utf-8")

    # 2. Corroborated botnet (actor >= 0.50) CANNOT launder spikes via --catalyst.
    bot_payload = dict(clean_payload)
    bot_payload["repo"] = "synth-org/bot-launder-attempt"
    bot_payload["actors"] = [
        {
            "actor_id": f"bot-{i:02d}",
            "created_at": "2026-09-05T00:00:00Z",
            "public_repos": 5,
            "original_repos": 0,
            "contributions_total": 6,
            "starred_at": "2026-09-13T03:00:00Z",
            "starred_repos": ["c1/a", "c2/b", "c3/c", "c4/d"],
        }
        for i in range(14)
    ]
    bot_fixture = tmp_path / "bot_launder.json"
    bot_fixture.write_text(json.dumps(bot_payload), encoding="utf-8")
    out_bot = tmp_path / "bot_cat.json"
    rc_bot = cli_main([
        "audit",
        "synth-org/bot-launder-attempt",
        "--fixture",
        str(bot_fixture),
        "--catalyst",
        "2026-09-13",
        "--json",
        str(out_bot),
    ])
    assert rc_bot == 0
    bot_data = json.loads(out_bot.read_text(encoding="utf-8"))
    assert bot_data["activity_assessment"]["organic_estimate"]["waves"][0]["exemption_factor"] == 0.0
    assert bot_data["activity_assessment"]["verdict"] != "Organic"

    # 3. Invalid --catalyst date fails cleanly with exit code 2.
    bad_rc = cli_main([
        "audit",
        "synth-org/viral-post-demo",
        "--fixture",
        str(clean_fixture),
        "--catalyst",
        "not-a-date",
    ])
    assert bad_rc == 2
    assert "invalid --catalyst" in capsys.readouterr().err


def test_catalyst_discovery_gating_skips_steady_repos_and_botnets() -> None:
    steady_snap = RepoSnapshot(
        repo="synth-org/steady-repo",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=120,
        forks_count=10,
        daily_stars=[DailyCount(date=f"2026-09-{d:02d}", count=4) for d in range(1, 25)],
    )
    assert github_api._should_discover_catalysts(steady_snap, discover_catalysts=True) is False

    spike_daily = [DailyCount(date=f"2026-09-{d:02d}", count=2) for d in range(1, 25)]
    spike_daily[12] = DailyCount(date="2026-09-13", count=200)
    bot_spike_snap = RepoSnapshot(
        repo="synth-org/bot-spike",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=250,
        forks_count=5,
        daily_stars=spike_daily,
        actors=[
            ActorProfile(
                actor_id=f"b-{i:02d}",
                created_at="2026-09-05T00:00:00Z",
                public_repos=5,
                original_repos=0,
                contributions_total=6,
                starred_repos=["c1/a", "c2/b", "c3/c", "c4/d"],
            )
            for i in range(12)
        ],
    )
    assert github_api._should_discover_catalysts(bot_spike_snap, discover_catalysts=True) is False

    clean_spike_snap = RepoSnapshot(
        repo="synth-org/clean-spike",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=250,
        forks_count=20,
        daily_stars=spike_daily,
        actors=[
            ActorProfile(
                actor_id=f"h-{i:02d}",
                created_at=f"202{i % 5}-0{(i % 8) + 1}-10T00:00:00Z",
                public_repos=15,
                original_repos=10,
                contributions_total=150,
                starred_repos=[f"ind-{i}/p{j}" for j in range(3)],
            )
            for i in range(12)
        ],
    )
    assert github_api._should_discover_catalysts(clean_spike_snap, discover_catalysts=True) is True
    assert github_api._should_discover_catalysts(clean_spike_snap, discover_catalysts=False) is False


def test_graphql_and_static_raw_cache_hits_consume_zero_budget(tmp_path: Path) -> None:
    db_file = tmp_path / "warm.sqlite3"
    payload = b'{"query": "{ viewer { login } }"}'
    raw_calls: list[str] = []

    class _FakeResp:
        def __init__(self, body: bytes) -> None:
            self.status = 200
            self.headers: dict[str, str] = {}
            self._body = body

        def read(self, _limit: int = -1) -> bytes:
            return self._body

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_: object) -> None:
            return None

    with SqliteEtagCache(db_file) as cache:
        budget1 = ApiBudget(max_calls=5)
        with patch.object(github_api, "urlopen", return_value=_FakeResp(b'{"data": {"viewer": {"login": "a"}}}') ):
            code1, _, note1 = github_api._http_request(
                github_api._GRAPHQL_URL, budget=budget1, token="tok", cache=cache, payload=payload
            )
        assert code1 == 200 and note1 == "ok" and budget1.used == 1

        budget2 = ApiBudget(max_calls=0)
        with patch.object(github_api, "urlopen", side_effect=AssertionError("should hit cache")):
            code2, body2, note2 = github_api._http_request(
                github_api._GRAPHQL_URL, budget=budget2, token="tok", cache=cache, payload=payload
            )
        assert code2 == 200 and note2 == "cache_fresh" and "viewer" in body2 and budget2.used == 0

        def fake_raw(url: str, max_bytes: int) -> tuple[int, bytes]:
            raw_calls.append(url)
            if url.endswith("/README.md"):
                return 200, b"# Demo\n"
            return 404, b""

        with patch.object(github_api, "_fetch_one_raw_url", side_effect=fake_raw):
            files1, _, ch1 = github_api._fetch_static_raw_files("synth-org/demo", "main", [], cache=cache)
        assert "README.md" in files1 and ch1.status == "ok" and len(raw_calls) > 0

        raw_calls.clear()
        with patch.object(github_api, "_fetch_one_raw_url", side_effect=AssertionError("raw should hit cache")):
            files2, _, ch2 = github_api._fetch_static_raw_files("synth-org/demo", "main", [], cache=cache)
        assert files2 == files1 and ch2.status == "ok" and raw_calls == []


def test_costar_dense_2core_clique_ring_weak_chain_and_missing_stars() -> None:
    from geng_github.signals.actors import _costar_overlap_signal, _extract_dense_core

    def _actor(name: str, repos: list[str], stars: dict[str, int] | None = None) -> ActorProfile:
        return ActorProfile(
            actor_id=name,
            created_at="2024-01-10T00:00:00Z",
            public_repos=10,
            original_repos=8,
            contributions_total=80,
            starred_repos=repos,
            starred_repo_stars=stars or {},
        )

    # Direct 2-core density verification on K4 and C4 with a 1-degree pendant leaf.
    k4_adj = [[1, 2, 3, 4], [0, 2, 3], [0, 1, 3], [0, 1, 2], [0]]
    assert _extract_dense_core(5, k4_adj) == (4, 1.0)
    c4_adj = [[1, 3, 4], [0, 2], [1, 3], [0, 2], [0]]
    c4_size, c4_density = _extract_dense_core(5, c4_adj)
    assert c4_size == 4 and abs(c4_density - (2.0 / 3.0)) < 1e-9

    # (a) 4-node clique (K4) and 4-node ring (C4) retain strong s_costar.
    k4_repos = ["k-a/r1", "k-b/r2", "k-c/r3", "k-d/r4"]
    k4_actors = [_actor(f"k4-{i}", k4_repos) for i in range(4)] + [
        _actor(f"k4-iso-{i}", [f"iso-{i}/u1", f"iso-{i}/u2"]) for i in range(2)
    ]
    active_k4, s_k4, _, size_k4 = _costar_overlap_signal(k4_actors, "synth-org/k4-target")
    assert active_k4 is True and size_k4 == 4 and s_k4 > 0.90

    edges = [
        ["e0-a/r1", "e0-b/r2"],
        ["e1-a/r1", "e1-b/r2"],
        ["e2-a/r1", "e2-b/r2"],
        ["e3-a/r1", "e3-b/r2"],
    ]
    c4_actors = [_actor(f"c4-{i}", edges[i] + edges[(i - 1) % 4]) for i in range(4)] + [
        _actor(f"c4-iso-{i}", [f"ciso-{i}/u1", f"ciso-{i}/u2"]) for i in range(2)
    ]
    active_c4, s_c4, _, size_c4 = _costar_overlap_signal(c4_actors, "synth-org/c4-target")
    assert active_c4 is True and size_c4 == 4 and s_c4 > 0.90

    # (b) 12-node weak trending chain (len(shared)=4, wj < 0.12) scores 0.0.
    chain_actors: list[ActorProfile] = []
    for i in range(12):
        repos = [f"u-{i}/priv-{k}" for k in range(36)]
        if i > 0:
            repos += [f"sh-{i - 1}-{m}/r" for m in range(4)]
        if i < 11:
            repos += [f"sh-{i}-{m}/r" for m in range(4)]
        chain_actors.append(_actor(f"ch-{i:02d}", repos))
    active_ch, s_ch, _, size_ch = _costar_overlap_signal(chain_actors, "synth-org/chain-target")
    assert active_ch is True and size_ch == 0 and s_ch == 0.0

    # (c) Missing starred_repo_stars preserves legacy behavior; known popularity reduces weight.
    shared_pool = ["p-a/r1", "p-b/r2", "p-c/r3", "p-d/r4"]
    no_stars_actors = [_actor(f"leg-{i}", shared_pool) for i in range(6)]
    _, s_leg, _, size_leg = _costar_overlap_signal(no_stars_actors, "synth-org/legacy-target")
    assert size_leg == 6 and s_leg == 1.0

    # Two pairs share 4 popular (5k-star) repos plus 12 rare (30-star) unique repos each.
    mixed_no_stars = [
        _actor(f"mix-{i}", shared_pool + [f"rare-{i}/x{k}" for k in range(12)]) for i in range(4)
    ] + [_actor(f"miso-{i}", [f"mo-{i}/a", f"mo-{i}/b"]) for i in range(2)]
    mixed_with_stars = [
        _actor(
            f"mix-{i}",
            shared_pool + [f"rare-{i}/x{k}" for k in range(12)],
            {**{r: 5000 for r in shared_pool}, **{f"rare-{i}/x{k}": 30 for k in range(12)}},
        )
        for i in range(4)
    ] + [_actor(f"miso-{i}", [f"mo-{i}/a", f"mo-{i}/b"]) for i in range(2)]
    _, s_no_stars, _, size_no_stars = _costar_overlap_signal(mixed_no_stars, "synth-org/mix-target")
    _, s_with_stars, _, size_with_stars = _costar_overlap_signal(mixed_with_stars, "synth-org/mix-target")
    assert size_no_stars == 4 and s_no_stars > 0.90
    assert size_with_stars == 0 and s_with_stars == 0.0

    # (d) Large padded botnet (24/30 sharing 10 obscure 200-star repos + 20 unique 500-star repos).
    bot_shared = [f"client-{k}/r{k}" for k in range(10)]
    padded_bots = [
        _actor(
            f"pbot-{i:02d}",
            bot_shared + [f"pad-{i:02d}/p{k}" for k in range(20)],
            {**{r: 200 for r in bot_shared}, **{f"pad-{i:02d}/p{k}": 500 for k in range(20)}},
        )
        for i in range(24)
    ] + [
        _actor(
            f"pclean-{i:02d}",
            [f"cln-{i:02d}/c{k}" for k in range(10)],
            {f"cln-{i:02d}/c{k}": 500 for k in range(10)},
        )
        for i in range(6)
    ]
    _, s_pbot, _, size_pbot = _costar_overlap_signal(padded_bots, "synth-org/padded-botnet")
    assert size_pbot == 24 and s_pbot == 1.0


def test_smooth_organic_launch_damping_and_invariants() -> None:
    from geng_github.scoring.calibration import _compute_fusion, _organic_launch_damping

    def _fams(
        t_score: float,
        a_score: float,
        c_score: float,
        *,
        s_drip: float | None = 0.0,
        s_iat: float | None = 0.05,
        s_night: float | None = 0.07,
        star_disp: float | None = 0.65,
        pkg_score: float | None = None,
    ) -> dict[str, SignalFamilyResult]:
        fams = {
            "temporal": SignalFamilyResult(
                "temporal",
                t_score,
                "ok",
                1.0,
                metrics={
                    "s_drip": s_drip,
                    "s_iat": s_iat,
                    "s_night": s_night,
                    "star_dispersion": star_disp,
                },
            ),
            "actor": SignalFamilyResult("actor", a_score, "ok", 1.0),
            "coupling": SignalFamilyResult("coupling", c_score, "ok", 1.0),
        }
        if pkg_score is not None:
            fams["package"] = SignalFamilyResult("package", pkg_score, "ok", 1.0)
        return fams

    # (a) Archetype A cold-start viral launch scores Grade A (C < 0.30).
    arch_a = _fams(0.64, 0.12, 0.27)
    c_a, k_a = _compute_fusion(arch_a, w_n=1.0, global_viral_exemption=0.0)
    assert k_a == 1 and c_a < 0.30

    # (b) Missing microstructure metrics never trigger damping.
    for missing in ("s_drip", "s_iat", "star_disp"):
        kw = {missing: None}
        fams_miss = _fams(0.64, 0.12, 0.27, **kw)
        assert _organic_launch_damping(fams_miss, {"temporal": 0.64, "actor": 0.12, "coupling": 0.27}, 1, ["temporal"]) == 0.0
        c_miss, _ = _compute_fusion(fams_miss, w_n=1.0, global_viral_exemption=0.0)
        raw_weighted = (0.30 * 0.64 + 0.30 * 0.12 + 0.20 * 0.27) / 0.80
        assert abs(c_miss - raw_weighted) < 1e-9

    # (c) Monotonicity: increasing actor or coupling suspicion strictly decreases damping.
    actor_dampings = [
        _organic_launch_damping(_fams(0.64, a, 0.27), {"temporal": 0.64, "actor": a, "coupling": 0.27}, 1, ["temporal"])
        for a in (0.12, 0.17, 0.22, 0.27, 0.32)
    ]
    assert all(actor_dampings[i] > actor_dampings[i + 1] for i in range(len(actor_dampings) - 1))
    assert actor_dampings[-1] == 0.0

    coupling_dampings = [
        _organic_launch_damping(_fams(0.64, 0.12, c), {"temporal": 0.64, "actor": 0.12, "coupling": c}, 1, ["temporal"])
        for c in (0.20, 0.26, 0.32, 0.38, 0.45)
    ]
    assert all(coupling_dampings[i] > coupling_dampings[i + 1] for i in range(len(coupling_dampings) - 1))
    assert coupling_dampings[-1] == 0.0

    # (d) Dual-family / multi-family boosted campaigns receive zero damping and keep Grade D/E.
    dual_fams = _fams(0.85, 0.72, 0.68)
    assert _organic_launch_damping(dual_fams, {"temporal": 0.85, "actor": 0.72, "coupling": 0.68}, 3, ["temporal", "actor", "coupling"]) == 0.0
    c_dual, k_dual = _compute_fusion(dual_fams, w_n=1.0, global_viral_exemption=0.0)
    expected_dual = (0.30 * 0.85 + 0.30 * 0.72 + 0.20 * 0.68) / 0.80
    assert k_dual == 3 and abs(c_dual - expected_dual) < 1e-9 and c_dual >= 0.75

    # (e) Full pipeline preserves Grade U (< 30 stars).
    tiny_snap = RepoSnapshot(
        repo="synth-org/tiny-grade-u",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=29,
        forks_count=3,
        created_at="2026-10-01T00:00:00Z",
    )
    tiny_report = run_audit_pipeline(tiny_snap)
    assert tiny_report.activity_assessment.grade == "U"
    assert tiny_report.activity_assessment.verdict == "Unclassified"

    # Full pipeline Archetype A cold-start launch with >= 10 commits (observed star_dispersion) -> Grade A.
    daily = [DailyCount(date=f"2026-09-{d:02d}", count=2) for d in range(1, 29)]
    daily[20] = DailyCount(date="2026-09-21", count=180)
    daily[21] = DailyCount(date="2026-09-22", count=160)
    spread_hours = [1, 3, 7, 10, 11, 14, 15, 19, 20, 22, 2, 6, 9, 13, 18]
    spread_mins = [5, 42, 11, 53, 8, 27, 49, 16, 33, 4, 55, 19, 44, 2, 38]
    actors_a = [
        ActorProfile(
            actor_id=f"arch-dev-{i:02d}",
            created_at=f"202{i % 5}-0{(i % 9) + 1}-10T10:00:00Z",
            public_repos=20 + i,
            original_repos=12 + (i % 5),
            contributions_total=150 + i * 30,
            starred_at=f"2026-09-21T{spread_hours[i]:02d}:{spread_mins[i]:02d}:00Z",
            starred_repos=[f"dev-{i}/p{j}" for j in range(3)],
            source="event",
        )
        for i in range(15)
    ]
    commits_a = [
        CommitRecord(
            sha=f"abc{i:04d}def",
            authored_at=f"2026-09-{(i % 10) + 1:02d}T14:{i:02d}:00Z",
            author_id=f"maint-{i % 2}",
            message=f"feat: step {i}",
            files=[f"src/m{i}.py"],
        )
        for i in range(12)
    ]
    snap_a = RepoSnapshot(
        repo="synth-org/archetype-a-launch",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=392,
        forks_count=40,
        subscribers_count=15,
        created_at="2026-09-01T00:00:00Z",
        daily_stars=daily,
        actors=actors_a,
        commits=commits_a,
        external_issue_authors=14,
        external_pr_authors=8,
        diverged_forks=12,
        channels=[
            ChannelStatus("repo_meta", "ok", 1),
            ChannelStatus("stars_history", "ok", len(daily)),
            ChannelStatus("events", "ok", len(actors_a)),
            ChannelStatus("issues_prs_forks", "ok", 22),
            ChannelStatus("commits", "ok", len(commits_a)),
        ],
    )
    report_a = run_audit_pipeline(snap_a)
    assert report_a.activity_assessment.families["temporal"].metrics["star_dispersion"] is not None
    assert report_a.activity_assessment.grade == "A"
    assert report_a.activity_assessment.verdict == "Organic"
    assert report_a.activity_assessment.anomaly_confidence < 0.30


def test_graphql_actor_lean_fallback_recovers_after_502_timeout() -> None:
    captured_queries: list[str] = []

    def fake_request(
        url: str,
        *,
        budget: ApiBudget,
        payload: bytes | None = None,
        timeout: float = 10.0,
        **_: object,
    ) -> tuple[int, str, str]:
        assert payload is not None
        assert timeout >= 15.0
        query = json.loads(payload.decode("utf-8"))["query"]
        captured_queries.append(query)
        budget.consume(1)
        if "contributionsCollection" in query:
            return 502, "", "http_502"
        data = {
            f"u{idx}": {
                "login": f"dev-{idx:02d}",
                "createdAt": "2022-05-01T00:00:00Z",
                "repositories": {"totalCount": 14},
                "orig": {"totalCount": 9},
                "starredRepositories": {
                    "nodes": [{"nameWithOwner": f"org-{idx}/tool", "stargazerCount": 250}]
                },
            }
            for idx in range(10)
        }
        return 200, json.dumps({"data": data}), "ok"

    budget = ApiBudget(max_calls=15)
    logins = [f"dev-{i:02d}" for i in range(10)]
    with patch.object(github_api, "_http_request", side_effect=fake_request):
        profiles, ch = github_api._fetch_batched_graphql_actors(
            logins, budget=budget, token="fake-token", cache=None
        )
    assert ch.status == "ok"
    assert "lean fallback" in ch.note
    assert len(captured_queries) == 2
    assert "contributionsCollection" in captured_queries[0]
    assert "contributionsCollection" not in captured_queries[1]
    assert len(profiles) == 10
    assert profiles["dev-00"].contributions_total is None
    assert profiles["dev-00"].starred_repos == ["org-0/tool"]


def test_graphql_actor_subchunk_fallback_when_lean_batch_fails() -> None:
    captured_sizes: list[int] = []

    def fake_request(
        url: str,
        *,
        budget: ApiBudget,
        payload: bytes | None = None,
        **_: object,
    ) -> tuple[int, str, str]:
        assert payload is not None
        query = json.loads(payload.decode("utf-8"))["query"]
        count = query.count(": user(")
        captured_sizes.append(count)
        budget.consume(1)
        if count > 5:
            return 0, "TimeoutError: The read operation timed out", "error"
        data = {
            f"u{idx}": {
                "login": f"u-{idx}",
                "createdAt": "2021-01-01T00:00:00Z",
                "repositories": {"totalCount": 4},
                "orig": {"totalCount": 3},
                "starredRepositories": {"nodes": []},
            }
            for idx in range(count)
        }
        return 200, json.dumps({"data": data}), "ok"

    budget = ApiBudget(max_calls=20)
    logins = [f"user-{i:02d}" for i in range(12)]
    with patch.object(github_api, "_http_request", side_effect=fake_request):
        profiles, ch = github_api._fetch_batched_graphql_actors(
            logins, budget=budget, token="fake-token", cache=None
        )
    assert ch.status == "ok"
    assert len(profiles) == 12
    assert captured_sizes == [12, 12, 5, 5, 2]


def test_unhydrated_actor_stubs_return_null_instead_of_zero() -> None:
    daily = [DailyCount(date=f"2026-09-{d:02d}", count=2) for d in range(1, 29)]
    daily[15] = DailyCount(date="2026-09-16", count=400)
    stubs = [
        ActorProfile(actor_id=f"stub-user-{i:02d}", starred_at="2026-09-16T12:00:00Z", source="event")
        for i in range(15)
    ]
    snap = RepoSnapshot(
        repo="synth-org/stub-only-actors",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=500,
        forks_count=1,
        subscribers_count=0,
        created_at="2025-01-01T00:00:00Z",
        daily_stars=daily,
        actors=stubs,
        external_issue_authors=0,
        external_pr_authors=0,
        channels=[
            ChannelStatus("repo_meta", "ok", 1),
            ChannelStatus("stars_history", "ok", len(daily)),
            ChannelStatus("events", "ok", len(stubs)),
            ChannelStatus("reverse_starred", "error", 0, "GraphQL error"),
            ChannelStatus("issues_prs_forks", "ok", 0),
        ],
    )
    actor_res = evaluate_actors(snap)
    assert actor_res.score is None
    assert actor_res.status == "insufficient_data"
    assert actor_res.coverage == 0.0
    assert actor_res.metrics["actors_sampled"] == 0

    report = run_audit_pipeline(snap)
    assert report.activity_assessment.families["actor"].score is None
    # Without fake 0.0 actor dilution, temporal + coupling anomalies should NOT be suppressed to Organic.
    assert report.activity_assessment.verdict in ("ElevatedAnomaly", "HighAnomaly")


def test_costar_lockstep_weight_ramp_botnet_vs_moderate_oss() -> None:
    from geng_github.signals.actors import _costar_weight

    # Smooth monotonicity: unchanged for moderate overlap (<=0.65) and small circles (<=6).
    assert _costar_weight(0.60, 15) == 0.40
    assert _costar_weight(0.65, 29) == 0.40
    assert _costar_weight(1.00, 4) == 0.40
    assert _costar_weight(1.00, 6) == 0.40
    assert 0.40 < _costar_weight(0.85, 8) < 0.55
    assert _costar_weight(0.90, 10) == pytest.approx(0.55)
    assert _costar_weight(1.00, 29) == pytest.approx(0.55)

    # (a) Aged commercial botnet: 29/30 (96.7%) in one dense 2-core, clean created_at/repos/ghosts.
    shared_bot = [f"client-{k}/app" for k in range(4)]
    shared_stars = {repo: 300 for repo in shared_bot}
    bot_actors = [
        ActorProfile(
            actor_id=f"aged-bot-{i:02d}",
            created_at=f"202{i % 5}-{(i % 12) + 1:02d}-{(i % 20) + 1:02d}T10:00:00Z",
            public_repos=12,
            original_repos=8,
            contributions_total=90,
            starred_at="2026-09-16T03:00:00Z",
            starred_repos=(shared_bot if i < 29 else ["solo-a/r1", "solo-b/r2"]),
            starred_repo_stars=(shared_stars if i < 29 else {"solo-a/r1": 200, "solo-b/r2": 200}),
            source="event",
        )
        for i in range(30)
    ]
    bot_daily = [DailyCount(date=f"2026-09-{d:02d}", count=2) for d in range(1, 29)]
    bot_daily[15] = DailyCount(date="2026-09-16", count=400)
    bot_snap = RepoSnapshot(
        repo="synth-org/aged-lockstep-botnet",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=500,
        forks_count=1,
        subscribers_count=0,
        created_at="2024-01-01T00:00:00Z",
        daily_stars=bot_daily,
        actors=bot_actors,
        external_issue_authors=0,
        external_pr_authors=0,
        diverged_forks=0,
        channels=[
            ChannelStatus("repo_meta", "ok", 1),
            ChannelStatus("stars_history", "ok", len(bot_daily)),
            ChannelStatus("events", "ok", len(bot_actors)),
            ChannelStatus("issues_prs_forks", "ok", 0),
        ],
    )
    bot_report = run_audit_pipeline(bot_snap)
    bot_actor = bot_report.activity_assessment.families["actor"]
    assert bot_actor.metrics["s_fork"] == 0.0
    assert bot_actor.metrics["s_batch"] == 0.0
    assert bot_actor.metrics["s_ghost"] == 0.0
    assert bot_actor.metrics["s_costar"] == 1.0
    assert bot_actor.metrics["cluster_size"] == 29
    assert bot_actor.score == pytest.approx(0.55)
    assert (30 / 36) * bot_actor.score >= 0.45
    assert bot_report.activity_assessment.corroborating_families >= 2
    assert bot_report.activity_assessment.organic_estimate is not None
    bot_waves = bot_report.activity_assessment.organic_estimate.waves
    assert len(bot_waves) == 1
    assert bot_waves[0].p_anom == pytest.approx(0.7525)
    assert bot_waves[0].quarantined is True
    assert bot_waves[0].external_burst_possible is False

    # (b) Normal popular OSS repo with moderate co-star overlap (15/30 => s_costar=0.60) and mild batching.
    oss_shared = [f"niche-{k}/lib" for k in range(4)]
    oss_stars = {repo: 300 for repo in oss_shared}
    oss_actors = [
        ActorProfile(
            actor_id=f"oss-dev-{i:02d}",
            created_at=(
                f"2024-06-{(i % 10) + 1:02d}T10:00:00Z"
                if i < 11
                else f"202{i % 5}-{(i % 12) + 1:02d}-{(i % 20) + 1:02d}T10:00:00Z"
            ),
            public_repos=18 + (i % 6),
            original_repos=12 + (i % 4),
            contributions_total=150 + i * 20,
            starred_at=f"2026-09-{(i % 20) + 5:02d}T{(i * 5) % 24:02d}:00:00Z",
            starred_repos=(oss_shared if i < 15 else [f"u-{i}/a", f"v-{i}/b"]),
            starred_repo_stars=(oss_stars if i < 15 else {f"u-{i}/a": 200, f"v-{i}/b": 200}),
            source="event",
        )
        for i in range(30)
    ]
    base_pattern = [2, 5, 1, 7, 3, 0, 4, 6, 2, 1, 8, 3, 0, 5]
    oss_daily = [DailyCount(date=f"2026-09-{d:02d}", count=base_pattern[(d - 1) % len(base_pattern)]) for d in range(1, 29)]
    oss_daily[15] = DailyCount(date="2026-09-16", count=28)
    oss_commits = [
        CommitRecord(sha=f"oss{i:04d}abcd", authored_at=f"2026-09-{i + 1:02d}T12:00:00Z", author_id=f"m-{i % 2}", message=f"feat: part {i}", files=[f"src/p{i}.py"])
        for i in range(12)
    ]
    oss_snap = RepoSnapshot(
        repo="synth-org/popular-oss-moderate-costar",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=350,
        forks_count=35,
        subscribers_count=18,
        created_at="2024-01-01T00:00:00Z",
        daily_stars=oss_daily,
        actors=oss_actors,
        commits=oss_commits,
        external_issue_authors=15,
        external_pr_authors=8,
        diverged_forks=12,
        channels=[
            ChannelStatus("repo_meta", "ok", 1),
            ChannelStatus("stars_history", "ok", len(oss_daily)),
            ChannelStatus("events", "ok", len(oss_actors)),
            ChannelStatus("issues_prs_forks", "ok", 23),
            ChannelStatus("commits", "ok", len(oss_commits)),
        ],
    )
    oss_report = run_audit_pipeline(oss_snap)
    oss_actor = oss_report.activity_assessment.families["actor"]
    assert oss_actor.metrics["s_costar"] == pytest.approx(0.60)
    assert oss_actor.metrics["cluster_size"] == 15
    assert (30 / 36) * (oss_actor.score or 0.0) < 0.30
    assert oss_report.activity_assessment.grade == "A"
    assert oss_report.activity_assessment.verdict == "Organic"
    assert oss_report.activity_assessment.organic_estimate is not None
    assert oss_report.activity_assessment.organic_estimate.quarantined_stars == 0


def test_graphql_actor_skips_fallback_on_non_retryable_4xx() -> None:
    for status_code in (401, 403):
        calls = 0

        def fake_request(
            url: str,
            *,
            budget: ApiBudget,
            payload: bytes | None = None,
            _code: int = status_code,
            **_: object,
        ) -> tuple[int, str, str]:
            nonlocal calls
            calls += 1
            budget.consume(1)
            return _code, "", f"http_{_code}"

        budget = ApiBudget(max_calls=20)
        logins = [f"user-{i:02d}" for i in range(10)]
        with patch.object(github_api, "_http_request", side_effect=fake_request):
            profiles, ch = github_api._fetch_batched_graphql_actors(
                logins, budget=budget, token="fake-token", cache=None
            )
        assert profiles == {}
        assert ch.status == "error"
        assert calls == 1
        assert budget.used == 1


def test_wave_local_actor_threshold_mid_band_not_quarantined() -> None:
    from geng_github.models import ExemptionResult
    from geng_github.scoring.calibration import _score_waves
    from geng_github.signals.actors import score_actor_subset

    # Six aged accounts forming a small 6-node 2-core (s_costar=1.0, weight=0.40) yield c_k=0.40.
    shared_small = [f"circle-{k}/lib" for k in range(4)]
    shared_stars = {repo: 300 for repo in shared_small}
    mid_actors = [
        ActorProfile(
            actor_id=f"mid-actor-{i:02d}",
            created_at=f"202{i % 5}-{(i % 12) + 1:02d}-{(i % 20) + 1:02d}T10:00:00Z",
            public_repos=12,
            original_repos=8,
            contributions_total=90,
            starred_at="2026-09-16T03:00:00Z",
            starred_repos=shared_small,
            starred_repo_stars=shared_stars,
            source="event",
        )
        for i in range(6)
    ]
    c_k, _ = score_actor_subset(mid_actors, "synth-org/mid-band-wave")
    assert c_k == pytest.approx(0.40)

    snap = RepoSnapshot(
        repo="synth-org/mid-band-wave",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=500,
        forks_count=15,
        created_at="2024-01-01T00:00:00Z",
        actors=mid_actors,
    )
    raw_wave = {
        "wave_id": "W1",
        "start_date": "2026-09-16",
        "end_date": "2026-09-16",
        "duration_days": 1,
        "kind": "spike",
        "excess_stars": 200,
        "temporal_intensity": 1.0,
    }
    summaries, counts = _score_waves(
        snap,
        [raw_wave],
        ExemptionResult(),
        s_actor_eff=0.0,
        s_coupling_eff=0.0,
    )
    assert counts == [6]
    assert summaries[0].p_anom <= 0.60
    assert summaries[0].quarantined is False
    assert summaries[0].external_burst_possible is True


def test_partial_hydration_uses_hydrated_actor_count_for_shrinkage_ci_and_waves() -> None:
    from geng_github.scoring.calibration import (
        _estimate_organic_stars,
        _hydrated_actor_count,
        _sample_shrinkage,
        _wave_actors_in_span,
    )

    hydrated = [
        ActorProfile(
            actor_id=f"hyd-{i:02d}",
            created_at="2023-05-01T00:00:00Z",
            public_repos=10,
            original_repos=8,
            contributions_total=50,
            starred_at="2026-09-16T05:00:00Z",
            source="event",
        )
        for i in range(8)
    ]
    stubs = [
        ActorProfile(
            actor_id=f"stub-{i:02d}",
            starred_at="2026-09-16T06:00:00Z",
            source="event",
        )
        for i in range(22)
    ]
    daily = [DailyCount(date=f"2026-09-{d:02d}", count=2) for d in range(1, 13)]
    snap = RepoSnapshot(
        repo="synth-org/partial-hydration",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=500,
        forks_count=10,
        created_at="2024-01-01T00:00:00Z",
        daily_stars=daily,
        actors=hydrated + stubs,
    )
    assert _hydrated_actor_count(snap) == 8
    assert _sample_shrinkage(snap) == pytest.approx(8.0 / 14.0)
    assert len(_wave_actors_in_span(snap, "2026-09-16", "2026-09-16")) == 8

    # With daily_stars // 2 == 6 < 8 < 30, n_base must reflect 8 hydrated actors, not 30 total.
    est_hydrated = _estimate_organic_stars(snap, [], [], coverage_ratio=1.0)
    snap_only_hydrated = RepoSnapshot(
        repo=snap.repo,
        fetched_at=snap.fetched_at,
        mode=snap.mode,
        stars_total=snap.stars_total,
        forks_count=snap.forks_count,
        created_at=snap.created_at,
        daily_stars=daily,
        actors=hydrated,
    )
    est_expected = _estimate_organic_stars(snap_only_hydrated, [], [], coverage_ratio=1.0)
    assert est_hydrated.ci_90_low == est_expected.ci_90_low
    assert est_hydrated.ci_90_high == est_expected.ci_90_high


def test_graphql_two_chunks_circuit_break_on_401_403_and_rate_limited() -> None:
    cases = [
        (401, "", "http_401", "http_401"),
        (403, "", "http_403", "http_403"),
        (200, json.dumps({"data": None, "errors": [{"type": "RATE_LIMITED"}]}), "ok", "RATE_LIMITED"),
    ]
    logins = [f"user-{i:02d}" for i in range(24)]

    for status_code, body, note, expected_token in cases:
        calls = 0

        def fake_request(
            url: str,
            *,
            budget: ApiBudget,
            payload: bytes | None = None,
            _code: int = status_code,
            _body: str = body,
            _note: str = note,
            **_: object,
        ) -> tuple[int, str, str]:
            nonlocal calls
            calls += 1
            budget.consume(1)
            return _code, _body, _note

        budget = ApiBudget(max_calls=20)
        with patch.object(github_api, "_http_request", side_effect=fake_request):
            profiles, ch = github_api._fetch_batched_graphql_actors(
                logins, budget=budget, token="fake-token", cache=None
            )
        assert profiles == {}
        assert ch.status == "error"
        assert expected_token in ch.note
        assert calls == 1
        assert budget.used == 1

    # Network error (HTTP 0) retains concise error detail instead of swallowing it.
    def fake_timeout(
        url: str,
        *,
        budget: ApiBudget,
        payload: bytes | None = None,
        **_: object,
    ) -> tuple[int, str, str]:
        budget.consume(1)
        return 0, "TimeoutError: The read operation timed out", "error"

    timeout_budget = ApiBudget(max_calls=2)
    with patch.object(github_api, "_http_request", side_effect=fake_timeout):
        profiles, ch = github_api._fetch_batched_graphql_actors(
            ["only-user"], budget=timeout_budget, token="fake-token", cache=None
        )
    assert profiles == {}
    assert ch.status == "error"
    assert "TimeoutError" in ch.note


def test_wave_local_actor_threshold_exact_boundary_050() -> None:
    from geng_github.models import ExemptionResult
    from geng_github.scoring.calibration import _score_waves

    boundary_actors = [
        ActorProfile(
            actor_id=f"bnd-actor-{i:02d}",
            created_at="2023-05-01T00:00:00Z",
            public_repos=10,
            original_repos=8,
            contributions_total=50,
            starred_at="2026-09-16T03:00:00Z",
            source="event",
        )
        for i in range(6)
    ]
    snap = RepoSnapshot(
        repo="synth-org/exact-boundary-wave",
        fetched_at="2026-10-15T00:00:00Z",
        mode="unified",
        stars_total=500,
        forks_count=15,
        created_at="2024-01-01T00:00:00Z",
        actors=boundary_actors,
    )
    raw_wave = {
        "wave_id": "W1",
        "start_date": "2026-09-16",
        "end_date": "2026-09-16",
        "duration_days": 1,
        "kind": "spike",
        "excess_stars": 200,
        "temporal_intensity": 1.0,
    }
    with patch("geng_github.scoring.calibration.score_actor_subset", return_value=(0.50, [])):
        summaries, counts = _score_waves(
            snap,
            [raw_wave],
            ExemptionResult(),
            s_actor_eff=0.0,
            s_coupling_eff=0.0,
        )
    assert counts == [6]
    assert summaries[0].p_anom == pytest.approx(0.725)
    assert summaries[0].external_burst_possible is False




