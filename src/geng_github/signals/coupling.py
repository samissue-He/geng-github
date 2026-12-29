"""Engineering coupling detector: stars vs external issues, PRs, diverged forks, and watchers."""

from __future__ import annotations

import math

from geng_github.models import RepoSnapshot, SignalFamilyResult
from geng_github.signals.temporal import parse_iso_utc

_MIN_STARS = 80
_MIN_AGE_DAYS = 14


def _clip01(val: float) -> float:
    return max(0.0, min(1.0, val))


def _repo_age_days(snapshot: RepoSnapshot) -> float | None:
    if not snapshot.created_at:
        return None
    created = parse_iso_utc(snapshot.created_at)
    fetched = parse_iso_utc(snapshot.fetched_at)
    if created is None or fetched is None:
        return None
    return max(0.0, (fetched - created).total_seconds() / 86400.0)


def _deficit_score(stars: int, count: int, offset: float) -> tuple[float, float]:
    log_ratio = math.log((stars + 1.0) / (max(0, count) + 1.0))
    return log_ratio, _clip01((log_ratio - offset) / 2.2)


def evaluate_coupling(
    snapshot: RepoSnapshot,
    archetype_exempt: bool = False,
    stars_override: int | None = None,
) -> SignalFamilyResult:
    """Evaluate high-cost engineering engagement relative to star count."""
    if archetype_exempt:
        return SignalFamilyResult(
            family="coupling",
            score=None,
            status="exempted",
            coverage=0.0,
            summary="Exempted by archetype gate (mega-repo, curated list, or docs/tutorial).",
        )

    stars = snapshot.stars_total if stars_override is None else max(0, int(stars_override))
    age_days = _repo_age_days(snapshot)
    if stars < _MIN_STARS or (age_days is not None and age_days < _MIN_AGE_DAYS):
        return SignalFamilyResult(
            family="coupling",
            score=None,
            status="insufficient_data",
            coverage=0.0,
            metrics={"stars_evaluated": stars, "age_days": None if age_days is None else round(age_days, 1)},
            summary="Below coupling threshold (stars < 80 or repo age < 14 days).",
        )

    components: list[tuple[str, float, float]] = []
    metrics: dict[str, float | int | bool | None] = {
        "stars_evaluated": stars,
        "age_days": None if age_days is None else round(age_days, 1),
        "external_issue_authors": snapshot.external_issue_authors,
        "external_pr_authors": snapshot.external_pr_authors,
        "diverged_forks": snapshot.diverged_forks,
        "subscribers_count": snapshot.subscribers_count,
    }

    if snapshot.external_issue_authors is not None:
        r_issue, d_issue = _deficit_score(stars, snapshot.external_issue_authors, 4.2)
        components.append(("issue", 0.45, d_issue))
        metrics["r_issue"] = round(r_issue, 4)
        metrics["d_issue"] = round(d_issue, 4)

    if snapshot.external_pr_authors is not None:
        r_pr, d_pr = _deficit_score(stars, snapshot.external_pr_authors, 5.0)
        components.append(("pr", 0.30, d_pr))
        metrics["r_pr"] = round(r_pr, 4)
        metrics["d_pr"] = round(d_pr, 4)

    if snapshot.diverged_forks is not None:
        r_fork, d_fork = _deficit_score(stars, snapshot.diverged_forks, 4.8)
        components.append(("fork", 0.25, d_fork))
        metrics["r_fork"] = round(r_fork, 4)
        metrics["d_fork"] = round(d_fork, 4)

    if not components:
        return SignalFamilyResult(
            family="coupling",
            score=None,
            status="insufficient_data",
            coverage=0.0,
            metrics=metrics,
            summary="No external issue, PR, or diverged-fork counts observed.",
        )

    weight_sum = sum(weight for _, weight, _ in components)
    base_score = sum(weight * value for _, weight, value in components) / weight_sum
    watcher_penalty = 0.0
    if snapshot.subscribers_count is not None and stars >= 500 and snapshot.subscribers_count <= 2:
        watcher_penalty = 0.10
    watch_inflation_penalty = 0.0
    d_watch_inflation = 0.0
    if snapshot.subscribers_count is not None and snapshot.subscribers_count >= 10:
        watch_ratio = snapshot.subscribers_count / stars
        d_watch_inflation = _clip01((watch_ratio - 0.06) / 0.10)
        watch_inflation_penalty = 0.35 * d_watch_inflation
        metrics["watch_ratio"] = round(watch_ratio, 4)
        metrics["d_watch_inflation"] = round(d_watch_inflation, 4)
        metrics["watch_inflation_penalty"] = round(watch_inflation_penalty, 4)
    score = min(1.0, base_score + watcher_penalty + watch_inflation_penalty)
    metrics["watcher_penalty"] = watcher_penalty

    evidence_ids = [f"COUPLE-{name.upper()}" for name, _, value in components if value >= 0.45]
    if d_watch_inflation >= 0.45:
        evidence_ids.append("COUPLE-WATCH-INFLATION")
    return SignalFamilyResult(
        family="coupling",
        score=score,
        status="ok",
        coverage=round(weight_sum, 4),
        metrics=metrics,
        evidence_ids=evidence_ids,
        summary=f"Engagement deficit={score:.2f} over {len(components)} observed indicator(s).",
    )
