# geng-github Methodology Reference

This reference specifies the deterministic, standard-library statistical pipeline in `geng-github` for post-July-2026 GitHub repositories.

## 1. Post-July-2026 Data Channels and Stratified Sampling

Non-admin `GET /repos/{o}/{r}/stargazers` and GraphQL `repository.stargazers` return `403`, `404`, or empty payloads after the July 2026 GitHub API restrictions. `geng-github` combines macro daily series with equidistant cross-window and stratified actor sampling within a default cap of `30` API calls (`100` with `--owner-access`):

| Channel | Source | Weight in `coverage_ratio` | Notes |
|---|---|---:|---|
| `repo_meta` | `GET /repos/{o}/{r}` | `0.20` | Required baseline (`404` exits with code `3`) |
| `stars_history` | `GET /repos/{o}/{r}/stargazers/history` | `0.25` | Weekly buckets expanded to daily increments for spike and plateau segmentation |
| `events` / `owner_stargazers` | `GET /repos/{o}/{r}/events` (`<= 100` per page) or windowed `/stargazers` | `0.25` | Proxy actors and sub-day timestamps; `unified` auto-probes `/stargazers` page 1 when authenticated |
| `issues_prs_forks` | Issues, PRs, and `/forks` | `0.20` | External engagement coupling and historical fork actors |
| `commits` | Recent commit records (`per_page=30`) | `0.10` | Maintainer active-hour anchor and commit verification questions |

Stratified actor pool (`<= 30` handles total):
- Primary handles (`owner_stargazers` when available, else `/events` `WatchEvent` handles) are sampled equidistantly (`_sample_equidistant`) up to `15` handles so early, middle, and late windows receive even coverage.
- Historical strata add up to `10` oldest fork owners (`GET /repos/{o}/{r}/forks?sort=oldest`) and up to `10` watchers (one compact GraphQL query). Remaining slots fill equidistantly from unpicked primary handles.
- Up to `30` handles are enriched in **2 aliased GraphQL batch queries** (`<= 15` users per query, `15s` timeout, fetching profile stats and top 30 recently starred repos with global `stargazerCount`). On `502`/timeout, failed chunks retry without `contributionsCollection` and split into `5`-user sub-chunks if needed. Deterministic `4xx` and rate-limit failures stop retries immediately, all calls stay within `ApiBudget`, and fallback runs record `GraphQL batch (lean fallback)`.

Optional enrichment channels (outside core `coverage_ratio`):
- `static_raw`: parallel `raw.githubusercontent.com` fetches outside the API budget, capped at `15` files and `512 KB`.
- `registries`: npm (`api.npmjs.org`), PyPI (`pypistats.org`, `mirrors=false`), and GitHub Releases when verified package mappings exist.
- `external_catalysts`: parallel public JSON queries to Hacker News Algolia (unquoted `owner/repo` query matching story URLs and text), Reddit search, and Bluesky search (`2.5s` timeout, `0` GitHub API cost). Triggered only on unexempted non-drip spikes when `actor < 0.50`. Reports explicit tri-state status (`ok`, `empty` with any degraded source noted, or `error`). Never required for Grade A.
- `gh_archive`: opt-in (`--use-gh-archive`), down-weighted (`0.50`).

## 2. Wave Segmentation and Net Organic Stars (`S_organic`)

Given daily increments $\Delta S_t$:
1. **Baseline and MAD**: For series with $T \ge 21$ days, compute median $m$ and $\sigma_{\text{rob}} = 1.4826 \cdot \text{MAD}$ over the lower 60% of sorted daily counts (`max(7, int(0.60 * T))`) so sustained waves cannot inflate their own baseline. Spike days satisfy $\Delta S_t > m + k_{\text{MAD}}\sigma_{\text{rob}} + 5$, with $k_{\text{MAD}} = 6.0$ for mega-repos ($S_{\text{total}} \ge 25{,}000$) and $3.5$ otherwise.
2. **Drip-Feed Plateaus**: Sliding windows $W \in \{7, 14, 28, 56\}$ with mean $\bar{y}_W \in [10, 150]$, Fano factor $F_W = s_W^2 / \bar{y}_W < 0.65$, and $\ge 80\%$ of days inside $[0.6\bar{y}_W, 1.4\bar{y}_W]$.
3. **Wave Anomaly Probability $P_{\text{anom}}(W_k)$**:
   Wave actor count $n_k$ counts **hydrated** actors (`has_actor_profile_data`; empty stubs excluded) with `starred_at` inside $W_k$.
   - Observed wave actors ($n_k \ge 5$) with $c_k \ge 0.50$: $0.45\,t_k + 0.55\,c_k$.
   - Observed clean wave actors ($n_k \ge 5$) with $c_k < 0.50$: $\min(0.60, 0.60\,t_k)$ (sets `external_burst_possible` if unexempted and large).
   - Unobserved / historical wave ($n_k < 5 \implies c_k = \text{None}$): $0.45\,t_k + 0.55\,s_{\text{actor,eff}}$ when $s_{\text{actor,eff}} \ge 0.45$, else $0.60\,t_k + 0.25\,s_{\text{actor,eff}} + 0.15\,s_{\text{coupling,eff}}$.
4. **Full Excess Subtraction and 90% Wilson CI**:
   - Quarantine waves with $P_{\text{anom}}(W_k) \ge 0.75$.
   - $A_{\text{est}} = \sum S_{W_k}(1 - E_k)\mathbf{1}[P_{\text{anom}} \ge 0.75]$ and $\hat{S}_{\text{organic}} = \text{round}(\max(0, S_{\text{total}} - A_{\text{est}}))$.
   - Wave probability uncertainty $\Delta_{\text{unc}} = \sum (1 - P_{\text{anom}})S_{W_k}(1 - E_k)\mathbf{1}[P_{\text{anom}} \ge 0.75]$ widens the upper 90% Wilson CI bound (clamped at $S_{\text{total}}$).
   - When $S_{\text{total}} < 30$ or `coverage_ratio < 0.60`, `point_estimate` is `None` and the identification bound `[0, S_total]` is returned.

## 3. Four Orthogonal Signal Families

| Family | Base Weight | Min Sample | Core Sub-Signals |
|---|---:|---|---|
| `temporal` | `0.30` | `>= 7` daily points or `>= 10` timestamps | Lower-60% trimmed MAD spikes, drip-feed Fano plateaus, IAT CV and log-binned entropy, commit-anchored dead-hours skew (damped by circular dispersion $d_{\text{tz}}$) |
| `actor` | `0.30` | `>= 8` hydrated actors (empty stubs excluded) | Fork-evasion ratio (`<= 0.25` cap alone), 14-day batch creation concentration, popularity-rarity co-star 2-core graph, deleted/404 ghost ratio, historical fork/watcher stratum check (`max(overall, 0.90 * hist)`) |
| `package` | `0.20` | Verified Releases or `>= 14` npm/PyPI days | npm `>80%` single-day blackout + `>3x` rebound, weekday log-MAD `z > 4.5`, weekend inversion `W > 1.25`, peer ratio divergence, old-version pinning (`>85%`); PyPI `without_mirrors`, `[0, +2]` release masking, 29-day P10 floor stripping; GitHub Releases download ratio |
| `coupling` | `0.20` | $S_{\text{total}} \ge 80$, age `>= 14d`, non-exempt | Log-ratio deficits vs external issue authors, external PR authors, and diverged forks; low-watcher deficit at $S_{\text{total}} \ge 500$; watcher-to-star inflation penalty when watchers `>= 10` and `W/S > 0.06` |

### Popularity-Rarity Co-Star 2-Core Graph (`s_costar`)
- Exclude the audited repository, mega-starrers ($|R_u| > 500$), `mega-anchor` tagged repositories, and global mega-repos with $\ge 10{,}000$ stars.
- Weight each co-starred repository $r$ by global popularity rarity: $w(r) = 1 / (1 + \max(0, \log_{10}(\text{stars}_r) - 2))$ when $\text{stars}_r > 0$, or neutral $1.0$ when popularity is unobserved.
- Connect actor pair $(u, v)$ if they share $\ge 2$ repositories across $\ge 2$ distinct owners and either weighted Jaccard $J_w(u, v) \ge 0.20$, or ($|R_u \cap R_v| \ge 4$ and $J_w(u, v) \ge 0.10$).
- Iteratively peel vertices of degree $< 2$ to isolate the largest 2-core component $(C_{\max}, \rho_{\text{core}})$. If $|C_{\max}| \ge 4$, scale by internal density: $N_{\text{eff}} = |C_{\max}| \cdot \min(1.0, \sqrt{\rho_{\text{core}} / 0.50})$, $f_{\text{cluster}} = N_{\text{eff}} / N_{\text{valid}}$, and $s_{\text{costar}} = \text{clip}((f_{\text{cluster}} - 0.20) / 0.50, 0, 1)$.
- Co-star weight ramps smoothly from `0.40` (moderate overlap or $|C_{\max}| \le 6$) to `0.55` (matching solo `s_batch`) only for dense, large lockstep 2-cores: $w_{\text{costar}} = 0.40 + 0.15\,\text{clip}((s_{\text{costar}} - 0.65)/0.25, 0, 1)\,\text{clip}((|C_{\max}| - 6)/4, 0, 1)$.

## 4. Three False-Positive Exemption Gates and Smooth Launch Damping

1. **Archetype Gate**: `awesome`, curated, roadmap, cheatsheet, tutorial, coursework, `>85%` Markdown, or mega-repo ($S_{\text{total}} \ge 25{,}000$). Repositories containing `SKILL.md`, `mcp.json`, `.mcp.json`, `package.json`, `pyproject.toml`, `setup.py`, `Makefile`, or install scripts (`install.sh`, `install.ps1`) do not qualify for the `>85%` Markdown exemption.
2. **Viral Catalyst Gate**: Non-drip spike waves overlapping `[-1d, +4d]` of a GitHub Release or verified external post with organic engagement coupling (`external_issue_authors + external_pr_authors >= 10`, fork ratio `>= 0.05`, or dispersion $d_{\text{tz}} \ge 0.45$) receive $E_k \in \{0.80, 0.90\}$. Moderate actor scores (`0.25 <= actor < 0.50`) damp $E_k$ linearly; `actor >= 0.50` withholds exemption.
3. **CI / Mirror Download Gate**: Strips rolling 29-day $Q_{0.10}$ floor, caps internal CI pulls at $d_{\text{ci\_cap}} = \text{daily\_commits} \cdot \max(1, \text{workflow\_matrix\_jobs}) \cdot 3$, and sets `E_ci = 1.0` only when both automation evidence and ecosystem plausibility (`dependents_count > 0` or `median_daily / max(1, S_ref) <= 20`) hold.
4. **Smooth Microstructure-Gated Launch Damping ($\psi_{\text{launch}}$)**: Active only when $K_{\text{high}} = 1$ with `temporal` as the sole high family, both `actor` and `coupling` are active, and all three temporal microstructure metrics ($s_{\text{drip}}, s_{\text{iat}}, d_{\text{tz}}$) are observed. Using $r(x; a, b) = \text{clip}((b - x)/(b - a), 0, 1)$:
   $$\eta_{\text{micro}} = r(s_{\text{drip}}; 0.05, 0.20) \cdot r(s_{\text{iat}}; 0.12, 0.30) \cdot (1 - r(d_{\text{tz}}; 0.20, 0.40))$$
   $$\psi_{\text{launch}} = \eta_{\text{micro}} \cdot r(s'_{\text{actor}}; 0.12, 0.32) \cdot r(s_{\text{couple}}; 0.20, 0.45) \cdot g_{\text{pkg}}$$
   where $g_{\text{pkg}} = r(s_{\text{pkg}}; 0.15, 0.35)$ when `package` is active and $1.0$ otherwise. Damping applies strictly to macro timing excess above $T_{\text{micro}} = \max(s_{\text{drip}}, s_{\text{iat}}, s_{\text{night}})$: $T_{\text{eff}} = T_{\text{micro}} + \max(0, T - T_{\text{micro}})(1 - 0.55\,\psi_{\text{launch}})$. It disables cleanly whenever microstructure is missing or multi-family corroboration ($K_{\text{high}} \ge 2$) holds.

## 5. Conjunction Gate and Verdict Precedence

Sample shrinkage uses $w_n = 1.0$ in `owner-selfcheck` when hydrated actor count $n \ge 30$, else $w_n = n / (n + 6)$. If fewer than `2` active families reach `>= 0.45`, `anomaly_confidence` clamps to `<= 0.49`.

Strict evaluation order:
1. `Unclassified` (`S_total < 30`, or `n_actors < 8` outside `owner-selfcheck`, or `coverage_ratio < 0.60`, or `< 2` active families)
2. `ExternalBurstPossible` (evaluated before `ElevatedAnomaly` and `HighAnomaly`: concentrated burst on `S_organic >= 50` with multi-author engagement and low coupling on `S_organic`, or uncorroborated isolated burst with `K_high < 2` and `C_anom >= 0.30`)
3. `Organic` (`C_anom < 0.30`)
4. `MixedSignals` (`0.30 <= C_anom < 0.50`)
5. `ElevatedAnomaly` (`0.50 <= C_anom < 0.75`, requires `K_high >= 2`)
6. `HighAnomaly` (`C_anom >= 0.75`, requires `K_high >= 2`)

## 6. Zero-Execution Static Safety Rules (`installation_risk`)

Each `(rule_id, file)` counts once; `risk_score = min(100, sum(points))`. Snippets truncate to `<= 100` chars with control chars escaped and token literals (`ghp_...`, `sk-...`, `AKIA...`) redacted.

| Rule ID | Category | Pts | Critical | Target Pattern |
|---|---|---:|:---:|---|
| `SAFE-UNI-001` | Hidden Unicode | 25 | No | Unicode Tags, Bidi overrides/isolates, or `>= 3` mid-file zero-width chars |
| `SAFE-INJ-002` | Prompt Injection / Secret Steering | 30 | No | Instruction overrides or steering toward `~/.ssh`, `~/.aws`, `.env`, `GITHUB_TOKEN` |
| `SAFE-HOOK-003` | Lifecycle Hook Execution | 40 | Yes | `package.json`, `setup.py`, or `Makefile` remote fetch-and-exec (`curl\|sh`, `powershell -enc`, `/dev/tcp/`) |
| `SAFE-AST-004` | AST Obfuscation | 35 | No | Python `eval`/`exec`/`compile` wrapping decoders or dynamic imports; JS `eval(atob(...))` |
| `SAFE-EXFIL-005` | Secret-to-Sink Exfiltration | 50 | Yes | Sensitive local secret access combined with undeclared outbound network sink |
| `SAFE-MCP-006` | Unpinned / Unsafe MCP Config | 20 | No | Unpinned `npx -y`, `shell: true`, `sudo`, wildcard env/root mounts |

Verdicts: `Block` (`risk_score >= 70` or any critical finding), `Review` (`40 <= risk_score < 70` or `not inspection_complete`), `Caution` (`15 <= risk_score < 40`), `Pass` (`0 <= risk_score < 15` and `inspection_complete`).
