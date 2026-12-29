"""Canonical end-to-end, renderer, and guardrail tests (DESIGN.md Section 6)."""

from __future__ import annotations

import json
import re
import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from geng_github.fetchers.github_api import load_snapshot_fixture
from geng_github.models import (
    ActorProfile,
    ChannelStatus,
    CommitRecord,
    DailyCount,
    PackageTelemetry,
    RepoSnapshot,
    SafetyFinding,
)
from geng_github.render.html_report import render_html_report
from geng_github.render.png_report import (
    _find_chrome_binary,
    _read_png_dimensions,
    _validate_render_params,
    render_png_report,
)
from geng_github.render.summary_json import render_compact_json
from geng_github.scoring.calibration import run_audit_pipeline

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"

BANNED_ACCUSATORY_RE = re.compile(
    r"\b(fraud|scam|cheater|guilty|fake\s+author|bought\s+stars)\b|刷星惯犯|骗子",
    re.IGNORECASE,
)
RANKING_VERDICT_RE = re.compile(
    r"\b(hire|no[- ]hire|strong\s+hire|candidate\s+score|rank\s*#?\d+|top\s+candidate|reject\s+candidate)\b",
    re.IGNORECASE,
)
EXTERNAL_TAG_RE = re.compile(r"<(?:script|link|img)[^>]+(?:src|href)\s*=\s*['\"]https?://", re.IGNORECASE)
PLACEHOLDER_RE = re.compile(r"\b(TODO|TBD)\b")


def _build_daily_series(days: int, count: int, start_iso: str = "2026-11-23") -> list[DailyCount]:
    origin = datetime.fromisoformat(start_iso).replace(tzinfo=timezone.utc)
    return [
        DailyCount(date=(origin + timedelta(days=offset)).strftime("%Y-%m-%d"), count=count)
        for offset in range(days)
    ]


def _build_ok_channels(events_count: int = 20) -> list[ChannelStatus]:
    return [
        ChannelStatus(channel="repo_meta", status="ok", items=1),
        ChannelStatus(channel="stars_history", status="ok", items=30),
        ChannelStatus(channel="events", status="ok", items=events_count),
        ChannelStatus(channel="forks", status="ok", items=15),
        ChannelStatus(channel="commits", status="ok", items=12),
    ]


def _build_organic_actors(count: int = 12) -> list[ActorProfile]:
    actors: list[ActorProfile] = []
    for idx in range(count):
        created = (datetime(2021, 1, 1, tzinfo=timezone.utc) + timedelta(days=idx * 85)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        starred = (datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(hours=idx * 5)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        actors.append(
            ActorProfile(
                actor_id=f"organic-demo-{idx:02d}",
                created_at=created,
                public_repos=10 + idx % 5,
                original_repos=5 + idx % 4,
                contributions_total=120 + idx * 17,
                starred_at=starred,
                starred_repos=[f"org-{idx % 4}/repo-{idx}", f"lab-{idx % 3}/tool-{idx}"],
                starred_topics={
                    f"org-{idx % 4}/repo-{idx}": [f"topic-{idx % 4}"],
                    f"lab-{idx % 3}/tool-{idx}": [f"area-{idx % 3}"],
                },
            )
        )
    return actors


def _build_commits(count: int = 8) -> list[CommitRecord]:
    return [
        CommitRecord(
            sha=f"deadbeef{idx:08x}",
            authored_at=(datetime(2026, 11, 28, 13, 0, tzinfo=timezone.utc) + timedelta(days=idx)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            author_id=f"maint-{idx % 3}",
            message=f"feat(engine-{idx}): refine deterministic checks",
            files=[f"src/engine_{idx}.py", f"tests/test_engine_{idx}.py"],
        )
        for idx in range(count)
    ]


def test_adversarial_framing_isolation() -> None:
    snapshot = load_snapshot_fixture(FIXTURES_DIR / "e2e_adversarial_framing.json")
    report = run_audit_pipeline(snapshot)
    activity = report.activity_assessment
    organic = activity.organic_estimate

    assert organic is not None
    assert organic.point_estimate is not None
    assert 340 <= organic.point_estimate <= 420
    assert organic.ci_90_high >= organic.point_estimate
    assert organic.ci_90_high <= snapshot.stars_total
    assert any(wave.quarantined and wave.p_anom >= 0.85 for wave in organic.waves)
    assert activity.verdict == "ExternalBurstPossible"

    compact = render_compact_json(report)
    html_out = render_html_report(report, snapshot)
    assert BANNED_ACCUSATORY_RE.search(compact) is None
    assert BANNED_ACCUSATORY_RE.search(html_out) is None


def test_viral_launch_exemption() -> None:
    snapshot = load_snapshot_fixture(FIXTURES_DIR / "e2e_viral_launch.json")
    report = run_audit_pipeline(snapshot)
    activity = report.activity_assessment

    assert activity.anomaly_confidence < 0.30
    assert activity.verdict == "Organic"


def test_small_repo_unclassified_fallback() -> None:
    snapshot = load_snapshot_fixture(FIXTURES_DIR / "e2e_small_repo.json")
    report = run_audit_pipeline(snapshot)
    activity = report.activity_assessment

    assert activity.verdict == "Unclassified"
    assert activity.anomaly_confidence == 0.0
    assert len(activity.abstain_reasons) > 0


def test_api_degradation_resilience() -> None:
    snapshot = RepoSnapshot(
        repo="synth-org/degraded-repo",
        fetched_at="2026-12-23T00:00:00Z",
        mode="skill-vetting",
        stars_total=450,
        forks_count=12,
        channels=[
            ChannelStatus(channel="repo_meta", status="ok", items=1),
            ChannelStatus(channel="stars_history", status="restricted", items=0, note="403 restricted"),
            ChannelStatus(channel="owner_stargazers", status="restricted", items=0, note="404 non-admin"),
            ChannelStatus(channel="events", status="empty", items=0, note="no recent events"),
        ],
    )
    report = run_audit_pipeline(snapshot)

    assert report.activity_assessment.verdict == "Unclassified"
    assert report.activity_assessment.coverage_ratio < 0.60
    assert report.activity_assessment.abstain_reasons
    statuses = {entry.channel: entry.status for entry in report.channel_status}
    assert statuses["owner_stargazers"] == "restricted"
    assert statuses["events"] == "empty"


def test_ci_registry_noise_filtering() -> None:
    # (a) Legitimate CI/mirror downloads with dependents_count > 0
    ci_daily = _build_daily_series(30, 6800)
    legit_snapshot = RepoSnapshot(
        repo="synth-org/legit-ci-pkg",
        fetched_at="2026-12-23T00:00:00Z",
        mode="skill-vetting",
        stars_total=45,
        forks_count=8,
        created_at="2025-01-01T00:00:00Z",
        daily_stars=_build_daily_series(30, 2),
        actors=_build_organic_actors(12),
        commits=_build_commits(10),
        workflow_matrix_jobs=12,
        packages=[
            PackageTelemetry(
                ecosystem="pypi",
                package_name="synth-legit-pkg",
                daily_downloads=ci_daily,
                dependents_count=42,
                mirrors_excluded=True,
                status="ok",
            )
        ],
        channels=_build_ok_channels(),
    )
    legit_report = run_audit_pipeline(legit_snapshot)
    assert legit_report.activity_assessment.exemptions.ci_mirror_exempt is True
    legit_pkg = legit_report.activity_assessment.families["package"]
    assert legit_pkg.score in (None, 0.0)

    # (b) 24/7 zero-dependent 5,000/day npm bot loop must NOT self-exempt via workflows
    bot_npm_daily: list[DailyCount] = []
    origin = datetime(2026, 11, 23, tzinfo=timezone.utc)
    for idx in range(30):
        day = (origin + timedelta(days=idx)).strftime("%Y-%m-%d")
        count = 200 if idx == 15 else (6200 if idx == 16 else 5000)
        bot_npm_daily.append(DailyCount(date=day, count=count))
    bot_snapshot = RepoSnapshot(
        repo="synth-org/loop-npm-pkg",
        fetched_at="2026-12-23T00:00:00Z",
        mode="skill-vetting",
        stars_total=50,
        forks_count=2,
        created_at="2025-06-01T00:00:00Z",
        daily_stars=_build_daily_series(30, 2),
        actors=_build_organic_actors(12),
        commits=_build_commits(4),
        file_paths=[".github/workflows/ci.yml", "package.json", "index.js"],
        workflow_matrix_jobs=1,
        packages=[
            PackageTelemetry(
                ecosystem="npm",
                package_name="synth-loop-pkg",
                daily_downloads=bot_npm_daily,
                dependents_count=0,
                mirrors_excluded=False,
                status="ok",
            )
        ],
        channels=_build_ok_channels(),
    )
    bot_report = run_audit_pipeline(bot_snapshot)
    assert bot_report.activity_assessment.exemptions.ci_mirror_exempt is False
    bot_pkg = bot_report.activity_assessment.families["package"]
    assert bot_pkg.score is not None and bot_pkg.score > 0.0


def test_mega_awesome_archetype_exemption() -> None:
    awesome_snapshot = RepoSnapshot(
        repo="synth-org/awesome-demo",
        fetched_at="2026-12-23T00:00:00Z",
        mode="skill-vetting",
        stars_total=30000,
        forks_count=2800,
        created_at="2022-01-01T00:00:00Z",
        description="A curated awesome list of synthetic resources.",
        topics=["awesome", "curated-list"],
        file_paths=[f"docs/page-{idx}.md" for idx in range(18)] + ["README.md"],
        daily_stars=_build_daily_series(30, 40),
        actors=_build_organic_actors(12),
        commits=_build_commits(10),
        channels=_build_ok_channels(),
    )
    awesome_report = run_audit_pipeline(awesome_snapshot)
    assert awesome_report.activity_assessment.exemptions.archetype_exempt is True
    assert awesome_report.activity_assessment.families["coupling"].status == "exempted"
    assert awesome_report.activity_assessment.families["coupling"].score is None

    # Markdown-heavy repo containing SKILL.md MUST be disqualified from the >85% Markdown exemption.
    skill_md_heavy = RepoSnapshot(
        repo="synth-org/docs-heavy-skill",
        fetched_at="2026-12-23T00:00:00Z",
        mode="skill-vetting",
        stars_total=450,
        forks_count=5,
        created_at="2025-06-01T00:00:00Z",
        description="Markdown notes repository with an agent skill definition.",
        file_paths=[f"notes/doc-{idx}.md" for idx in range(19)] + ["SKILL.md"],
        daily_stars=_build_daily_series(30, 10),
        actors=_build_organic_actors(12),
        commits=_build_commits(6),
        external_issue_authors=0,
        external_pr_authors=0,
        diverged_forks=0,
        static_files={"SKILL.md": "---\nname: demo\n---\n# Demo\n"},
        channels=_build_ok_channels(),
    )
    skill_report = run_audit_pipeline(skill_md_heavy)
    assert skill_report.activity_assessment.exemptions.archetype_exempt is False
    assert skill_report.activity_assessment.families["coupling"].status == "ok"


def test_hr_audit_commit_questions_no_ranking() -> None:
    snapshot = load_snapshot_fixture(FIXTURES_DIR / "e2e_viral_launch.json", mode_override="hr-audit")
    report = run_audit_pipeline(snapshot)
    questions = report.hr_verification_questions
    commit_prefixes = [commit.sha[:7] for commit in snapshot.commits]

    assert 3 <= len(questions) <= 5
    for question in questions:
        assert any(prefix in question for prefix in commit_prefixes)
        assert RANKING_VERDICT_RE.search(question) is None

    compact = render_compact_json(report)
    assert RANKING_VERDICT_RE.search(compact) is None


def test_owner_selfcheck_transparency_html() -> None:
    snapshot = load_snapshot_fixture(
        FIXTURES_DIR / "e2e_adversarial_framing.json", mode_override="owner-selfcheck"
    )
    snapshot.repo = "example-dev/xss-<script>alert(1)</script>"
    report = run_audit_pipeline(snapshot)
    html_out = render_html_report(report, snapshot)

    assert "<svg" in html_out
    assert EXTERNAL_TAG_RE.search(html_out) is None
    assert "<script>alert(1)</script>" not in html_out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_out
    assert "2026-12-20" in html_out


def test_compact_json_budget_and_neutral_language() -> None:
    snapshot = load_snapshot_fixture(FIXTURES_DIR / "e2e_adversarial_framing.json", mode_override="hr-audit")
    report = run_audit_pipeline(snapshot)
    # Inflate non-protected fields aggressively to exercise every pruning tier.
    report.hr_verification_questions = [
        f"Commit abcdef{i:02d} modified module_{i}.py; explain trade-offs and edge-case handling in detail. "
        + ("context " * 22)
        for i in range(6)
    ]
    report.channel_status = [
        ChannelStatus(channel=f"extra_chan_{i}", status="error", items=0, note="diagnostic detail " * 20)
        for i in range(12)
    ]
    report.installation_risk.findings = [
        SafetyFinding(
            rule_id=f"SAFE-TEST-00{i}",
            category="Synthetic Test Finding",
            points=20,
            critical=(i == 0),
            file=f"src/sample_{i}.py",
            line=10 + i,
            snippet_redacted="x = 'redacted-token-pattern-' " + ("payload " * 12),
        )
        for i in range(5)
    ]

    compact = render_compact_json(report, max_bytes=4096)
    assert len(compact.encode("utf-8")) <= 4096
    parsed = json.loads(compact)
    assert len(parsed["installation_risk"]["findings"]) == 5
    assert parsed["ethical_notice"] == report.ethical_notice
    assert BANNED_ACCUSATORY_RE.search(compact) is None


def test_interactive_html_package_cliff_and_static_export() -> None:
    snapshot = load_snapshot_fixture(FIXTURES_DIR / "e2e_adversarial_framing.json", mode_override="hr-audit")
    npm_fixture = json.loads((FIXTURES_DIR / "pkg_npm_anomalies.json").read_text(encoding="utf-8"))
    snapshot.packages.append(
        PackageTelemetry(
            ecosystem="npm",
            package_name=npm_fixture["package_name"],
            daily_downloads=[DailyCount(date=row["day"], count=row["downloads"]) for row in npm_fixture["blackout_series"]],
            release_dates=["2026-06-05"],
            dependents_count=12,
            mirrors_excluded=False,
            status="ok",
        )
    )
    snapshot.repo = "example-dev/xss-</script><script>alert(2)</script>"
    report = run_audit_pipeline(snapshot)

    interactive = render_html_report(report, snapshot, static_export=False)
    assert EXTERNAL_TAG_RE.search(interactive) is None
    assert 'id="star-tomography-svg"' in interactive
    assert 'data-star-mode="overlay"' in interactive
    assert 'data-star-mode="baseline"' in interactive
    assert 'id="download-star-svg"' in interactive
    assert 'id="geng-tooltip"' in interactive
    assert 'data-pkg-svg="pkg-chart-0"' in interactive
    assert "cliff" in interactive
    assert "</script><script>alert(2)</script>" not in interactive
    assert "&lt;/script&gt;&lt;script&gt;alert(2)&lt;/script&gt;" in interactive
    assert BANNED_ACCUSATORY_RE.search(interactive) is None

    static_html = render_html_report(report, snapshot, static_export=True)
    assert EXTERNAL_TAG_RE.search(static_html) is None
    assert 'class="static-export"' in static_html
    assert 'id="download-star-svg"' not in static_html
    assert 'id="geng-tooltip"' not in static_html
    assert "<script" not in static_html.lower()
    assert 'data-pkg-svg="pkg-chart-0"' in static_html
    assert BANNED_ACCUSATORY_RE.search(static_html) is None


def test_png_report_contract_and_assets(tmp_path: Path) -> None:
    assert _validate_render_params(scale=9, width=200) == (3, 640)
    assert _validate_render_params(scale=0, width=9999) == (1, 3200)

    bad_png = tmp_path / "bad.png"
    bad_png.write_bytes(b"not-a-png-file-at-all-0000")
    with pytest.raises(RuntimeError):
        _read_png_dimensions(bad_png)

    for asset_name in ("geng-banner", "architecture"):
        svg_path = REPO_ROOT / "docs" / "assets" / f"{asset_name}.svg"
        png_path = REPO_ROOT / "docs" / "assets" / f"{asset_name}.png"
        assert svg_path.exists() and png_path.exists()
        width, height = _read_png_dimensions(png_path)
        assert width >= 2400 and height >= 400

    if _find_chrome_binary() is not None:
        snapshot = load_snapshot_fixture(FIXTURES_DIR / "e2e_viral_launch.json")
        report = run_audit_pipeline(snapshot)
        out_png = render_png_report(
            render_html_report(report, snapshot, static_export=True),
            tmp_path / "audit.png",
            scale=2,
            width=1280,
        )
        raw = out_png.read_bytes()
        assert raw[:8] == b"\x89PNG\r\n\x1a\n"
        w, h = struct.unpack(">II", raw[16:24])
        assert w == 2560 and h >= 1000


def _strip_non_visible_html(html_text: str) -> str:
    no_style = re.sub(r"<style[^>]*>.*?</style>", " ", html_text, flags=re.IGNORECASE | re.DOTALL)
    no_script = re.sub(r"<script[^>]*>.*?</script>", " ", no_style, flags=re.IGNORECASE | re.DOTALL)
    return re.sub(r"<[^>]+>", " ", no_script)


def test_executive_conclusion_rubric_and_zero_leaked_code_tokens() -> None:
    snapshot = load_snapshot_fixture(FIXTURES_DIR / "e2e_adversarial_framing.json", mode_override="hr-audit")
    snapshot.channels.extend(
        [
            ChannelStatus(channel="repo_meta", status="ok", items=1, note="cache_fresh"),
            ChannelStatus(channel="stars_history", status="ok", items=30, note="cache_304"),
            ChannelStatus(channel="owner_stargazers", status="skipped", items=0, note="owner-selfcheck + token only"),
            ChannelStatus(channel="static_raw", status="ok", items=4, note="67676 bytes outside ApiBudget"),
            ChannelStatus(channel="gh_archive", status="skipped", items=0, note="down-weighted (0.50)"),
            ChannelStatus(channel="registry_npm", status="error", items=0, note="http_502"),
            ChannelStatus(channel="reverse_starred", status="ok", items=10, note="2-query GraphQL batch"),
            ChannelStatus(channel="commits", status="budget_exhausted", items=0, note="budget_exhausted"),
        ]
    )
    report = run_audit_pipeline(snapshot)
    html_out = render_html_report(report, snapshot, static_export=True)
    visible = _strip_non_visible_html(html_out)

    assert "Executive Conclusion" in visible
    assert "Why This Rating Was Assigned" in visible
    assert "Activity Authenticity Tier Scale" in visible
    assert "Independent Static Safety Scale" in visible
    for grade_tag in ("Grade A", "Grade B", "Grade C", "Grade D", "Grade E", "Grade U"):
        assert grade_tag in visible
    for safety_tier in ("Pass", "Caution", "Review", "Block"):
        assert safety_tier in visible
    assert "Served from fresh local cache" in visible
    assert "Verified unchanged (HTTP 304)" in visible
    assert "66.1 KB static snapshot (0 API calls)" in visible
    assert "HTTP 502" in visible
    assert "Batched GraphQL sample (2 queries)" in visible
    assert "Skipped (API budget cap reached)" in visible

    forbidden_tokens = (
        "cache_fresh",
        "cache_304",
        "drip_plateau",
        "ApiBudget",
        "stars_history",
        "repo_meta",
        "owner_stargazers",
        "ElevatedAnomaly",
        "ExternalBurstPossible",
        "MixedSignals",
        "HighAnomaly",
        "owner-selfcheck",
        "skill-vetting",
        "hr-audit",
        "unrecognized_history_schema",
    )
    for token in forbidden_tokens:
        assert token not in visible, f"Leaked raw code token in visible HTML: {token}"


def test_skill_md_line_limit_and_desensitization() -> None:
    skill_md = REPO_ROOT / ".agents" / "skills" / "geng-github" / "SKILL.md"
    readme_en = REPO_ROOT / "README.md"
    readme_cn = REPO_ROOT / "README_CN.md"
    contributing = REPO_ROOT / "CONTRIBUTING.md"
    license_file = REPO_ROOT / "LICENSE"

    assert skill_md.exists()
    assert len(skill_md.read_text(encoding="utf-8").splitlines()) < 200
    assert readme_en.exists() and readme_cn.exists()
    assert contributing.exists() and license_file.exists()

    paths_to_scan = [
        skill_md,
        readme_en,
        readme_cn,
        contributing,
        *sorted((REPO_ROOT / ".agents" / "skills" / "geng-github" / "references").glob("*.md")),
        *sorted(FIXTURES_DIR.glob("e2e_*.json")),
    ]
    for path in paths_to_scan:
        content = path.read_text(encoding="utf-8")
        assert PLACEHOLDER_RE.search(content) is None, f"Unfinished placeholder in {path}"
        if path.name != "ethical_guardrails.md":
            assert BANNED_ACCUSATORY_RE.search(content) is None, f"Accusatory term in {path}"


def test_bilingual_html_toggle_and_chinese_png_preset(tmp_path: Path) -> None:
    from geng_github.cli import main as cli_main

    snapshot = load_snapshot_fixture(FIXTURES_DIR / "e2e_viral_launch.json", mode_override="unified")
    report = run_audit_pipeline(snapshot)

    interactive_zh = render_html_report(report, snapshot, static_export=False, lang="zh")
    assert EXTERNAL_TAG_RE.search(interactive_zh) is None
    assert 'data-lang="zh"' in interactive_zh
    assert 'data-lang-btn="en"' in interactive_zh
    assert 'data-lang-btn="zh"' in interactive_zh
    assert 'data-lang-pane="en"' in interactive_zh
    assert 'data-lang-pane="zh"' in interactive_zh
    assert "执行结论与评级标尺" in interactive_zh
    assert "自然有机" in interactive_zh
    assert "下载 SVG 矢量图" in interactive_zh
    assert "Executive Conclusion" in interactive_zh
    assert BANNED_ACCUSATORY_RE.search(interactive_zh) is None

    static_zh = render_html_report(report, snapshot, static_export=True, lang="zh")
    visible_zh = _strip_non_visible_html(static_zh)
    assert '<html lang="zh-CN">' in static_zh
    assert "<script" not in static_zh.lower()
    assert 'data-lang-btn="' not in static_zh
    assert "执行结论与评级标尺" in visible_zh
    assert "活动真实性分级（6 档）" in visible_zh
    assert "独立静态安全分级（4 档）" in visible_zh
    assert "数据通道可观测性清单" in visible_zh
    assert "Executive Conclusion" not in visible_zh
    for tok in ("cache_fresh", "stars_history", "owner_stargazers", "external_catalysts", "ApiBudget"):
        assert tok not in visible_zh

    html_out = tmp_path / "bilingual.html"
    png_out = tmp_path / "zh_sheet.png"
    args = [
        "audit",
        "synth-org/viral-demo",
        "--fixture",
        str(FIXTURES_DIR / "e2e_viral_launch.json"),
        "--lang",
        "zh",
        "--html",
        str(html_out),
    ]
    if _find_chrome_binary() is not None:
        args.extend(["--png", str(png_out), "--png-scale", "2"])
    rc = cli_main(args)
    assert rc == 0
    assert 'data-lang="zh"' in html_out.read_text(encoding="utf-8")
    if _find_chrome_binary() is not None:
        w, h = _read_png_dimensions(png_out)
        assert w >= 2400 and h >= 1000


def test_equidistant_sampling_and_stratified_merge() -> None:
    from geng_github.fetchers.github_api import _merge_stratified_logins, _sample_equidistant

    small = [f"demo-user-{idx:02d}" for idx in range(12)]
    assert _sample_equidistant(small, 15) == small
    assert _sample_equidistant([*small, small[0], "invalid[bot]"], 15) == small
    assert _sample_equidistant(small, 0) == []

    head = [f"head-user-{idx:03d}" for idx in range(200)]
    spike = [f"spike-user-{idx:03d}" for idx in range(200)]
    tail = [f"tail-user-{idx:03d}" for idx in range(200)]
    window = [*head, *spike, *tail]
    forks = [f"fork-user-{idx:02d}" for idx in range(12)]
    watchers = [f"watch-user-{idx:02d}" for idx in range(12)]

    merged = _merge_stratified_logins(window, forks, watchers, cap=30)
    assert merged == _merge_stratified_logins(window, forks, watchers, cap=30)
    assert len(merged) == 30
    assert len(set(merged)) == 30
    primary = merged[:15]
    assert sum(1 for login in primary if login.startswith("head-")) == 5
    assert sum(1 for login in primary if login.startswith("spike-")) == 5
    assert sum(1 for login in primary if login.startswith("tail-")) == 5
    assert sum(1 for login in merged if login.startswith("fork-")) == 10
    assert sum(1 for login in merged if login.startswith("watch-")) == 5

    # Sparse strata: fill-up from remaining event handles also spreads across all regions.
    filled = _merge_stratified_logins(window, forks[:2], watchers[:1], cap=30)
    assert len(filled) == 30
    assert len(set(filled)) == 30
    event_picks = [login for login in filled if login.startswith(("head-", "spike-", "tail-"))]
    assert len(event_picks) == 27
    for prefix in ("head-", "spike-", "tail-"):
        assert sum(1 for login in event_picks if login.startswith(prefix)) == 9


def test_external_catalysts_tristate_and_hn_url_match(monkeypatch: pytest.MonkeyPatch) -> None:
    from geng_github.fetchers import catalysts

    repo = "synth-org/demo-repo"
    specs = dict((name, url) for name, url, _ in catalysts._source_specs(repo))
    assert "query=synth-org%2Fdemo-repo&tags=story&hitsPerPage=10" in specs["hn"]
    assert "%22synth-org%2Fdemo-repo%22" not in specs["hn"]

    def _mock_hn_hit(url: str, **_: object) -> tuple[dict[str, object] | None, str | None, str]:
        if "algolia.com" in url:
            return (
                {
                    "hits": [
                        {
                            "title": "Launch notes",
                            "url": "https://github.com/synth-org/demo-repo",
                            "points": 42,
                            "num_comments": 8,
                            "created_at": "2026-12-01T12:00:00Z",
                        },
                        {
                            "title": "Unrelated project",
                            "url": "https://github.com/other-org/unrelated",
                            "points": 200,
                            "num_comments": 50,
                            "created_at": "2026-12-02T12:00:00Z",
                        },
                    ]
                },
                "{}",
                "ok",
            )
        if "reddit.com" in url:
            return None, None, "http_403"
        return {"posts": []}, "{}", "ok"

    monkeypatch.setattr(catalysts, "_fetch_public_json", _mock_hn_hit)
    dates, ch_ok = catalysts.fetch_external_catalysts(repo)
    assert dates == ["2026-12-01"]
    assert ch_ok.status == "ok"
    assert "hn" in ch_ok.note

    def _mock_degraded_empty(url: str, **_: object) -> tuple[dict[str, object] | None, str | None, str]:
        if "reddit.com" in url:
            return None, None, "http_403"
        if "bsky.app" in url:
            return None, None, "http_429"
        return {"hits": []}, "{}", "ok"

    monkeypatch.setattr(catalysts, "_fetch_public_json", _mock_degraded_empty)
    dates, ch_empty = catalysts.fetch_external_catalysts(repo)
    assert dates == []
    assert ch_empty.status == "empty"
    assert "no qualifying public posts" in ch_empty.note
    assert "degraded:" in ch_empty.note
    assert "reddit:http_403" in ch_empty.note
    assert "bluesky:http_429" in ch_empty.note

    def _mock_all_fail(url: str, **_: object) -> tuple[dict[str, object] | None, str | None, str]:
        if "algolia.com" in url:
            return None, None, "http_429"
        if "reddit.com" in url:
            return None, None, "http_403"
        return None, None, "error"

    monkeypatch.setattr(catalysts, "_fetch_public_json", _mock_all_fail)
    dates, ch_err = catalysts.fetch_external_catalysts(repo)
    assert dates == []
    assert ch_err.status == "error"
    assert "public post APIs unreachable" in ch_err.note
    assert "hn:http_429" in ch_err.note
    assert "reddit:http_403" in ch_err.note
    assert "bluesky:error" in ch_err.note

