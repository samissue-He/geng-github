"""Three false-positive exemption gates: Archetype, +/-72h Viral Catalyst, and CI/Mirror."""

from __future__ import annotations

import math
import re
import statistics
from datetime import timedelta
from pathlib import PurePosixPath
from typing import Any

from geng_github.fetchers.catalysts import normalize_catalyst_date
from geng_github.models import ExemptionResult, PackageTelemetry, RepoSnapshot
from geng_github.signals.temporal import parse_iso_utc

_ARCHETYPE_PATTERN = re.compile(
    r"(awesome|curated|roadmap|cheatsheet|tutorial|course|homework|assignment|interview[-_ ]questions)",
    re.IGNORECASE,
)
_COURSEWORK_PATTERN = re.compile(r"(course|homework|assignment)", re.IGNORECASE)

_MD_EXEMPTION_DISQUALIFIERS = frozenset({
    "skill.md",
    "mcp.json",
    ".mcp.json",
    "package.json",
    "pyproject.toml",
    "setup.py",
    "makefile",
    "install.sh",
    "install.ps1",
})
_DOC_EXTENSIONS = frozenset({".md", ".markdown", ".rst", ".txt"})
_MEGA_REPO_STARS = 25_000


def _basename_lower(path: str) -> str:
    return PurePosixPath(path.replace("\\", "/")).name.lower()


def _markdown_share_exempt(snapshot: RepoSnapshot) -> bool:
    all_paths = list(snapshot.file_paths) + list(snapshot.static_files.keys())
    if not all_paths:
        return False
    basenames = {_basename_lower(p) for p in all_paths}
    if basenames & _MD_EXEMPTION_DISQUALIFIERS:
        return False
    unique_paths = set(all_paths)
    doc_count = sum(
        1 for p in unique_paths
        if PurePosixPath(p.replace("\\", "/")).suffix.lower() in _DOC_EXTENSIONS
        or "/docs/" in f"/{p.replace(chr(92), '/').lower()}"
    )
    return (doc_count / len(unique_paths)) > 0.85


def _evaluate_archetype_gate(snapshot: RepoSnapshot, result: ExemptionResult) -> None:
    text = " ".join([snapshot.repo, snapshot.description, " ".join(snapshot.topics)])
    for match in _ARCHETYPE_PATTERN.finditer(text):
        tag = match.group(1).lower()
        if tag not in result.archetype_tags:
            result.archetype_tags.append(tag)

    if _COURSEWORK_PATTERN.search(text):
        result.suppress_fork_evasion = True
        result.notes.append("Coursework archetype suppresses fork-evasion signal.")

    if snapshot.stars_total >= _MEGA_REPO_STARS:
        result.mad_multiplier = 6.0
        if "mega-repo" not in result.archetype_tags:
            result.archetype_tags.append("mega-repo")
        result.notes.append("Mega-repo gate raised MAD multiplier to 6.0.")

    if _markdown_share_exempt(snapshot):
        if "markdown-heavy" not in result.archetype_tags:
            result.archetype_tags.append("markdown-heavy")
    elif any(_basename_lower(p) in _MD_EXEMPTION_DISQUALIFIERS for p in (*snapshot.file_paths, *snapshot.static_files)):
        result.notes.append("Markdown exemption disqualified due to Skill/manifest/install files.")

    if result.archetype_tags:
        result.archetype_exempt = True


def _star_circular_dispersion(snapshot: RepoSnapshot) -> float | None:
    raw = snapshot.star_timestamps or [a.starred_at for a in snapshot.actors if a.starred_at]
    times = [dt for item in raw if (dt := parse_iso_utc(item)) is not None]
    if len(times) < 10:
        return None
    angles = [2.0 * math.pi * (dt.hour + dt.minute / 60.0) / 24.0 for dt in times]
    resultant = math.hypot(sum(math.cos(a) for a in angles), sum(math.sin(a) for a in angles))
    return max(0.0, min(1.0, 1.0 - resultant / len(angles)))


def _catalyst_dates(snapshot: RepoSnapshot) -> list[Any]:
    dates = []
    for rel in snapshot.releases:
        dt = parse_iso_utc(rel.published_at)
        if dt is not None:
            dates.append(dt.date())
    for raw in snapshot.external_catalysts:
        dt = parse_iso_utc(raw)
        if dt is not None:
            dates.append(dt.date())
            continue
        day = normalize_catalyst_date(raw)
        if day is not None:
            parsed = parse_iso_utc(f"{day}T00:00:00Z")
            if parsed is not None:
                dates.append(parsed.date())
    return dates


def _evaluate_viral_catalyst_gate(
    snapshot: RepoSnapshot,
    raw_waves: list[dict[str, Any]],
    result: ExemptionResult,
    *,
    actor_score: float | None = None,
) -> None:
    catalysts = _catalyst_dates(snapshot)
    if not catalysts or not raw_waves:
        return

    if actor_score is not None and actor_score >= 0.50:
        result.notes.append(
            "Viral catalyst exemption withheld due to corroborated actor-cluster anomaly."
        )
        return

    dispersion = _star_circular_dispersion(snapshot)
    external_discourse = (snapshot.external_issue_authors or 0) + (snapshot.external_pr_authors or 0)
    coupling_hits = sum([
        external_discourse >= 10,
        (snapshot.forks_count / max(1, snapshot.stars_total)) >= 0.05,
        dispersion is not None and dispersion >= 0.45,
    ])
    if coupling_hits == 0:
        return

    wave_exemption = 0.90 if coupling_hits >= 2 else 0.80
    if actor_score is not None and actor_score >= 0.25:
        damping = max(0.0, 1.0 - 2.0 * (actor_score - 0.25))
        wave_exemption = round(wave_exemption * damping, 4)
        if wave_exemption <= 0.0:
            return

    total_excess = sum(max(0, int(w.get("excess_stars", 0))) for w in raw_waves)
    global_max = 0.0

    for wave in raw_waves:
        # Flat metronomic drip plateaus are not single-release viral spikes.
        if wave.get("kind") == "drip_plateau":
            continue
        start_dt = parse_iso_utc(f"{wave['start_date']}T00:00:00Z")
        end_dt = parse_iso_utc(f"{wave['end_date']}T00:00:00Z")
        if start_dt is None or end_dt is None:
            continue
        w_start, w_end = start_dt.date(), end_dt.date()
        overlaps = any(
            not (w_end < (cat - timedelta(days=1)) or w_start > (cat + timedelta(days=4)))
            for cat in catalysts
        )
        if overlaps:
            wid = str(wave["wave_id"])
            result.wave_exemptions[wid] = wave_exemption
            excess = max(0, int(wave.get("excess_stars", 0)))
            global_max = max(global_max, wave_exemption * excess / max(1, total_excess))

    if global_max > 0.0:
        result.global_viral_exemption = round(global_max, 4)
        result.notes.append(
            f"Viral catalyst gate exempted wave(s) with factor {wave_exemption:.2f} "
            f"({coupling_hits}/3 organic indicators)."
        )


def _quantile_linear(values: list[float], q: float) -> float:
    ordered = sorted(values)
    pos = q * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = min(len(ordered) - 1, lo + 1)
    frac = pos - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _autocorrelation(values: list[float], lag: int) -> float:
    if len(values) <= lag:
        return 0.0
    mean = statistics.mean(values)
    denom = sum((v - mean) ** 2 for v in values)
    if denom <= 0.0:
        return 0.0
    num = sum((values[i] - mean) * (values[i - lag] - mean) for i in range(lag, len(values)))
    return num / denom


def _estimate_daily_commits(snapshot: RepoSnapshot) -> float:
    if not snapshot.commits:
        return 0.0
    dates = sorted(
        dt.date() for c in snapshot.commits if (dt := parse_iso_utc(c.authored_at)) is not None
    )
    if not dates:
        return float(len(snapshot.commits))
    span_days = max(1, (dates[-1] - dates[0]).days + 1)
    return len(dates) / span_days


def _weekend_ratio(pkg: PackageTelemetry) -> float:
    weekday: list[int] = []
    weekend: list[int] = []
    for entry in pkg.daily_downloads:
        dt = parse_iso_utc(f"{entry.date}T00:00:00Z")
        if dt is None:
            continue
        if dt.weekday() >= 5:
            weekend.append(entry.count)
        else:
            weekday.append(entry.count)
    if not weekday or not weekend:
        return 1.0
    return statistics.mean(weekend) / max(1.0, statistics.mean(weekday))


def _package_passes_ci_gate(
    pkg: PackageTelemetry,
    d_ci_cap: float,
    workflow_matrix_jobs: int,
    stars_ref: int,
) -> bool:
    counts = [float(max(0, d.count)) for d in pkg.daily_downloads]
    if len(counts) < 14:
        return False
    median_daily = statistics.median(counts)
    if median_daily <= 0.0:
        return False

    q10 = _quantile_linear(counts, 0.10)
    q10_ratio = q10 / median_daily
    acf1 = _autocorrelation(counts, 1)
    acf7 = _autocorrelation(counts, 7)
    w_ratio = _weekend_ratio(pkg)

    automation_ok = (
        (workflow_matrix_jobs > 0 and median_daily <= d_ci_cap)
        or (q10_ratio > 0.60 and w_ratio <= 1.25)
        or ((acf1 > 0.75 or acf7 > 0.75) and 0.85 <= w_ratio <= 1.15)
    )
    plausibility_ok = pkg.dependents_count > 0 or (median_daily / max(1.0, float(stars_ref))) <= 20.0
    return automation_ok and plausibility_ok


def _evaluate_ci_mirror_gate(snapshot: RepoSnapshot, result: ExemptionResult) -> None:
    candidates = [
        pkg for pkg in snapshot.packages
        if pkg.ecosystem in ("npm", "pypi") and pkg.status == "ok" and len(pkg.daily_downloads) >= 14
    ]
    if not candidates:
        return
    daily_commits = _estimate_daily_commits(snapshot)
    d_ci_cap = daily_commits * max(1, snapshot.workflow_matrix_jobs) * 3.0

    passed = all(
        _package_passes_ci_gate(pkg, d_ci_cap, snapshot.workflow_matrix_jobs, snapshot.stars_total)
        for pkg in candidates
    )
    if passed:
        result.ci_mirror_exempt = True
        result.notes.append("CI/mirror gate verified automation and ecosystem plausibility.")
    else:
        result.notes.append("CI/mirror gate withheld (unverified volume or zero dependents).")


def evaluate_exemptions(
    snapshot: RepoSnapshot,
    raw_waves: list[dict[str, Any]],
    *,
    actor_score: float | None = None,
) -> ExemptionResult:
    """Evaluate Archetype, +/-72h Viral Catalyst, and CI/Mirror exemption gates."""
    result = ExemptionResult()
    _evaluate_archetype_gate(snapshot, result)
    _evaluate_viral_catalyst_gate(snapshot, raw_waves, result, actor_score=actor_score)
    _evaluate_ci_mirror_gate(snapshot, result)
    return result
