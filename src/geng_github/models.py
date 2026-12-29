"""Frozen data models shared across geng-github modules (DESIGN.md Section 5.2)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

AuditMode = Literal["unified", "skill-vetting", "hr-audit", "owner-selfcheck"]
ChannelState = Literal["ok", "restricted", "empty", "budget_exhausted", "error", "skipped"]
FamilyStatus = Literal["ok", "insufficient_data", "disabled", "exempted"]
ActivityVerdict = Literal[
    "Organic",
    "MixedSignals",
    "ElevatedAnomaly",
    "HighAnomaly",
    "ExternalBurstPossible",
    "Unclassified",
]
SafetyVerdict = Literal["Pass", "Caution", "Review", "Block"]

DEFAULT_ETHICAL_NOTICE = (
    "Statistical signals measure observable traffic patterns and static file risks; "
    "they do not attribute intent, authorship of external traffic, or individual merit."
)


@dataclass
class ChannelStatus:
    channel: str
    status: ChannelState
    items: int = 0
    note: str = ""


@dataclass
class DailyCount:
    date: str  # YYYY-MM-DD (UTC)
    count: int


@dataclass
class ActorProfile:
    actor_id: str
    created_at: str | None = None
    public_repos: int | None = None
    original_repos: int | None = None
    contributions_total: int | None = None
    is_deleted: bool = False
    starred_at: str | None = None
    starred_repos: list[str] = field(default_factory=list)
    starred_topics: dict[str, list[str]] = field(default_factory=dict)
    starred_repo_stars: dict[str, int] = field(default_factory=dict)
    bio: str | None = None
    source: str = "event"  # "event" | "fork" | "watcher" | "owner"


@dataclass
class CommitRecord:
    sha: str
    authored_at: str
    author_id: str
    message: str
    files: list[str] = field(default_factory=list)


@dataclass
class ReleaseRecord:
    tag_name: str
    published_at: str
    asset_downloads: int = 0


@dataclass
class PackageTelemetry:
    ecosystem: Literal["npm", "pypi", "github_releases"]
    package_name: str
    daily_downloads: list[DailyCount] = field(default_factory=list)
    peer_daily_median: list[DailyCount] = field(default_factory=list)
    release_dates: list[str] = field(default_factory=list)
    top_version_share: float | None = None
    dependents_count: int = 0
    mirrors_excluded: bool = False
    status: ChannelState = "ok"


@dataclass
class RepoSnapshot:
    repo: str
    fetched_at: str
    mode: AuditMode
    stars_total: int
    forks_count: int
    subscribers_count: int | None = None
    created_at: str | None = None
    pushed_at: str | None = None
    description: str = ""
    topics: list[str] = field(default_factory=list)
    file_paths: list[str] = field(default_factory=list)
    daily_stars: list[DailyCount] = field(default_factory=list)
    star_timestamps: list[str] = field(default_factory=list)
    timestamps_from_archive_only: bool = False
    actors: list[ActorProfile] = field(default_factory=list)
    commits: list[CommitRecord] = field(default_factory=list)
    releases: list[ReleaseRecord] = field(default_factory=list)
    external_issue_authors: int | None = None
    external_pr_authors: int | None = None
    diverged_forks: int | None = None
    workflow_matrix_jobs: int = 0
    external_catalysts: list[str] = field(default_factory=list)
    packages: list[PackageTelemetry] = field(default_factory=list)
    static_files: dict[str, str] = field(default_factory=dict)
    static_truncated: bool = False
    channels: list[ChannelStatus] = field(default_factory=list)
    api_calls_used: int = 0
    api_calls_budget: int = 30


@dataclass
class WaveSummary:
    wave_id: str
    start_date: str
    end_date: str
    kind: Literal["spike", "drip_plateau", "mixed"]
    excess_stars: int
    p_anom: float
    exemption_factor: float
    quarantined: bool
    external_burst_possible: bool = False


@dataclass
class OrganicEstimate:
    stars_total: int
    point_estimate: int | None
    ci_90_low: int
    ci_90_high: int
    quarantined_stars: int
    waves: list[WaveSummary] = field(default_factory=list)
    note: str = ""


@dataclass
class SignalFamilyResult:
    family: Literal["temporal", "actor", "package", "coupling"]
    score: float | None
    status: FamilyStatus
    coverage: float
    metrics: dict[str, float | int | bool | None] = field(default_factory=dict)
    evidence_ids: list[str] = field(default_factory=list)
    summary: str = ""

    def __post_init__(self) -> None:
        if self.score is not None:
            self.score = max(0.0, min(1.0, float(self.score)))


@dataclass
class SafetyFinding:
    rule_id: str
    category: str
    points: int
    critical: bool
    file: str
    line: int
    snippet_redacted: str


@dataclass
class InstallationRiskReport:
    verdict: SafetyVerdict
    risk_score: int
    inspection_complete: bool
    files_scanned: int
    findings: list[SafetyFinding] = field(default_factory=list)


@dataclass
class ExemptionResult:
    archetype_exempt: bool = False
    archetype_tags: list[str] = field(default_factory=list)
    mad_multiplier: float = 3.5
    suppress_fork_evasion: bool = False
    wave_exemptions: dict[str, float] = field(default_factory=dict)
    global_viral_exemption: float = 0.0
    ci_mirror_exempt: bool = False
    notes: list[str] = field(default_factory=list)


@dataclass
class ActivityAssessment:
    verdict: ActivityVerdict
    anomaly_confidence: float
    corroborating_families: int
    coverage_ratio: float
    abstain_reasons: list[str] = field(default_factory=list)
    organic_estimate: OrganicEstimate | None = None
    families: dict[str, SignalFamilyResult] = field(default_factory=dict)
    exemptions: ExemptionResult = field(default_factory=ExemptionResult)
    grade: str = "U"
    grade_label: str = "Unclassified"
    executive_summary: str = ""
    verdict_rationale: list[str] = field(default_factory=list)


@dataclass
class AuditReport:
    schema_version: str
    repo: str
    mode: AuditMode
    generated_at: str
    activity_assessment: ActivityAssessment
    installation_risk: InstallationRiskReport
    hr_verification_questions: list[str] = field(default_factory=list)
    channel_status: list[ChannelStatus] = field(default_factory=list)
    api_calls_used: int = 0
    api_calls_budget: int = 30
    ethical_notice: str = DEFAULT_ETHICAL_NOTICE
