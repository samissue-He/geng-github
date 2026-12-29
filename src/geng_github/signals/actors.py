"""Actor structure detector: fork-evasion, 14-day batching, popularity-weighted co-star clustering, ghost ratio."""

from __future__ import annotations

import math
from collections import deque

from geng_github.models import ActorProfile, RepoSnapshot, SignalFamilyResult
from geng_github.signals.temporal import parse_iso_utc

_MIN_ACTORS = 8
_MIN_COSTAR_ACTORS = 6
_MIN_CLUSTER_SIZE = 4
_BATCH_WINDOW_SECONDS = 14 * 86400
_YOUNG_REPO_DAYS = 45
_MEGA_STARRER_LIMIT = 500
_MEGA_ANCHOR_STARS = 10_000


def _clip01(val: float) -> float:
    return max(0.0, min(1.0, val))


def has_actor_profile_data(actor: ActorProfile) -> bool:
    """Return True when an ActorProfile contains fetched telemetry rather than an empty stub."""
    return (
        actor.is_deleted
        or actor.created_at is not None
        or actor.public_repos is not None
        or actor.original_repos is not None
        or actor.contributions_total is not None
        or bool(actor.starred_repos)
    )


def _fork_evasion_signal(
    actors: list[ActorProfile],
    suppress: bool,
) -> tuple[float, float | None, int]:
    eligible = [
        a for a in actors
        if not a.is_deleted
        and a.contributions_total is not None
        and a.public_repos is not None
        and a.original_repos is not None
    ]
    if not eligible:
        return 0.0, None, 0

    flagged = sum(
        1 for a in eligible
        if abs((a.contributions_total or 0) - ((a.public_repos or 0) + 1)) <= 1
        and (a.original_repos or 0) == 0
        and (a.public_repos or 0) >= 3
    )
    ratio = flagged / len(eligible)
    score = 0.0 if suppress else _clip01((ratio - 0.15) / 0.45)
    return score, ratio, flagged


def _is_young_repo(snapshot: RepoSnapshot) -> bool:
    created = parse_iso_utc(snapshot.created_at) if snapshot.created_at else None
    fetched = parse_iso_utc(snapshot.fetched_at)
    if created is None or fetched is None:
        return False
    return (fetched - created).total_seconds() < _YOUNG_REPO_DAYS * 86400


def _batch_creation_signal(
    actors: list[ActorProfile],
    young_repo: bool,
) -> tuple[float, float | None]:
    epochs = sorted(
        dt.timestamp()
        for a in actors
        if not a.is_deleted and a.created_at and (dt := parse_iso_utc(a.created_at)) is not None
    )
    if not epochs:
        return 0.0, None

    max_count = 0
    left = 0
    for right, ts in enumerate(epochs):
        while ts - epochs[left] > _BATCH_WINDOW_SECONDS:
            left += 1
        max_count = max(max_count, right - left + 1)

    concentration = max_count / len(epochs)
    baseline = 0.40 if young_repo else 0.25
    return _clip01((concentration - baseline) / 0.45), concentration


def _extract_dense_core(node_count: int, adjacency: list[list[int]]) -> tuple[int, float]:
    """Peel degree < 2 vertices iteratively and return (size, density) of largest 2-core component."""
    active = [True] * node_count
    degrees = [len(neighbors) for neighbors in adjacency]
    peel = deque(i for i, deg in enumerate(degrees) if deg < 2)
    while peel:
        curr = peel.popleft()
        if not active[curr]:
            continue
        active[curr] = False
        for nxt in adjacency[curr]:
            if active[nxt]:
                degrees[nxt] -= 1
                if degrees[nxt] < 2:
                    peel.append(nxt)
    return _largest_core_component(active, adjacency)


def _largest_core_component(active: list[bool], adjacency: list[list[int]]) -> tuple[int, float]:
    visited = [False] * len(active)
    best_size, best_density = 0, 0.0
    for start, is_active in enumerate(active):
        if not is_active or visited[start]:
            continue
        size, edge_sum = _bfs_core_component(start, active, visited, adjacency)
        density = edge_sum / (size * (size - 1)) if size >= 2 else 0.0
        if (size, density) > (best_size, best_density):
            best_size, best_density = size, density
    return best_size, best_density


def _bfs_core_component(
    start: int,
    active: list[bool],
    visited: list[bool],
    adjacency: list[list[int]],
) -> tuple[int, int]:
    visited[start] = True
    queue = deque([start])
    size, edge_sum = 0, 0
    while queue:
        curr = queue.popleft()
        size += 1
        for nxt in adjacency[curr]:
            if active[nxt]:
                edge_sum += 1
                if not visited[nxt]:
                    visited[nxt] = True
                    queue.append(nxt)
    return size, edge_sum


def _filter_costar_actors(
    actors: list[ActorProfile],
    target_repo: str,
) -> tuple[list[set[str]], dict[str, int]]:
    target_lower = target_repo.lower()
    topic_lookup: dict[str, set[str]] = {}
    star_lookup: dict[str, int] = {}
    for actor in actors:
        if actor.is_deleted:
            continue
        for repo_name, topics in actor.starred_topics.items():
            key = repo_name.lower()
            if key != target_lower:
                topic_lookup.setdefault(key, set()).update(t.lower() for t in topics)
        for repo_name, star_count in actor.starred_repo_stars.items():
            key = repo_name.lower()
            if key != target_lower and isinstance(star_count, int) and not isinstance(star_count, bool):
                star_lookup[key] = max(star_lookup.get(key, 0), star_count)

    repo_sets: list[set[str]] = []
    for actor in actors:
        if actor.is_deleted or not actor.starred_repos:
            continue
        if len(actor.starred_repos) > _MEGA_STARRER_LIMIT:
            continue
        cleaned = {
            r.lower() for r in actor.starred_repos
            if r.lower() != target_lower
        }
        cleaned = {
            r for r in cleaned
            if "mega-anchor" not in topic_lookup.get(r, set())
            and star_lookup.get(r, 0) < _MEGA_ANCHOR_STARS
        }
        if cleaned:
            repo_sets.append(cleaned)

    return repo_sets, star_lookup


def _repo_weight(stars: int) -> float:
    return 1.0 / (1.0 + max(0.0, math.log10(stars) - 2.0)) if stars > 0 else 1.0


def _build_costar_adjacency(
    repo_sets: list[set[str]],
    weights: dict[str, float],
) -> list[list[int]]:
    n_valid = len(repo_sets)
    adjacency: list[list[int]] = [[] for _ in range(n_valid)]
    for i in range(n_valid):
        set_i = repo_sets[i]
        for j in range(i + 1, n_valid):
            shared = set_i & repo_sets[j]
            if len(shared) < 2 or len({r.split("/", 1)[0].lower() for r in shared}) < 2:
                continue
            den = sum(weights[r] for r in (set_i | repo_sets[j]))
            wj = (sum(weights[r] for r in shared) / den) if den > 0.0 else 0.0
            if wj >= 0.20 or (len(shared) >= 4 and wj >= 0.10):
                adjacency[i].append(j)
                adjacency[j].append(i)
    return adjacency


def _costar_overlap_signal(
    actors: list[ActorProfile],
    target_repo: str,
) -> tuple[bool, float, float | None, int]:
    repo_sets, star_lookup = _filter_costar_actors(actors, target_repo)
    n_valid = len(repo_sets)
    if n_valid < _MIN_COSTAR_ACTORS:
        return False, 0.0, None, 0

    weights = {
        repo: _repo_weight(star_lookup.get(repo, 0))
        for repos in repo_sets
        for repo in repos
    }
    adjacency = _build_costar_adjacency(repo_sets, weights)
    comp_size, internal_density = _extract_dense_core(n_valid, adjacency)
    if comp_size < _MIN_CLUSTER_SIZE:
        return True, 0.0, 0.0, comp_size
    eff_size = comp_size * min(1.0, math.sqrt(internal_density / 0.50))
    cluster_ratio = eff_size / n_valid
    return True, _clip01((cluster_ratio - 0.20) / 0.50), cluster_ratio, comp_size


def _ghost_ratio_signal(actors: list[ActorProfile]) -> tuple[float, float]:
    ghost_count = sum(1 for a in actors if a.is_deleted)
    ratio = ghost_count / len(actors)
    return _clip01((ratio - 0.12) / 0.38), ratio


def _costar_weight(s_costar: float, cluster_size: int) -> float:
    """Ramp co-star weight from 0.40 to 0.55 only for dense, large lockstep 2-core clusters."""
    lockstep = _clip01((s_costar - 0.65) / 0.25) * _clip01((cluster_size - 6) / 4.0)
    return 0.40 + 0.15 * lockstep


def score_actor_subset(
    actors: list[ActorProfile],
    target_repo: str,
    *,
    young_repo: bool = False,
    suppress_fork_evasion: bool = False,
) -> tuple[float, dict[str, float | int | bool | None]]:
    """Compute actor anomaly score on an arbitrary non-empty subset (used for wave localization)."""
    s_fork, f_fork, fork_flagged = _fork_evasion_signal(actors, suppress_fork_evasion)
    s_batch, f_batch = _batch_creation_signal(actors, young_repo)
    costar_active, s_costar, f_cluster, cluster_size = _costar_overlap_signal(actors, target_repo)
    s_ghost, f_ghost = _ghost_ratio_signal(actors)

    if costar_active:
        base = (
            0.25 * s_fork
            + 0.35 * s_batch
            + _costar_weight(s_costar, cluster_size) * s_costar
            + 0.25 * s_ghost
        )
    else:
        base = 0.25 * s_fork + 0.55 * s_batch + 0.30 * s_ghost
    score = _clip01(base)
    metrics: dict[str, float | int | bool | None] = {
        "actors_sampled": len(actors),
        "s_fork": round(s_fork, 4),
        "fork_evasion_ratio": None if f_fork is None else round(f_fork, 4),
        "fork_evasion_count": fork_flagged,
        "s_batch": round(s_batch, 4),
        "batch_14d_ratio": None if f_batch is None else round(f_batch, 4),
        "costar_active": costar_active,
        "s_costar": round(s_costar, 4) if costar_active else None,
        "cluster_ratio": None if f_cluster is None else round(f_cluster, 4),
        "cluster_size": cluster_size,
        "s_ghost": round(s_ghost, 4),
        "ghost_ratio": round(f_ghost, 4),
    }
    return score, metrics


def evaluate_actors(
    snapshot: RepoSnapshot,
    suppress_fork_evasion: bool = False,
) -> SignalFamilyResult:
    """Evaluate account structure, batch creation, co-star clustering, and ghost ratio."""
    actors = [a for a in snapshot.actors if has_actor_profile_data(a)]
    if len(actors) < _MIN_ACTORS:
        return SignalFamilyResult(
            family="actor",
            score=None,
            status="insufficient_data",
            coverage=0.0,
            metrics={"actors_sampled": len(actors)},
            summary=f"Insufficient hydrated actors ({len(actors)} < {_MIN_ACTORS}).",
        )

    young = _is_young_repo(snapshot)
    overall_score, metrics = score_actor_subset(
        actors,
        snapshot.repo,
        young_repo=young,
        suppress_fork_evasion=suppress_fork_evasion,
    )
    # Check non-event historical actors separately so recent organic /events cannot hide past boosting.
    hist_actors = [a for a in actors if a.source in ("fork", "watcher")]
    hist_score: float | None = None
    score = overall_score
    metrics["historical_stratum_count"] = len(hist_actors)
    metrics["historical_stratum_score"] = None
    if len(hist_actors) >= _MIN_ACTORS:
        hist_score, _ = score_actor_subset(
            hist_actors,
            snapshot.repo,
            young_repo=young,
            suppress_fork_evasion=suppress_fork_evasion,
        )
        metrics["historical_stratum_score"] = round(hist_score, 4)
        score = max(overall_score, 0.90 * hist_score)

    coverage = min(1.0, len(actors) / 30.0)
    evidence_ids: list[str] = []
    if metrics["s_fork"] and float(metrics["s_fork"]) >= 0.45:
        evidence_ids.append("ACTOR-FORK")
    if metrics["s_batch"] and float(metrics["s_batch"]) >= 0.45:
        evidence_ids.append("ACTOR-BATCH")
    if metrics["s_costar"] and float(metrics["s_costar"]) >= 0.45:
        evidence_ids.append("ACTOR-COSTAR")
    if metrics["s_ghost"] and float(metrics["s_ghost"]) >= 0.45:
        evidence_ids.append("ACTOR-GHOST")
    if hist_score is not None and 0.90 * hist_score > overall_score and hist_score >= 0.45:
        evidence_ids.append("ACTOR-HIST")

    costar_text = f"{metrics['s_costar']:.2f}" if metrics["s_costar"] is not None else "n/a"
    hist_suffix = f", hist={hist_score:.2f}" if hist_score is not None else ""
    return SignalFamilyResult(
        family="actor",
        score=score,
        status="ok",
        coverage=coverage,
        metrics=metrics,
        evidence_ids=evidence_ids,
        summary=(
            f"n={len(actors)}; fork={metrics['s_fork']:.2f}, batch={metrics['s_batch']:.2f}, "
            f"costar={costar_text}, ghost={metrics['s_ghost']:.2f}{hist_suffix}."
        ),
    )
