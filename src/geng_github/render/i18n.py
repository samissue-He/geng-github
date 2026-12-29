"""Bilingual (English / Simplified Chinese) copy and labels for HTML/PNG reports."""

from __future__ import annotations

import re
from typing import Literal

from geng_github.models import ActivityAssessment, InstallationRiskReport

ReportLang = Literal["en", "zh"]

_FAMILY_LABELS_ZH = {
    "temporal": "时序节律",
    "actor": "账号结构",
    "package": "包下载遥测",
    "coupling": "工程互动耦合",
}
_FAMILY_ORDER = ("temporal", "actor", "package", "coupling")

_CHANNEL_LABELS_ZH = {
    "repo_meta": "仓库元数据",
    "stars_history": "每日 Star 历史",
    "events": "近期事件流",
    "forks": "Fork 列表",
    "watchers": "仓库 Watchers",
    "commits": "提交历史",
    "releases": "发版时间线",
    "issues_prs_forks": "Issue / PR 与 Fork",
    "owner_stargazers": "维护者 Star 列表",
    "reverse_starred": "账号共星图谱",
    "external_catalysts": "外部帖子与提及",
    "gh_archive": "GH Archive 历史",
    "registry_npm": "npm 下载量",
    "registry_pypi": "PyPI 下载量",
    "registry_github_releases": "GitHub Releases",
    "static_raw": "静态文本文件",
}

_STATUS_LABELS_ZH = {
    "ok": "可用",
    "empty": "无数据",
    "skipped": "已跳过",
    "restricted": "访问受限",
    "budget_exhausted": "触达预算上限",
    "insufficient_data": "样本不足",
    "exempted": "已豁免",
    "disabled": "未启用",
    "error": "不可用",
    "unavailable": "不可用",
}

_MODE_LABELS_ZH = {
    "unified": "统一审计",
    "skill-vetting": "技能审查",
    "hr-audit": "技术复核",
    "owner-selfcheck": "维护者自查",
}

_ACTIVITY_ZH: dict[str, tuple[str, str]] = {
    "Organic": ("自然有机", "C < 0.30"),
    "ExternalBurstPossible": ("可能为外部突发", "健康基线上的短期突发"),
    "MixedSignals": ("混合信号", "0.30–0.49 或 < 2 族达标"),
    "ElevatedAnomaly": ("显著异常", "0.50–0.74 且 ≥ 2 族达标"),
    "HighAnomaly": ("高度异常", "≥ 0.75 且 ≥ 2 族达标"),
    "Unclassified": ("样本不足弃权", "数据或覆盖率不足"),
}

_SAFETY_ZH: dict[str, tuple[str, str]] = {
    "Pass": ("通过", "0–14"),
    "Caution": ("留意", "15–39"),
    "Review": ("复核", "40–69 或扫描截断"),
    "Block": ("阻断", "≥ 70 或命中高危规则"),
}

_NOTE_ZH_MAP = {
    "cache_fresh": "命中本地热缓存",
    "cache_304": "校验未变更（HTTP 304）",
    "ok": "实时拉取",
    "budget_exhausted": "已跳过（达到 API 预算上限）",
    "owner-selfcheck + token only": "需维护者令牌（公开模式已跳过）",
    "2-query GraphQL batch": "批量 GraphQL 采样（2 次查询）",
    "2-query GraphQL batch (partial errors)": "批量 GraphQL 采样（含部分接口错误）",
    "GraphQL batch (lean fallback)": "批量 GraphQL 采样（降级精简查询）",
    "down-weighted (0.50)": "历史归档数据（0.50 权重）",
    "unrecognized_history_schema": "未识别的历史数据格式",
    "403 restricted": "访问受限（HTTP 403）",
    "404 non-admin": "需维护者权限（HTTP 404）",
    "no recent events": "近期无公开事件",
    "not triggered": "无需触发（无未豁免尖峰）",
    "no qualifying public posts": "未检出达标公开社区帖子",
    "public post APIs unreachable": "公开帖子接口暂不可达",
    "verified external catalyst(s)": "已核实外部帖子催化剂",
    "unauthenticated or no handles": "未认证或无待查账号",
    "unauthenticated or invalid repo": "未认证或仓库名无效",
    "local-dir": "本地目录扫描",
    "truncated at raw guard": "触达静态抓取上限已截断",
    "weekly_buckets": "按周聚合桶展开",
}

_UI_TEXT: dict[ReportLang, dict[str, str]] = {
    "en": {
        "instrument_id": "geng-github forensic audit sheet",
        "title_prefix": "geng-github Audit",
        "audit_mode": "Audit mode",
        "generated": "Generated",
        "schema": "Schema",
        "api_budget": "API budget",
        "axis_activity": "Activity assessment",
        "axis_safety": "Installation risk",
        "exec_title": "Executive Conclusion & Rating Rubric",
        "exec_sub": "Plain-language verdict, full scoring scale, and evidence-backed rationale.",
        "rubric_activity": "Activity Authenticity Tier Scale",
        "rubric_safety": "Independent Static Safety Scale",
        "rationale_title": "Why This Rating Was Assigned",
        "active_tag": "Active",
        "grade_prefix": "Grade",
        "safety_code": "Safety",
        "sep_title": "Strict verdict separation:",
        "sep_body": (
            "Traffic authenticity and zero-execution static safety are independent measurements. "
            "Popularity does not certify safety, and star anomalies never establish malicious intent or attribution."
        ),
        "act_title": "Activity Assessment",
        "act_sub": "Estimated net organic stars (<i>S</i><sub>org</sub>) after wave isolation.",
        "bound_only": "Bound only",
        "total_unavail": "Total stars unavailable",
        "of_total": "of {total} total stars (90% CI {ci})",
        "stat_conf": "Anomaly confidence",
        "stat_corr": "Corroborating",
        "stat_quar": "Quarantined",
        "stat_cov": "Coverage",
        "abstain_title": "Abstention reasons",
        "chip_archetype": "Archetype exempt",
        "chip_viral": "Viral catalyst ({val})",
        "chip_ci": "CI / mirror exempt",
        "saf_title": "Installation Risk",
        "saf_sub": "Zero-execution static Skill/MCP safety check.",
        "saf_caption": "/ 100 static risk index",
        "saf_files": "Files scanned",
        "saf_findings": "Findings",
        "saf_inspection": "Inspection",
        "saf_complete": "Complete",
        "saf_truncated": "Truncated",
        "saf_callout": (
            "Static thresholds: Pass (0–14), Caution (15–39), Review (40–69 or truncated), "
            "Block (70+ or any critical rule). Target files are never executed or imported."
        ),
        "stars_title": "Daily Star & Wave Tomography",
        "stars_sub": "Daily increments with quarantined anomaly bands separated from the baseline curve.",
        "stars_sub_empty": "Observed daily star increments with wave quarantine windows.",
        "stars_empty": "Daily star series unavailable in this snapshot.",
        "stars_badge": "{days} days · {waves} wave(s)",
        "btn_overlay": "Overlay: Quarantined Waves",
        "btn_baseline": "Net Organic Baseline",
        "btn_download_svg": "Download SVG",
        "leg_obs_stars": "Observed daily stars",
        "leg_median": "Median baseline",
        "leg_quar": "Quarantined wave",
        "leg_viral": "Viral-exempt wave",
        "leg_retained": "Retained flagged wave",
        "pkg_title": "Cross-Ecosystem Package Download Cliffs",
        "pkg_sub": "Daily npm and PyPI downloads with weekend bands, release ticks, and blackout cliff markers.",
        "pkg_meta": "dependents: {dep} · mirrors excluded: {mir} · blackout cliffs: {cliffs}",
        "yes": "yes",
        "no": "no",
        "cliff_label": "cliff",
        "leg_pkg_dl": "Daily downloads",
        "leg_weekend": "Weekend band",
        "leg_release": "Release day",
        "leg_blackout": "Detected blackout cliff",
        "fam_title": "Four Orthogonal Signal Families",
        "fam_sub": "Elevated Anomaly and High Anomaly require at least two active signal families scoring 0.45 or higher.",
        "fam_gate": "0.45 conjunction gate",
        "waves_title": "Detected Star Waves",
        "waves_sub": "Excess volume above unflagged baseline median, paired with localized anomaly probability.",
        "th_wave": "Wave",
        "th_window": "Window (UTC)",
        "th_type": "Type",
        "th_excess": "Excess Stars",
        "th_panom": "<i>P</i><sub>anom</sub>",
        "th_exemption": "Exemption",
        "th_isolation": "Isolation",
        "wave_quarantined": "Quarantined",
        "wave_retained": "Retained",
        "wave_ext_burst": "External burst",
        "kind_spike": "Spike",
        "kind_drip": "Drip plateau",
        "kind_mixed": "Mixed",
        "to_sep": "to",
        "findings_title": "Static Safety Findings",
        "findings_sub": "Redacted zero-execution rule hits, evaluated independently from traffic authenticity.",
        "findings_ok": "No static Skill/MCP safety findings triggered in scanned files.",
        "th_rule": "Rule",
        "th_category": "Category",
        "th_pts": "Pts",
        "th_severity": "Severity",
        "th_location": "Location",
        "th_snippet": "Redacted snippet",
        "sev_critical": "Critical",
        "sev_warning": "Warning",
        "hr_title": "Commit-Anchored Verification Questions",
        "hr_sub": "Technical familiarity prompts tied to concrete repository commits. Never ranks candidates.",
        "ch_title": "Channel Observability",
        "ch_sub": "Missing, restricted (403/404), and budget-exhausted channels remain null rather than zero.",
        "th_channel": "Channel",
        "th_status": "Status",
        "th_items": "Items",
        "th_notes": "Notes",
        "notice_title": "Ethical & non-attribution notice:",
        "tip_daily": "Daily stars: ",
        "tip_base": "Baseline est.: ",
        "tip_wave": "Wave: ",
        "tip_status": "Status: ",
        "tip_org_day": "Status: Organic baseline day",
        "tip_dl": "Downloads: ",
        "tip_weekend": "Day type: Weekend",
        "tip_weekday": "Day type: Weekday",
        "tip_release": "Event: Release published",
        "tip_blackout": "Flag: Blackout cliff detected",
        "ws_quar": "Quarantined anomaly wave",
        "ws_viral": "Viral-exempt wave",
        "ws_burst": "External burst possible",
        "ws_flagged": "Flagged (retained)",
        "ws_org": "Organic baseline",
    },
    "zh": {
        "instrument_id": "GitHub 耿同学 · 开源仓库真实性与安全审计单",
        "title_prefix": "GitHub 耿同学审计报告",
        "audit_mode": "审计模式",
        "generated": "生成时间",
        "schema": "数据版本",
        "api_budget": "API 预算",
        "axis_activity": "活动真实性评级",
        "axis_safety": "静态安全评级",
        "exec_title": "执行结论与评级标尺",
        "exec_sub": "面向阅读者的直白结论、完整分档标尺及基于证据的评分依据。",
        "rubric_activity": "活动真实性分级（6 档）",
        "rubric_safety": "独立静态安全分级（4 档）",
        "rationale_title": "评级依据说明",
        "active_tag": "当前档位",
        "grade_prefix": "等级",
        "safety_code": "安全档",
        "sep_title": "严格结论分离：",
        "sep_body": (
            "流量真实性与零执行静态安全为两套完全独立的指标。"
            "高星不代表代码安全，星数异常也不构成恶意意图或归因定性。"
        ),
        "act_title": "活动真实性评估",
        "act_sub": "隔离异常波次后保留的估算净有机星数（<i>S</i><sub>org</sub>）。",
        "bound_only": "仅输出区间",
        "total_unavail": "总星数不可用",
        "of_total": "（总计 {total} 星，90% 置信区间 {ci}）",
        "stat_conf": "异常置信度",
        "stat_corr": "佐证信号族",
        "stat_quar": "已隔离异常星",
        "stat_cov": "通道覆盖率",
        "abstain_title": "样本不足弃权原因",
        "chip_archetype": "原型豁免",
        "chip_viral": "外部传播豁免 ({val})",
        "chip_ci": "CI / 镜像豁免",
        "saf_title": "安装与静态安全风险",
        "saf_sub": "零执行 Skill / MCP 静态文本与 AST 安全扫描。",
        "saf_caption": "/ 100 静态风险分",
        "saf_files": "已扫文件数",
        "saf_findings": "命中规则数",
        "saf_inspection": "扫描完整度",
        "saf_complete": "完整",
        "saf_truncated": "已截断",
        "saf_callout": (
            "静态分档阈值：通过（0–14）、留意（15–39）、复核（40–69 或扫描截断）、"
            "阻断（≥ 70 或命中任意高危规则）。全程不执行、不导入任何目标代码。"
        ),
        "stars_title": "每日 Star 曲线与波次断层图",
        "stars_sub": "每日新增 Star 与隔离波次带分离展示，可切换查看净有机基线。",
        "stars_sub_empty": "每日新增 Star 与异常波次隔离窗口。",
        "stars_empty": "当前快照中无每日 Star 历史序列。",
        "stars_badge": "{days} 天 · {waves} 个波次",
        "btn_overlay": "叠加：异常波次带",
        "btn_baseline": "切换：净有机基线",
        "btn_download_svg": "下载 SVG 矢量图",
        "leg_obs_stars": "观测每日新增 Star",
        "leg_median": "中位数基线",
        "leg_quar": "已隔离异常波次",
        "leg_viral": "已豁免传播波次",
        "leg_retained": "保留观测波次",
        "pkg_title": "跨生态包下载断崖监测",
        "pkg_sub": "npm 与 PyPI 日下载量，标注周末带、发版日及单日断崖标记。",
        "pkg_meta": "下游依赖：{dep} · 已去镜像：{mir} · 检出断崖：{cliffs}",
        "yes": "是",
        "no": "否",
        "cliff_label": "断崖",
        "leg_pkg_dl": "每日下载量",
        "leg_weekend": "周末区间",
        "leg_release": "发版日",
        "leg_blackout": "检出单日断崖",
        "fam_title": "四组正交信号族评分",
        "fam_sub": "达到「显著异常」或「高度异常」需至少 2 个活跃信号族同时达到 0.45 门限。",
        "fam_gate": "0.45 合取门限",
        "waves_title": "检出的 Star 波动波次",
        "waves_sub": "高于未标记基线中位数的超额增量，配对局部异常概率与豁免系数。",
        "th_wave": "波次",
        "th_window": "时间窗口 (UTC)",
        "th_type": "形态",
        "th_excess": "超额星数",
        "th_panom": "异常概率 <i>P</i>",
        "th_exemption": "豁免系数",
        "th_isolation": "处置",
        "wave_quarantined": "已隔离",
        "wave_retained": "已保留",
        "wave_ext_burst": "外部突发可能",
        "kind_spike": "尖峰",
        "kind_drip": "滴灌平台",
        "kind_mixed": "混合",
        "to_sep": "至",
        "findings_title": "静态安全规则命中详情",
        "findings_sub": "脱敏后的零执行静态规则命中，与流量真实性完全独立评估。",
        "findings_ok": "已扫描文件中未触发任何静态 Skill / MCP 安全告警。",
        "th_rule": "规则 ID",
        "th_category": "风险类别",
        "th_pts": "分值",
        "th_severity": "级别",
        "th_location": "文件位置",
        "th_snippet": "脱敏片段",
        "sev_critical": "高危",
        "sev_warning": "警告",
        "hr_title": "锚定提交记录的技术核验问题",
        "hr_sub": "基于仓库真实 Commit 生成的技术探讨问题，绝不对个人打分或排名。",
        "ch_title": "数据通道可观测性清单",
        "ch_sub": "缺失、受限（403/404）或预算耗尽的通道保持为空，绝不当作 0 处理。",
        "th_channel": "数据通道",
        "th_status": "状态",
        "th_items": "条数",
        "th_notes": "说明",
        "notice_title": "伦理与不指认声明：",
        "tip_daily": "当日新增 Star：",
        "tip_base": "基线估算：",
        "tip_wave": "所属波次：",
        "tip_status": "波次状态：",
        "tip_org_day": "状态：正常基线日",
        "tip_dl": "当日下载量：",
        "tip_weekend": "日期类型：周末",
        "tip_weekday": "日期类型：工作日",
        "tip_release": "事件：当日发版",
        "tip_blackout": "标记：检出单日断崖",
        "ws_quar": "已隔离异常波次",
        "ws_viral": "外部传播豁免波次",
        "ws_burst": "可能为外部突发",
        "ws_flagged": "标记波次（已保留）",
        "ws_org": "正常基线",
    },
}

_BYTES_RE = re.compile(r"\b(\d+)\s+bytes\s+outside\s+(?:ApiBudget|API\s+budget)\b")
_PAGES_RE = re.compile(r"^(\d+)\s+pages?$")
_HTTP_RE = re.compile(r"\bhttp_(\d+)\b", re.IGNORECASE)
_PUBLIC_POSTS_RE = re.compile(r"^public posts \(([^)]+)\)$")
_HR_TPL1_RE = re.compile(
    r'^In commit ([0-9a-zA-Z]+) \(([^:]+): "(.+)"\), what core tradeoff drove the chosen design'
)
_HR_TPL2_RE = re.compile(
    r'^For commit ([0-9a-zA-Z]+) \(([^:]+): "(.+)"\), which failure mode or edge case'
)
_HR_TPL3_RE = re.compile(
    r'^Regarding commit ([0-9a-zA-Z]+) \(([^:]+): "(.+)"\), how were backward compatibility'
)
_HR_FALLBACK_ZH = {
    "Walk through the primary module boundary in the repository and identify one invariant enforced by tests.": (
        "请梳理仓库最核心的模块边界，并指出其中一条由单元测试强制保障的不变量。"
    ),
    "Which dependency or runtime constraint in the manifest creates the highest operational maintenance risk?": (
        "项目清单中哪项依赖或运行时约束带来了最高的长期维护风险？"
    ),
    "Describe how an external issue or pull request would be validated before merging into the default branch.": (
        "外部提交的 Issue 或 Pull Request 在合入默认分支前，需要经过哪些验证环节？"
    ),
    "Point to one recent release tag or tagless milestone and explain how regressions are detected post-change.": (
        "请举出一个近期发版或关键里程碑，说明改动合入后如何检测潜在回归。"
    ),
}


def ui(lang: ReportLang, key: str) -> str:
    return _UI_TEXT[lang][key]


def zh_family_label(family: str) -> str:
    return _FAMILY_LABELS_ZH.get(family, family)


def zh_channel_label(channel: str) -> str:
    return _CHANNEL_LABELS_ZH.get(channel, channel.replace("_", " "))


def zh_status_label(status: str) -> str:
    return _STATUS_LABELS_ZH.get(status, status)


def zh_mode_label(mode: str) -> str:
    return _MODE_LABELS_ZH.get(mode, mode)


def zh_activity_meta(verdict: str) -> tuple[str, str]:
    return _ACTIVITY_ZH.get(verdict, _ACTIVITY_ZH["Unclassified"])


def zh_safety_meta(verdict: str) -> tuple[str, str]:
    return _SAFETY_ZH.get(verdict, (verdict, ""))


def zh_channel_note(note: str) -> str:
    stripped = note.strip()
    if not stripped:
        return "—"
    if stripped in _NOTE_ZH_MAP:
        return _NOTE_ZH_MAP[stripped]
    match_bytes = _BYTES_RE.search(stripped)
    if match_bytes:
        size = int(match_bytes.group(1))
        formatted = f"{size / 1024:.1f} KB" if size >= 1024 else f"{size:,} B"
        return f"{formatted} 静态快照（0 次 API 消耗）"
    match_pages = _PAGES_RE.match(stripped)
    if match_pages:
        return f"窗口分页（{match_pages.group(1)} 页）"
    match_posts = _PUBLIC_POSTS_RE.match(stripped)
    if match_posts:
        return f"公开社区帖子命中（{match_posts.group(1)}）"
    if "HTTP 404 (cached)" in stripped:
        return "HTTP 404（已缓存）"
    if stripped.startswith("GraphQL "):
        return "GraphQL 接口暂不可用"
    return _HTTP_RE.sub(r"HTTP \1", stripped)


def zh_abstain_reason(reason: str) -> str:
    if reason.startswith("stars_total <"):
        return "仓库总星数低于 30"
    if reason.startswith("sampled actors <"):
        return "可采样账号数少于 8 个"
    if reason.startswith("coverage_ratio"):
        return "数据通道覆盖率低于 60%"
    if reason.startswith("active signal families"):
        return "活跃信号族少于 2 个"
    return reason


def zh_ethical_notice() -> str:
    return (
        "所有统计信号仅衡量可观测的流量模式与静态文件风险，不归因维护者意图、"
        "外部流量购买者身份或个人能力。"
    )


def translate_hr_question_zh(question: str) -> str:
    if question in _HR_FALLBACK_ZH:
        return _HR_FALLBACK_ZH[question]
    m1 = _HR_TPL1_RE.match(question)
    if m1:
        sha, target, summary = m1.groups()
        target_zh = "相关模块" if target == "the affected module" else target
        return f"在提交 {sha}（{target_zh}：「{summary}」）中，核心设计权衡是什么？当时放弃了哪一种替代方案？"
    m2 = _HR_TPL2_RE.match(question)
    if m2:
        sha, target, summary = m2.groups()
        target_zh = "相关模块" if target == "the affected module" else target
        return f"针对提交 {sha}（{target_zh}：「{summary}」），最容易触发的失效模式或边界条件是什么？测试如何捕获它？"
    m3 = _HR_TPL3_RE.match(question)
    if m3:
        sha, target, summary = m3.groups()
        target_zh = "相关模块" if target == "the affected module" else target
        return f"关于提交 {sha}（{target_zh}：「{summary}」），合入前如何评估向后兼容性与运行时性能？"
    return question


def build_zh_summary_and_rationale(
    activity: ActivityAssessment,
    risk: InstallationRiskReport,
) -> tuple[str, list[str]]:
    verdict = activity.verdict
    grade = activity.grade or "U"
    label, rule = zh_activity_meta(verdict)
    conf = activity.anomaly_confidence
    k_high = activity.corroborating_families
    organic = activity.organic_estimate

    summary_map = {
        "Organic": "可观测的 Star 增长节律与工程互动整体符合自然有机采用特征。",
        "ExternalBurstPossible": (
            "在健康的有机基线上出现短期集中突发波次；外部流量不能归因于仓库维护者。"
        ),
        "MixedSignals": (
            "存在局部异常信号，但达到 0.45 门限的独立信号族少于 2 个，或被干净基线部分抵消。"
            if k_high < 2
            else "两个及以上信号族出现局部异常，但被健康的基线或包下载表现部分抵消。"
        ),
        "ElevatedAnomaly": "两个及以上独立信号族出现显著异常，建议结合下方证据链进一步复核。",
        "HighAnomaly": "多个独立信号族在流量与配套指标上均呈现高度异常，建议审慎核查。",
        "Unclassified": "当前公开可观测数据不足以给出已校准的真实性分档，系统保守弃权。",
    }
    summary = summary_map.get(verdict, summary_map["Unclassified"])

    rationale: list[str] = []
    if verdict == "Unclassified":
        reasons = "、".join(zh_abstain_reason(r) for r in activity.abstain_reasons) or "样本或覆盖率不足"
        rationale.append(f"评为等级 {grade}（{label}），因未满足最低评估门槛：{reasons}。")
    else:
        rationale.append(
            f"评为等级 {grade}（{label}），对应规则「{rule}」（综合异常置信度 {conf:.2f}，{k_high}/4 个信号族达 0.45 门限）。"
        )

    above: list[str] = []
    below: list[str] = []
    for key in _FAMILY_ORDER:
        fam = activity.families.get(key)
        if fam is None or fam.score is None:
            continue
        item = f"{zh_family_label(key)}（{fam.score:.2f}）"
        (above if fam.score >= 0.45 else below).append(item)
    if above:
        below_part = f"；低于门限：{'、'.join(below)}" if below else ""
        rationale.append(f"达到 0.45 门限的信号族：{'、'.join(above)}{below_part}。")
    elif below:
        rationale.append(f"无活跃信号族达到 0.45 门限；实测：{'、'.join(below)}。")

    if organic is not None:
        if organic.point_estimate is None:
            rationale.append(
                f"因星数或通道覆盖率低于点估计门槛，净有机星数仅输出范围 0–{organic.stars_total:,}。"
            )
        else:
            quar = [w for w in organic.waves if w.quarantined]
            exempted = [w for w in organic.waves if w.exemption_factor >= 0.50 and not w.quarantined]
            if quar:
                rationale.append(
                    f"已隔离 {len(quar)} 个高置信度异常波次（共 {organic.quarantined_stars:,} 颗超额星），"
                    f"保留估算净有机星数 {organic.point_estimate:,}（90% 置信区间：{organic.ci_90_low:,}–{organic.ci_90_high:,}）。"
                )
            elif exempted:
                rationale.append(
                    f"已对 {len(exempted)} 个与发版或外部帖子重合的波次予以豁免，"
                    f"保留估算净有机星数 {organic.point_estimate:,}（90% 置信区间：{organic.ci_90_low:,}–{organic.ci_90_high:,}）。"
                )
            else:
                rationale.append(
                    f"无波次达到 0.75 隔离阈值，保留估算净有机星数 {organic.point_estimate:,}（90% 置信区间：{organic.ci_90_low:,}–{organic.ci_90_high:,}）。"
                )

    safety_zh, _ = zh_safety_meta(risk.verdict)
    pct = int(round(activity.coverage_ratio * 100))
    rationale.append(
        f"通道覆盖率为 {pct}%；独立静态安全评级为「{safety_zh}」（{risk.risk_score}/100，扫描 {risk.files_scanned} 个文件）。"
    )
    return summary, rationale
