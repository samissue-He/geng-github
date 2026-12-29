"""Self-contained Archival Forensic HTML5 + inline SVG report renderer."""

from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import html
import json
import re
import statistics
from typing import Any, Sequence

from geng_github.models import (
    ActivityAssessment,
    AuditReport,
    ChannelStatus,
    DailyCount,
    InstallationRiskReport,
    OrganicEstimate,
    PackageTelemetry,
    RepoSnapshot,
    SignalFamilyResult,
    WaveSummary,
)
from geng_github.render.i18n import (
    ReportLang,
    build_zh_summary_and_rationale,
    translate_hr_question_zh,
    ui,
    zh_abstain_reason,
    zh_activity_meta,
    zh_channel_label,
    zh_channel_note,
    zh_ethical_notice,
    zh_family_label,
    zh_mode_label,
    zh_safety_meta,
    zh_status_label,
)

_FAMILY_ORDER = ("temporal", "actor", "package", "coupling")
_FAMILY_LABELS = {
    "temporal": "Temporal Cadence",
    "actor": "Actor Structure",
    "package": "Package Telemetry",
    "coupling": "Engagement Coupling",
}
_CHANNEL_LABELS = {
    "repo_meta": "Repo metadata",
    "stars_history": "Daily star history",
    "events": "Recent events",
    "forks": "Fork listing",
    "watchers": "Repository watchers",
    "commits": "Commit history",
    "releases": "Release timeline",
    "issues_prs_forks": "Issues, PRs & forks",
    "owner_stargazers": "Owner stargazers",
    "reverse_starred": "Actor star graph",
    "external_catalysts": "External posts & mentions",
    "gh_archive": "GH Archive",
    "registry_npm": "npm downloads",
    "registry_pypi": "PyPI downloads",
    "registry_github_releases": "GitHub releases",
    "static_raw": "Static text files",
}
_STATUS_LABELS = {
    "ok": "Available",
    "empty": "No data",
    "skipped": "Skipped",
    "restricted": "Restricted",
    "budget_exhausted": "Budget cap",
    "insufficient_data": "Insufficient data",
    "exempted": "Exempted",
    "disabled": "Disabled",
    "error": "Unavailable",
    "unavailable": "Unavailable",
}
_MODE_LABELS = {
    "unified": "Unified Audit",
    "skill-vetting": "Skill Vetting",
    "hr-audit": "Technical Review",
    "owner-selfcheck": "Maintainer Self-Check",
}
_ACTIVITY_VERDICT_META: dict[str, tuple[str, str, str, str, str, str]] = {
    "Organic": ("A", "Natural Organic", "C < 0.30", "tone-ok", "dot-pine", "#15803d"),
    "ExternalBurstPossible": (
        "B",
        "External Burst Possible",
        "Short burst on healthy base",
        "tone-warn",
        "dot-amber",
        "#c2410c",
    ),
    "MixedSignals": (
        "C",
        "Mixed Signals",
        "0.30–0.49 or < 2 families",
        "tone-warn",
        "dot-amber",
        "#b45309",
    ),
    "ElevatedAnomaly": (
        "D",
        "Elevated Anomaly",
        "0.50–0.74 & ≥ 2 families",
        "tone-risk",
        "dot-vermilion",
        "#c2410c",
    ),
    "HighAnomaly": (
        "E",
        "High Anomaly",
        "≥ 0.75 & ≥ 2 families",
        "tone-risk",
        "dot-vermilion",
        "#b91c1c",
    ),
    "Unclassified": (
        "U",
        "Unclassified",
        "Insufficient data",
        "tone-neutral",
        "dot-slate",
        "#64748b",
    ),
}
_RUBRIC_ORDER = (
    "Organic",
    "ExternalBurstPossible",
    "MixedSignals",
    "ElevatedAnomaly",
    "HighAnomaly",
    "Unclassified",
)
_SAFETY_RUBRIC: tuple[tuple[str, str, str, str], ...] = (
    ("Pass", "0–14", "tone-ok", "#15803d"),
    ("Caution", "15–39", "tone-warn", "#b45309"),
    ("Review", "40–69 or partial", "tone-risk", "#c2410c"),
    ("Block", "≥ 70 or critical", "tone-risk", "#b91c1c"),
)
_NOTE_EXACT_MAP = {
    "cache_fresh": "Served from fresh local cache",
    "cache_304": "Verified unchanged (HTTP 304)",
    "ok": "Live fetch",
    "budget_exhausted": "Skipped (API budget cap reached)",
    "owner-selfcheck + token only": "Maintainer token required (skipped in public mode)",
    "2-query GraphQL batch": "Batched GraphQL sample (2 queries)",
    "GraphQL batch (lean fallback)": "Batched GraphQL sample (lean fallback without contributions)",
    "down-weighted (0.50)": "Historical archive (0.50 weight)",
    "unrecognized_history_schema": "Unrecognized history format",
    "403 restricted": "Access restricted (HTTP 403)",
    "404 non-admin": "Maintainer access required (HTTP 404)",
    "no recent events": "No recent public events",
    "not triggered": "Not needed (no unexempted spike)",
    "no qualifying public posts": "No qualifying public posts found",
    "public post APIs unreachable": "Public post APIs unreachable",
    "verified external catalyst(s)": "Verified external post catalyst(s)",
}
_PROSE_TOKEN_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("ExternalBurstPossible", "External Burst Possible"),
    ("ElevatedAnomaly", "Elevated Anomaly"),
    ("MixedSignals", "Mixed Signals"),
    ("HighAnomaly", "High Anomaly"),
    ("owner_stargazers", "owner stargazers"),
    ("stars_history", "daily star history"),
    ("reverse_starred", "actor star graph"),
    ("external_catalysts", "external posts & mentions"),
    ("registry_github_releases", "GitHub releases"),
    ("registry_npm", "npm downloads"),
    ("registry_pypi", "PyPI downloads"),
    ("gh_archive", "GH Archive"),
    ("repo_meta", "repo metadata"),
    ("static_raw", "static text files"),
    ("drip_plateau", "drip plateau"),
    ("cache_fresh", "fresh local cache"),
    ("cache_304", "ETag cache (HTTP 304)"),
    ("budget_exhausted", "API budget cap reached"),
    ("unrecognized_history_schema", "unrecognized history format"),
    ("ApiBudget", "API budget"),
    ("owner-selfcheck", "Maintainer Self-Check"),
    ("skill-vetting", "Skill Vetting"),
    ("hr-audit", "Technical Review"),
)
_BYTES_OUTSIDE_BUDGET_RE = re.compile(r"\b(\d+)\s+bytes\s+outside\s+(?:ApiBudget|API\s+budget)\b")
_HTTP_CODE_RE = re.compile(r"\bhttp_(\d+)\b", re.IGNORECASE)
_GRAPHQL_ERROR_RE = re.compile(r"\bGraphQL\s+error\b", re.IGNORECASE)


def _human_channel(channel: str, lang: ReportLang = "en") -> str:
    if lang == "zh":
        return zh_channel_label(channel)
    return _CHANNEL_LABELS.get(channel, channel.replace("_", " ").capitalize())


def _human_status(status: str, lang: ReportLang = "en") -> str:
    if lang == "zh":
        return zh_status_label(status)
    return _STATUS_LABELS.get(status, status.replace("_", " ").capitalize())


def _human_mode(mode: str, lang: ReportLang = "en") -> str:
    if lang == "zh":
        return zh_mode_label(mode)
    return _MODE_LABELS.get(mode, mode.replace("-", " ").replace("_", " ").title())


def _activity_meta(verdict: str) -> tuple[str, str, str, str, str, str]:
    return _ACTIVITY_VERDICT_META.get(verdict, _ACTIVITY_VERDICT_META["Unclassified"])


def _human_verdict(verdict: str, lang: ReportLang = "en") -> str:
    grade, label, _, _, _, _ = _activity_meta(verdict)
    if lang == "zh":
        zh_label, _ = zh_activity_meta(verdict)
        return f"等级 {grade} · {zh_label}"
    return f"Grade {grade} · {label}"


def _human_safety_verdict(verdict: str, lang: ReportLang = "en") -> str:
    if lang == "zh":
        zh_label, _ = zh_safety_meta(verdict)
        return f"{zh_label} ({verdict})"
    return verdict


def _format_bytes_outside_budget(match: re.Match[str]) -> str:
    size = int(match.group(1))
    formatted = f"{size / 1024:.1f} KB" if size >= 1024 else f"{size:,} B"
    return f"{formatted} static snapshot (0 API calls)"


def _sanitize_prose(text: str) -> str:
    cleaned = _BYTES_OUTSIDE_BUDGET_RE.sub(_format_bytes_outside_budget, text)
    cleaned = _HTTP_CODE_RE.sub(r"HTTP \1", cleaned)
    cleaned = _GRAPHQL_ERROR_RE.sub("GraphQL query unavailable", cleaned)
    for token, replacement in _PROSE_TOKEN_REPLACEMENTS:
        if token in cleaned:
            cleaned = cleaned.replace(token, replacement)
    return cleaned


def _human_note(note: str, lang: ReportLang = "en") -> str:
    if lang == "zh":
        return zh_channel_note(note)
    stripped = note.strip()
    if not stripped:
        return "—"
    if stripped in _NOTE_EXACT_MAP:
        return _NOTE_EXACT_MAP[stripped]
    return _sanitize_prose(stripped)

_BLACKOUT_NEIGHBOR_FLOOR = 50.0
_BLACKOUT_DROP_RATIO = 0.20
_BLACKOUT_REBOUND_RATIO = 3.0

_STYLES = """
:root {
  --ground: #f7f8fa;
  --surface: #ffffff;
  --well: #f0f2f5;
  --rule: #d8dee6;
  --grid: #e7ecf2;
  --ink: #14191f;
  --muted: #52606d;
  --cobalt: #1d4ed8;
  --cobalt-soft: rgba(29, 78, 216, 0.09);
  --amber: #c2410c;
  --amber-soft: rgba(194, 65, 12, 0.12);
  --vermilion: #b91c1c;
  --vermilion-soft: rgba(185, 28, 28, 0.09);
  --pine: #15803d;
  --pine-soft: rgba(21, 128, 61, 0.09);
  --slate-soft: rgba(82, 96, 109, 0.10);
  --font-sans: "Helvetica Neue", "Inter", "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Microsoft YaHei", system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  background: var(--ground);
  color: var(--ink);
  font-family: var(--font-sans);
  line-height: 1.5;
  -webkit-font-smoothing: antialiased;
}
.sheet {
  max-width: 1240px;
  margin: 0 auto;
  padding: 36px 36px 56px;
}
body.static-export .sheet {
  width: 1320px;
  max-width: 1320px;
  padding: 40px 48px 52px;
}
.masthead {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 28px;
  align-items: end;
  padding-bottom: 22px;
  border-bottom: 2px solid var(--ink);
  margin-bottom: 20px;
}
.instrument-id {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 13px;
  font-weight: 600;
  color: var(--muted);
  margin-bottom: 6px;
}
.reticle-mark { flex: 0 0 auto; }
h1 {
  margin: 0 0 8px;
  font-family: var(--font-mono);
  font-size: 30px;
  font-weight: 700;
  letter-spacing: -0.02em;
  line-height: 1.15;
  color: var(--ink);
  word-break: break-word;
}
.meta-line {
  font-size: 13px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.meta-line span + span { margin-left: 16px; }
.verdict-plate {
  display: grid;
  grid-template-columns: auto auto;
  background: var(--surface);
  border: 1px solid var(--rule);
  border-radius: 3px;
}
.verdict-axis {
  padding: 12px 18px;
  min-width: 170px;
}
.verdict-axis + .verdict-axis { border-left: 1px solid var(--rule); }
.axis-name {
  font-size: 11px;
  color: var(--muted);
  margin-bottom: 4px;
}
.axis-value {
  font-size: 15px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  gap: 7px;
  white-space: nowrap;
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
  flex: 0 0 auto;
}
.dot-pine { background: var(--pine); }
.dot-cobalt { background: var(--cobalt); }
.dot-amber { background: var(--amber); }
.dot-vermilion { background: var(--vermilion); }
.dot-slate { background: var(--muted); }
.separation-note {
  display: flex;
  align-items: baseline;
  gap: 12px;
  padding: 11px 16px;
  margin-bottom: 24px;
  background: var(--surface);
  border: 1px solid var(--rule);
  border-left: 3px solid var(--cobalt);
  font-size: 13px;
  color: var(--muted);
}
.separation-note p { margin: 0; max-width: none; }
.separation-note strong { color: var(--ink); }
.telemetry-pair {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 0.85fr);
  gap: 0;
  background: var(--surface);
  border: 1px solid var(--rule);
  margin-bottom: 24px;
}
.plate {
  background: var(--surface);
  border: 1px solid var(--rule);
  padding: 22px 24px;
  margin-bottom: 24px;
}
.telemetry-pair .plate {
  border: 0;
  margin-bottom: 0;
}
.telemetry-pair .plate + .plate {
  border-left: 1px solid var(--rule);
}
.plate-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 14px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--grid);
  margin-bottom: 16px;
}
.plate-head > div { min-width: 0; }
.plate-title {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  letter-spacing: -0.01em;
  color: var(--ink);
}
.plate-sub {
  margin: 2px 0 0;
  font-size: 12.5px;
  color: var(--muted);
  max-width: 96ch;
}
.exec-plate {
  border-top: 3px solid var(--cobalt);
}
.exec-summary {
  margin: 0 0 16px;
  font-size: 14.5px;
  line-height: 1.55;
  color: var(--ink);
  max-width: none;
}
.rubric-group {
  margin-top: 16px;
}
.rubric-label {
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.04em;
  text-transform: uppercase;
  color: var(--muted);
  margin-bottom: 8px;
}
.rubric-strip {
  display: grid;
  grid-template-columns: repeat(6, minmax(0, 1fr));
  gap: 8px;
}
.rubric-strip.safety {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}
.tier-cell {
  border: 1px solid var(--rule);
  background: var(--ground);
  padding: 9px 10px;
  border-radius: 2px;
  min-width: 0;
}
.tier-cell.active {
  background: var(--surface);
  border-width: 2px;
  box-shadow: 0 1px 4px rgba(20, 25, 31, 0.07);
}
.tier-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 4px;
  margin-bottom: 3px;
}
.tier-code {
  font-size: 11px;
  font-weight: 700;
  color: var(--muted);
  letter-spacing: 0.02em;
}
.tier-active-tag {
  font-size: 10px;
  font-weight: 700;
  color: #ffffff;
  padding: 1px 5px;
  border-radius: 2px;
  text-transform: uppercase;
  letter-spacing: 0.03em;
}
.tier-name {
  font-size: 12.5px;
  font-weight: 700;
  color: var(--ink);
  line-height: 1.25;
}
.tier-rule {
  font-size: 11px;
  color: var(--muted);
  margin-top: 2px;
  line-height: 1.3;
}
.rationale-box {
  margin-top: 16px;
  padding: 12px 16px;
  background: var(--ground);
  border: 1px solid var(--rule);
  border-left: 3px solid var(--ink);
}
.rationale-title {
  font-size: 12px;
  font-weight: 700;
  color: var(--ink);
  margin: 0 0 6px;
}
.badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 9px;
  border-radius: 2px;
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
  border: 1px solid transparent;
}
.tone-ok { background: var(--pine-soft); color: var(--pine); border-color: rgba(21, 128, 61, 0.22); }
.tone-warn { background: var(--amber-soft); color: var(--amber); border-color: rgba(194, 65, 12, 0.24); }
.tone-risk { background: var(--vermilion-soft); color: var(--vermilion); border-color: rgba(185, 28, 28, 0.24); }
.tone-info { background: var(--cobalt-soft); color: var(--cobalt); border-color: rgba(29, 78, 216, 0.22); }
.tone-neutral { background: var(--slate-soft); color: var(--muted); border-color: var(--rule); }
.hero-metric {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 14px;
  margin-bottom: 14px;
}
.hero-figure {
  font-size: 38px;
  font-weight: 700;
  line-height: 1;
  letter-spacing: -0.03em;
  font-variant-numeric: tabular-nums;
  color: var(--cobalt);
}
.hero-figure.risk-ink { color: var(--vermilion); }
.hero-figure.pine-ink { color: var(--pine); }
.hero-figure.amber-ink { color: var(--amber); }
.hero-caption {
  font-size: 13px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.ci-track {
  position: relative;
  height: 10px;
  background: var(--well);
  border: 1px solid var(--rule);
  margin: 10px 0 18px;
}
.ci-organic {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  background: rgba(29, 78, 216, 0.22);
}
.ci-band {
  position: absolute;
  top: -3px;
  bottom: -3px;
  background: rgba(29, 78, 216, 0.45);
  border-left: 2px solid var(--cobalt);
  border-right: 2px solid var(--cobalt);
}
.ci-point {
  position: absolute;
  top: -5px;
  bottom: -5px;
  width: 2px;
  background: var(--ink);
}
.ci-quarantined {
  position: absolute;
  top: 0;
  bottom: 0;
  right: 0;
  background: repeating-linear-gradient(
    -45deg,
    rgba(194, 65, 12, 0.26),
    rgba(194, 65, 12, 0.26) 4px,
    rgba(194, 65, 12, 0.08) 4px,
    rgba(194, 65, 12, 0.08) 8px
  );
}
.stats-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--grid);
}
.stats-strip.three { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.stat-label {
  font-size: 11.5px;
  color: var(--muted);
  margin-bottom: 2px;
}
.stat-val {
  font-size: 17px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--ink);
}
.meter {
  position: relative;
  height: 10px;
  background: var(--well);
  border: 1px solid var(--rule);
  margin: 10px 0 18px;
}
.meter-fill { height: 100%; }
.meter-tick {
  position: absolute;
  top: -3px;
  bottom: -3px;
  width: 1px;
  background: var(--muted);
  opacity: 0.5;
}
.chip-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 14px;
}
.callout {
  margin-top: 14px;
  padding: 10px 14px;
  background: var(--ground);
  border-left: 3px solid var(--rule);
  font-size: 13px;
  color: var(--muted);
}
.callout.ok { border-left-color: var(--pine); }
.callout strong { color: var(--ink); }
.controls-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 12px;
}
.seg-group {
  display: inline-flex;
  border: 1px solid var(--rule);
  background: var(--ground);
  border-radius: 2px;
}
.seg-btn {
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--muted);
  font-family: var(--font-sans);
  font-size: 12px;
  font-weight: 600;
  padding: 6px 12px;
  cursor: pointer;
}
.seg-btn + .seg-btn { border-left: 1px solid var(--rule); }
.seg-btn[aria-pressed="true"] {
  background: var(--ink);
  color: #ffffff;
}
.action-btn {
  appearance: none;
  border: 1px solid var(--rule);
  background: var(--surface);
  color: var(--ink);
  font-family: var(--font-sans);
  font-size: 12px;
  font-weight: 600;
  padding: 6px 12px;
  border-radius: 2px;
  cursor: pointer;
}
.action-btn:hover { border-color: var(--cobalt); color: var(--cobalt); }
.action-btn:focus-visible, .seg-btn:focus-visible {
  outline: 2px solid var(--cobalt);
  outline-offset: 2px;
}
.legend-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  align-items: center;
  font-size: 12px;
  color: var(--muted);
  margin-top: 10px;
}
.swatch-item { display: inline-flex; align-items: center; gap: 6px; }
.swatch-box { width: 12px; height: 10px; display: inline-block; border: 1px solid rgba(20, 25, 31, 0.15); }
.swatch-line { width: 16px; height: 0; border-top: 2px solid var(--cobalt); display: inline-block; }
.swatch-dash { width: 16px; height: 0; border-top: 1.5px dashed var(--muted); display: inline-block; }
.swatch-ring { width: 10px; height: 10px; border-radius: 50%; border: 2px solid var(--vermilion); display: inline-block; }
.chart-stage { position: relative; width: 100%; }
svg.chart { width: 100%; height: auto; display: block; font-family: var(--font-sans); }
.pkg-stack { display: grid; gap: 18px; }
.pkg-block { border-top: 1px solid var(--grid); padding-top: 14px; }
.pkg-block:first-child { border-top: 0; padding-top: 0; }
.pkg-meta {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 6px;
  font-size: 13px;
}
.pkg-title { font-family: var(--font-mono); font-weight: 700; color: var(--ink); }
.pkg-stats { color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.tooltip {
  position: fixed;
  z-index: 40;
  pointer-events: none;
  background: var(--ink);
  color: #ffffff;
  padding: 9px 12px;
  border-radius: 2px;
  font-size: 12px;
  line-height: 1.45;
  max-width: 280px;
  font-variant-numeric: tabular-nums;
  opacity: 0;
  transform: translateY(4px);
  transition: opacity 0.08s ease;
}
.tooltip.visible { opacity: 1; transform: translateY(0); }
.tooltip-title { font-family: var(--font-mono); font-weight: 700; margin-bottom: 2px; }
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
th, td {
  text-align: left;
  padding: 9px 10px;
  border-bottom: 1px solid var(--grid);
  vertical-align: top;
}
th {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--muted);
  border-bottom: 1px solid var(--rule);
  background: var(--ground);
}
tbody tr:last-child td { border-bottom: 0; }
.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; padding-right: 18px; }
th.num + th, td.num + td { padding-left: 14px; }
code, .mono { font-family: var(--font-mono); font-size: 12px; word-break: break-word; }
ul.clean { margin: 6px 0 0; padding-left: 18px; font-size: 13px; max-width: none; }
ul.clean li { max-width: none; }
ul.clean li + li { margin-top: 6px; }
.notice {
  background: var(--surface);
  border: 1px solid var(--rule);
  border-left: 3px solid var(--ink);
  padding: 14px 18px;
  font-size: 12.5px;
  color: var(--muted);
}
.notice p { margin: 0; max-width: none; }
.notice strong { color: var(--ink); }
.stars-baseline-mode .wave-band { opacity: 0.12; }
.stars-baseline-mode .organic-layer { opacity: 1; }
.stars-baseline-mode .raw-layer { opacity: 0.25; }
.organic-layer { opacity: 0; transition: opacity 0.16s ease; }
.raw-layer, .wave-band { transition: opacity 0.16s ease; }
.lang-bar {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  margin-bottom: 12px;
}
body[data-lang="en"] .lang-pane[data-lang-pane="zh"] { display: none; }
body[data-lang="zh"] .lang-pane[data-lang-pane="en"] { display: none; }
@media (max-width: 860px) {
  .sheet { padding: 20px 16px 36px; }
  .masthead { grid-template-columns: 1fr; align-items: start; }
  .telemetry-pair { grid-template-columns: 1fr; }
  .telemetry-pair .plate + .plate { border-left: 0; border-top: 1px solid var(--rule); }
  .stats-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .rubric-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .rubric-strip.safety { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (prefers-reduced-motion: reduce) {
  .tooltip, .organic-layer, .raw-layer, .wave-band { transition: none; }
}
@media print {
  body { background: #ffffff; }
  .sheet { max-width: none; padding: 12px; }
  .controls-bar, .lang-bar, .tooltip { display: none; }
  .plate, .telemetry-pair, .notice { break-inside: avoid; }
}
""".strip()

_INTERACTIVE_JS = """
(function () {
  var tip = document.getElementById("geng-tooltip");
  function showTip(ev, title, lines) {
    if (!tip) return;
    tip.textContent = "";
    var head = document.createElement("div");
    head.className = "tooltip-title";
    head.textContent = title;
    tip.appendChild(head);
    for (var i = 0; i < lines.length; i++) {
      var row = document.createElement("div");
      row.textContent = lines[i];
      tip.appendChild(row);
    }
    tip.classList.add("visible");
    var x = Math.min(window.innerWidth - 296, ev.clientX + 14);
    var y = Math.min(window.innerHeight - 120, ev.clientY + 14);
    tip.style.left = Math.max(8, x) + "px";
    tip.style.top = Math.max(8, y) + "px";
  }
  function hideTip() {
    if (tip) tip.classList.remove("visible");
  }

  var langBtns = document.querySelectorAll("[data-lang-btn]");
  for (var lb = 0; lb < langBtns.length; lb++) {
    langBtns[lb].addEventListener("click", function () {
      var target = this.getAttribute("data-lang-btn") || "en";
      document.body.setAttribute("data-lang", target);
      document.documentElement.setAttribute("lang", target === "zh" ? "zh-CN" : "en");
      for (var k = 0; k < langBtns.length; k++) {
        langBtns[k].setAttribute("aria-pressed", langBtns[k] === this ? "true" : "false");
      }
      hideTip();
    });
  }

  var starSvgs = document.querySelectorAll("[data-star-chart]");
  for (var s = 0; s < starSvgs.length; s++) {
    (function (starSvg) {
      var pane = starSvg.closest("[data-lang-pane]") || document;
      var dataId = starSvg.getAttribute("data-star-chart");
      var starDataEl = document.getElementById(dataId);
      if (!starDataEl) return;
      var payload = JSON.parse(starDataEl.textContent || "{}");
      var pts = payload.points || [];
      var bounds = payload.bounds || null;
      var lbl = payload.labels || {};
      var cross = starSvg.querySelector(".star-crosshair");
      var marker = starSvg.querySelector(".star-marker");
      var hit = starSvg.querySelector(".star-hit-layer");
      if (hit && bounds && pts.length > 0) {
        hit.addEventListener("mousemove", function (ev) {
          var rect = starSvg.getBoundingClientRect();
          var vbW = starSvg.viewBox.baseVal.width || 960;
          var svgX = ((ev.clientX - rect.left) / Math.max(1, rect.width)) * vbW;
          var rel = Math.max(0, Math.min(1, (svgX - bounds.left) / Math.max(1, bounds.width)));
          var idx = pts.length === 1 ? 0 : Math.round(rel * (pts.length - 1));
          var pt = pts[idx];
          var baselineMode = starSvg.classList.contains("stars-baseline-mode");
          var cy = baselineMode ? pt.yOrg : pt.y;
          if (cross) {
            cross.setAttribute("x1", pt.x);
            cross.setAttribute("x2", pt.x);
            cross.setAttribute("visibility", "visible");
          }
          if (marker) {
            marker.setAttribute("cx", pt.x);
            marker.setAttribute("cy", cy);
            marker.setAttribute("visibility", "visible");
          }
          var lines = [
            (lbl.daily || "Daily stars: ") + pt.count.toLocaleString(),
            (lbl.base || "Baseline est.: ") + pt.organic.toLocaleString()
          ];
          if (pt.waveId) {
            lines.push((lbl.wave || "Wave: ") + pt.waveId + " (P=" + pt.pAnom.toFixed(2) + ")");
            lines.push((lbl.status || "Status: ") + pt.status);
          } else {
            lines.push(lbl.orgDay || "Status: Organic baseline day");
          }
          showTip(ev, pt.date, lines);
        });
        hit.addEventListener("mouseleave", function () {
          if (cross) cross.setAttribute("visibility", "hidden");
          if (marker) marker.setAttribute("visibility", "hidden");
          hideTip();
        });
      }

      var btns = pane.querySelectorAll("[data-star-mode]");
      for (var b = 0; b < btns.length; b++) {
        btns[b].addEventListener("click", function () {
          var mode = this.getAttribute("data-star-mode");
          starSvg.classList.toggle("stars-baseline-mode", mode === "baseline");
          for (var j = 0; j < btns.length; j++) {
            btns[j].setAttribute("aria-pressed", btns[j] === this ? "true" : "false");
          }
        });
      }

      var dlBtn = pane.querySelector("[data-download-star-svg]");
      if (dlBtn) {
        dlBtn.addEventListener("click", function () {
          var clone = starSvg.cloneNode(true);
          clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
          var blob = new Blob([clone.outerHTML], { type: "image/svg+xml;charset=utf-8" });
          var url = URL.createObjectURL(blob);
          var link = document.createElement("a");
          link.href = url;
          link.download = (payload.filename || "star-tomography") + ".svg";
          document.body.appendChild(link);
          link.click();
          link.remove();
          setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
        });
      }
    })(starSvgs[s]);
  }

  var pkgSvgs = document.querySelectorAll("[data-pkg-svg]");
  for (var p = 0; p < pkgSvgs.length; p++) {
    (function (svg) {
      var id = svg.getAttribute("data-pkg-svg");
      var dataEl = document.getElementById(id + "-data");
      var hit = svg.querySelector(".pkg-hit-layer");
      var cross = svg.querySelector(".pkg-crosshair");
      var dot = svg.querySelector(".pkg-marker");
      if (!dataEl || !hit) return;
      var payload = JSON.parse(dataEl.textContent || "{}");
      var pts = payload.points || [];
      var bounds = payload.bounds || null;
      var lbl = payload.labels || {};
      if (!bounds || pts.length === 0) return;
      hit.addEventListener("mousemove", function (ev) {
        var rect = svg.getBoundingClientRect();
        var vbW = svg.viewBox.baseVal.width || 960;
        var svgX = ((ev.clientX - rect.left) / Math.max(1, rect.width)) * vbW;
        var rel = Math.max(0, Math.min(1, (svgX - bounds.left) / Math.max(1, bounds.width)));
        var idx = pts.length === 1 ? 0 : Math.round(rel * (pts.length - 1));
        var pt = pts[idx];
        if (cross) {
          cross.setAttribute("x1", pt.x);
          cross.setAttribute("x2", pt.x);
          cross.setAttribute("visibility", "visible");
        }
        if (dot) {
          dot.setAttribute("cx", pt.x);
          dot.setAttribute("cy", pt.y);
          dot.setAttribute("visibility", "visible");
        }
        var lines = [
          payload.pkg + " (" + payload.eco + ")",
          (lbl.dl || "Downloads: ") + pt.count.toLocaleString(),
          pt.weekend ? (lbl.weekend || "Day type: Weekend") : (lbl.weekday || "Day type: Weekday")
        ];
        if (pt.release) lines.push(lbl.release || "Event: Release published");
        if (pt.blackout) lines.push(lbl.blackout || "Flag: Blackout cliff detected");
        showTip(ev, pt.date, lines);
      });
      hit.addEventListener("mouseleave", function () {
        if (cross) cross.setAttribute("visibility", "hidden");
        if (dot) dot.setAttribute("visibility", "hidden");
        hideTip();
      });
    })(pkgSvgs[p]);
  }
})();
""".strip()


@dataclass(frozen=True)
class _PlotBounds:
    left: float
    top: float
    width: float
    height: float


@dataclass(frozen=True)
class _StarPoint:
    date: str
    count: int
    organic: int
    x: float
    y: float
    y_org: float
    wave_id: str
    p_anom: float
    status: str


def _esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def _safe_json_for_script(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return raw.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _slug_filename(repo: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in ("-", "_") else "-" for ch in repo.lower())
    return cleaned.strip("-") or "geng-audit"


def _activity_tone(verdict: str) -> tuple[str, str]:
    _, _, _, tone_cls, dot_cls, _ = _activity_meta(verdict)
    return tone_cls, dot_cls


def _build_fallback_summary(activity: ActivityAssessment, risk: InstallationRiskReport) -> str:
    grade, label, _, _, _, _ = _activity_meta(activity.verdict)
    organic = activity.organic_estimate
    base_phrase = f"Grade {grade} ({label})"
    if activity.verdict == "Unclassified":
        summary = (
            f"{base_phrase} — audit abstained because observable volume or channel coverage "
            f"({activity.coverage_ratio:.0%}) fell below classification thresholds."
        )
    elif organic is not None and organic.point_estimate is not None:
        quarantined = organic.quarantined_stars
        wave_count = sum(1 for w in organic.waves if w.quarantined)
        if quarantined > 0:
            summary = (
                f"{base_phrase} — estimated {organic.point_estimate:,} net organic stars of "
                f"{organic.stars_total:,} total after isolating {wave_count} anomalous wave(s) "
                f"({quarantined:,} excess stars), with {activity.corroborating_families} of 4 "
                "signal families crossing the 0.45 corroboration gate."
            )
        else:
            summary = (
                f"{base_phrase} — estimated {organic.point_estimate:,} net organic stars of "
                f"{organic.stars_total:,} total, with anomaly confidence "
                f"{activity.anomaly_confidence:.2f} and {activity.corroborating_families} of 4 "
                "signal families crossing the 0.45 corroboration gate."
            )
    else:
        summary = (
            f"{base_phrase} — anomaly confidence {activity.anomaly_confidence:.2f} with "
            f"{activity.corroborating_families} of 4 signal families crossing the 0.45 gate."
        )
    return f"{summary} Independent static safety status: {risk.verdict} ({risk.risk_score}/100)."


def _build_fallback_rationale(activity: ActivityAssessment, risk: InstallationRiskReport) -> list[str]:
    grade, label, rule, _, _, _ = _activity_meta(activity.verdict)
    bullets: list[str] = [
        f"Assigned Grade {grade} ({label}) under rule threshold '{rule}' "
        f"(anomaly confidence {activity.anomaly_confidence:.2f}, coverage {activity.coverage_ratio:.0%})."
    ]
    active_parts: list[str] = []
    flagged_names: list[str] = []
    for key in _FAMILY_ORDER:
        fam = activity.families.get(key)
        if fam is None or fam.score is None:
            status_lbl = _human_status(fam.status) if fam is not None else "unavailable"
            active_parts.append(f"{_FAMILY_LABELS[key]} ({status_lbl.lower()})")
        else:
            active_parts.append(f"{_FAMILY_LABELS[key]} {fam.score:.2f}")
            if fam.score >= 0.45:
                flagged_names.append(_FAMILY_LABELS[key])
    bullets.append(
        f"{activity.corroborating_families} of 4 signal families reached the 0.45 corroboration gate"
        + (f" ({', '.join(flagged_names)})." if flagged_names else ".")
        + " Scores: "
        + "; ".join(active_parts)
        + "."
    )
    organic = activity.organic_estimate
    if organic is not None:
        quar_waves = [w for w in organic.waves if w.quarantined]
        if quar_waves:
            bullets.append(
                f"Isolated {len(quar_waves)} high-confidence wave(s) totaling {organic.quarantined_stars:,} "
                f"excess stars to preserve {organic.point_estimate:,} estimated net organic stars "
                f"(90% CI {organic.ci_90_low:,}–{organic.ci_90_high:,})."
            )
        elif organic.waves:
            bullets.append(
                f"Detected {len(organic.waves)} star wave(s), none meeting the quarantine threshold "
                f"(all retained in the {organic.stars_total:,}-star baseline)."
            )
    if activity.abstain_reasons:
        bullets.append("Abstention note: " + "; ".join(_sanitize_prose(r) for r in activity.abstain_reasons) + ".")
    exempt_notes: list[str] = []
    if activity.exemptions.archetype_exempt:
        exempt_notes.append("repository archetype exemption")
    if activity.exemptions.global_viral_exemption > 0:
        exempt_notes.append(f"viral catalyst factor ({activity.exemptions.global_viral_exemption:.2f})")
    if activity.exemptions.ci_mirror_exempt:
        exempt_notes.append("CI / mirror download exemption")
    if exempt_notes:
        bullets.append("Active false-positive safeguards: " + ", ".join(exempt_notes) + ".")
    complete_text = "complete" if risk.inspection_complete else "truncated"
    bullets.append(
        f"Static safety evaluated separately: {risk.verdict} ({risk.risk_score}/100 across "
        f"{risk.files_scanned} scanned files, {len(risk.findings)} finding(s), {complete_text} scan)."
    )
    return bullets


def _render_activity_rubric_strip(active_verdict: str, lang: ReportLang = "en") -> str:
    cells: list[str] = []
    for key in _RUBRIC_ORDER:
        grade, label, rule, _, _, accent = _activity_meta(key)
        if lang == "zh":
            label, rule = zh_activity_meta(key)
        is_active = key == active_verdict
        cls = "tier-cell active" if is_active else "tier-cell"
        style = f' style="border-color:{accent}"' if is_active else ""
        active_tag = (
            f'<span class="tier-active-tag" style="background:{accent}">{_esc(ui(lang, "active_tag"))}</span>'
            if is_active
            else ""
        )
        grade_code = f"{ui(lang, 'grade_prefix')} {grade}"
        cells.append(
            f'<div class="{cls}"{style}>'
            f'<div class="tier-top"><span class="tier-code">{_esc(grade_code)}</span>{active_tag}</div>'
            f'<div class="tier-name">{_esc(label)}</div>'
            f'<div class="tier-rule">{_esc(rule)}</div>'
            '</div>'
        )
    return f'<div class="rubric-strip" role="list" aria-label="{_esc(ui(lang, "rubric_activity"))}">{"".join(cells)}</div>'


def _render_safety_rubric_strip(active_verdict: str, lang: ReportLang = "en") -> str:
    cells: list[str] = []
    for label, rule, _, accent in _SAFETY_RUBRIC:
        disp_label, disp_rule = (zh_safety_meta(label) if lang == "zh" else (label, rule))
        is_active = label == active_verdict
        cls = "tier-cell active" if is_active else "tier-cell"
        style = f' style="border-color:{accent}"' if is_active else ""
        active_tag = (
            f'<span class="tier-active-tag" style="background:{accent}">{_esc(ui(lang, "active_tag"))}</span>'
            if is_active
            else ""
        )
        cells.append(
            f'<div class="{cls}"{style}>'
            f'<div class="tier-top"><span class="tier-code">{_esc(ui(lang, "safety_code"))}</span>{active_tag}</div>'
            f'<div class="tier-name">{_esc(disp_label)}</div>'
            f'<div class="tier-rule">{_esc(disp_rule)}</div>'
            '</div>'
        )
    return f'<div class="rubric-strip safety" role="list" aria-label="{_esc(ui(lang, "rubric_safety"))}">{"".join(cells)}</div>'


def _render_executive_conclusion_plate(
    activity: ActivityAssessment,
    risk: InstallationRiskReport,
    lang: ReportLang = "en",
) -> str:
    raw_grade = getattr(activity, "grade", "") or ""
    raw_label = getattr(activity, "grade_label", "") or ""
    default_grade, default_label, _, tone_cls, dot_cls, _ = _activity_meta(activity.verdict)
    use_override = bool(raw_grade) and not (raw_grade == "U" and activity.verdict != "Unclassified")
    display_grade = raw_grade if use_override else default_grade
    if lang == "zh":
        zh_label, _ = zh_activity_meta(activity.verdict)
        badge_text = f"等级 {display_grade} · {zh_label}"
        summary_text, rationale_items = build_zh_summary_and_rationale(activity, risk)
    else:
        display_label = _sanitize_prose(raw_label) if (use_override and raw_label) else default_label
        badge_text = f"Grade {display_grade} · {display_label}"
        raw_summary = (getattr(activity, "executive_summary", "") or "").strip()
        summary_text = _sanitize_prose(raw_summary) if raw_summary else _build_fallback_summary(activity, risk)
        raw_rationale = getattr(activity, "verdict_rationale", None) or []
        rationale_items = (
            [_sanitize_prose(str(line)) for line in raw_rationale if str(line).strip()]
            if raw_rationale
            else _build_fallback_rationale(activity, risk)
        )
    rationale_html = "".join(f"<li>{_esc(item)}</li>" for item in rationale_items)

    return (
        f'<section class="plate exec-plate" aria-label="{_esc(ui(lang, "exec_title"))}">'
        '<div class="plate-head"><div>'
        f'<h2 class="plate-title">{_esc(ui(lang, "exec_title"))}</h2>'
        f'<p class="plate-sub">{_esc(ui(lang, "exec_sub"))}</p>'
        '</div>'
        f'<span class="badge {tone_cls}"><span class="dot {dot_cls}"></span>{_esc(badge_text)}</span></div>'
        f'<p class="exec-summary">{_esc(summary_text)}</p>'
        f'<div class="rubric-group"><div class="rubric-label">{_esc(ui(lang, "rubric_activity"))}</div>'
        f'{_render_activity_rubric_strip(activity.verdict, lang)}</div>'
        f'<div class="rubric-group"><div class="rubric-label">{_esc(ui(lang, "rubric_safety"))}</div>'
        f'{_render_safety_rubric_strip(risk.verdict, lang)}</div>'
        f'<div class="rationale-box"><h3 class="rationale-title">{_esc(ui(lang, "rationale_title"))}</h3>'
        f'<ul class="clean">{rationale_html}</ul></div>'
        '</section>'
    )


def _safety_tone(verdict: str) -> tuple[str, str]:
    if verdict == "Pass":
        return "tone-ok", "dot-pine"
    if verdict == "Caution":
        return "tone-warn", "dot-amber"
    if verdict in ("Review", "Block"):
        return "tone-risk", "dot-vermilion"
    return "tone-neutral", "dot-slate"


def _channel_tone(status: str) -> str:
    if status == "ok":
        return "tone-ok"
    if status in ("empty", "skipped"):
        return "tone-neutral"
    if status == "budget_exhausted":
        return "tone-warn"
    return "tone-risk"


def _risk_bar_color(score: int) -> str:
    if score >= 70:
        return "#b91c1c"
    if score >= 40:
        return "#c2410c"
    if score >= 15:
        return "#b45309"
    return "#15803d"


def _reticle_mark_svg() -> str:
    return (
        '<svg class="reticle-mark" width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">'
        '<circle cx="10" cy="10" r="7" fill="none" stroke="#1d4ed8" stroke-width="1.5"/>'
        '<line x1="10" y1="1" x2="10" y2="5" stroke="#14191f" stroke-width="1.5"/>'
        '<line x1="10" y1="15" x2="10" y2="19" stroke="#14191f" stroke-width="1.5"/>'
        '<line x1="1" y1="10" x2="5" y2="10" stroke="#14191f" stroke-width="1.5"/>'
        '<line x1="15" y1="10" x2="19" y2="10" stroke="#14191f" stroke-width="1.5"/>'
        '<circle cx="10" cy="10" r="1.8" fill="#c2410c"/></svg>'
    )


def _render_ci_track(estimate: OrganicEstimate | None) -> str:
    if estimate is None or estimate.stars_total <= 0 or estimate.point_estimate is None:
        return ""
    total = float(estimate.stars_total)
    pt_pct = max(0.0, min(100.0, (estimate.point_estimate / total) * 100.0))
    low_pct = max(0.0, min(100.0, (estimate.ci_90_low / total) * 100.0))
    high_pct = max(low_pct, min(100.0, (estimate.ci_90_high / total) * 100.0))
    quar_pct = max(0.0, min(100.0, (estimate.quarantined_stars / total) * 100.0))
    return (
        '<div class="ci-track" role="img" '
        f'aria-label="Organic estimate {estimate.point_estimate:,} of {estimate.stars_total:,} stars">'
        f'<div class="ci-organic" style="width:{pt_pct:.2f}%"></div>'
        f'<div class="ci-quarantined" style="width:{quar_pct:.2f}%"></div>'
        f'<div class="ci-band" style="left:{low_pct:.2f}%;width:{max(0.8, high_pct - low_pct):.2f}%"></div>'
        f'<div class="ci-point" style="left:{pt_pct:.2f}%"></div>'
        '</div>'
    )


def _render_activity_plate(activity: ActivityAssessment, lang: ReportLang = "en") -> str:
    tone_cls, dot_cls = _activity_tone(activity.verdict)
    organic = activity.organic_estimate
    if organic is None:
        hero_val, ci_text, quarantined_text, total_caption = "n/a", "n/a", "0", ui(lang, "total_unavail")
    else:
        hero_val = f"{organic.point_estimate:,}" if organic.point_estimate is not None else ui(lang, "bound_only")
        ci_text = f"{organic.ci_90_low:,}–{organic.ci_90_high:,}"
        quarantined_text = f"{organic.quarantined_stars:,}"
        total_caption = ui(lang, "of_total").format(total=f"{organic.stars_total:,}", ci=ci_text)

    chips: list[str] = []
    if activity.exemptions.archetype_exempt:
        chips.append(ui(lang, "chip_archetype"))
    if activity.exemptions.global_viral_exemption > 0:
        chips.append(ui(lang, "chip_viral").format(val=f"{activity.exemptions.global_viral_exemption:.2f}"))
    if activity.exemptions.ci_mirror_exempt:
        chips.append(ui(lang, "chip_ci"))
    chips.extend(tag.replace("_", " ").replace("-", " ").capitalize() for tag in activity.exemptions.archetype_tags)
    chips_html = ""
    if chips:
        rendered = "".join(f'<span class="badge tone-info">{_esc(tag)}</span>' for tag in chips)
        chips_html = f'<div class="chip-row">{rendered}</div>'

    abstain_html = ""
    if activity.abstain_reasons:
        items = "".join(
            f"<li>{_esc(zh_abstain_reason(reason) if lang == 'zh' else _sanitize_prose(reason))}</li>"
            for reason in activity.abstain_reasons
        )
        abstain_html = (
            f'<div class="callout"><strong>{_esc(ui(lang, "abstain_title"))}</strong>'
            f'<ul class="clean">{items}</ul></div>'
        )

    return (
        f'<section class="plate" aria-label="{_esc(ui(lang, "act_title"))}">'
        f'<div class="plate-head"><div><h2 class="plate-title">{_esc(ui(lang, "act_title"))}</h2>'
        f'<p class="plate-sub">{ui(lang, "act_sub")}</p></div>'
        f'<span class="badge {tone_cls}"><span class="dot {dot_cls}"></span>{_esc(_human_verdict(activity.verdict, lang))}</span></div>'
        '<div class="hero-metric">'
        f'<div class="hero-figure">{_esc(hero_val)}</div>'
        f'<div class="hero-caption">{_esc(total_caption)}</div></div>'
        f'{_render_ci_track(organic)}'
        '<div class="stats-strip">'
        f'<div><div class="stat-label">{_esc(ui(lang, "stat_conf"))}</div><div class="stat-val">{activity.anomaly_confidence:.2f}</div></div>'
        f'<div><div class="stat-label">{_esc(ui(lang, "stat_corr"))}</div><div class="stat-val">{activity.corroborating_families} / 4</div></div>'
        f'<div><div class="stat-label">{_esc(ui(lang, "stat_quar"))}</div><div class="stat-val">{_esc(quarantined_text)}</div></div>'
        f'<div><div class="stat-label">{_esc(ui(lang, "stat_cov"))}</div><div class="stat-val">{activity.coverage_ratio:.0%}</div></div>'
        '</div>'
        f'{chips_html}{abstain_html}'
        '</section>'
    )


def _render_safety_plate(risk: InstallationRiskReport, lang: ReportLang = "en") -> str:
    tone_cls, dot_cls = _safety_tone(risk.verdict)
    complete_label = ui(lang, "saf_complete") if risk.inspection_complete else ui(lang, "saf_truncated")
    complete_tone = "tone-ok" if risk.inspection_complete else "tone-warn"
    fill_color = _risk_bar_color(risk.risk_score)
    hero_cls = "risk-ink" if risk.verdict in ("Block", "Review") else ("amber-ink" if risk.verdict == "Caution" else "pine-ink")
    clamped_score = min(100, max(0, risk.risk_score))
    return (
        f'<section class="plate" aria-label="{_esc(ui(lang, "saf_title"))}">'
        f'<div class="plate-head"><div><h2 class="plate-title">{_esc(ui(lang, "saf_title"))}</h2>'
        f'<p class="plate-sub">{_esc(ui(lang, "saf_sub"))}</p></div>'
        f'<span class="badge {tone_cls}"><span class="dot {dot_cls}"></span>{_esc(_human_safety_verdict(risk.verdict, lang))}</span></div>'
        '<div class="hero-metric">'
        f'<div class="hero-figure {hero_cls}">{risk.risk_score}</div>'
        f'<div class="hero-caption">{_esc(ui(lang, "saf_caption"))}</div></div>'
        f'<div class="meter" role="progressbar" aria-valuenow="{clamped_score}" aria-valuemin="0" aria-valuemax="100">'
        f'<div class="meter-fill" style="width:{clamped_score}%;background:{fill_color}"></div>'
        '<div class="meter-tick" style="left:15%"></div>'
        '<div class="meter-tick" style="left:40%"></div>'
        '<div class="meter-tick" style="left:70%"></div></div>'
        '<div class="stats-strip three">'
        f'<div><div class="stat-label">{_esc(ui(lang, "saf_files"))}</div><div class="stat-val">{risk.files_scanned}</div></div>'
        f'<div><div class="stat-label">{_esc(ui(lang, "saf_findings"))}</div><div class="stat-val">{len(risk.findings)}</div></div>'
        f'<div><div class="stat-label">{_esc(ui(lang, "saf_inspection"))}</div>'
        f'<div class="stat-val" style="font-size:13px"><span class="badge {complete_tone}">{_esc(complete_label)}</span></div></div>'
        '</div>'
        f'<div class="callout">{_esc(ui(lang, "saf_callout"))}</div>'
        '</section>'
    )


def _resolve_wave_for_day(day: str, waves: Sequence[WaveSummary]) -> WaveSummary | None:
    best: WaveSummary | None = None
    for wave in waves:
        if wave.start_date <= day <= wave.end_date:
            if best is None or wave.quarantined and not best.quarantined or wave.p_anom > best.p_anom:
                best = wave
    return best


def _wave_fill_style(wave: WaveSummary) -> tuple[str, str]:
    if wave.quarantined:
        return "#c2410c", "0.14"
    if wave.exemption_factor >= 0.5:
        return "#1d4ed8", "0.10"
    return "#52606d", "0.11"


def _wave_status_label(wave: WaveSummary, lang: ReportLang = "en") -> str:
    if wave.quarantined:
        return ui(lang, "ws_quar")
    if wave.exemption_factor >= 0.5:
        return ui(lang, "ws_viral")
    if wave.external_burst_possible:
        return ui(lang, "ws_burst")
    return ui(lang, "ws_flagged")


def _build_star_points(
    ordered: Sequence[DailyCount],
    waves: Sequence[WaveSummary],
    bounds: _PlotBounds,
    median_val: float,
    lang: ReportLang = "en",
) -> list[_StarPoint]:
    counts = [max(0, entry.count) for entry in ordered]
    peak = max(counts) if max(counts) > 0 else 1
    span = max(1, len(counts) - 1)
    baseline_cap = max(1, round(median_val))

    points: list[_StarPoint] = []
    for idx, entry in enumerate(ordered):
        count = max(0, entry.count)
        wave = _resolve_wave_for_day(entry.date, waves)
        organic_val = min(count, baseline_cap) if (wave is not None and wave.quarantined) else count
        x = bounds.left + (bounds.width / 2 if len(counts) == 1 else (idx / span) * bounds.width)
        y = bounds.top + bounds.height - (count / peak) * bounds.height
        y_org = bounds.top + bounds.height - (organic_val / peak) * bounds.height
        points.append(
            _StarPoint(
                date=entry.date,
                count=count,
                organic=organic_val,
                x=round(x, 2),
                y=round(y, 2),
                y_org=round(y_org, 2),
                wave_id=wave.wave_id if wave is not None else "",
                p_anom=round(wave.p_anom, 4) if wave is not None else 0.0,
                status=_wave_status_label(wave, lang) if wave is not None else ui(lang, "ws_org"),
            )
        )
    return points


def _wave_bands_svg(dates: list[str], waves: Sequence[WaveSummary], bounds: _PlotBounds) -> str:
    if not dates or not waves:
        return ""
    span = max(1, len(dates) - 1)
    bar_unit = bounds.width / max(1, len(dates))
    rects: list[str] = []
    for wave in waves:
        start_idx = next((idx for idx, day in enumerate(dates) if day >= wave.start_date), 0)
        end_idx = next((idx for idx in range(len(dates) - 1, -1, -1) if dates[idx] <= wave.end_date), len(dates) - 1)
        if end_idx < start_idx:
            continue
        x_start = bounds.left + (start_idx / span) * bounds.width - bar_unit * 0.25 if len(dates) > 1 else bounds.left
        x_end = bounds.left + (end_idx / span) * bounds.width + bar_unit * 0.25 if len(dates) > 1 else bounds.left + bounds.width
        x_clamped = max(bounds.left, x_start)
        width = max(5.0, min(bounds.left + bounds.width, x_end) - x_clamped)
        fill, opacity = _wave_fill_style(wave)
        title = _esc(f"{wave.wave_id}: {wave.start_date}..{wave.end_date} (+{wave.excess_stars:,}, P={wave.p_anom:.2f})")
        rects.append(
            f'<g class="wave-band"><rect x="{x_clamped:.1f}" y="{bounds.top:.1f}" '
            f'width="{width:.1f}" height="{bounds.height:.1f}" fill="{fill}" fill-opacity="{opacity}">'
            f'<title>{title}</title></rect>'
            f'<line x1="{x_clamped:.1f}" y1="{bounds.top:.1f}" x2="{x_clamped:.1f}" y2="{bounds.top + bounds.height:.1f}" '
            f'stroke="{fill}" stroke-opacity="0.45" stroke-width="1"/>'
            f'<text x="{x_clamped + width / 2:.1f}" y="{bounds.top - 6:.1f}" text-anchor="middle" '
            f'fill="{fill}" font-size="10" font-weight="600">{_esc(wave.wave_id)}</text></g>'
        )
    return "".join(rects)


def _format_axis_tick(val: int) -> str:
    if val >= 1_000_000:
        return f"{val / 1_000_000:.1f}M"
    if val >= 10_000:
        return f"{val / 1_000:.1f}k"
    return f"{val:,}"


def _render_daily_stars_section(
    repo: str,
    daily_stars: Sequence[DailyCount],
    waves: Sequence[WaveSummary],
    *,
    static_export: bool,
    lang: ReportLang = "en",
) -> tuple[str, str]:
    width, height = 980, 268
    bounds = _PlotBounds(left=68.0, top=30.0, width=width - 92.0, height=height - 68.0)
    suffix = "" if lang == "en" else f"-{lang}"
    svg_id = f"star-tomography-svg{suffix}"
    data_id = f"star-series-data{suffix}"
    dl_id = f"download-star-svg{suffix}"

    controls = ""
    if not static_export and daily_stars:
        controls = (
            '<div class="controls-bar">'
            '<div class="seg-group" role="group" aria-label="Star chart overlay mode">'
            '<button type="button" class="seg-btn" data-star-mode="overlay" aria-pressed="true">'
            f'{_esc(ui(lang, "btn_overlay"))}</button>'
            '<button type="button" class="seg-btn" data-star-mode="baseline" aria-pressed="false">'
            f'{_esc(ui(lang, "btn_baseline"))}</button></div>'
            f'<button type="button" class="action-btn" id="{dl_id}" data-download-star-svg="1">'
            f'{_esc(ui(lang, "btn_download_svg"))}</button>'
            '</div>'
        )

    if not daily_stars:
        svg = (
            f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{_esc(ui(lang, "stars_title"))}">'
            f'<rect x="{bounds.left}" y="{bounds.top}" width="{bounds.width}" height="{bounds.height}" '
            'fill="#f7f8fa" stroke="#d8dee6"/>'
            f'<text x="{width / 2:.1f}" y="{height / 2:.1f}" text-anchor="middle" fill="#52606d" font-size="13">'
            f'{_esc(ui(lang, "stars_empty"))}</text></svg>'
        )
        return (
            '<section class="plate"><div class="plate-head"><div>'
            f'<h2 class="plate-title">{_esc(ui(lang, "stars_title"))}</h2>'
            f'<p class="plate-sub">{_esc(ui(lang, "stars_sub_empty"))}</p>'
            f'</div></div>{svg}</section>',
            "",
        )

    ordered = sorted(daily_stars, key=lambda entry: entry.date)
    dates = [entry.date for entry in ordered]
    counts = [max(0, entry.count) for entry in ordered]
    peak = max(counts) if max(counts) > 0 else 1
    median_val = float(statistics.median(counts))
    points = _build_star_points(ordered, waves, bounds, median_val, lang)

    def y_pos(val: float) -> float:
        return bounds.top + bounds.height - (val / peak) * bounds.height

    baseline_y = bounds.top + bounds.height
    raw_line = " ".join(f"{pt.x:.1f},{pt.y:.1f}" for pt in points)
    raw_area = f"{points[0].x:.1f},{baseline_y:.1f} {raw_line} {points[-1].x:.1f},{baseline_y:.1f}"
    org_line = " ".join(f"{pt.x:.1f},{pt.y_org:.1f}" for pt in points)
    org_area = f"{points[0].x:.1f},{baseline_y:.1f} {org_line} {points[-1].x:.1f},{baseline_y:.1f}"
    median_y = y_pos(median_val)
    bands = _wave_bands_svg(dates, waves, bounds)

    grid_lines = "".join(
        f'<line x1="{bounds.left}" y1="{y_pos(tick):.1f}" x2="{bounds.left + bounds.width}" y2="{y_pos(tick):.1f}" '
        'stroke="#e7ecf2" stroke-width="1"/>'
        f'<text x="{bounds.left - 10}" y="{y_pos(tick) + 4:.1f}" text-anchor="end" fill="#52606d" font-size="11">{_format_axis_tick(tick)}</text>'
        for tick in (0, peak // 2, peak)
    )
    tick_indices = sorted({0, len(dates) // 4, len(dates) // 2, (3 * len(dates)) // 4, len(dates) - 1})
    x_labels = "".join(
        f'<text x="{points[idx].x:.1f}" y="{height - 14}" '
        f'text-anchor="{"start" if idx == 0 else ("end" if idx == len(dates) - 1 else "middle")}" '
        f'fill="#52606d" font-size="11">{_esc(dates[idx])}</text>'
        for idx in tick_indices
    )
    interactive_overlay = ""
    json_script = ""
    if not static_export:
        interactive_overlay = (
            f'<line class="star-crosshair" x1="0" y1="{bounds.top:.1f}" x2="0" y2="{baseline_y:.1f}" '
            'stroke="#14191f" stroke-opacity="0.35" stroke-dasharray="3 3" stroke-width="1" visibility="hidden"/>'
            '<circle class="star-marker" cx="0" cy="0" r="4.5" fill="#1d4ed8" stroke="#ffffff" stroke-width="1.5" visibility="hidden"/>'
            f'<rect class="star-hit-layer" x="{bounds.left:.1f}" y="{bounds.top:.1f}" '
            f'width="{bounds.width:.1f}" height="{bounds.height:.1f}" fill="transparent" style="cursor:crosshair"/>'
        )
        payload = {
            "filename": f"{_slug_filename(repo)}-star-tomography{suffix}",
            "bounds": {"left": bounds.left, "width": bounds.width},
            "labels": {
                "daily": ui(lang, "tip_daily"),
                "base": ui(lang, "tip_base"),
                "wave": ui(lang, "tip_wave"),
                "status": ui(lang, "tip_status"),
                "orgDay": ui(lang, "tip_org_day"),
            },
            "points": [
                {
                    "date": pt.date,
                    "count": pt.count,
                    "organic": pt.organic,
                    "x": pt.x,
                    "y": pt.y,
                    "yOrg": pt.y_org,
                    "waveId": pt.wave_id,
                    "pAnom": pt.p_anom,
                    "status": pt.status,
                }
                for pt in points
            ],
        }
        json_script = f'<script type="application/json" id="{data_id}">{_safe_json_for_script(payload)}</script>'

    svg = (
        f'<svg id="{svg_id}" data-star-chart="{data_id}" class="chart" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{_esc(ui(lang, "stars_title"))}">'
        f'<rect x="{bounds.left}" y="{bounds.top}" width="{bounds.width}" height="{bounds.height}" fill="#ffffff"/>'
        f'{grid_lines}{bands}'
        f'<line x1="{bounds.left}" y1="{median_y:.1f}" x2="{bounds.left + bounds.width}" y2="{median_y:.1f}" '
        'stroke="#52606d" stroke-dasharray="4 4" stroke-width="1"/>'
        f'<g class="raw-layer"><polygon points="{raw_area}" fill="#1d4ed8" fill-opacity="0.08"/>'
        f'<polyline points="{raw_line}" fill="none" stroke="#1d4ed8" stroke-width="2" stroke-linejoin="round"/></g>'
        f'<g class="organic-layer"><polygon points="{org_area}" fill="#15803d" fill-opacity="0.11"/>'
        f'<polyline points="{org_line}" fill="none" stroke="#15803d" stroke-width="2" stroke-linejoin="round"/></g>'
        f'<line x1="{bounds.left}" y1="{baseline_y}" x2="{bounds.left + bounds.width}" y2="{baseline_y}" stroke="#94a3b8" stroke-width="1"/>'
        f'{x_labels}{interactive_overlay}</svg>'
    )
    legend = (
        '<div class="legend-strip">'
        f'<span class="swatch-item"><span class="swatch-line"></span>{_esc(ui(lang, "leg_obs_stars"))}</span>'
        f'<span class="swatch-item"><span class="swatch-dash"></span>{_esc(ui(lang, "leg_median"))}</span>'
        f'<span class="swatch-item"><span class="swatch-box" style="background:rgba(194,65,12,0.22)"></span>{_esc(ui(lang, "leg_quar"))}</span>'
        f'<span class="swatch-item"><span class="swatch-box" style="background:rgba(29,78,216,0.16)"></span>{_esc(ui(lang, "leg_viral"))}</span>'
        f'<span class="swatch-item"><span class="swatch-box" style="background:rgba(82,96,109,0.18)"></span>{_esc(ui(lang, "leg_retained"))}</span>'
        '</div>'
    )
    badge_text = ui(lang, "stars_badge").format(days=len(ordered), waves=len(waves))
    html_block = (
        '<section class="plate">'
        f'<div class="plate-head"><div><h2 class="plate-title">{_esc(ui(lang, "stars_title"))}</h2>'
        f'<p class="plate-sub">{_esc(ui(lang, "stars_sub"))}</p></div>'
        f'<span class="badge tone-neutral">{_esc(badge_text)}</span></div>'
        f'{controls}<div class="chart-stage">{svg}</div>{legend}</section>'
    )
    return html_block, json_script


def _parse_iso_date(raw: str) -> dt.date | None:
    if len(raw) < 10:
        return None
    try:
        return dt.date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _detect_display_blackouts(ordered: Sequence[DailyCount]) -> set[str]:
    values = [max(0, entry.count) for entry in ordered]
    parsed_dates = [_parse_iso_date(entry.date) for entry in ordered]
    weekday_vals = [val for val, day in zip(values, parsed_dates) if day is not None and day.weekday() < 5]
    weekend_vals = [val for val, day in zip(values, parsed_dates) if day is not None and day.weekday() >= 5]
    weekend_ratio = None
    if weekday_vals and weekend_vals:
        wk_med = float(statistics.median(weekday_vals))
        if wk_med > 0:
            weekend_ratio = float(statistics.median(weekend_vals)) / wk_med

    blackouts: set[str] = set()
    length = len(values)
    for idx in range(length):
        day = parsed_dates[idx]
        if day is not None and day.weekday() >= 5 and weekend_ratio is not None and weekend_ratio < 0.50:
            continue
        neighbors = values[max(0, idx - 3) : idx] + values[idx + 1 : min(length, idx + 4)]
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
        rebound = values[idx + 1 : min(length, idx + 3)]
        if rebound and max(rebound) > _BLACKOUT_REBOUND_RATIO * max(1, values[idx]):
            blackouts.add(ordered[idx].date)
    return blackouts


def _render_single_package_svg(
    pkg: PackageTelemetry,
    idx_num: int,
    release_days: set[str],
    *,
    static_export: bool,
    lang: ReportLang = "en",
) -> tuple[str, str]:
    ordered = sorted(pkg.daily_downloads, key=lambda entry: entry.date)
    counts = [max(0, entry.count) for entry in ordered]
    peak = max(counts) if max(counts) > 0 else 1
    blackouts = _detect_display_blackouts(ordered)

    width, height = 980, 196
    bounds = _PlotBounds(left=68.0, top=22.0, width=width - 92.0, height=height - 56.0)
    span = max(1, len(ordered) - 1)
    bar_w = bounds.width / max(1, len(ordered))

    def x_pos(idx: int) -> float:
        return bounds.left + (bounds.width / 2 if len(ordered) == 1 else (idx / span) * bounds.width)

    def y_pos(val: float) -> float:
        return bounds.top + bounds.height - (val / peak) * bounds.height

    weekend_rects: list[str] = []
    release_ticks: list[str] = []
    cliff_marks: list[str] = []
    points_json: list[dict[str, Any]] = []
    poly_pts: list[str] = []
    cliff_text = _esc(ui(lang, "cliff_label"))
    for idx, entry in enumerate(ordered):
        x = x_pos(idx)
        y = y_pos(max(0, entry.count))
        poly_pts.append(f"{x:.1f},{y:.1f}")
        parsed = _parse_iso_date(entry.date)
        is_weekend = parsed is not None and parsed.weekday() >= 5
        if is_weekend:
            rx = max(bounds.left, x - bar_w * 0.45)
            rw = min(bounds.left + bounds.width, x + bar_w * 0.45) - rx
            weekend_rects.append(
                f'<rect x="{rx:.1f}" y="{bounds.top:.1f}" width="{max(2.0, rw):.1f}" '
                f'height="{bounds.height:.1f}" fill="#edf1f7"/>'
            )
        is_rel = entry.date in release_days
        if is_rel:
            release_ticks.append(
                f'<line x1="{x:.1f}" y1="{bounds.top:.1f}" x2="{x:.1f}" y2="{bounds.top + bounds.height:.1f}" '
                'stroke="#15803d" stroke-dasharray="2 3" stroke-width="1"/>'
                f'<circle cx="{x:.1f}" cy="{bounds.top + 4:.1f}" r="2.5" fill="#15803d"/>'
            )
        is_blackout = entry.date in blackouts
        if is_blackout:
            label_y = y + 16 if y < bounds.top + 22 else max(bounds.top + 12, y - 11)
            cliff_marks.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5.5" fill="#ffffff" stroke="#b91c1c" stroke-width="2.2"/>'
                f'<text x="{x:.1f}" y="{label_y:.1f}" text-anchor="middle" '
                'fill="#b91c1c" stroke="#ffffff" stroke-width="3" paint-order="stroke" '
                f'font-size="10" font-weight="700">{cliff_text}</text>'
            )
        points_json.append(
            {
                "date": entry.date,
                "count": max(0, entry.count),
                "x": round(x, 2),
                "y": round(y, 2),
                "weekend": is_weekend,
                "release": is_rel,
                "blackout": is_blackout,
            }
        )

    baseline_y = bounds.top + bounds.height
    line_str = " ".join(poly_pts)
    area_str = f"{x_pos(0):.1f},{baseline_y:.1f} {line_str} {x_pos(len(ordered) - 1):.1f},{baseline_y:.1f}"
    grid_lines = "".join(
        f'<line x1="{bounds.left}" y1="{y_pos(tick):.1f}" x2="{bounds.left + bounds.width}" y2="{y_pos(tick):.1f}" '
        'stroke="#e7ecf2" stroke-width="1"/>'
        f'<text x="{bounds.left - 10}" y="{y_pos(tick) + 4:.1f}" text-anchor="end" fill="#52606d" font-size="11">{_format_axis_tick(tick)}</text>'
        for tick in (0, peak // 2, peak)
    )
    mid_idx = len(ordered) // 2
    x_labels = (
        f'<text x="{bounds.left}" y="{height - 12}" text-anchor="start" fill="#52606d" font-size="11">{_esc(ordered[0].date)}</text>'
        f'<text x="{x_pos(mid_idx):.1f}" y="{height - 12}" text-anchor="middle" fill="#52606d" font-size="11">{_esc(ordered[mid_idx].date)}</text>'
        f'<text x="{bounds.left + bounds.width}" y="{height - 12}" text-anchor="end" fill="#52606d" font-size="11">{_esc(ordered[-1].date)}</text>'
    )
    suffix = "" if lang == "en" else f"-{lang}"
    svg_id = f"pkg-chart-{idx_num}{suffix}"
    interactive = ""
    script_tag = ""
    if not static_export:
        interactive = (
            f'<line class="pkg-crosshair" x1="0" y1="{bounds.top:.1f}" x2="0" y2="{baseline_y:.1f}" '
            'stroke="#14191f" stroke-opacity="0.35" stroke-dasharray="3 3" stroke-width="1" visibility="hidden"/>'
            '<circle class="pkg-marker" cx="0" cy="0" r="4" fill="#14191f" stroke="#ffffff" stroke-width="1.5" visibility="hidden"/>'
            f'<rect class="pkg-hit-layer" x="{bounds.left:.1f}" y="{bounds.top:.1f}" '
            f'width="{bounds.width:.1f}" height="{bounds.height:.1f}" fill="transparent" style="cursor:crosshair"/>'
        )
        script_tag = (
            f'<script type="application/json" id="{svg_id}-data">'
            f'{_safe_json_for_script({"pkg": pkg.package_name, "eco": pkg.ecosystem, "bounds": {"left": bounds.left, "width": bounds.width}, "labels": {"dl": ui(lang, "tip_dl"), "weekend": ui(lang, "tip_weekend"), "weekday": ui(lang, "tip_weekday"), "release": ui(lang, "tip_release"), "blackout": ui(lang, "tip_blackout")}, "points": points_json})}'
            '</script>'
        )

    svg = (
        f'<svg class="chart" data-pkg-svg="{svg_id}" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="Daily downloads for {_esc(pkg.package_name)}">'
        f'{"".join(weekend_rects)}{grid_lines}{"".join(release_ticks)}'
        f'<polygon points="{area_str}" fill="#1d4ed8" fill-opacity="0.06"/>'
        f'<polyline points="{line_str}" fill="none" stroke="#1d4ed8" stroke-width="1.8" stroke-linejoin="round"/>'
        f'{"".join(cliff_marks)}'
        f'<line x1="{bounds.left}" y1="{baseline_y}" x2="{bounds.left + bounds.width}" y2="{baseline_y}" stroke="#94a3b8" stroke-width="1"/>'
        f'{x_labels}{interactive}</svg>'
    )
    meta = ui(lang, "pkg_meta").format(
        dep=f"{pkg.dependents_count:,}",
        mir=ui(lang, "yes") if pkg.mirrors_excluded else ui(lang, "no"),
        cliffs=len(blackouts),
    )
    block = (
        '<div class="pkg-block">'
        '<div class="pkg-meta">'
        f'<div class="pkg-title">{_esc(pkg.ecosystem)}:{_esc(pkg.package_name)}</div>'
        f'<div class="pkg-stats">{_esc(meta)}</div></div>'
        f'{svg}</div>'
    )
    return block, script_tag


def _render_packages_section(
    snapshot: RepoSnapshot | None,
    *,
    static_export: bool,
    lang: ReportLang = "en",
) -> tuple[str, str]:
    if snapshot is None:
        return "", ""
    with_series = [pkg for pkg in snapshot.packages if pkg.daily_downloads][:3]
    if not with_series:
        return "", ""
    snapshot_releases = {rel.published_at[:10] for rel in snapshot.releases if len(rel.published_at) >= 10}
    blocks: list[str] = []
    scripts: list[str] = []
    for idx, pkg in enumerate(with_series):
        rel_days = snapshot_releases | {raw[:10] for raw in pkg.release_dates if len(raw) >= 10}
        block, script = _render_single_package_svg(pkg, idx, rel_days, static_export=static_export, lang=lang)
        blocks.append(block)
        if script:
            scripts.append(script)
    legend = (
        '<div class="legend-strip">'
        f'<span class="swatch-item"><span class="swatch-line"></span>{_esc(ui(lang, "leg_pkg_dl"))}</span>'
        f'<span class="swatch-item"><span class="swatch-box" style="background:#edf1f7"></span>{_esc(ui(lang, "leg_weekend"))}</span>'
        f'<span class="swatch-item"><span class="swatch-dash" style="border-top-color:#15803d"></span>{_esc(ui(lang, "leg_release"))}</span>'
        f'<span class="swatch-item"><span class="swatch-ring"></span>{_esc(ui(lang, "leg_blackout"))}</span>'
        '</div>'
    )
    section = (
        '<section class="plate">'
        f'<div class="plate-head"><div><h2 class="plate-title">{_esc(ui(lang, "pkg_title"))}</h2>'
        f'<p class="plate-sub">{_esc(ui(lang, "pkg_sub"))}</p>'
        '</div></div>'
        f'<div class="pkg-stack">{"".join(blocks)}</div>{legend}</section>'
    )
    return section, "".join(scripts)


def _render_family_bars_svg(families: dict[str, SignalFamilyResult], lang: ReportLang = "en") -> str:
    width, row_h, top = 980, 48, 30
    left, right = 196.0, 224.0
    bar_max_w = width - left - right
    height = top + row_h * len(_FAMILY_ORDER) + 24
    threshold_x = left + 0.45 * bar_max_w
    pat_id = f"exempt-hatch-{lang}"

    hatch = (
        f'<defs><pattern id="{pat_id}" width="8" height="8" patternUnits="userSpaceOnUse" '
        'patternTransform="rotate(45)">'
        '<rect width="8" height="8" fill="#f0f2f5"/>'
        '<line x1="0" y1="0" x2="0" y2="8" stroke="#94a3b8" stroke-width="2"/></pattern></defs>'
    )
    rows: list[str] = []
    for idx, name in enumerate(_FAMILY_ORDER):
        family = families.get(name)
        y_center = top + idx * row_h + 20
        label = zh_family_label(name) if lang == "zh" else _FAMILY_LABELS[name]
        rows.append(
            f'<text x="{left - 14}" y="{y_center + 4}" text-anchor="end" fill="#14191f" font-size="13" font-weight="600">'
            f'{_esc(label)}</text>'
        )
        if family is None or family.score is None:
            status_text = family.status if family is not None else "unavailable"
            if status_text == "exempted":
                rows.append(
                    f'<rect x="{left}" y="{y_center - 11}" width="{bar_max_w}" height="22" '
                    f'fill="url(#{pat_id})" stroke="#cbd5e1" stroke-width="1"/>'
                )
            else:
                rows.append(
                    f'<rect x="{left}" y="{y_center - 11}" width="{bar_max_w}" height="22" '
                    'fill="#f7f8fa" stroke="#cbd5e1" stroke-dasharray="4 3" stroke-width="1"/>'
                )
            rows.append(
                f'<text x="{left + bar_max_w + 14}" y="{y_center + 4}" fill="#52606d" font-size="12">'
                f'n/a ({_esc(_human_status(status_text, lang))})</text>'
            )
            continue

        rows.append(f'<rect x="{left}" y="{y_center - 11}" width="{bar_max_w}" height="22" fill="#f0f2f5"/>')
        bar_w = max(2.0, family.score * bar_max_w)
        if family.score >= 0.75:
            color = "#b91c1c"
        elif family.score >= 0.45:
            color = "#c2410c"
        else:
            color = "#15803d"
        rows.append(f'<rect x="{left}" y="{y_center - 11}" width="{bar_w:.1f}" height="22" fill="{color}"/>')
        rows.append(
            f'<text x="{left + bar_max_w + 14}" y="{y_center + 4}" fill="#14191f" font-size="12" font-weight="600">'
            f'{family.score:.2f} · {_esc(_human_status(family.status, lang))} ({family.coverage:.0%})</text>'
        )

    axis_bottom = top + row_h * len(_FAMILY_ORDER)
    return (
        f'<svg class="chart" viewBox="0 0 {width} {height}" role="img" aria-label="{_esc(ui(lang, "fam_title"))}">'
        f'{hatch}'
        f'<text x="{left}" y="16" fill="#52606d" font-size="11">0.00</text>'
        f'<text x="{threshold_x:.1f}" y="16" text-anchor="middle" fill="#c2410c" font-size="11" font-weight="600">{_esc(ui(lang, "fam_gate"))}</text>'
        f'<text x="{left + bar_max_w}" y="16" text-anchor="end" fill="#52606d" font-size="11">1.00</text>'
        f'{"".join(rows)}'
        f'<line x1="{threshold_x:.1f}" y1="{top - 4}" x2="{threshold_x:.1f}" y2="{axis_bottom}" '
        'stroke="#c2410c" stroke-dasharray="4 3" stroke-width="1.5"/>'
        '</svg>'
    )


def _render_waves_table(waves: Sequence[WaveSummary], lang: ReportLang = "en") -> str:
    if not waves:
        return ""
    kind_labels = {
        "spike": ui(lang, "kind_spike"),
        "drip_plateau": ui(lang, "kind_drip"),
        "mixed": ui(lang, "kind_mixed"),
    }
    rows = []
    for wave in waves:
        isolation = (
            f'<span class="badge tone-risk">{_esc(ui(lang, "wave_quarantined"))}</span>'
            if wave.quarantined
            else f'<span class="badge tone-neutral">{_esc(ui(lang, "wave_retained"))}</span>'
        )
        burst = (
            f' <span class="badge tone-warn">{_esc(ui(lang, "wave_ext_burst"))}</span>'
            if wave.external_burst_possible
            else ""
        )
        rows.append(
            "<tr>"
            f'<td class="mono">{_esc(wave.wave_id)}</td>'
            f'<td class="mono">{_esc(wave.start_date)} {_esc(ui(lang, "to_sep"))} {_esc(wave.end_date)}</td>'
            f'<td>{_esc(kind_labels.get(wave.kind, wave.kind))}</td>'
            f'<td class="num">{wave.excess_stars:,}</td>'
            f'<td class="num">{wave.p_anom:.2f}</td>'
            f'<td class="num">{wave.exemption_factor:.2f}</td>'
            f'<td>{isolation}{burst}</td>'
            "</tr>"
        )
    return (
        '<section class="plate"><div class="plate-head"><div>'
        f'<h2 class="plate-title">{_esc(ui(lang, "waves_title"))}</h2>'
        f'<p class="plate-sub">{_esc(ui(lang, "waves_sub"))}</p>'
        '</div></div>'
        f'<table><thead><tr><th>{_esc(ui(lang, "th_wave"))}</th><th>{_esc(ui(lang, "th_window"))}</th>'
        f'<th>{_esc(ui(lang, "th_type"))}</th><th class="num">{_esc(ui(lang, "th_excess"))}</th>'
        f'<th class="num">{ui(lang, "th_panom")}</th><th class="num">{_esc(ui(lang, "th_exemption"))}</th>'
        f'<th>{_esc(ui(lang, "th_isolation"))}</th>'
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table></section>'
    )


def _render_safety_findings_panel(risk: InstallationRiskReport, lang: ReportLang = "en") -> str:
    if not risk.findings:
        body = f'<div class="callout ok">{_esc(ui(lang, "findings_ok"))}</div>'
    else:
        rows = "".join(
            "<tr>"
            f'<td class="mono">{_esc(finding.rule_id)}</td>'
            f'<td>{_esc(finding.category)}</td>'
            f'<td class="num">{finding.points}</td>'
            f'<td><span class="badge {"tone-risk" if finding.critical else "tone-warn"}">'
            f'{_esc(ui(lang, "sev_critical") if finding.critical else ui(lang, "sev_warning"))}</span></td>'
            f'<td class="mono">{_esc(finding.file)}:{finding.line}</td>'
            f'<td><code>{_esc(finding.snippet_redacted)}</code></td>'
            "</tr>"
            for finding in risk.findings
        )
        body = (
            f'<table><thead><tr><th>{_esc(ui(lang, "th_rule"))}</th><th>{_esc(ui(lang, "th_category"))}</th>'
            f'<th class="num">{_esc(ui(lang, "th_pts"))}</th><th>{_esc(ui(lang, "th_severity"))}</th>'
            f'<th>{_esc(ui(lang, "th_location"))}</th><th>{_esc(ui(lang, "th_snippet"))}</th></tr></thead>'
            f'<tbody>{rows}</tbody></table>'
        )
    return (
        '<section class="plate"><div class="plate-head"><div>'
        f'<h2 class="plate-title">{_esc(ui(lang, "findings_title"))}</h2>'
        f'<p class="plate-sub">{_esc(ui(lang, "findings_sub"))}</p>'
        f'</div></div>{body}</section>'
    )


def _render_hr_questions_panel(questions: Sequence[str], lang: ReportLang = "en") -> str:
    if not questions:
        return ""
    items = "".join(
        f"<li>{_esc(translate_hr_question_zh(question) if lang == 'zh' else _sanitize_prose(question))}</li>"
        for question in questions
    )
    return (
        '<section class="plate"><div class="plate-head"><div>'
        f'<h2 class="plate-title">{_esc(ui(lang, "hr_title"))}</h2>'
        f'<p class="plate-sub">{_esc(ui(lang, "hr_sub"))}</p>'
        f'</div></div><ul class="clean">{items}</ul></section>'
    )


def _format_channel_items(entry: ChannelStatus) -> str:
    if entry.items == 0 and entry.status in ("restricted", "error", "skipped", "budget_exhausted"):
        return "—"
    return f"{entry.items:,}"


def _render_channels_table(channels: Sequence[ChannelStatus], lang: ReportLang = "en") -> str:
    if not channels:
        return ""
    rows = "".join(
        "<tr>"
        f'<td>{_esc(_human_channel(entry.channel, lang))}</td>'
        f'<td><span class="badge {_channel_tone(entry.status)}">{_esc(_human_status(entry.status, lang))}</span></td>'
        f'<td class="num">{_format_channel_items(entry)}</td>'
        f'<td>{_esc(_human_note(entry.note, lang))}</td>'
        "</tr>"
        for entry in channels
    )
    return (
        '<section class="plate"><div class="plate-head"><div>'
        f'<h2 class="plate-title">{_esc(ui(lang, "ch_title"))}</h2>'
        f'<p class="plate-sub">{_esc(ui(lang, "ch_sub"))}</p>'
        '</div></div>'
        f'<table><thead><tr><th>{_esc(ui(lang, "th_channel"))}</th><th>{_esc(ui(lang, "th_status"))}</th>'
        f'<th class="num">{_esc(ui(lang, "th_items"))}</th><th>{_esc(ui(lang, "th_notes"))}</th></tr></thead>'
        f'<tbody>{rows}</tbody></table></section>'
    )


def _render_sheet_pane(
    report: AuditReport,
    snapshot: RepoSnapshot | None,
    *,
    static_export: bool,
    lang: ReportLang,
) -> tuple[str, str]:
    activity = report.activity_assessment
    waves = activity.organic_estimate.waves if activity.organic_estimate is not None else []
    daily_stars = snapshot.daily_stars if snapshot is not None else []

    act_tone, act_dot = _activity_tone(activity.verdict)
    saf_tone, saf_dot = _safety_tone(report.installation_risk.verdict)

    masthead = (
        '<header class="masthead"><div>'
        f'<div class="instrument-id">{_reticle_mark_svg()}'
        f'<span>{_esc(ui(lang, "instrument_id"))}</span></div>'
        f'<h1>{_esc(report.repo)}</h1>'
        '<div class="meta-line">'
        f'<span>{_esc(ui(lang, "audit_mode"))}: <strong>{_esc(_human_mode(report.mode, lang))}</strong></span>'
        f'<span>{_esc(ui(lang, "generated"))}: {_esc(report.generated_at)}</span>'
        f'<span>{_esc(ui(lang, "schema"))}: {_esc(report.schema_version)}</span>'
        f'<span>{_esc(ui(lang, "api_budget"))}: {report.api_calls_used}/{report.api_calls_budget}</span>'
        '</div></div>'
        '<div class="verdict-plate" aria-label="Separated verdicts">'
        f'<div class="verdict-axis"><div class="axis-name">{_esc(ui(lang, "axis_activity"))}</div>'
        f'<div class="axis-value"><span class="badge {act_tone}"><span class="dot {act_dot}"></span>'
        f'{_esc(_human_verdict(activity.verdict, lang))}</span></div></div>'
        f'<div class="verdict-axis"><div class="axis-name">{_esc(ui(lang, "axis_safety"))}</div>'
        f'<div class="axis-value"><span class="badge {saf_tone}"><span class="dot {saf_dot}"></span>'
        f'{_esc(_human_safety_verdict(report.installation_risk.verdict, lang))}</span></div></div>'
        '</div></header>'
    )
    executive_plate = _render_executive_conclusion_plate(activity, report.installation_risk, lang)
    separation = (
        f'<div class="separation-note"><p><strong>{_esc(ui(lang, "sep_title"))}</strong> '
        f'{_esc(ui(lang, "sep_body"))}</p></div>'
    )
    stars_section, star_data_script = _render_daily_stars_section(
        report.repo, daily_stars, waves, static_export=static_export, lang=lang
    )
    pkg_section, pkg_data_script = _render_packages_section(snapshot, static_export=static_export, lang=lang)
    families_section = (
        '<section class="plate"><div class="plate-head"><div>'
        f'<h2 class="plate-title">{_esc(ui(lang, "fam_title"))}</h2>'
        f'<p class="plate-sub">{_esc(ui(lang, "fam_sub"))}</p>'
        f'</div></div>{_render_family_bars_svg(activity.families, lang)}</section>'
    )
    notice_body = zh_ethical_notice() if lang == "zh" else _sanitize_prose(report.ethical_notice)
    footer = (
        f'<footer class="notice"><p><strong>{_esc(ui(lang, "notice_title"))}</strong> '
        f'{_esc(notice_body)}</p></footer>'
    )
    body_html = (
        f'{masthead}{executive_plate}{separation}'
        f'<div class="telemetry-pair">{_render_activity_plate(activity, lang)}{_render_safety_plate(report.installation_risk, lang)}</div>'
        f'{stars_section}{pkg_section}{families_section}'
        f'{_render_waves_table(waves, lang)}'
        f'{_render_safety_findings_panel(report.installation_risk, lang)}'
        f'{_render_hr_questions_panel(report.hr_verification_questions, lang)}'
        f'{_render_channels_table(report.channel_status, lang)}'
        f'{footer}'
    )
    return body_html, f"{star_data_script}{pkg_data_script}"


def render_html_report(
    report: AuditReport,
    snapshot: RepoSnapshot | None = None,
    *,
    static_export: bool = False,
    lang: ReportLang = "en",
) -> str:
    """Render a self-contained offline HTML5 + inline SVG report (bilingual interactive or static preset)."""
    active_lang: ReportLang = "zh" if lang == "zh" else "en"
    html_lang_attr = "zh-CN" if active_lang == "zh" else "en"
    title_text = _esc(f"{ui(active_lang, 'title_prefix')}: {report.repo}")

    if static_export:
        sheet_inner, _ = _render_sheet_pane(report, snapshot, static_export=True, lang=active_lang)
        return (
            f'<!DOCTYPE html><html lang="{html_lang_attr}"><head>'
            '<meta charset="utf-8"/>'
            '<meta name="viewport" content="width=device-width, initial-scale=1"/>'
            f'<title>{title_text}</title>'
            f'<style>{_STYLES}</style>'
            f'</head><body class="static-export" data-lang="{active_lang}">'
            f'<main class="sheet">{sheet_inner}</main>'
            '</body></html>'
        )

    en_body, en_scripts = _render_sheet_pane(report, snapshot, static_export=False, lang="en")
    zh_body, zh_scripts = _render_sheet_pane(report, snapshot, static_export=False, lang="zh")
    en_pressed = "true" if active_lang == "en" else "false"
    zh_pressed = "true" if active_lang == "zh" else "false"
    lang_bar = (
        '<div class="lang-bar">'
        '<div class="seg-group" role="group" aria-label="Language">'
        f'<button type="button" class="seg-btn" data-lang-btn="en" aria-pressed="{en_pressed}">EN</button>'
        f'<button type="button" class="seg-btn" data-lang-btn="zh" aria-pressed="{zh_pressed}">中文</button>'
        '</div></div>'
    )
    tooltip_html = '<div id="geng-tooltip" class="tooltip" role="tooltip"></div>'
    scripts_html = f"{en_scripts}{zh_scripts}<script>{_INTERACTIVE_JS}</script>"

    return (
        f'<!DOCTYPE html><html lang="{html_lang_attr}"><head>'
        '<meta charset="utf-8"/>'
        '<meta name="viewport" content="width=device-width, initial-scale=1"/>'
        f'<title>{title_text}</title>'
        f'<style>{_STYLES}</style>'
        f'</head><body data-lang="{active_lang}">'
        f'<main class="sheet">{lang_bar}'
        f'<div class="lang-pane" data-lang-pane="en">{en_body}</div>'
        f'<div class="lang-pane" data-lang-pane="zh">{zh_body}</div>'
        '</main>'
        f'{tooltip_html}{scripts_html}</body></html>'
    )
