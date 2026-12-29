# geng-github Compact JSON Output Schema

`render_compact_json(report, max_bytes=4096)` keeps the UTF-8 byte length of the serialized JSON digest strictly within `<= max_bytes`.

## Top-Level Fields

```json
{
  "schema_version": "1.1",
  "repo": "synth-org/sample-skill",
  "mode": "unified",
  "generated_at": "2026-12-29T00:00:00Z",
  "activity_assessment": {
    "grade": "A",
    "grade_label": "Natural Organic",
    "verdict": "Organic",
    "executive_summary": "Observed activity and engagement align with natural organic adoption.",
    "rationale": [
      "Assigned Grade A (Natural Organic) because anomaly confidence is 0.12, below the 0.30 organic threshold."
    ],
    "anomaly_confidence": 0.12,
    "corroborating_families": 0,
    "coverage_ratio": 0.9,
    "abstain_reasons": [],
    "organic_estimate": {
      "stars_total": 420,
      "point_estimate": 420,
      "ci_90": [388, 420],
      "quarantined_stars": 0,
      "waves": []
    },
    "families": {
      "temporal": {"score": 0.1, "status": "ok", "coverage": 1.0},
      "actor": {"score": 0.14, "status": "ok", "coverage": 0.8},
      "package": {"score": null, "status": "disabled", "coverage": 0.0},
      "coupling": {"score": 0.12, "status": "ok", "coverage": 1.0}
    }
  },
  "installation_risk": {
    "verdict": "Pass",
    "risk_score": 0,
    "inspection_complete": true,
    "files_scanned": 4,
    "findings": []
  },
  "hr_verification_questions": [],
  "channels": {
    "total": 5,
    "ok": 5,
    "degraded": []
  },
  "api_budget": {"used": 8, "max": 30},
  "ethical_notice": "Statistical signals measure observable traffic patterns and static file risks; they do not attribute intent, authorship of external traffic, or individual merit."
}
```

## Field Notes

- `organic_estimate.waves[*]`: `{wave_id, start_date, end_date, kind, excess_stars, p_anom, exemption_factor, quarantined, external_burst_possible}`.
- `installation_risk.findings[*]`: top-5 findings ordered by `(critical desc, points desc, rule_id asc, file asc, line asc)`. Each entry contains `{rule_id, category, points, critical, file, line, snippet_redacted}`.
- `hr_verification_questions`: 3–5 non-merge commit-anchored verification prompts populated in `unified` and `hr-audit` modes.
- `channels`: includes `total`, `ok`, and `degraded` (entries with status `restricted`, `empty`, `budget_exhausted`, `error`, or `skipped`).
- `families[*].score`: `float` in `[0.0, 1.0]` when active, or `null` when `insufficient_data`, `disabled`, or `exempted`.

## `<= 4096`-Byte Pruning Precedence

Applied sequentially only when serialized UTF-8 exceeds `max_bytes`:
1. Prune `organic_estimate.waves` to the top-3 waves by `excess_stars`.
2. Trim `hr_verification_questions` (clip to `<= 140` chars, then `<= 90` chars, then drop trailing entries).
3. Trim `activity_assessment.rationale` and `executive_summary`.
4. Trim `channels.degraded[*].note` (clip to `<= 60` chars, then empty string).
5. Remove secondary `families[*].metrics` dicts and trim verbose `abstain_reasons`.
6. Last-resort compaction: clip `snippet_redacted` down to `48` chars and simplify wave/degraded entries while **never dropping `installation_risk.findings` or `ethical_notice`**.

## CLI Exit Codes

- `0`: Audit completed normally.
- `2`: Invalid CLI arguments, fixture payload, or PNG rasterizer failure.
- `3`: Target repository unreachable or HTTP `404`.
- `4`: `installation_risk.verdict == "Block"` when `--fail-on-block` is set.
