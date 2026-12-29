<div align="center">

<img src="docs/assets/geng-banner.png" alt="geng-github v1.0" width="100%">

<p>
  <strong>English</strong> · <a href="README_CN.md">简体中文</a> · <a href="#architecture-overview">Architecture</a> · <a href="#empirical-benchmark-desensitized">Benchmark</a> · <a href="#quick-start">Quick Start</a>
</p>

<p>
  <img src="https://img.shields.io/badge/version-v1.0-555555" alt="version v1.0">
  <img src="https://img.shields.io/badge/python-3.10+-2563EB" alt="python 3.10+">
  <img src="https://img.shields.io/badge/license-MIT-16A34A" alt="license MIT">
  <img src="https://img.shields.io/badge/runtime%20deps-0%20(stdlib)-0F172A" alt="zero runtime dependencies">
  <img src="https://img.shields.io/badge/Agent%20Skill-SKILL.md-0D9488" alt="Agent Skill">
</p>

</div>

`geng-github` audits GitHub repository activity under the July 2026 API restrictions and scans Skill or MCP files without executing target code. It runs on Python `>=3.10` using only the standard library. Each audit emits a compact JSON digest (`<= 4096` UTF-8 bytes) and a bilingual offline HTML report with an inline **`EN / 中文`** toggle, plus optional English or Chinese high-DPI PNG sheets.

---

## Architecture Overview

![](docs/assets/architecture.png)

---

## Core Design

In July 2026, GitHub restricted non-admin access to `GET /repos/{o}/{r}/stargazers` and GraphQL `repository.stargazers`. Audits that iterate over complete stargazer lists stop working under these limits. `geng-github` separates observable signals across public channels instead:

- **Net Organic Stars (`S_organic`)**: Wave isolation segments daily star surges above a lower-60% trimmed median baseline. The pipeline subtracts only high-confidence anomalous waves (`P_anom >= 0.75`) and absorbs wave uncertainty into the upper bound of a 90% Wilson confidence interval.
- **Separated Verdicts**: `activity_assessment` (traffic authenticity) and `installation_risk` (static Skill/MCP safety) stay independent outputs. The pipeline never combines them into one scalar score.
- **Zero-Execution Static Safety**: The scanner reads `SKILL.md`, `mcp.json`, manifests, and source files as immutable text or Python AST. It never executes, imports, installs, or starts target code.
- **Equidistant Cross-Window and Stratified Sampling**: Within a default `<= 30` API call budget (`100` with `--owner-access`), the fetcher samples up to 15 equidistant handles across fetched stargazer or event windows plus up to 10 oldest fork owners and up to 10 watchers, enriching up to 30 profiles in 2 aliased GraphQL batch queries (`15s` timeout). On `502`/timeout, failed chunks retry without `contributionsCollection` and split into `5`-user sub-chunks when needed within `ApiBudget`; unhydrated empty stubs are excluded instead of scored as `0`.
- **Abstention Under Low Coverage (`Unclassified`)**: Missing, `403`, and `404` channels stay `null`. Audits abstain (`Unclassified`) below 30 stars, below 8 public actors, below 2 active signal families, or below 60% channel coverage.

---

## Comparison with Existing Approaches

| Dimension | [StarScout](https://github.com/hehao98/StarScout) (Offline Research) | Full Stargazer Crawlers | `geng-github` |
|---|---|---|---|
| Data source and infrastructure | Multi-terabyte GH Archive scans on BigQuery | Paginated `/stargazers` REST or GraphQL lists | Public live APIs (`<= 30` calls per repository, stdlib only) |
| Post-July-2026 non-admin access | Historical archive snapshots | Blocked or empty for non-admins | Operates on public history, events, registries, and GraphQL samples |
| Output and attribution posture | Suspected fake-star flags and ratios | Raw spike heuristics or single scores | Net `S_organic` with 90% CI, Grade `A`–`E`/`U`, and `ExternalBurstPossible` |
| Skill and MCP static safety | Out of scope | Out of scope | Zero-execution scan (`Pass`–`Block`) decoupled from activity grade |
| Agent integration | Offline research pipeline | Ad-hoc scripts or web UIs | Single CLI call emitting `<= 4096`-byte JSON plus offline HTML/PNG |

Use [StarScout](https://github.com/hehao98/StarScout) when you run multi-year, ecosystem-wide retrospective studies over GH Archive on BigQuery. Use `geng-github` when you audit a specific repository live under the July 2026 API limits. One CLI call delivers separated static safety checks and bounded JSON output for coding agents.

---

## Intended Users and Use Cases

| Audience | Workflow | Primary Output |
|---|---|---|
| **HR, Technical Recruiters, and Interviewers** | Batch-screen public repositories linked on resumes at the repository level before interviews. | Retained `S_organic` baseline separated from concentrated bursts and 3–5 commit-SHA-anchored technical discussion questions (repository context only: never ranks candidates, scores developers, or issues hire/no-hire verdicts). |
| **AI Agent Users and Security Reviewers** | Run zero-execution static safety scans before installing third-party Agent Skills or MCP servers. | Independent `installation_risk` tier (`Pass`–`Block`) with redacted findings across `SKILL.md`, `mcp.json`, install hooks, AST obfuscation, and secret-to-sink patterns. |
| **Open-Source Maintainers** | Run `--owner-access` self-audits to isolate unattributed external bursts (`ExternalBurstPossible`). | Exact wave windows, retained `S_organic` with 90% Wilson CI, and standalone bilingual HTML or Retina PNG reports. |
| **Engineering Leads and Dependency Evaluators** | Batch-check candidate libraries and CLI tools across registry telemetry (`npm`, `PyPI`, GitHub Releases) and engineering coupling before adoption. | Activity grade (`A`–`E` or `U`), download cliff checks, and external issue/PR/fork coupling deficits. |
| **Grant Committees, Ecosystem Researchers, and Analysts** | Run reproducible, API-bounded (`<= 30` calls/repo) cohort audits across repository batches. | Fixed-schema compact JSON digests (`<= 4096` UTF-8 bytes) with explicit `channels.degraded` and `Unclassified` abstention records. |

---

## Empirical Benchmark (Desensitized)

![](docs/assets/benchmark.png)

All measurements below come from a single-environment, cold-cache evaluation (empty SQLite cache per run, identical model, zero repository names, usernames, or star counts disclosed). Results vary across repositories, cache state, and API conditions.

### 1. Paired Cold-Start Agent Audit (Bare Agent vs. `geng-github` Skill)

Full activity authenticity and static safety audit on the same public repository from scratch:

| Metric | Bare Agent (No Skill/CLI) | `geng-github` Skill (Cold Cache) | Observed Delta |
|---|---:|---:|---:|
| Wall-clock time | `170.0s` (commands `35.9s`) | `46.0s` (CLI `22.8s`) | `-72.9%` (`3.70x` faster) |
| Total tokens (New + Cache + Out) | `484,018` | `135,716` | `-72.0%` (`3.57x` fewer) |
| Uncached tokens (New + Out) | `100,767` (`83,226` + `17,541`) | `42,490` (`39,761` + `2,729`) | `-57.8%` |
| Output tokens | `17,541` | `2,729` | `-84.4%` |
| LLM turns / GitHub API calls / Web searches | `8` / `25` / `3` | `4` / `16` / `0` | `-50%` turns, `-36.0%` API |

In this paired run, the CLI emitted a `3,903`-byte JSON digest (`~1.0k` tokens), keeping agent context bounded across turns. Without a fixed CLI or skill, the bare agent synthesized ad-hoc, target-specific query scripts across `8` turns and `3` web searches. Across repeated repository audits, a single deterministic CLI keeps the schema, scoring rules, and API budget fixed instead of regenerating target-specific scripts.

### 2. Twelve-Archetype Cold-Cache Blind CLI Sweep

Empty SQLite cache per run, `api_calls_max = 30`, exit code `0` on `12/12` cases, zero stderr, and every JSON digest within `<= 4096` bytes:

| Case | Archetype | Grade | `C` | Corroborating (`k`) | Wall Time (s) | API Calls | JSON Size (B) | Safety |
|---|---|---|---:|---:|---:|---:|---:|---|
| Case 1 | Organic Launch | **A** | `0.232` | `1` | `28.7` | `17` | `3,827` | Pass |
| Case 2 | Multi-Family Anomaly | **D** | `0.634` | `3` | `18.6` | `13` | `4,085` | Pass |
| Case 3 | Dual-Family Anomaly | **C** | `0.451` | `2` | `25.2` | `13` | `3,979` | Pass |
| Case 4 | High-Activity Tool | **A** | `0.174` | `1` | `34.1` | `13` | `4,030` | Pass |
| Case 5 | Curated Index | **A** | `0.011` | `0` | `28.0` | `11` | `3,462` | Pass |
| Case 6 | Low-Sample Abstention | **U** | `0.000` | `0` | `8.2` | `12` | `3,396` | Pass |
| Case 7 | Viral Spec Repo | **A** | `0.149` | `2` | `24.0` | `11` | `3,485` | Pass |
| Case 8 | Active Dev Tool | **A** | `0.074` | `1` | `45.6` | `13` | `3,847` | Pass |
| Case 9 | Large Agent Runtime | **A** | `0.134` | `0` | `39.5` | `14` | `4,034` | Pass |
| Case 10 | Coupling-Deficit Surge | **D** | `0.574` | `2` | `13.1` | `11` | `3,962` | Pass |
| Case 11 | Lockstep Co-Star Spike | **D** | `0.579` | `2` | `18.5` | `11` | `3,553` | Pass |
| Case 12 | Historical Mixed Signal | **C** | `0.436` | `2` | `18.5` | `13` | `3,919` | Pass |

All 12 cold-cache runs exited with code `0`, produced zero stderr, and passed static safety (`12/12 Pass`). CLI latency spanned `8.2–45.6s` (median `24.6s`), live API usage stayed within `11–17 / 30` calls (mean `12.7`), and JSON digests spanned `3,396–4,085` bytes (`~0.9–1.1k` tokens, all `<= 4096` bytes). Cases 7–12 ran with lean GraphQL fallback enabled and reported zero `reverse_starred` channel errors. Non-fatal channel limitations are recorded in `channels.degraded`, and all runs exited with code `0`.

A subset of the evaluated anomaly cases comes from the public [StarScout](https://github.com/hehao98/StarScout) dataset of suspected fake-star repositories. On those evaluated cases, `geng-github` matches the StarScout anomaly flags using `11–17` live API calls per repository without BigQuery scans of GH Archive.

---

## Signal Families, Exemption Gates, and Launch Damping

| Signal Family | Weight | Measured Indicators |
|---|---:|---|
| `temporal` | `0.30` | Lower-60% trimmed Median-MAD spikes, low-Fano drip plateaus (`10–150`/day), inter-arrival CV and log-binned entropy, commit-anchored dead-hours skew |
| `actor` | `0.30` | `>= 8` hydrated actors (empty stubs excluded); fork-evasion ratio (`<= 0.25` cap alone), 14-day account creation clustering, popularity-rarity co-star 2-core graph (`w(r)` excluding `>= 10k` mega-repos, missing popularity neutral `1.0`, weighted Jaccard `>= 0.20` or `>= 4` shared with `>= 0.10`, iterative 2-core peeling and density scaling, lockstep weight `w_costar` ramping `0.40 -> 0.55` only when `s_costar > 0.65` and `cluster_size > 6`), deleted-account ratio, historical fork/watcher stratum check |
| `package` | `0.20` | npm single-day `>80%` blackouts with `>3x` rebound, weekend inversion, peer ratio, version pinning; PyPI `without_mirrors` `[0, +2]` release masking and rolling 29-day P10 floor stripping; GitHub Releases download ratio |
| `coupling` | `0.20` | Log-ratio deficits against external issue authors, external PR authors, and diverged forks, plus watcher-to-star inflation |

**Conjunction Gate**: `ElevatedAnomaly` and `HighAnomaly` require at least two active signal families scoring `>= 0.45`. Otherwise the fusion score clamps at `<= 0.49`.

**False-Positive Exemption Gates and Smooth Launch Damping**:
1. **Archetype Gate**: `awesome`, tutorial, and coursework repositories exempt `coupling`. Mega-repos (`>= 25,000` stars) raise the spike MAD multiplier from `3.5` to `6.0`. Repositories containing `SKILL.md`, `mcp.json`, `package.json`, `pyproject.toml`, `setup.py`, `Makefile`, or install scripts do not qualify for the `>85%` Markdown exemption.
2. **Viral Catalyst Gate (Tri-State Discovery)**: Non-drip spike waves overlapping a GitHub Release or a verified external post (`[-1d, +4d]`) with organic engagement coupling receive an exemption factor (`0.80`–`0.90`, linearly damped for `0.25 <= actor < 0.50` and withheld when `actor >= 0.50`). On unexempted spikes with `actor < 0.50`, the CLI queries Hacker News (unquoted URL/text search), Reddit, and Bluesky JSON endpoints in parallel (`2.5s` timeout, `0` GitHub API cost) with explicit tri-state status (`ok`, `empty` with per-source degradation notes, or `error`). External lookup is optional enrichment and never required for Grade A.
3. **CI and Mirror Gate**: Package exemption requires both automation evidence (`daily_commits * max(1, workflow_matrix_jobs) * 3`, high `Q0.10` floor, or high lag-1/lag-7 autocorrelation) and ecosystem plausibility (`dependents_count > 0` or `median_daily / max(1, S_ref) <= 20`).
4. **Smooth Organic Launch Damping (`ψ_launch`)**: When `k_high == 1` with `temporal` as the sole high family, active `actor` and `coupling`, and observed temporal microstructure (`s_drip`, `s_iat`, `star_dispersion`), a smooth factor monotone-decreasing in `actor`, `coupling`, and optional `package` damps strictly the macro timing excess `(T - T_micro)`. It disables automatically on missing microstructure or multi-family corroboration (`k_high >= 2`).

---

## Static Safety Scanner (`installation_risk`)

| Rule ID | Category | Points | Critical |
|---|---|---:|:---:|
| `SAFE-UNI-001` | Hidden Unicode tags, bidi overrides, or zero-width characters | 25 | No |
| `SAFE-INJ-002` | Prompt injection and secret steering (`~/.ssh`, `~/.aws`, `.env`) | 30 | No |
| `SAFE-HOOK-003` | Lifecycle hook execution (`postinstall` `curl\|sh`, `powershell -enc`) | 40 | Yes |
| `SAFE-AST-004` | Python AST or JavaScript payload obfuscation | 35 | No |
| `SAFE-EXFIL-005` | Secret-to-sink exfiltration to undeclared hosts | 50 | Yes |
| `SAFE-MCP-006` | Unpinned or unsafe MCP config (`npx -y`, `shell: true`, `sudo`) | 20 | No |

Every matched snippet escapes control characters, redacts token-like literals, and truncates to `<= 100` characters.

---

## Rating Scales

### Activity Authenticity (6 Tiers)

| Grade | Label | Threshold |
|---|---|---|
| **A** | Natural Organic | `C < 0.30` |
| **B** | External Burst Possible | Short burst on an active organic baseline |
| **C** | Mixed Signals | `0.30–0.49` or `< 2` active families `>= 0.45` |
| **D** | Elevated Anomaly | `0.50–0.74` and `>= 2` active families `>= 0.45` |
| **E** | High Anomaly | `>= 0.75` and `>= 2` active families `>= 0.45` |
| **U** | Unclassified | Insufficient data, `< 30` stars, or `< 60%` coverage |

### Static Safety (4 Tiers)

| Tier | Condition | Meaning |
|---|---|---|
| **Pass** | `0–14` | No static risks detected |
| **Caution** | `15–39` | Minor advisories flagged for review |
| **Review** | `40–69` or truncated scan | Manual file review recommended |
| **Block** | `>= 70` or any critical rule | High-risk static pattern detected |

---

## Outputs and Exit Codes

- **Compact JSON (`--json`)**: Fits within `<= 4096` UTF-8 bytes via ordered pruning (`waves` -> `hr_verification_questions` -> `rationale`/`executive_summary` -> channel notes -> secondary metrics). `installation_risk.findings` (top 5 redacted) and `ethical_notice` are never dropped.
- **Bilingual Offline HTML (`--html`, `--lang en|zh`)**: Embeds inline CSS, inline SVG charts, hover crosshair tooltips, wave-overlay vs. net-organic toggles, SVG download, and an inline **`EN / 中文`** toggle bar. Zero external scripts, stylesheets, or CDN URLs load.
- **High-DPI PNG (`--png`, `--png-scale 1..3`, `--lang en|zh`)**: Exports a static single-language Retina sheet (`>= 2400px` wide at `2x`) via headless Chrome/Chromium, Playwright CLI, or macOS `qlmanage` + `sips`.
- **Exit Codes**: `0` success, `2` invalid CLI arguments, fixture payload, or PNG rasterizer failure, `3` unreachable repository or HTTP `404`, `4` `Block` verdict with `--fail-on-block`.

Sample audit sheet rendered from the synthetic fixture [`tests/fixtures/e2e_viral_launch.json`](tests/fixtures/e2e_viral_launch.json):

![](docs/assets/sample-audit-en.svg)

---

## Quick Start

Requires Python `>=3.10` with zero third-party runtime dependencies (`pytest>=7.0` is an optional development dependency).

```bash
git clone https://github.com/samissue-He/geng-github.git
cd geng-github
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

Run a deterministic offline audit on a synthetic fixture (compact JSON, interactive bilingual HTML, and a 2x Chinese Retina PNG):

```bash
geng-github audit synth-org/sample-skill \
  --fixture tests/fixtures/e2e_viral_launch.json \
  --lang zh \
  --json - \
  --html report.html \
  --png report_zh.png \
  --png-scale 2
```

Run a live audit (tokens resolve from `--token`, `GITHUB_TOKEN`, `GH_TOKEN`, or `gh auth token`):

```bash
# 1. Unified audit (default): authenticity + static safety + commit questions + HTML/PNG
geng-github audit synth-org/sample-skill --html out.html --png out.png

# 2. Chinese default HTML and Chinese high-DPI PNG preset
geng-github audit synth-org/sample-skill --lang zh --html out.html --png out_zh.png --png-scale 2

# 3. Local directory static safety scan without executing files
geng-github audit synth-org/sample-skill --local-dir ./my-skill --json -

# 4. Maintainer self-audit with windowed /stargazers pagination
geng-github audit example-dev/demo-tool --owner-access --max-api-calls 100 --html owner.html --png owner.png

# 5. Re-evaluate with a verified external post date against the warm SQLite cache
geng-github audit synth-org/sample-skill --catalyst 2026-12-13 --json -
```

Install the bundled Agent Skill (`SKILL.md < 100` lines, single-run CLI workflow):

```bash
geng-github install-skill --target ~/.agents/skills/geng-github
```

---

## Testing, Documentation, and Contributing

```bash
PYTHONPATH=src python3 -m pytest -q
wc -l .agents/skills/geng-github/SKILL.md
```

All tests run offline against synthetic fixtures. Read [docs/DESIGN.md](docs/DESIGN.md) for the mathematical and architectural specification, and review [CONTRIBUTING.md](CONTRIBUTING.md) before opening issues or pull requests.

---

## License and Scope

Released under the [MIT License](LICENSE). Signals measure observable repository activity and static file patterns only. They do not attribute maintainer intent, traffic origin, or individual merit, and they cannot detect coordinated behavior that leaves no signal in public telemetry or scanned static files.
