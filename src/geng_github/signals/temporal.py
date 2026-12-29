"""Temporal signal detector: MAD spikes, drip-feed plateaus, IAT regularity, and circadian skew."""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from geng_github.models import DailyCount, RepoSnapshot, SignalFamilyResult

_PLATEAU_WINDOWS = (7, 14, 28, 56)
_PLATEAU_MEAN_MIN = 10.0
_PLATEAU_MEAN_MAX = 150.0
_PLATEAU_FANO_MAX = 0.65
_PLATEAU_BAND_SHARE_MIN = 0.80
_MIN_DAILY_DAYS = 7
_MIN_TIMESTAMPS = 10


def _clip01(val: float) -> float:
    return max(0.0, min(1.0, val))


def parse_iso_utc(raw: str) -> datetime | None:
    """Parse an ISO-8601 UTC timestamp string; return None if malformed."""
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _normalize_daily_series(daily_stars: list[DailyCount]) -> list[tuple[str, int]]:
    totals: dict[str, int] = defaultdict(int)
    for entry in daily_stars:
        totals[entry.date] += max(0, int(entry.count))
    return sorted(totals.items(), key=lambda pair: pair[0])


def _find_plateau_flags(counts: list[int]) -> tuple[list[bool], dict[int, float], float]:
    n = len(counts)
    flagged = [False] * n
    best_fano_by_day: dict[int, float] = {}
    max_severity = 0.0

    for width in _PLATEAU_WINDOWS:
        if n < width:
            continue
        for start in range(n - width + 1):
            window = counts[start : start + width]
            mean_w = sum(window) / width
            if not (_PLATEAU_MEAN_MIN <= mean_w <= _PLATEAU_MEAN_MAX):
                continue
            fano_w = statistics.variance(window) / mean_w
            if fano_w >= _PLATEAU_FANO_MAX:
                continue
            low, high = 0.6 * mean_w, 1.4 * mean_w
            in_band = sum(1 for y in window if low <= y <= high)
            if in_band / width < _PLATEAU_BAND_SHARE_MIN:
                continue
            severity = _clip01((_PLATEAU_FANO_MAX - fano_w) / 0.45)
            max_severity = max(max_severity, severity)
            for idx in range(start, start + width):
                flagged[idx] = True
                prev = best_fano_by_day.get(idx)
                if prev is None or fano_w < prev:
                    best_fano_by_day[idx] = fano_w

    return flagged, best_fano_by_day, max_severity


def _group_flagged_indices(flagged_indices: list[int]) -> list[list[int]]:
    if not flagged_indices:
        return []
    groups: list[list[int]] = [[flagged_indices[0]]]
    for idx in flagged_indices[1:]:
        # Bridge gaps of <= 1 unflagged day between flagged days.
        if idx - groups[-1][-1] <= 2:
            groups[-1].append(idx)
        else:
            groups.append([idx])
    return groups


def _compute_wave_record(
    wave_idx: int,
    series: list[tuple[str, int]],
    span: tuple[int, int],
    baseline: float,
    spike_z: dict[int, float],
    plateau_fano: dict[int, float],
) -> dict[str, Any]:
    start, end = span
    excess = sum(max(0.0, series[i][1] - baseline) for i in range(start, end + 1))
    has_spike = any(i in spike_z for i in range(start, end + 1))
    has_plateau = any(i in plateau_fano for i in range(start, end + 1))

    if has_spike and has_plateau:
        kind = "mixed"
    elif has_spike:
        kind = "spike"
    else:
        kind = "drip_plateau"

    max_z = max((spike_z[i] for i in range(start, end + 1) if i in spike_z), default=0.0)
    min_fano = min(
        (plateau_fano[i] for i in range(start, end + 1) if i in plateau_fano),
        default=None,
    )
    spike_t = _clip01((max_z - 3.5) / 10.0) if has_spike else 0.0
    plateau_t = _clip01(1.0 - (min_fano / _PLATEAU_FANO_MAX)) if min_fano is not None else 0.0

    return {
        "wave_id": f"W{wave_idx}",
        "start_date": series[start][0],
        "end_date": series[end][0],
        "duration_days": end - start + 1,
        "kind": kind,
        "is_spike": has_spike,
        "is_plateau": has_plateau,
        "excess_stars": int(round(excess)),
        "temporal_intensity": round(max(spike_t, plateau_t), 4),
        "max_z": round(max_z, 4),
        "min_fano": None if min_fano is None else round(min_fano, 4),
        "baseline": round(baseline, 4),
    }


def _robust_baseline_stats(counts: list[int]) -> tuple[float, float]:
    """Compute median and 1.4826 * MAD on lower 60% for series >= 21 days to resist campaign inflation."""
    if len(counts) >= 21:
        sorted_counts = sorted(counts)
        cutoff = max(7, int(0.60 * len(sorted_counts)))
        sample = sorted_counts[:cutoff]
    else:
        sample = counts
    median_val = float(statistics.median(sample))
    mad_val = float(statistics.median([abs(c - median_val) for c in sample]))
    return median_val, 1.4826 * mad_val


def segment_star_waves(
    daily_stars: list[DailyCount],
    mad_multiplier: float = 3.5,
) -> list[dict[str, Any]]:
    """Segment daily star counts into anomalous spike or drip-feed plateau waves."""
    series = _normalize_daily_series(daily_stars)
    if len(series) < _MIN_DAILY_DAYS:
        return []

    counts = [count for _, count in series]
    median_val, sigma_rob = _robust_baseline_stats(counts)
    spike_threshold = median_val + mad_multiplier * sigma_rob + 5.0
    sigma_eff = max(sigma_rob, 1.0)

    spike_z: dict[int, float] = {}
    for idx, count in enumerate(counts):
        if count > spike_threshold:
            spike_z[idx] = (count - median_val) / sigma_eff

    plateau_flags, plateau_fano, _ = _find_plateau_flags(counts)
    flagged_indices = [
        idx for idx in range(len(counts)) if idx in spike_z or plateau_flags[idx]
    ]
    if not flagged_indices:
        return []

    flagged_set = set(flagged_indices)
    unflagged_counts = [counts[i] for i in range(len(counts)) if i not in flagged_set]
    baseline = float(statistics.median(unflagged_counts)) if unflagged_counts else 0.0

    groups = _group_flagged_indices(flagged_indices)
    return [
        _compute_wave_record(
            wave_idx=pos,
            series=series,
            span=(group[0], group[-1]),
            baseline=baseline,
            spike_z=spike_z,
            plateau_fano=plateau_fano,
        )
        for pos, group in enumerate(groups, start=1)
    ]


def _compute_iat_score(
    timestamps: list[datetime],
    from_archive_only: bool,
) -> tuple[float, float | None, float | None]:
    n_ts = len(timestamps)
    if n_ts < _MIN_TIMESTAMPS:
        return 0.0, None, None

    ordered = sorted(dt.timestamp() for dt in timestamps)
    intervals = [ordered[i] - ordered[i - 1] for i in range(1, n_ts) if ordered[i] > ordered[i - 1]]
    gamma = min(1.0, n_ts / 50.0)

    if not intervals:
        raw = 1.0
        cv_val: float | None = 0.0
        h_norm: float | None = 0.0
    else:
        mean_dt = statistics.mean(intervals)
        std_dt = statistics.stdev(intervals) if len(intervals) >= 2 else 0.0
        cv_val = std_dt / mean_dt if mean_dt > 0 else 0.0
        c_cv = _clip01((0.65 - cv_val) / 0.45)

        bins = max(5, min(12, int(math.sqrt(n_ts))))
        log_vals = [math.log(1.0 + dt) for dt in intervals]
        lo, hi = min(log_vals), max(log_vals)
        if hi <= lo:
            h_norm = 0.0
        else:
            counts = [0] * bins
            span = hi - lo
            for val in log_vals:
                idx = min(bins - 1, int((val - lo) / span * bins))
                counts[idx] += 1
            total = len(log_vals)
            entropy = -sum((c / total) * math.log(c / total) for c in counts if c > 0)
            h_norm = entropy / math.log(bins)
        c_h = _clip01((0.85 - h_norm) / 0.45)
        raw = 0.55 * c_cv + 0.45 * c_h

    score = gamma * raw
    if from_archive_only:
        score *= 0.50
    return score, cv_val, h_norm


def _compute_overnight_skew(
    commit_times: list[datetime],
    star_times: list[datetime],
) -> tuple[float, float | None, float | None]:
    if len(commit_times) < _MIN_TIMESTAMPS or len(star_times) < _MIN_TIMESTAMPS:
        return 0.0, None, None

    dev_angles = [2.0 * math.pi * (dt.hour + dt.minute / 60.0) / 24.0 for dt in commit_times]
    mean_angle = math.atan2(sum(math.sin(a) for a in dev_angles), sum(math.cos(a) for a in dev_angles))
    dev_peak_hour = (mean_angle * 24.0 / (2.0 * math.pi)) % 24.0
    dead_center = (dev_peak_hour + 12.0) % 24.0

    star_hours = [dt.hour + dt.minute / 60.0 for dt in star_times]
    in_dead = sum(
        1 for hour in star_hours if min(abs(hour - dead_center), 24.0 - abs(hour - dead_center)) <= 2.0
    )
    share_night = in_dead / len(star_hours)

    star_angles = [2.0 * math.pi * hour / 24.0 for hour in star_hours]
    resultant = math.hypot(sum(math.cos(a) for a in star_angles), sum(math.sin(a) for a in star_angles))
    d_tz = _clip01(1.0 - resultant / len(star_angles))

    score = _clip01((share_night - 0.30) / 0.40) * (1.0 - 0.75 * d_tz)
    return score, share_night, d_tz


def _collect_star_timestamps(snapshot: RepoSnapshot) -> list[datetime]:
    raw_values = snapshot.star_timestamps
    if not raw_values:
        raw_values = [a.starred_at for a in snapshot.actors if a.starred_at]
    parsed = [parse_iso_utc(raw) for raw in raw_values]
    return [dt for dt in parsed if dt is not None]


def evaluate_temporal(snapshot: RepoSnapshot, mad_multiplier: float = 3.5) -> SignalFamilyResult:
    """Evaluate temporal cadence, spike bursts, drip-feed plateaus, and circadian skew."""
    series = _normalize_daily_series(snapshot.daily_stars)
    star_times = _collect_star_timestamps(snapshot)

    has_daily = len(series) >= _MIN_DAILY_DAYS
    has_ts = len(star_times) >= _MIN_TIMESTAMPS
    if not has_daily and not has_ts:
        return SignalFamilyResult(
            family="temporal",
            score=None,
            status="insufficient_data",
            coverage=0.0,
            metrics={"daily_days": len(series), "timestamp_count": len(star_times)},
            summary="Insufficient daily history (<7 days) and timestamps (<10 events).",
        )

    waves = segment_star_waves(snapshot.daily_stars, mad_multiplier=mad_multiplier) if has_daily else []
    counts = [count for _, count in series]
    _, _, s_drip = _find_plateau_flags(counts) if has_daily else ([], {}, 0.0)

    spike_excess = sum(w["excess_stars"] for w in waves if w["is_spike"])
    s_spike = _clip01(spike_excess / max(1.0, 0.5 * max(1, snapshot.stars_total)))

    s_iat, cv_val, h_norm = _compute_iat_score(star_times, snapshot.timestamps_from_archive_only)

    commit_times = [dt for raw in (c.authored_at for c in snapshot.commits) if (dt := parse_iso_utc(raw)) is not None]
    s_night, share_night, d_tz = _compute_overnight_skew(commit_times, star_times)

    score = min(1.0, max(s_drip, s_iat, 0.70 * s_spike) + 0.25 * s_night)
    coverage = (0.5 if has_daily else 0.0) + (0.5 if has_ts else 0.0)
    evidence_ids = [w["wave_id"] for w in waves]

    return SignalFamilyResult(
        family="temporal",
        score=score,
        status="ok",
        coverage=coverage,
        metrics={
            "daily_days": len(series),
            "timestamp_count": len(star_times),
            "wave_count": len(waves),
            "s_spike": round(s_spike, 4),
            "s_drip": round(s_drip, 4),
            "s_iat": round(s_iat, 4),
            "s_night": round(s_night, 4),
            "iat_cv": None if cv_val is None else round(cv_val, 4),
            "iat_h_norm": None if h_norm is None else round(h_norm, 4),
            "share_night": None if share_night is None else round(share_night, 4),
            "star_dispersion": None if d_tz is None else round(d_tz, 4),
        },
        evidence_ids=evidence_ids,
        summary=(
            f"Detected {len(waves)} wave(s); spike={s_spike:.2f}, drip={s_drip:.2f}, "
            f"iat={s_iat:.2f}, night={s_night:.2f}."
        ),
    )
