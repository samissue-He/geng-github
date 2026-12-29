"""Compact UTF-8 byte-bounded JSON serializer for LLM agent consumption."""

from __future__ import annotations

import json
from typing import Any

from geng_github.models import (
    AuditReport,
    ChannelStatus,
    OrganicEstimate,
    SafetyFinding,
    SignalFamilyResult,
    WaveSummary,
)

_FAMILY_ORDER = ("temporal", "actor", "package", "coupling")
_MAX_FINDINGS = 5
_MIN_SNIPPET_CHARS = 48
_MIN_QUESTION_CHARS = 90
_SHORT_QUESTION_CHARS = 140
_SHORT_NOTE_CHARS = 60
_SHORT_REASON_CHARS = 80
_SHORT_SUMMARY_CHARS = 120
_SHORT_RATIONALE_CHARS = 140


def _encode_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _byte_len(text: str) -> int:
    return len(text.encode("utf-8"))


def _clip_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1].rstrip() + "…"


def _serialize_wave(wave: WaveSummary) -> dict[str, Any]:
    return {
        "wave_id": wave.wave_id,
        "start_date": wave.start_date,
        "end_date": wave.end_date,
        "kind": wave.kind,
        "excess_stars": wave.excess_stars,
        "p_anom": round(wave.p_anom, 4),
        "exemption_factor": round(wave.exemption_factor, 4),
        "quarantined": wave.quarantined,
        "external_burst_possible": wave.external_burst_possible,
    }


def _serialize_organic(estimate: OrganicEstimate | None) -> dict[str, Any] | None:
    if estimate is None:
        return None
    return {
        "stars_total": estimate.stars_total,
        "point_estimate": estimate.point_estimate,
        "ci_90": [estimate.ci_90_low, estimate.ci_90_high],
        "quarantined_stars": estimate.quarantined_stars,
        "waves": [_serialize_wave(wave) for wave in estimate.waves],
    }


def _serialize_family(family: SignalFamilyResult) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "score": round(family.score, 4) if family.score is not None else None,
        "status": family.status,
        "coverage": round(family.coverage, 4),
    }
    if family.metrics:
        payload["metrics"] = dict(family.metrics)
    return payload


def _select_top_findings(findings: list[SafetyFinding]) -> list[dict[str, Any]]:
    ordered = sorted(
        findings,
        key=lambda finding: (not finding.critical, -finding.points, finding.rule_id, finding.file, finding.line),
    )
    return [
        {
            "rule_id": finding.rule_id,
            "category": finding.category,
            "points": finding.points,
            "critical": finding.critical,
            "file": finding.file,
            "line": finding.line,
            "snippet_redacted": finding.snippet_redacted,
        }
        for finding in ordered[:_MAX_FINDINGS]
    ]


def _serialize_channels(channels: list[ChannelStatus]) -> dict[str, Any]:
    ok_count = sum(1 for entry in channels if entry.status == "ok")
    degraded = [
        {
            "channel": entry.channel,
            "status": entry.status,
            "items": entry.items,
            "note": entry.note,
        }
        for entry in channels
        if entry.status != "ok"
    ]
    return {"total": len(channels), "ok": ok_count, "degraded": degraded}


def _build_payload(report: AuditReport) -> dict[str, Any]:
    activity = report.activity_assessment
    families = {
        name: _serialize_family(activity.families[name])
        for name in _FAMILY_ORDER
        if name in activity.families
    }
    for name, family in activity.families.items():
        if name not in families:
            families[name] = _serialize_family(family)

    questions = (
        list(report.hr_verification_questions)
        if report.mode in ("unified", "hr-audit")
        else []
    )
    risk = report.installation_risk
    return {
        "schema_version": report.schema_version,
        "repo": report.repo,
        "mode": report.mode,
        "generated_at": report.generated_at,
        "activity_assessment": {
            "grade": activity.grade,
            "grade_label": activity.grade_label,
            "verdict": activity.verdict,
            "executive_summary": activity.executive_summary,
            "rationale": list(activity.verdict_rationale),
            "anomaly_confidence": round(activity.anomaly_confidence, 4),
            "corroborating_families": activity.corroborating_families,
            "coverage_ratio": round(activity.coverage_ratio, 4),
            "abstain_reasons": list(activity.abstain_reasons),
            "organic_estimate": _serialize_organic(activity.organic_estimate),
            "families": families,
        },
        "installation_risk": {
            "verdict": risk.verdict,
            "risk_score": risk.risk_score,
            "inspection_complete": risk.inspection_complete,
            "files_scanned": risk.files_scanned,
            "findings": _select_top_findings(risk.findings),
        },
        "hr_verification_questions": questions,
        "channels": _serialize_channels(report.channel_status),
        "api_budget": {"used": report.api_calls_used, "max": report.api_calls_budget},
        "ethical_notice": report.ethical_notice,
    }


def _prune_waves_to_top_three(payload: dict[str, Any]) -> None:
    organic = payload["activity_assessment"]["organic_estimate"]
    if organic is None:
        return
    waves = organic["waves"]
    if len(waves) > 3:
        ranked = sorted(waves, key=lambda wave: (-wave["excess_stars"], wave["wave_id"]))
        organic["waves"] = ranked[:3]


def _trim_questions(payload: dict[str, Any], max_bytes: int) -> None:
    questions: list[str] = payload["hr_verification_questions"]
    if not questions:
        return
    payload["hr_verification_questions"] = [_clip_text(q, _SHORT_QUESTION_CHARS) for q in questions]
    if _byte_len(_encode_json(payload)) <= max_bytes:
        return
    payload["hr_verification_questions"] = [_clip_text(q, _MIN_QUESTION_CHARS) for q in questions]
    if _byte_len(_encode_json(payload)) <= max_bytes:
        return
    while payload["hr_verification_questions"] and _byte_len(_encode_json(payload)) > max_bytes:
        payload["hr_verification_questions"].pop()


def _trim_channel_notes(payload: dict[str, Any], max_bytes: int) -> None:
    degraded: list[dict[str, Any]] = payload["channels"]["degraded"]
    for entry in degraded:
        entry["note"] = _clip_text(entry["note"], _SHORT_NOTE_CHARS)
    if _byte_len(_encode_json(payload)) <= max_bytes:
        return
    for entry in degraded:
        entry["note"] = ""


def _trim_rationale_and_summary(payload: dict[str, Any], max_bytes: int) -> None:
    activity = payload["activity_assessment"]
    rationale: list[str] = activity.get("rationale") or []
    activity["rationale"] = [_clip_text(line, _SHORT_RATIONALE_CHARS) for line in rationale]
    if _byte_len(_encode_json(payload)) <= max_bytes:
        return
    while activity["rationale"] and _byte_len(_encode_json(payload)) > max_bytes:
        activity["rationale"].pop()
    if _byte_len(_encode_json(payload)) <= max_bytes:
        return
    activity["executive_summary"] = _clip_text(str(activity.get("executive_summary", "")), _SHORT_SUMMARY_CHARS)
    if _byte_len(_encode_json(payload)) <= max_bytes:
        return
    activity["executive_summary"] = ""


def _trim_family_metrics_and_reasons(payload: dict[str, Any], max_bytes: int) -> None:
    for family in payload["activity_assessment"]["families"].values():
        family.pop("metrics", None)
    if _byte_len(_encode_json(payload)) <= max_bytes:
        return
    activity = payload["activity_assessment"]
    activity["abstain_reasons"] = [_clip_text(r, _SHORT_REASON_CHARS) for r in activity["abstain_reasons"]]
    if _byte_len(_encode_json(payload)) <= max_bytes:
        return
    while len(activity["abstain_reasons"]) > 1 and _byte_len(_encode_json(payload)) > max_bytes:
        activity["abstain_reasons"].pop()


def _compact_non_protected_fields(payload: dict[str, Any], max_bytes: int) -> None:
    # Protected fields (never dropped): installation_risk.findings and ethical_notice.
    for finding in payload["installation_risk"]["findings"]:
        finding["snippet_redacted"] = _clip_text(finding["snippet_redacted"], _MIN_SNIPPET_CHARS)
    if _byte_len(_encode_json(payload)) <= max_bytes:
        return
    organic = payload["activity_assessment"]["organic_estimate"]
    if organic is not None and organic["waves"]:
        organic["waves"] = [
            {
                "wave_id": wave["wave_id"],
                "start_date": wave["start_date"],
                "end_date": wave["end_date"],
                "excess_stars": wave["excess_stars"],
                "p_anom": wave["p_anom"],
                "quarantined": wave["quarantined"],
            }
            for wave in organic["waves"][:3]
        ]
    if _byte_len(_encode_json(payload)) <= max_bytes:
        return
    degraded: list[dict[str, Any]] = payload["channels"]["degraded"]
    while degraded and _byte_len(_encode_json(payload)) > max_bytes:
        degraded.pop()
    if _byte_len(_encode_json(payload)) <= max_bytes:
        return
    if organic is not None:
        while organic["waves"] and _byte_len(_encode_json(payload)) > max_bytes:
            organic["waves"].pop()


def render_compact_json(report: AuditReport, max_bytes: int = 4096) -> str:
    """Serialize an AuditReport into compact JSON strictly <= max_bytes UTF-8 bytes.

    Pruning precedence when exceeding max_bytes:
      1. Prune organic_estimate.waves to top-3 by excess_stars.
      2. Trim hr_verification_questions (shorten, then cap count).
      3. Trim activity_assessment.rationale and executive_summary.
      4. Trim channels.degraded[*].note strings.
      5. Trim secondary families[*].metrics and verbose abstain_reasons.
      6. Last-resort compaction while preserving installation_risk.findings and ethical_notice.
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")

    payload = _build_payload(report)
    stages = (
        lambda: _prune_waves_to_top_three(payload),
        lambda: _trim_questions(payload, max_bytes),
        lambda: _trim_rationale_and_summary(payload, max_bytes),
        lambda: _trim_channel_notes(payload, max_bytes),
        lambda: _trim_family_metrics_and_reasons(payload, max_bytes),
        lambda: _compact_non_protected_fields(payload, max_bytes),
    )
    encoded = _encode_json(payload)
    for apply_stage in stages:
        if _byte_len(encoded) <= max_bytes:
            return encoded
        apply_stage()
        encoded = _encode_json(payload)

    if _byte_len(encoded) > max_bytes:
        raise ValueError(
            f"Unable to fit protected audit fields within max_bytes={max_bytes} "
            f"(actual={_byte_len(encoded)})"
        )
    return encoded
