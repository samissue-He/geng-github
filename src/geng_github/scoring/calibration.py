"""Wave isolation, 90% Wilson CI, conjunction calibration, and HR audit question builder."""

from __future__ import annotations

import math
from typing import Any

from geng_github import SCHEMA_VERSION
from geng_github.models import (
    ActivityAssessment,
    ActivityVerdict,
    AuditReport,
    ExemptionResult,
    OrganicEstimate,
    RepoSnapshot,
    SignalFamilyResult,
    WaveSummary,
)
from geng_github.scoring.exemptions import evaluate_exemptions
from geng_github.signals.actors import evaluate_actors, has_actor_profile_data, score_actor_subset
from geng_github.signals.coupling import evaluate_coupling
from geng_github.signals.packages import evaluate_packages
from geng_github.signals.safety import scan_static_files
from geng_github.signals.temporal import evaluate_temporal, parse_iso_utc, segment_star_waves

_Z_90 = 1.6448536
_WAVE_QUARANTINE_THRESHOLD = 0.75
_WAVE_LOCAL_ACTOR_THRESHOLD = 0.50
_MIN_LOCAL_WAVE_ACTORS = 5
_BASE_WEIGHTS = {
    "temporal": 0.30,
    "actor": 0.30,
    "coupling": 0.20,
    "package": 0.20,
}
_GRADE_MAP: dict[ActivityVerdict, tuple[str, str]] = {
    "Organic": ("A", "Natural Organic"),
    "ExternalBurstPossible": ("B", "External Burst Possible"),
    "MixedSignals": ("C", "Mixed Signals"),
    "ElevatedAnomaly": ("D", "Elevated Anomaly"),
    "HighAnomaly": ("E", "High Anomaly"),
    "Unclassified": ("U", "Unclassified (Insufficient Data)"),
}
_FAMILY_LABELS = {
    "temporal": "timing patterns",
    "actor": "account profiles",
    "package": "package downloads",
    "coupling": "engineering engagement",
}
_EXECUTIVE_SUMMARIES: dict[ActivityVerdict, str] = {
    "Organic": "Observed activity and engagement align with natural organic adoption.",
    "ExternalBurstPossible": (
        "A short, concentrated burst occurred atop an active organic baseline; "
        "external traffic cannot be attributed to repository maintainers."
    ),
    "MixedSignals": (
        "Some activity indicators appear unusual, but fewer than two independent "
        "signal families corroborate a broad anomaly."
    ),
    "ElevatedAnomaly": (
        "Two or more independent signal families show elevated anomalies warranting closer review."
    ),
    "HighAnomaly": (
        "Multiple independent signal families show strong anomalies across traffic and supporting indicators."
    ),
    "Unclassified": (
        "Available public data is insufficient for a calibrated authenticity grade."
    ),
}


def _clip01(val: float) -> float:
    return max(0.0, min(1.0, val))


def _compute_coverage_ratio(snapshot: RepoSnapshot) -> float:
    channel_states = {ch.channel: ch.status for ch in snapshot.channels}
    coverage = 0.0

    if channel_states.get("repo_meta", "ok") == "ok":
        coverage += 0.20
    if len(snapshot.daily_stars) >= 7 or channel_states.get("stars_history") == "ok":
        coverage += 0.25
    if (
        snapshot.actors
        or snapshot.star_timestamps
        or channel_states.get("events") == "ok"
        or channel_states.get("owner_stargazers") == "ok"
    ):
        coverage += 0.25
    if (
        snapshot.external_issue_authors is not None
        or snapshot.external_pr_authors is not None
        or snapshot.diverged_forks is not None
        or channel_states.get("issues_prs_forks") == "ok"
        or channel_states.get("forks") == "ok"
    ):
        coverage += 0.20
    if snapshot.commits or channel_states.get("commits") == "ok":
        coverage += 0.10

    return round(_clip01(coverage), 4)


def _hydrated_actor_count(snapshot: RepoSnapshot) -> int:
    return sum(1 for actor in snapshot.actors if has_actor_profile_data(actor))


def _sample_shrinkage(snapshot: RepoSnapshot) -> float:
    n_actors = _hydrated_actor_count(snapshot)
    if snapshot.mode == "owner-selfcheck" and n_actors >= 30:
        return 1.0
    return n_actors / (n_actors + 6.0)


def _is_young_repo(snapshot: RepoSnapshot) -> bool:
    created = parse_iso_utc(snapshot.created_at) if snapshot.created_at else None
    fetched = parse_iso_utc(snapshot.fetched_at)
    if created is None or fetched is None:
        return False
    return (fetched - created).total_seconds() < 45 * 86400


def _wave_actors_in_span(snapshot: RepoSnapshot, start_date: str, end_date: str) -> list[Any]:
    matched = []
    for actor in snapshot.actors:
        if not actor.starred_at or not has_actor_profile_data(actor):
            continue
        day = actor.starred_at[:10]
        if start_date <= day <= end_date:
            matched.append(actor)
    return matched


def _score_waves(
    snapshot: RepoSnapshot,
    raw_waves: list[dict[str, Any]],
    exemptions: ExemptionResult,
    s_actor_eff: float,
    s_coupling_eff: float,
) -> tuple[list[WaveSummary], list[int]]:
    young = _is_young_repo(snapshot)
    summaries: list[WaveSummary] = []
    actor_counts: list[int] = []

    for wave in raw_waves:
        t_k = float(wave.get("temporal_intensity", 0.0))
        local_actors = _wave_actors_in_span(snapshot, wave["start_date"], wave["end_date"])
        n_k = len(local_actors)
        actor_counts.append(n_k)

        c_k: float | None = None
        if n_k >= _MIN_LOCAL_WAVE_ACTORS:
            c_k, _ = score_actor_subset(
                local_actors,
                snapshot.repo,
                young_repo=young,
                suppress_fork_evasion=exemptions.suppress_fork_evasion,
            )

        if c_k is not None and c_k >= _WAVE_LOCAL_ACTOR_THRESHOLD:
            p_anom = 0.45 * t_k + 0.55 * c_k
        elif c_k is not None:
            p_anom = min(0.60, 0.60 * t_k)
        elif s_actor_eff >= 0.45:
            # Historical waves outside the 30-day event window rely on actor-stratum evidence.
            p_anom = 0.45 * t_k + 0.55 * s_actor_eff
        else:
            p_anom = 0.60 * t_k + 0.25 * s_actor_eff + 0.15 * s_coupling_eff
        p_anom = round(_clip01(p_anom), 4)

        wid = str(wave["wave_id"])
        e_k = float(exemptions.wave_exemptions.get(wid, 0.0))
        excess = max(0, int(wave.get("excess_stars", 0)))
        quarantined = p_anom >= _WAVE_QUARANTINE_THRESHOLD
        ext_burst = (
            e_k < 0.50
            and excess >= max(50, int(0.25 * snapshot.stars_total))
            and c_k is not None
            and c_k < _WAVE_LOCAL_ACTOR_THRESHOLD
        )
        summaries.append(
            WaveSummary(
                wave_id=wid,
                start_date=str(wave["start_date"]),
                end_date=str(wave["end_date"]),
                kind=wave["kind"],
                excess_stars=excess,
                p_anom=p_anom,
                exemption_factor=round(e_k, 4),
                quarantined=quarantined,
                external_burst_possible=ext_burst,
            )
        )

    return summaries, actor_counts


def _wilson_bounds(p_hat: float, n_eff: int) -> tuple[float, float]:
    z_sq = _Z_90 * _Z_90
    denom = 1.0 + z_sq / n_eff
    center = (p_hat + z_sq / (2.0 * n_eff)) / denom
    margin = (_Z_90 * math.sqrt((p_hat * (1.0 - p_hat)) / n_eff + z_sq / (4.0 * n_eff * n_eff))) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def _estimate_organic_stars(
    snapshot: RepoSnapshot,
    waves: list[WaveSummary],
    wave_actor_counts: list[int],
    coverage_ratio: float,
) -> OrganicEstimate:
    total = max(0, int(snapshot.stars_total))
    if total < 30 or coverage_ratio < 0.60:
        return OrganicEstimate(
            stars_total=total,
            point_estimate=None,
            ci_90_low=0,
            ci_90_high=total,
            quarantined_stars=0,
            waves=waves,
            note="Identification bound only (stars < 30 or coverage < 0.60).",
        )

    a_est = sum(w.excess_stars * (1.0 - w.exemption_factor) for w in waves if w.quarantined)
    quarantined_stars = int(round(min(total, a_est)))
    s_organic = int(round(max(0.0, total - a_est)))
    delta_unc = sum(
        (1.0 - w.p_anom) * w.excess_stars * (1.0 - w.exemption_factor)
        for w in waves if w.quarantined
    )

    n_base = min(total, max(_hydrated_actor_count(snapshot), len(snapshot.daily_stars) // 2))
    wave_term = sum(n_k * min(1.0, n_k / 30.0) for n_k in wave_actor_counts)
    n_eff = min(total, max(8, int(round(wave_term + n_base))))

    p_hat = s_organic / max(1, total)
    p_low, p_high = _wilson_bounds(p_hat, n_eff)
    ci_low = max(0, int(math.floor(total * p_low)))
    ci_high = min(total, int(math.ceil(total * p_high + delta_unc)))
    if ci_low > s_organic:
        ci_low = s_organic
    if ci_high < s_organic:
        ci_high = s_organic

    return OrganicEstimate(
        stars_total=total,
        point_estimate=s_organic,
        ci_90_low=ci_low,
        ci_90_high=ci_high,
        quarantined_stars=quarantined_stars,
        waves=waves,
        note="Quarantined waves subtract full excess; uncertainty absorbed into 90% CI upper bound.",
    )


def _concentrated_burst_on_organic_baseline(
    snapshot: RepoSnapshot,
    raw_waves: list[dict[str, Any]],
    waves: list[WaveSummary],
    organic: OrganicEstimate,
    c_anom: float,
    *,
    s_actor_eff: float = 0.0,
    s_coupling_eff: float = 0.0,
) -> bool:
    if not waves or organic.point_estimate is None or organic.point_estimate < 50:
        return False
    total_excess = sum(w.excess_stars for w in waves)
    if total_excess <= 0:
        return False

    raw_by_id = {str(w["wave_id"]): w for w in raw_waves}
    short_unexempted = [
        w for w in waves
        if w.exemption_factor < 0.50 and int(raw_by_id[w.wave_id]["duration_days"]) <= 7
    ]
    if not (1 <= len(short_unexempted) <= 2):
        return False
    has_corroboration = (
        any(w.quarantined for w in short_unexempted)
        or (s_actor_eff >= 0.35 and c_anom >= 0.30)
        or (s_coupling_eff >= 0.50 and c_anom >= 0.30)
    )
    if not has_corroboration:
        return False
    concentrated_share = sum(w.excess_stars for w in short_unexempted) / total_excess
    if concentrated_share < 0.80:
        return False

    commit_authors = len({c.author_id for c in snapshot.commits if c.author_id})
    ext_discourse = (snapshot.external_issue_authors or 0) + (snapshot.external_pr_authors or 0)
    if not (commit_authors >= 2 or ext_discourse >= 5):
        return False

    if organic.point_estimate < 150:
        return True
    baseline_coupling = evaluate_coupling(
        snapshot,
        archetype_exempt=False,
        stars_override=organic.point_estimate,
    )
    return baseline_coupling.score is not None and baseline_coupling.score < 0.45


def _select_verdict(
    snapshot: RepoSnapshot,
    raw_waves: list[dict[str, Any]],
    waves: list[WaveSummary],
    organic: OrganicEstimate,
    c_anom: float,
    k_high: int,
    abstain_reasons: list[str],
    *,
    s_actor_eff: float = 0.0,
    s_coupling_eff: float = 0.0,
) -> tuple[ActivityVerdict, float]:
    if abstain_reasons:
        return "Unclassified", 0.0

    # ExternalBurstPossible MUST be evaluated before ElevatedAnomaly/HighAnomaly.
    if _concentrated_burst_on_organic_baseline(
        snapshot,
        raw_waves,
        waves,
        organic,
        c_anom,
        s_actor_eff=s_actor_eff,
        s_coupling_eff=s_coupling_eff,
    ):
        return "ExternalBurstPossible", round(c_anom, 4)
    if any(w.external_burst_possible for w in waves) and k_high < 2 and c_anom >= 0.30:
        return "ExternalBurstPossible", round(c_anom, 4)

    if c_anom < 0.30:
        return "Organic", round(c_anom, 4)
    if c_anom < 0.50:
        return "MixedSignals", round(c_anom, 4)
    if c_anom < 0.75:
        return "ElevatedAnomaly", round(c_anom, 4)
    return "HighAnomaly", round(c_anom, 4)


def _trim_snippet(text: str, limit: int = 72) -> str:
    compact = " ".join(text.split())
    return compact if len(compact) <= limit else compact[: limit - 3] + "..."


_MERGE_COMMIT_PREFIXES = (
    "merge pull request",
    "merge branch",
    "merge remote-tracking",
)
_HR_QUESTION_TEMPLATES = (
    (
        "In commit {sha} ({target}: \"{summary}\"), what core tradeoff drove the "
        "chosen design, and what alternative was rejected?"
    ),
    (
        "For commit {sha} ({target}: \"{summary}\"), which failure mode or edge case "
        "is riskiest here, and how would a test catch it?"
    ),
    (
        "Regarding commit {sha} ({target}: \"{summary}\"), how were backward compatibility "
        "and runtime performance evaluated before landing it?"
    ),
)


def generate_hr_verification_questions(
    snapshot: RepoSnapshot,
    max_questions: int = 5,
) -> list[str]:
    """Build 3-5 commit-anchored repository verification questions without personal ranking."""
    cap = max(3, min(5, int(max_questions)))
    non_merge = [
        commit
        for commit in snapshot.commits
        if not commit.message.strip().lower().startswith(_MERGE_COMMIT_PREFIXES)
    ]
    pool = non_merge if non_merge else list(snapshot.commits)
    # Deduplicate identical commit subjects and prefer substantive changes over repetitive chore/bot commits.
    substantive: list[Any] = []
    housekeeping: list[Any] = []
    seen_subjects: set[str] = set()
    for commit in pool:
        first_line = (commit.message.splitlines()[0] if commit.message else "").strip()
        norm = " ".join(first_line.lower().split())
        if norm and norm in seen_subjects:
            continue
        if norm:
            seen_subjects.add(norm)
        if norm.startswith(("chore:", "chore(", "ci:", "docs:")):
            housekeeping.append(commit)
        else:
            substantive.append(commit)
    candidate_commits = substantive + housekeeping
    questions: list[str] = []

    for idx, commit in enumerate(candidate_commits):
        if len(questions) >= cap:
            break
        short_sha = commit.sha[:7] if commit.sha else "HEAD"
        target_file = commit.files[0] if commit.files else "the affected module"
        summary = _trim_snippet(commit.message or "this change", limit=64)
        template = _HR_QUESTION_TEMPLATES[idx % len(_HR_QUESTION_TEMPLATES)]
        questions.append(template.format(sha=short_sha, target=target_file, summary=summary))

    fallback_prompts = [
        "Walk through the primary module boundary in the repository and identify one invariant enforced by tests.",
        "Which dependency or runtime constraint in the manifest creates the highest operational maintenance risk?",
        "Describe how an external issue or pull request would be validated before merging into the default branch.",
        "Point to one recent release tag or tagless milestone and explain how regressions are detected post-change.",
    ]
    for prompt in fallback_prompts:
        if len(questions) >= cap:
            break
        questions.append(prompt)

    return questions[:cap]


def _ramp_down(val: float, lo: float, hi: float) -> float:
    return _clip01((hi - val) / (hi - lo))


def _organic_launch_damping(
    families: dict[str, SignalFamilyResult],
    active_scores: dict[str, float],
    k_high: int,
    high_families: list[str],
) -> float:
    if k_high != 1 or high_families != ["temporal"]:
        return 0.0
    if "actor" not in active_scores or "coupling" not in active_scores:
        return 0.0
    metrics = families["temporal"].metrics
    s_drip = metrics.get("s_drip")
    s_iat = metrics.get("s_iat")
    star_disp = metrics.get("star_dispersion")
    if s_drip is None or s_iat is None or star_disp is None:
        return 0.0
    eta_micro = (
        _ramp_down(float(s_drip), 0.05, 0.20)
        * _ramp_down(float(s_iat), 0.12, 0.30)
        * (1.0 - _ramp_down(float(star_disp), 0.20, 0.40))
    )
    g_actor = _ramp_down(active_scores["actor"], 0.12, 0.32)
    g_coupling = _ramp_down(active_scores["coupling"], 0.20, 0.45)
    g_pkg = _ramp_down(active_scores["package"], 0.15, 0.35) if "package" in active_scores else 1.0
    return eta_micro * g_actor * g_coupling * g_pkg


def _compute_fusion(
    families: dict[str, SignalFamilyResult],
    w_n: float,
    global_viral_exemption: float,
) -> tuple[float, int]:
    active_scores: dict[str, float] = {}
    for name, res in families.items():
        if res.score is None:
            continue
        active_scores[name] = (w_n * res.score) if name == "actor" else res.score

    if not active_scores:
        return 0.0, 0

    k_high = sum(1 for val in active_scores.values() if val >= 0.45)
    high_families = [name for name, val in active_scores.items() if val >= 0.45]
    psi_launch = _organic_launch_damping(families, active_scores, k_high, high_families)
    effective_scores = dict(active_scores)
    if psi_launch > 0.0:
        metrics = families["temporal"].metrics
        t_micro = max(
            float(metrics.get("s_drip") or 0.0),
            float(metrics.get("s_iat") or 0.0),
            float(metrics.get("s_night") or 0.0),
        )
        t_raw = active_scores["temporal"]
        effective_scores["temporal"] = t_micro + max(0.0, t_raw - t_micro) * (1.0 - 0.55 * psi_launch)

    weight_sum = sum(_BASE_WEIGHTS[name] for name in effective_scores)
    weighted = sum(_BASE_WEIGHTS[name] * val for name, val in effective_scores.items()) / weight_sum
    c_raw = weighted * (1.0 - 0.85 * global_viral_exemption)
    c_anom = min(c_raw, 0.49) if k_high < 2 else c_raw
    return _clip01(c_anom), k_high


def _humanize_abstain_reason(reason: str) -> str:
    if reason.startswith("stars_total <"):
        return "fewer than 30 total stars"
    if reason.startswith("sampled actors <"):
        return "fewer than 8 sampled actor accounts"
    if reason.startswith("coverage_ratio"):
        return "channel coverage below 60%"
    if reason.startswith("active signal families"):
        return "fewer than two active signal families"
    return reason


def _grade_threshold_sentence(
    verdict: ActivityVerdict,
    confidence: float,
    k_high: int,
    abstain_reasons: list[str],
) -> str:
    grade, label = _GRADE_MAP[verdict]
    if verdict == "Unclassified":
        human_reasons = ", ".join(_humanize_abstain_reason(r) for r in abstain_reasons)
        return f"Assigned Grade {grade} ({label}) because minimum gates were unmet: {human_reasons}."
    if verdict == "Organic":
        return (
            f"Assigned Grade {grade} ({label}) because anomaly confidence is {confidence:.2f}, "
            "below the 0.30 organic threshold."
        )
    if verdict == "ExternalBurstPossible":
        return (
            f"Assigned Grade {grade} ({label}) because a short concentrated burst stood above "
            f"an active organic baseline (overall confidence {confidence:.2f})."
        )
    if verdict == "MixedSignals":
        return (
            f"Assigned Grade {grade} ({label}) because anomaly confidence is {confidence:.2f} "
            "(0.30–0.49 band, or fewer than two families crossed the 0.45 gate)."
        )
    if verdict == "ElevatedAnomaly":
        return (
            f"Assigned Grade {grade} ({label}) because anomaly confidence is {confidence:.2f} "
            f"(0.50–0.74 band) with {k_high} independent families at or above 0.45."
        )
    return (
        f"Assigned Grade {grade} ({label}) because anomaly confidence is {confidence:.2f} "
        f"(0.75 or higher) with {k_high} independent families at or above 0.45."
    )


def _family_gate_sentence(families: dict[str, SignalFamilyResult]) -> str | None:
    above = [
        f"{_FAMILY_LABELS[name]} ({res.score:.2f})"
        for name, res in families.items()
        if res.score is not None and res.score >= 0.45
    ]
    below = [
        f"{_FAMILY_LABELS[name]} ({res.score:.2f})"
        for name, res in families.items()
        if res.score is not None and res.score < 0.45
    ]
    if above:
        below_text = f"; below gate: {', '.join(below)}" if below else ""
        return f"Families at or above the 0.45 gate: {', '.join(above)}{below_text}."
    if below:
        return f"No active family reached the 0.45 gate; observed: {', '.join(below)}."
    return None


def _organic_waves_sentence(organic: OrganicEstimate) -> str:
    if organic.point_estimate is None:
        return (
            f"Net organic stars are bounded at 0–{organic.stars_total:,} because star count or "
            "channel coverage is below point-estimate thresholds."
        )
    quarantined = [w for w in organic.waves if w.quarantined]
    exempted = [w for w in organic.waves if w.exemption_factor >= 0.50 and not w.quarantined]
    if quarantined:
        return (
            f"Quarantined {len(quarantined)} wave(s) totaling {organic.quarantined_stars:,} excess stars, "
            f"retaining {organic.point_estimate:,} estimated net organic stars "
            f"(90% CI: {organic.ci_90_low:,}–{organic.ci_90_high:,})."
        )
    if exempted:
        return (
            f"Exempted {len(exempted)} wave(s) overlapping a release or external catalyst, "
            f"retaining {organic.point_estimate:,} estimated net organic stars "
            f"(90% CI: {organic.ci_90_low:,}–{organic.ci_90_high:,})."
        )
    return (
        f"No waves met the 0.75 quarantine threshold, retaining {organic.point_estimate:,} "
        f"estimated net organic stars (90% CI: {organic.ci_90_low:,}–{organic.ci_90_high:,})."
    )


def _build_verdict_narrative(
    verdict: ActivityVerdict,
    confidence: float,
    k_high: int,
    *,
    coverage_ratio: float,
    actor_count: int,
    families: dict[str, SignalFamilyResult],
    organic: OrganicEstimate,
    abstain_reasons: list[str],
) -> tuple[str, list[str]]:
    rationale = [_grade_threshold_sentence(verdict, confidence, k_high, abstain_reasons)]
    family_line = _family_gate_sentence(families)
    if family_line is not None:
        rationale.append(family_line)
    rationale.append(_organic_waves_sentence(organic))
    pct = int(round(coverage_ratio * 100))
    rationale.append(
        f"Channel coverage is {pct}% across {actor_count} sampled actor account(s); "
        "signals reflect observable patterns only and do not attribute intent."
    )
    summary = _EXECUTIVE_SUMMARIES[verdict]
    if verdict == "MixedSignals" and k_high >= 2:
        summary = (
            "Localized anomalies appear across two or more signal families, "
            "partially offset by clean baseline or package activity."
        )
    return summary, rationale


def run_audit_pipeline(snapshot: RepoSnapshot) -> AuditReport:
    """Execute full offline audit pipeline over a RepoSnapshot and return AuditReport."""
    initial_mad = 6.0 if snapshot.stars_total >= 25_000 else 3.5
    raw_waves = segment_star_waves(snapshot.daily_stars, mad_multiplier=initial_mad)
    pre_exemptions = evaluate_exemptions(snapshot, raw_waves)
    if pre_exemptions.mad_multiplier != initial_mad:
        raw_waves = segment_star_waves(snapshot.daily_stars, mad_multiplier=pre_exemptions.mad_multiplier)

    actor_result = evaluate_actors(snapshot, suppress_fork_evasion=pre_exemptions.suppress_fork_evasion)
    exemptions = evaluate_exemptions(snapshot, raw_waves, actor_score=actor_result.score)

    families: dict[str, SignalFamilyResult] = {
        "temporal": evaluate_temporal(snapshot, mad_multiplier=exemptions.mad_multiplier),
        "actor": actor_result,
        "package": evaluate_packages(snapshot, ci_mirror_exempt=exemptions.ci_mirror_exempt),
        "coupling": evaluate_coupling(snapshot, archetype_exempt=exemptions.archetype_exempt),
    }

    coverage_ratio = _compute_coverage_ratio(snapshot)
    w_n = _sample_shrinkage(snapshot)
    s_actor_eff = (w_n * families["actor"].score) if families["actor"].score is not None else 0.0
    s_coupling_eff = families["coupling"].score if families["coupling"].score is not None else 0.0

    wave_summaries, wave_actor_counts = _score_waves(
        snapshot,
        raw_waves,
        exemptions,
        s_actor_eff,
        s_coupling_eff,
    )
    organic = _estimate_organic_stars(snapshot, wave_summaries, wave_actor_counts, coverage_ratio)

    active_count = sum(1 for fam in families.values() if fam.score is not None)
    abstain_reasons: list[str] = []
    if snapshot.stars_total < 30:
        abstain_reasons.append("stars_total < 30")
    if len(snapshot.actors) < 8 and snapshot.mode != "owner-selfcheck":
        abstain_reasons.append("sampled actors < 8 outside owner-selfcheck mode")
    if coverage_ratio < 0.60:
        abstain_reasons.append(f"coverage_ratio {coverage_ratio:.2f} < 0.60")
    if active_count < 2:
        abstain_reasons.append(f"active signal families {active_count} < 2")

    c_anom, k_high = _compute_fusion(families, w_n, exemptions.global_viral_exemption)
    verdict, final_confidence = _select_verdict(
        snapshot,
        raw_waves,
        wave_summaries,
        organic,
        c_anom,
        k_high,
        abstain_reasons,
        s_actor_eff=s_actor_eff,
        s_coupling_eff=s_coupling_eff,
    )
    grade, grade_label = _GRADE_MAP[verdict]
    executive_summary, verdict_rationale = _build_verdict_narrative(
        verdict,
        final_confidence,
        k_high,
        coverage_ratio=coverage_ratio,
        actor_count=_hydrated_actor_count(snapshot),
        families=families,
        organic=organic,
        abstain_reasons=abstain_reasons,
    )

    activity = ActivityAssessment(
        verdict=verdict,
        anomaly_confidence=final_confidence,
        corroborating_families=k_high,
        coverage_ratio=coverage_ratio,
        abstain_reasons=abstain_reasons,
        organic_estimate=organic,
        families=families,
        exemptions=exemptions,
        grade=grade,
        grade_label=grade_label,
        executive_summary=executive_summary,
        verdict_rationale=verdict_rationale,
    )
    safety = scan_static_files(snapshot.static_files, truncated=snapshot.static_truncated)
    hr_questions = (
        generate_hr_verification_questions(snapshot)
        if snapshot.mode in ("unified", "hr-audit")
        else []
    )

    return AuditReport(
        schema_version=SCHEMA_VERSION,
        repo=snapshot.repo,
        mode=snapshot.mode,
        generated_at=snapshot.fetched_at,
        activity_assessment=activity,
        installation_risk=safety,
        hr_verification_questions=hr_questions,
        channel_status=list(snapshot.channels),
        api_calls_used=snapshot.api_calls_used,
        api_calls_budget=snapshot.api_calls_budget,
    )
