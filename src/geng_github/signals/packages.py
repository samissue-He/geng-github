"""Package & release download anomaly detector (DESIGN.md Section 3.2 Family 3 & Gate 3)."""

from __future__ import annotations

import datetime as dt
import math
import statistics
from typing import Sequence

from geng_github.models import DailyCount, PackageTelemetry, RepoSnapshot, SignalFamilyResult

_MIN_REGISTRY_DAYS = 14
_BLACKOUT_NEIGHBOR_FLOOR = 50.0
_BLACKOUT_DROP_RATIO = 0.20
_BLACKOUT_REBOUND_RATIO = 3.0
_SPIKE_Z_THRESHOLD = 4.5
_MAX_ISOLATED_SPIKE_RUN = 2
_MAD_SCALE = 1.4826
_WEEKEND_BASE = 1.25
_WEEKEND_SPAN = 0.75
_PEER_HIGH_RATIO = 5.0
_PEER_LOW_RATIO = 0.15
_OLD_VERSION_PIN_THRESHOLD = 0.85
_OLD_VERSION_PIN_BONUS = 0.25
_RELEASE_MASK_DAYS = 2
_ROLLING_HALF_WINDOW = 14
_CI_COMMIT_MULTIPLIER = 3.0
_PLAUSIBILITY_DL_PER_STAR_CAP = 20.0
_RELEASE_DISCONNECT_STARS_MIN = 200
_RELEASE_DISCONNECT_RATIO = 0.05


def _clip(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _parse_iso_date(raw: str) -> dt.date | None:
    if len(raw) < 10:
        return None
    try:
        return dt.date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _quantile(values: Sequence[float], q: float) -> float:
    # Boundary: empty / single element / interior linear interpolation.
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = _clip(q) * (len(ordered) - 1)
    lower = math.floor(pos)
    upper = math.ceil(pos)
    if lower == upper:
        return ordered[lower]
    weight = pos - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def _rolling_p10_strip(counts: Sequence[float]) -> list[float]:
    # 29-day centered window [max(0, t-14) .. min(T-1, t+14)].
    length = len(counts)
    stripped: list[float] = []
    for idx in range(length):
        start = max(0, idx - _ROLLING_HALF_WINDOW)
        end = min(length, idx + _ROLLING_HALF_WINDOW + 1)
        floor_p10 = _quantile(counts[start:end], 0.10)
        stripped.append(max(0.0, counts[idx] - floor_p10))
    return stripped


def _collect_release_dates(telemetry: PackageTelemetry, snapshot: RepoSnapshot) -> set[dt.date]:
    release_dates: set[dt.date] = set()
    for raw in telemetry.release_dates:
        parsed = _parse_iso_date(raw)
        if parsed is not None:
            release_dates.add(parsed)
    for release in snapshot.releases:
        parsed = _parse_iso_date(release.published_at)
        if parsed is not None:
            release_dates.add(parsed)
    return release_dates


def _is_in_release_mask(day: dt.date, release_dates: set[dt.date]) -> bool:
    for rel_day in release_dates:
        delta = (day - rel_day).days
        if 0 <= delta <= _RELEASE_MASK_DAYS:
            return True
    return False


def _detect_blackouts(
    dates: Sequence[str],
    values: Sequence[float],
    parsed_dates: Sequence[dt.date] | None = None,
    weekend_ratio: float | None = None,
) -> tuple[float, list[str]]:
    # Boundary: first/last days may have fewer than 3 left/right neighbors or 2 rebound days.
    # Single-day isolation avoids flagging organic 2-day weekend troughs after P10 stripping.
    length = len(values)
    blackout_dates: list[str] = []
    skip_weekends = weekend_ratio is not None and weekend_ratio < 0.50
    for idx in range(length):
        if skip_weekends and parsed_dates is not None and parsed_dates[idx].weekday() >= 5:
            continue
        neighbors = list(values[max(0, idx - 3) : idx]) + list(values[idx + 1 : min(length, idx + 4)])
        if not neighbors:
            continue
        neighbor_med = float(statistics.median(neighbors))
        if neighbor_med < _BLACKOUT_NEIGHBOR_FLOOR:
            continue
        if values[idx] >= _BLACKOUT_DROP_RATIO * neighbor_med:
            continue
        if idx > 0 and values[idx - 1] < _BLACKOUT_DROP_RATIO * neighbor_med:
            continue
        if idx + 1 < length and values[idx + 1] < _BLACKOUT_DROP_RATIO * neighbor_med:
            continue
        rebound_window = values[idx + 1 : min(length, idx + 3)]
        if not rebound_window:
            continue
        if max(rebound_window) > _BLACKOUT_REBOUND_RATIO * max(1.0, values[idx]):
            blackout_dates.append(dates[idx])
    if not blackout_dates:
        return (0.0, [])
    score = min(1.0, 0.70 + 0.15 * (len(blackout_dates) - 1))
    return (score, blackout_dates)


def _detect_isolated_log_mad_spikes(
    dates: Sequence[dt.date],
    values: Sequence[float],
    release_dates: set[dt.date],
) -> tuple[float, list[str]]:
    weekday_logs: dict[int, list[float]] = {wd: [] for wd in range(7)}
    log_vals = [math.log1p(max(0.0, val)) for val in values]
    for day, log_val in zip(dates, log_vals):
        weekday_logs[day.weekday()].append(log_val)

    weekday_stats: dict[int, tuple[float, float]] = {}
    all_med = float(statistics.median(log_vals)) if log_vals else 0.0
    all_mad = float(statistics.median([abs(x - all_med) for x in log_vals])) if log_vals else 0.0
    for wd, bucket in weekday_logs.items():
        if len(bucket) >= 3:
            med = float(statistics.median(bucket))
            mad = float(statistics.median([abs(x - med) for x in bucket]))
            weekday_stats[wd] = (med, mad)
        else:
            weekday_stats[wd] = (all_med, all_mad)

    flagged: list[tuple[int, float]] = []
    for idx, (day, log_val) in enumerate(zip(dates, log_vals)):
        if _is_in_release_mask(day, release_dates):
            continue
        med, mad = weekday_stats[day.weekday()]
        z_score = (log_val - med) / (_MAD_SCALE * mad + 0.1)
        if z_score > _SPIKE_Z_THRESHOLD:
            flagged.append((idx, z_score))

    if not flagged:
        return (0.0, [])

    isolated_runs = _filter_isolated_runs(flagged)
    if not isolated_runs:
        return (0.0, [])

    max_z = max(z for _, z in isolated_runs)
    spike_dates = [dates[idx].isoformat() for idx, _ in isolated_runs]
    score = _clip(0.55 + (max_z - _SPIKE_Z_THRESHOLD) / 6.0)
    return (score, spike_dates)


def _filter_isolated_runs(flagged: list[tuple[int, float]]) -> list[tuple[int, float]]:
    runs: list[list[tuple[int, float]]] = []
    for entry in flagged:
        if runs and entry[0] == runs[-1][-1][0] + 1:
            runs[-1].append(entry)
        else:
            runs.append([entry])
    kept: list[tuple[int, float]] = []
    for run in runs:
        if len(run) <= _MAX_ISOLATED_SPIKE_RUN:
            kept.extend(run)
    return kept


def _compute_weekend_ratio(dates: Sequence[dt.date], values: Sequence[float]) -> float | None:
    weekday_vals: list[float] = []
    weekend_vals: list[float] = []
    for day, val in zip(dates, values):
        if day.weekday() >= 5:
            weekend_vals.append(val)
        else:
            weekday_vals.append(val)
    if not weekday_vals or not weekend_vals:
        return None
    return statistics.fmean(weekend_vals) / max(1.0, statistics.fmean(weekday_vals))


def _compute_peer_divergence(telemetry: PackageTelemetry) -> tuple[float, float | None]:
    if not telemetry.peer_daily_median:
        return (0.0, None)
    peer_map = {entry.date: float(entry.count) for entry in telemetry.peer_daily_median}
    ratios: list[float] = []
    diverged = 0
    for entry in telemetry.daily_downloads:
        peer_val = peer_map.get(entry.date)
        if peer_val is None:
            continue
        ratio = float(entry.count) / max(1.0, peer_val)
        ratios.append(ratio)
        if ratio > _PEER_HIGH_RATIO or ratio < _PEER_LOW_RATIO:
            diverged += 1
    if len(ratios) < 5:
        return (0.0, None)
    median_ratio = float(statistics.median(ratios))
    frac_diverged = diverged / len(ratios)
    if diverged < 3 or frac_diverged < 0.25:
        return (0.0, median_ratio)
    return (_clip(frac_diverged / 0.50), median_ratio)


def _compute_autocorrelation(values: Sequence[float], lag: int) -> float | None:
    if len(values) <= lag + 2:
        return None
    left = values[:-lag]
    right = values[lag:]
    mean_l = statistics.fmean(left)
    mean_r = statistics.fmean(right)
    num = sum((a - mean_l) * (b - mean_r) for a, b in zip(left, right))
    den_l = math.sqrt(sum((a - mean_l) ** 2 for a in left))
    den_r = math.sqrt(sum((b - mean_r) ** 2 for b in right))
    if den_l == 0.0 or den_r == 0.0:
        return None
    return num / (den_l * den_r)


def _estimate_daily_commits(snapshot: RepoSnapshot) -> float:
    if not snapshot.commits:
        return 0.0
    parsed = [_parse_iso_date(commit.authored_at) for commit in snapshot.commits]
    valid = [day for day in parsed if day is not None]
    if len(valid) < 2:
        return float(len(snapshot.commits)) / 30.0
    span_days = max(1, (max(valid) - min(valid)).days + 1)
    return float(len(valid)) / float(span_days)


def _compute_ci_diagnostics(
    snapshot: RepoSnapshot,
    telemetry: PackageTelemetry,
) -> dict[str, float | int | bool | None]:
    counts = [float(entry.count) for entry in telemetry.daily_downloads]
    median_daily = float(statistics.median(counts))
    q10_floor = _quantile(counts, 0.10)
    floor_ratio = q10_floor / max(1.0, median_daily)
    daily_commits = _estimate_daily_commits(snapshot)
    d_ci_cap = daily_commits * max(1, snapshot.workflow_matrix_jobs) * _CI_COMMIT_MULTIPLIER

    parsed_dates = [_parse_iso_date(entry.date) for entry in telemetry.daily_downloads]
    valid_pairs = [(d, c) for d, c in zip(parsed_dates, counts) if d is not None]
    w_ratio = _compute_weekend_ratio([d for d, _ in valid_pairs], [c for _, c in valid_pairs])
    ac1 = _compute_autocorrelation(counts, 1)
    ac7 = _compute_autocorrelation(counts, 7)

    auto_evidence = (
        (snapshot.workflow_matrix_jobs > 0 and median_daily <= d_ci_cap)
        or floor_ratio > 0.60
        or (
            w_ratio is not None
            and 0.85 <= w_ratio <= 1.15
            and ((ac1 is not None and ac1 > 0.75) or (ac7 is not None and ac7 > 0.75))
        )
    )
    downloads_per_star = median_daily / max(1, snapshot.stars_total)
    plausible = telemetry.dependents_count > 0 or downloads_per_star <= _PLAUSIBILITY_DL_PER_STAR_CAP
    return {
        "d_ci_cap": round(d_ci_cap, 2),
        "floor_ratio": round(floor_ratio, 3),
        "downloads_per_star": round(downloads_per_star, 3),
        "ci_plausible": plausible,
        "ci_gate_eligible": bool(auto_evidence and plausible),
    }


def _evaluate_npm(
    telemetry: PackageTelemetry,
    snapshot: RepoSnapshot,
    ci_mirror_exempt: bool,
) -> tuple[float, list[str], dict[str, float | int | bool | None]]:
    ordered = sorted(telemetry.daily_downloads, key=lambda entry: entry.date)
    values = [float(entry.count) for entry in ordered]
    parsed = [_parse_iso_date(entry.date) for entry in ordered]
    valid_pairs = [(d, v) for d, v in zip(parsed, values) if d is not None]
    valid_dates = [d for d, _ in valid_pairs]
    valid_vals = [v for _, v in valid_pairs]
    release_dates = _collect_release_dates(telemetry, snapshot)

    weekend_ratio = _compute_weekend_ratio(valid_dates, valid_vals)
    blackout_score, blackout_dates = _detect_blackouts(
        [d.isoformat() for d in valid_dates],
        valid_vals,
        parsed_dates=valid_dates,
        weekend_ratio=weekend_ratio,
    )
    spike_score, spike_dates = _detect_isolated_log_mad_spikes(
        valid_dates,
        valid_vals,
        release_dates,
    )
    s_cliff = max(blackout_score, spike_score)
    s_weekend = _clip((weekend_ratio - _WEEKEND_BASE) / _WEEKEND_SPAN) if weekend_ratio is not None else 0.0
    s_peer, median_peer_ratio = _compute_peer_divergence(telemetry)

    pin_bonus = 0.0
    evidence: list[str] = [f"npm_blackout:{day}" for day in blackout_dates[:3]]
    evidence.extend(f"npm_spike:{day}" for day in spike_dates[:3])
    if s_weekend > 0.0:
        evidence.append("npm_weekend_inversion")
    if s_peer > 0.0:
        evidence.append("npm_peer_divergence")
    if (
        not ci_mirror_exempt
        and telemetry.top_version_share is not None
        and telemetry.top_version_share > _OLD_VERSION_PIN_THRESHOLD
    ):
        pin_bonus = _OLD_VERSION_PIN_BONUS
        evidence.append("npm_old_version_pin")

    s_inv = _clip(max(s_weekend, s_peer) + pin_bonus)
    score = _clip(max(s_cliff, s_inv))
    metrics: dict[str, float | int | bool | None] = {
        "npm_blackout_count": len(blackout_dates),
        "npm_isolated_spike_count": len(spike_dates),
        "npm_weekend_ratio": round(weekend_ratio, 3) if weekend_ratio is not None else None,
        "npm_peer_median_ratio": round(median_peer_ratio, 3) if median_peer_ratio is not None else None,
        "npm_top_version_share": telemetry.top_version_share,
        "npm_score": round(score, 4),
    }
    return score, evidence, metrics


def _evaluate_pypi(
    telemetry: PackageTelemetry,
    snapshot: RepoSnapshot,
) -> tuple[float, list[str], dict[str, float | int | bool | None]]:
    ordered = sorted(telemetry.daily_downloads, key=lambda entry: entry.date)
    raw_counts = [float(entry.count) for entry in ordered]
    stripped = _rolling_p10_strip(raw_counts)
    release_dates = _collect_release_dates(telemetry, snapshot)

    unmasked_dates: list[dt.date] = []
    unmasked_date_strs: list[str] = []
    unmasked_vals: list[float] = []
    masked_days = 0
    for entry, adj_val in zip(ordered, stripped):
        parsed = _parse_iso_date(entry.date)
        if parsed is None:
            continue
        if _is_in_release_mask(parsed, release_dates):
            masked_days += 1
            continue
        unmasked_dates.append(parsed)
        unmasked_date_strs.append(entry.date)
        unmasked_vals.append(adj_val)

    weekend_ratio = _compute_weekend_ratio(unmasked_dates, unmasked_vals)
    blackout_score, blackout_dates = _detect_blackouts(
        unmasked_date_strs,
        unmasked_vals,
        parsed_dates=unmasked_dates,
        weekend_ratio=weekend_ratio,
    )
    s_weekend = _clip((weekend_ratio - _WEEKEND_BASE) / _WEEKEND_SPAN) if weekend_ratio is not None else 0.0
    score = _clip(max(blackout_score, s_weekend))

    evidence: list[str] = [f"pypi_blackout:{day}" for day in blackout_dates[:3]]
    if s_weekend > 0.0:
        evidence.append("pypi_weekend_inversion")

    metrics: dict[str, float | int | bool | None] = {
        "pypi_mirrors_excluded": telemetry.mirrors_excluded,
        "pypi_masked_release_days": masked_days,
        "pypi_blackout_count": len(blackout_dates),
        "pypi_weekend_ratio": round(weekend_ratio, 3) if weekend_ratio is not None else None,
        "pypi_score": round(score, 4),
    }
    return score, evidence, metrics


def _recent_star_surge_ratio(daily_stars: Sequence[DailyCount], stars_total: int) -> float:
    if not daily_stars or stars_total <= 0:
        return 0.0
    ordered = sorted(daily_stars, key=lambda entry: entry.date)
    recent_sum = sum(max(0, entry.count) for entry in ordered[-30:])
    return float(recent_sum) / float(stars_total)


def _evaluate_github_releases(
    snapshot: RepoSnapshot,
    has_registry_pkg: bool,
) -> tuple[float, list[str], dict[str, float | int | bool | None]]:
    total_assets = sum(max(0, rel.asset_downloads) for rel in snapshot.releases)
    ratio = float(total_assets) / float(max(1, snapshot.stars_total))
    score = 0.0
    evidence: list[str] = []

    if snapshot.stars_total >= _RELEASE_DISCONNECT_STARS_MIN and ratio < _RELEASE_DISCONNECT_RATIO:
        raw_disconnect = _clip((_RELEASE_DISCONNECT_RATIO - ratio) / _RELEASE_DISCONNECT_RATIO)
        surge_ratio = _recent_star_surge_ratio(snapshot.daily_stars, snapshot.stars_total)
        surge_factor = 1.0 if (not snapshot.daily_stars or surge_ratio >= 0.20) else 0.5
        registry_damp = 0.5 if has_registry_pkg else 1.0
        score = _clip(raw_disconnect * surge_factor * registry_damp)
        if score > 0.0:
            evidence.append("github_releases_disconnect")

    metrics: dict[str, float | int | bool | None] = {
        "releases_count": len(snapshot.releases),
        "releases_asset_downloads": total_assets,
        "releases_download_star_ratio": round(ratio, 4),
        "releases_score": round(score, 4),
    }
    return score, evidence, metrics


def evaluate_packages(
    snapshot: RepoSnapshot,
    ci_mirror_exempt: bool = False,
) -> SignalFamilyResult:
    """Evaluate cross-ecosystem registry cliffs, inversions, and release disconnects."""
    active_npm = [
        pkg for pkg in snapshot.packages
        if pkg.ecosystem == "npm" and pkg.status == "ok" and len(pkg.daily_downloads) >= _MIN_REGISTRY_DAYS
    ]
    active_pypi = [
        pkg for pkg in snapshot.packages
        if pkg.ecosystem == "pypi" and pkg.status == "ok" and len(pkg.daily_downloads) >= _MIN_REGISTRY_DAYS
    ]
    has_releases = len(snapshot.releases) >= 1

    if not active_npm and not active_pypi and not has_releases:
        return SignalFamilyResult(
            family="package",
            score=None,
            status="disabled",
            coverage=0.0,
            summary="No verified npm, PyPI (>=14d), or GitHub Releases telemetry available.",
        )

    scores: list[float] = []
    evidence_ids: list[str] = []
    metrics: dict[str, float | int | bool | None] = {"ci_mirror_exempt": ci_mirror_exempt}

    for pkg in active_npm:
        npm_score, npm_ev, npm_metrics = _evaluate_npm(pkg, snapshot, ci_mirror_exempt)
        scores.append(npm_score)
        evidence_ids.extend(npm_ev)
        metrics.update(npm_metrics)
        metrics.update(_compute_ci_diagnostics(snapshot, pkg))

    for pkg in active_pypi:
        pypi_score, pypi_ev, pypi_metrics = _evaluate_pypi(pkg, snapshot)
        scores.append(pypi_score)
        evidence_ids.extend(pypi_ev)
        metrics.update(pypi_metrics)
        if not active_npm:
            metrics.update(_compute_ci_diagnostics(snapshot, pkg))

    has_registry = bool(active_npm or active_pypi)
    if has_releases:
        rel_score, rel_ev, rel_metrics = _evaluate_github_releases(snapshot, has_registry)
        scores.append(rel_score)
        evidence_ids.extend(rel_ev)
        metrics.update(rel_metrics)

    coverage = 1.0 if has_registry else 0.6
    if ci_mirror_exempt:
        return SignalFamilyResult(
            family="package",
            score=0.0,
            status="exempted",
            coverage=coverage,
            metrics=metrics,
            evidence_ids=["ci_mirror_exempt"],
            summary="Package download variance exempted by quantitative CI/mirror gate.",
        )

    final_score = _clip(max(scores)) if scores else 0.0
    summary = (
        f"Package anomalies detected ({', '.join(evidence_ids[:3])})."
        if evidence_ids
        else "Package download cadence consistent with organic baseline."
    )
    return SignalFamilyResult(
        family="package",
        score=final_score,
        status="ok",
        coverage=coverage,
        metrics=metrics,
        evidence_ids=evidence_ids,
        summary=summary,
    )
