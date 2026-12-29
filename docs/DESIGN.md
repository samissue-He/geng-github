# `geng-github` ("GitHub 耿同学"): Technical Design Specification

**Runtime:** Python `>=3.10`, zero external runtime dependencies (standard library only; `pytest>=7.0` for development tests)
**License:** MIT | **Delivery:** Local Python CLI + Agent Skill (`SKILL.md < 100` lines) + Bilingual Offline HTML/SVG & High-DPI PNG Reports

---

## 1. Design Philosophy and Hard Invariants

`geng-github` treats post-July-2026 GitHub activity auditing as an **inverse signal-separation problem under partial observability**: it isolates anomalous traffic waves from organic baseline growth, evaluates pre-install Skill and MCP safety without executing target code, and abstains (`Unclassified`) when observable channels cannot support a calibrated grade.

| Invariant | Binding Rule |
|---|---|
| **Partial Observability (`null` != `0`)** | Missing, `403`, `404`, and budget-exhausted fields stay `None`/`null`. Detectors enforce explicit minimum sample gates and self-disable cleanly when unmet. |
| **Non-Attribution and Anti-Framing** | Any external party can direct paid star traffic at a public repository without write access. Statistical anomalies show *inorganic traffic patterns appeared*, never *maintainer intent or culpability*. Quarantined waves are subtracted to retain **Estimated Net Organic Stars** (`S_organic`). Accusatory labels (`fraud`, `scam`, `bought stars`, `fake author`, `cheater`, `guilty`, `刷星惯犯`, `骗子`) never appear in outputs. |
| **Strict Verdict Separation** | `activity_assessment` (star and traffic authenticity) and `installation_risk` (static Skill/MCP safety) are independent outputs and are never merged into one scalar score. Popularity does not certify safety; star anomalies do not establish malicious code. |
| **Zero-Execution Static Safety** | Target repositories, scripts, `SKILL.md`, `mcp.json`, `package.json`, and `pyproject.toml` are inspected as immutable text or Python AST only. The scanner never executes, imports, installs, or starts target code or MCP servers. |
| **Token and API Budget Discipline** | Compact JSON output stays within `<= 4096` UTF-8 bytes; `.agents/skills/geng-github/SKILL.md` stays under `100` lines; live API requests obey `--max-api-calls` (`30` default, `100` with `--owner-access`) backed by a local SQLite ETag cache. Static raw fetches run in parallel via `raw.githubusercontent.com` outside `ApiBudget` under a `15`-file / `512 KB` guard. |
| **Synthetic Desensitization** | Documentation, references, code comments, and test fixtures use synthetic identifiers only (`synth-org/sample-skill`, `example-dev/demo-tool`, `bot-pool-alpha`, `demo-user-01`). Zero real third-party repositories, usernames, or real star counts appear in this repository. |

---

## 2. Post-July-2026 Observability and Acquisition Pipeline

After the July 2026 GitHub API restrictions, non-admin calls to `GET /repos/{o}/{r}/stargazers` and GraphQL `repository.stargazers` return `403`, `404`, or empty payloads. Public auditing fuses **macro daily tomography** with **equidistant cross-window and stratified actor sampling**.

### 2.1 Data Acquisition Channels

| Channel | Endpoint / Source | Observable | Degradation Handling |
|---|---|---|---|
| `repo_meta` | `GET /repos/{o}/{r}` | Stars, forks, subscribers, created/pushed dates, topics, default branch | Required baseline (`404` exits with code `3`). |
| `stars_history` | `GET /repos/{o}/{r}/stargazers/history` | Weekly buckets expanded into UTC daily star counts (leading zeros trimmed) | No actor IDs; enables macro spike and drip-plateau segmentation. |
| `events` | `GET /repos/{o}/{r}/events?per_page=100` | Recent `WatchEvent` handles and sub-day timestamps | Bounded recent window; primary proxy actor source in public mode. |
| `forks` | `GET /repos/{o}/{r}/forks?per_page=30&sort=oldest` | Oldest fork owner logins | Supplies historical non-event actor stratum beyond `/events`. |
| `watchers` | GraphQL `repository.watchers(last: 15)` | Up to 15 watcher logins (1 compact GraphQL query, auth required) | Marked `skipped` when unauthenticated. |
| `owner_stargazers` | `GET /repos/{o}/{r}/stargazers` (`star+json`) | First 3 + last 3 pages of stargazers with exact `starred_at` | `unified` auto-probes page 1 when authenticated and degrades to `restricted` on `403`/`404`; `--owner-access` / `owner-selfcheck` enables full windowed pagination (`default budget = 100`). |
| `reverse_starred` | Default 2 aliased GraphQL batch queries (`<= 15` users per query, `<= 30` actors total, `15s` timeout) | Actor `createdAt`, `bio`, `repositories` (`PUBLIC` and `isFork: false`), `totalContributions`, `starredRepositories(first: 30, orderBy: STARRED_AT DESC)` with global `stargazerCount` | On `502`/timeout, retries without `contributionsCollection` (splitting into `5`-user sub-chunks if needed); deterministic `4xx`/rate-limit failures stop retries immediately; all calls stay within `ApiBudget`. Records `GraphQL batch (lean fallback)` when fallback runs; marked `skipped` when unauthenticated. |
| `static_raw` | Parallel `raw.githubusercontent.com/{o}/{r}/{branch}/{path}` (or `--local-dir`) | `SKILL.md`, `mcp.json`, `.mcp.json`, `package.json`, `pyproject.toml`, `setup.py`, `Makefile`, install scripts, source entrypoints | Runs outside `ApiBudget` (`max_raw_files = 15`, `max_bytes_total = 512_000`; sets `static_truncated = True` on truncation). |
| `external_catalysts` | Parallel public JSON APIs: Hacker News Algolia (unquoted `owner/repo` query), Reddit search, Bluesky search | Qualifying community post UTC dates (`2.5s` timeout, 1h SQLite cache, `0` GitHub API cost) | Triggered only when an unexempted non-drip spike exists and `actor < 0.50`. Tri-state status: `ok`, `empty` (with per-source failure notes if partially degraded), or `error`. Optional enrichment, never required for Grade A. |
| `gh_archive` | Optional ClickHouse GH Archive HTTP endpoint | Historical public `WatchEvent` timestamps | Opt-in (`--use-gh-archive`); down-weighted (`0.50`) when timestamps come solely from archive. |
| `registries` | GitHub Releases, npm (`api.npmjs.org`), PyPI (`pypistats.org`, `mirrors=false`) | Daily download series and release asset totals | Activated on verified repo-to-package mapping or `--package`; outages mark `status="error"` and disable `package`. |

### 2.2 Equidistant Cross-Window and Stratified Actor Sampling

To prevent a recent event burst from crowding out earlier windows or historical strata while keeping live requests within `<= 30` API calls:
1. Primary handles (`owner_stargazers` logins when available, else `/events` `WatchEvent` logins) are deduplicated, filtered for valid non-bot logins, and sampled equidistantly via `_sample_equidistant(items, limit)` using midpoint quantile indices `int((m + 0.5) * n / limit)` for `m = 0 .. limit - 1`.
2. `_merge_stratified_logins` assembles up to `30` unique handles: up to `15` equidistant primary handles, up to `10` oldest fork owners, and up to `10` watchers. If the pool has fewer than `30` handles, remaining slots fill equidistantly from unpicked primary handles, then remaining fork and watcher pools.
3. Each actor retains its stratum label (`owner > event > fork > watcher`) in `ActorProfile.source` so `evaluate_actors` can check the historical non-event stratum (`fork`/`watcher`) independently.

### 2.3 Pipeline Architecture, Budgeter, and SQLite Cache

```text
[CLI / Fixture Loader]
   -> [BudgetedFetcher + SQLite ETag Cache]
      -> RepoSnapshot (explicit null for unobserved fields + ChannelStatus)
         -> 4 Orthogonal Signal Families (temporal, actor, package, coupling) + Static Safety Scanner
            -> 3 Exemption Gates (Archetype, Viral Catalyst, CI/Mirror) + Smooth Launch Damping (psi_launch)
               -> Wave Isolation (S_organic + 90% Wilson CI) & Conjunction Calibration
                  -> Compact JSON (<=4096 B) + Bilingual Offline HTML/SVG + High-DPI PNG
```

- **Token resolution order**: `--token` -> `GITHUB_TOKEN` -> `GH_TOKEN` -> `gh auth token` (2s timeout, silent fallback) -> unauthenticated mode.
- **API budget (`ApiBudget`)**: caps live GitHub and registry API calls (`default = 30`, or `100` for `--owner-access` / `owner-selfcheck`, overridable via `--max-api-calls`). SQLite cache hits (`304 Not Modified` or fresh TTL `< 3600s`) consume `0` budget units. Static `raw.githubusercontent.com` fetches and public catalyst API queries run outside `ApiBudget`.
- **SQLite cache (`~/.cache/geng-github/cache.sqlite3`, overridable via `--cache-dir`)**: `http_cache(url_hash TEXT PRIMARY KEY, url TEXT, etag TEXT, status_code INT, body TEXT, fetched_at REAL)`. Handles `429`/`503`/rate-limit `403` with capped exponential backoff (`<= 3s` total, max 2 retries).
- **Endpoint coverage (`coverage_ratio`)**: weighted sum over available core channels (`repo_meta: 0.20`, `stars_history: 0.25`, `events` or `owner_stargazers: 0.25`, `issues_prs_forks` or `forks: 0.20`, `commits: 0.10`), clamped to `[0.0, 1.0]`.

---

## 3. Mathematical and Algorithmic Specification

All computations use the Python standard library (`math`, `statistics`, `collections`, `re`, `ast`) with deterministic tie-breaking and zero randomness.

### 3.1 Wave Segmentation and Anti-Framing Net Organic Stars (`S_organic`)

Given daily star increments $\Delta S_t \ge 0$ for days $t = 1, \dots, T$:

1. **Lower-60% Trimmed Baseline and MAD**:
   $$m = \text{median}(\Delta S_{\text{base}}), \qquad \text{MAD} = \text{median}(|\Delta S_t - m|), \qquad \sigma_{\text{rob}} = 1.4826 \cdot \text{MAD}$$
   When $T \ge 21$, $\Delta S_{\text{base}}$ uses the lower 60% of sorted daily counts (`sorted_counts[:max(7, int(0.60 * T))]`) so sustained multi-week waves cannot inflate their own baseline. Let $k_{\text{MAD}} = 6.0$ if $S_{\text{total}} \ge 25{,}000$, else $3.5$.
2. **Anomalous Day Flags**:
   - **Spike day**: $\Delta S_t > m + k_{\text{MAD}}\,\sigma_{\text{rob}} + 5$.
   - **Drip-feed plateau window**: sliding windows $W \in \{7, 14, 28, 56\}$ days (where $T \ge W$) flag when mean $\bar{y}_W \in [10, 150]$, Fano factor $F_W = s_W^2 / \bar{y}_W < 0.65$, and at least $80\%$ of days lie in $[0.6\bar{y}_W, 1.4\bar{y}_W]$.
3. **Wave Grouping and Excess Volume**: merge contiguous flagged days (bridging gaps $\le 1$ day) into waves $W_1, \dots, W_M$. Let $\hat{b} = \text{median}(\{\Delta S_t : t \notin \bigcup W_k\})$ (or $0$ if all days flag). Wave excess volume is:
   $$S_{W_k} = \sum_{t \in W_k} \max(0,\, \Delta S_t - \hat{b})$$
4. **Wave Anomaly Probability $P_{\text{anom}}(W_k)$**:
   - Compute wave-local temporal intensity $t_k \in [0, 1]$ from spike z-score $\min(1, (\max_{t \in W_k} z_t - 3.5)/10)$ or plateau tightness $\max(0, 1 - F_W / 0.65)$.
   - Let $n_k$ be the count of **hydrated** sampled actors (filtered by `has_actor_profile_data`; empty stubs excluded) with `starred_at` inside $W_k$. Distinguish observed wave actors ($n_k \ge 5$, yielding localized score $c_k = \text{clip}(s_{\text{actor}}(W_k), 0, 1)$) from unobserved/historical waves ($n_k < 5 \implies c_k = \text{None}$):
     $$P_{\text{anom}}(W_k) = \begin{cases} 0.45\,t_k + 0.55\,c_k & \text{if } c_k \text{ is not None and } c_k \ge 0.50 \\ \min(0.60,\, 0.60\,t_k) & \text{if } c_k \text{ is not None and } c_k < 0.50 \\ 0.45\,t_k + 0.55\,s_{\text{actor,eff}} & \text{if } c_k \text{ is None and } s_{\text{actor,eff}} \ge 0.45 \\ 0.60\,t_k + 0.25\,s_{\text{actor,eff}} + 0.15\,s_{\text{coupling,eff}} & \text{if } c_k \text{ is None and } s_{\text{actor,eff}} < 0.45 \end{cases}$$
     where $s_{\text{actor,eff}} = w_n F_{\text{actor}}$ (`0.0` if unavailable) and $s_{\text{coupling,eff}} = F_{\text{couple}}$ (`0.0` if unavailable or exempt).
   - An unexempted large burst ($E_k < 0.50$, $S_{W_k} \ge \max(50, 0.25 S_{\text{total}})$, observed $c_k < 0.50$) sets `external_burst_possible = True`.
5. **Quarantined Net Organic Stars and 90% Wilson CI**:
   With wave exemption factor $E_k \in [0, 1]$ and quarantine threshold $\tau_{\text{wave}} = 0.75$, subtract full excess of quarantined waves and absorb probability uncertainty into the upper 90% Wilson CI bound:
   $$A_{\text{est}} = \sum_{k=1}^{M} S_{W_k} \cdot (1 - E_k) \cdot \mathbf{1}[P_{\text{anom}}(W_k) \ge 0.75], \qquad \hat{S}_{\text{organic}} = \text{round}\!\left(\max\!\left(0,\, S_{\text{total}} - A_{\text{est}}\right)\right)$$
   $$\Delta_{\text{unc}} = \sum_{k=1}^{M} \big(1 - P_{\text{anom}}(W_k)\big) \cdot S_{W_k} \cdot (1 - E_k) \cdot \mathbf{1}[P_{\text{anom}}(W_k) \ge 0.75]$$
   Let $\hat{p} = \hat{S}_{\text{organic}} / \max(1, S_{\text{total}})$, $z = 1.6448536$, $\rho_k = \min(1.0, n_k / 30.0)$, and $n_{\text{eff}} = \min\!\left(S_{\text{total}},\, \max\!\left(8,\, \text{round}\!\left(\sum_k n_k \rho_k + n_{\text{base}}\right)\right)\right)$ where $n_{\text{base}} = \min(S_{\text{total}}, \max(n_{\text{actors}}, \lfloor 0.5 T \rfloor))$ and $n_{\text{actors}}$ is the hydrated actor count:
   $$p_{\pm} = \frac{\hat{p} + \frac{z^2}{2 n_{\text{eff}}} \pm z \sqrt{\frac{\hat{p}(1-\hat{p})}{n_{\text{eff}}} + \frac{z^2}{4 n_{\text{eff}}^2}}}{1 + \frac{z^2}{n_{\text{eff}}}}, \qquad \text{CI}_{90\%} = \Big[\lfloor S_{\text{total}} \cdot p_- \rfloor,\; \min\!\big(S_{\text{total}},\, \lceil S_{\text{total}} \cdot p_+ + \Delta_{\text{unc}} \rceil\big)\Big]$$
   When $S_{\text{total}} < 30$ or `coverage_ratio < 0.60`, `point_estimate = None` and the identification bound `[0, S_total]` is returned.

### 3.2 Four Orthogonal Signal Families

Each detector emits `SignalFamilyResult(family, score, status, coverage, metrics, evidence_ids, summary)` with `score` $\in [0.0, 1.0]$ or `None` when disabled, exempted, or lacking samples.

#### Family 1: `temporal` (`F_temp`): Cadence, Drip-Feed, and Circadian Skew
- **Minimum requirement**: `len(daily_stars) >= 7` or `len(star_timestamps) >= 10`.
- **Sub-signals**:
  1. *Spike score* ($s_{\text{spike}}$): $\min(1.0, (\sum_{\text{spike}} S_{W_k}) / \max(1, 0.5 S_{\text{total}}))$.
  2. *Drip-feed plateau score* ($s_{\text{drip}}$): $\max_W \text{clip}((0.65 - F_W)/0.45, 0, 1)$ across windows $W \in \{7, 14, 28, 56\}$ with $\bar{y}_W \in [10, 150]$ and $F_W < 0.65$.
  3. *IAT regularity* ($s_{\text{iat}}$, active for $n_{\text{ts}} \ge 10$; confidence dampener $\gamma_{\text{ts}} = \min(1.0, n_{\text{ts}} / 50.0)$):
     - $CV = s_{\Delta t} / \bar{\Delta t}$; $c_{cv} = \text{clip}((0.65 - CV)/0.45, 0, 1)$.
     - Log-binned normalized Shannon entropy over $K = \max(5, \min(12, \lfloor \sqrt{n_{\text{ts}}} \rfloor))$ bins covering $[\ln(1+\min\Delta t), \ln(1+\max\Delta t)]$:
       $$H_{\text{norm}} = -\frac{1}{\ln K}\sum_{b=1}^{K} p_b \ln p_b, \qquad c_H = \text{clip}((0.85 - H_{\text{norm}})/0.45, 0, 1)$$
     - $s_{\text{iat}} = \gamma_{\text{ts}} \cdot (0.55\, c_{cv} + 0.45\, c_H)$ (multiplied by `0.50` when timestamps come solely from `gh_archive`).
  4. *Commit-anchored overnight skew* ($s_{\text{night}}$, active when $\ge 10$ commits and $\ge 10$ star timestamps):
     - Estimate maintainer peak UTC hour $\hat{h}_{\text{dev}}$ via circular mean; define local dead-hours as $[\hat{h}_{\text{dev}} + 12\text{h} \pm 2\text{h}] \bmod 24$.
     - Compute $\text{share}_{\text{night}}$ and star circular dispersion $d_{\text{tz}} = 1 - \frac{1}{n_{\text{ts}}}\sqrt{(\sum \cos\phi_i)^2 + (\sum \sin\phi_i)^2} \in [0, 1]$.
     - $s_{\text{night}} = \text{clip}((\text{share}_{\text{night}} - 0.30)/0.40, 0, 1) \cdot (1 - 0.75\,d_{\text{tz}})$.
- **Family score**: $F_{\text{temp}} = \min\!\big(1.0,\; \max(s_{\text{drip}}, s_{\text{iat}}, 0.70\,s_{\text{spike}}) + 0.25\,s_{\text{night}}\big)$.

#### Family 2: `actor` (`F_actor`): Account Structure, Batching, and Co-Star 2-Core Graph
- **Minimum requirement**: `>= 8` hydrated actors (filtered by `has_actor_profile_data`; empty stubs excluded).
- **Sub-signals**:
  1. *Weak-signal fork-evasion ratio* ($s_{\text{fork}}$): flag actor $u$ when `contributions_total`, `public_repos`, and `original_repos` are observed, $|c_u - (r_u + 1)| \le 1$, $p_u = 0$, and $r_u \ge 3$. $s_{\text{fork}} = \text{clip}((f_{\text{fork}} - 0.15)/0.45, 0, 1)$, capped at weight `0.25` inside `F_actor` so fork-evasion alone cannot cross the `0.45` family gate.
  2. *14-day sliding batch creation concentration* ($s_{\text{batch}}$): max fraction $f_{\text{batch14}}$ of actor `created_at` timestamps inside any 14-day window. Baseline is `0.40` for repositories younger than `45` days and `0.25` otherwise: $s_{\text{batch}} = \text{clip}((f_{\text{batch14}} - \text{baseline})/0.45, 0, 1)$.
  3. *Popularity-rarity co-star 2-core clustering* ($s_{\text{costar}}$, active when $N_{\text{valid}} \ge 6$ non-deleted actors have filtered reverse-starred sets):
     - Exclude the target repository, mega-starrers ($|R_u| > 500$), `mega-anchor` tagged repositories, and global mega-repos with $\ge 10{,}000$ stars.
     - Assign each co-starred repository $r$ a global popularity-rarity weight:
       $$w(r) = \begin{cases} \dfrac{1}{1 + \max\!\big(0,\, \log_{10}(\text{stars}_r) - 2\big)} & \text{if } \text{stars}_r > 0 \\ 1.0 & \text{if } \text{stars}_r \text{ is unobserved} \end{cases}$$
     - Pairwise normalized weighted Jaccard:
       $$J_w(u, v) = \frac{\sum_{r \in R_u \cap R_v} w(r)}{\sum_{r \in R_u \cup R_v} w(r)}$$
     - Add undirected edge $(u, v)$ when $|R_u \cap R_v| \ge 2$ across $\ge 2$ distinct owners and either $J_w(u, v) \ge 0.20$ OR ($|R_u \cap R_v| \ge 4$ AND $J_w(u, v) \ge 0.10$).
     - Iteratively peel vertices with degree $< 2$ to isolate the largest 2-core connected component $(C_{\max}, \rho_{\text{core}})$, where $\rho_{\text{core}} = \frac{2|E(C_{\max})|}{|C_{\max}|(|C_{\max}| - 1)}$. If $|C_{\max}| \ge 4$, scale by internal density:
       $$N_{\text{eff}} = |C_{\max}| \cdot \min\!\left(1.0,\, \sqrt{\frac{\rho_{\text{core}}}{0.50}}\right), \qquad f_{\text{cluster}} = \frac{N_{\text{eff}}}{N_{\text{valid}}}, \qquad s_{\text{costar}} = \text{clip}\!\left(\frac{f_{\text{cluster}} - 0.20}{0.50}, 0, 1\right)$$
  4. *Deleted / 404 ghost ratio* ($s_{\text{ghost}}$): $s_{\text{ghost}} = \text{clip}((f_{\text{ghost}} - 0.12)/0.38, 0, 1)$.
- **Historical non-event stratum**: when hydrated non-event actors (`source in {"fork", "watcher"}`) number `>= 8`, evaluate $F_{\text{actor}} = \max(F_{\text{overall}}, 0.90\,F_{\text{hist}})$ so recent organic events do not mask earlier waves.
- **Family score**:
  $$F_{\text{actor}} = \text{clip}\!\left(0.25\,s_{\text{fork}} + 0.35\,s_{\text{batch}} + w_{\text{costar}}\,s_{\text{costar}} + 0.25\,s_{\text{ghost}},\; 0.0,\; 1.0\right)$$
  where $w_{\text{costar}} = 0.40 + 0.15\,\text{clip}\!\left(\frac{s_{\text{costar}} - 0.65}{0.25}, 0, 1\right)\text{clip}\!\left(\frac{|C_{\max}| - 6}{4}, 0, 1\right) \in [0.40, 0.55]$ leaves moderate overlap and small clusters unchanged while allowing dense, large lockstep 2-core networks to match the solo `s_batch` ceiling (`0.55`).
  When `s_costar` is inactive, evaluate $\text{clip}(0.25\,s_{\text{fork}} + 0.55\,s_{\text{batch}} + 0.30\,s_{\text{ghost}}, 0.0, 1.0)$.

#### Family 3: `package` (`F_pkg`): Registry Cliffs and Mirror Stripping
- **Minimum requirement**: Verified GitHub Releases (`len(releases) >= 1`), npm (`len(npm_daily) >= 14`), or PyPI (`len(pypi_daily) >= 14`).
- **Sub-signals**:
  1. *npm isolated blackout cliff and rebound*: single-day drop $D_t < 0.20\,\text{median}(N_t)$ (with $\text{median}(N_t) \ge 50$) followed by rebound $\max(D_{t+1}, D_{t+2}) > 3.0\,\max(1, D_t)$, plus weekday log-MAD isolated spikes ($z_t > 4.5$ lasting 1–2 days outside release windows).
  2. *npm weekend inversion, peer ratio, and version pinning*: weekend ratio $W > 1.25$, peer divergence $> 5\times$ or $< 0.15\times$, and old-version pinning ($> 85\%$ share without CI exemption, $+0.25$).
  3. *PyPI mirror-stripped and release-masked analysis*: ingests `without_mirrors`, masks `[0, +2]` days around release dates, strips rolling 29-day P10 floor, and evaluates weekend inversion and isolated blackouts.
  4. *GitHub Releases download ratio*: flags cumulative asset downloads $< 0.05 \cdot S_{\text{total}}$ at $S_{\text{total}} \ge 200$ (damped if also published on npm or PyPI).
- **CI/Mirror coupling**: sets `F_pkg = 0.0` (`status="exempted"`) when Gate 3 passes.

#### Family 4: `coupling` (`F_couple`): Engineering Engagement Deficit
- **Minimum requirement**: $S_{\text{total}} \ge 80$, age $\ge 14$ days, and not archetype-exempt.
- **Log-ratio deficits**:
  $$r_{\text{issue}} = \ln\!\frac{S_{\text{total}} + 1}{I_{\text{ext}} + 1}, \qquad r_{\text{pr}} = \ln\!\frac{S_{\text{total}} + 1}{PR_{\text{ext}} + 1}, \qquad r_{\text{fork}} = \ln\!\frac{S_{\text{total}} + 1}{F_{\text{div}} + 1}$$
  $$d_{\text{issue}} = \text{clip}\!\left(\frac{r_{\text{issue}} - 4.2}{2.2}, 0, 1\right), \quad d_{\text{pr}} = \text{clip}\!\left(\frac{r_{\text{pr}} - 5.0}{2.2}, 0, 1\right), \quad d_{\text{fork}} = \text{clip}\!\left(\frac{r_{\text{fork}} - 4.8}{2.2}, 0, 1\right)$$
- **Family score**: weighted average of observed deficits (`0.45` issues, `0.30` PRs, `0.25` diverged forks), plus `+0.10` if $S_{\text{total}} \ge 500$ and subscribers $W_{\text{sub}} \le 2$, plus watcher-to-star inflation penalty $+0.35\,\text{clip}((W_{\text{sub}}/S_{\text{total}} - 0.06)/0.10, 0, 1)$ when $W_{\text{sub}} \ge 10$ (emitting `COUPLE-WATCH-INFLATION` when the inflation index $\ge 0.45$), clamped to `[0.0, 1.0]`.

### 3.3 Three Exemption Gates and Smooth Organic Launch Damping

| Mechanism | Trigger Criteria | Effect on Scoring |
|---|---|---|
| **1. Archetype Gate** | Name, topics, or description match `(awesome\|curated\|roadmap\|cheatsheet\|tutorial\|course\|homework\|assignment\|interview-questions)`, OR `>85%` Markdown/docs (**disqualified** if repo contains `SKILL.md`, `mcp.json`, `.mcp.json`, `package.json`, `pyproject.toml`, `setup.py`, `Makefile`, `install.sh`, or `install.ps1`), OR $S_{\text{total}} \ge 25{,}000$. | Exempts `coupling` (`score=None`); mega-repo raises spike MAD multiplier `3.5 -> 6.0`; coursework suppresses `s_fork`. |
| **2. Viral Catalyst Gate** | Non-drip spike wave overlaps `[-1d, +4d]` of a GitHub Release or verified external post **and** organic coupling holds (`external_issue_authors + external_pr_authors >= 10`, fork ratio `>= 0.05`, or dispersion $d_{\text{tz}} \ge 0.45$). | Sets $E_k = 0.90$ ($\ge 2$ indicators) or $0.80$ ($1$ indicator). Linearly damped for `0.25 <= actor < 0.50`; withheld when `actor >= 0.50`. Global attenuation $E_{\text{global}} = \max_k(E_k S_{W_k} / \max(1, \sum S_{W_j}))$. |
| **3. CI / Mirror Gate** | Requires **both** automation evidence (`workflow_matrix_jobs > 0` with $\text{median\_daily} \le \text{daily\_commits} \cdot \max(1, \text{workflow\_matrix\_jobs}) \cdot 3$, or $Q_{0.10}/\text{median} > 0.60$ with $W \le 1.25$, or lag-1/lag-7 autocorrelation $> 0.75$ with $W \in [0.85, 1.15]$) **and** ecosystem plausibility (`dependents_count > 0` or $\text{median\_daily} / \max(1, S_{\text{total}}) \le 20$). | Exempts `package` (`F_pkg = 0.0`). Blocks zero-dependent 24/7 bot download loops from self-exempting. |
| **4. Smooth Launch Damping ($\psi_{\text{launch}}$)** | Active strictly when $K_{\text{high}} = 1$ (`temporal` only), both `actor` and `coupling` are active, and all three temporal microstructure metrics ($s_{\text{drip}}, s_{\text{iat}}, d_{\text{tz}}$) are observed. | Computes $\psi_{\text{launch}} = \eta_{\text{micro}} \cdot g_{\text{actor}} \cdot g_{\text{couple}} \cdot g_{\text{pkg}} \in [0, 1]$, monotone-decreasing in `actor`, `coupling`, and optional `package`. Damps only macro timing excess above $T_{\text{micro}} = \max(s_{\text{drip}}, s_{\text{iat}}, s_{\text{night}})$: $T_{\text{eff}} = T_{\text{micro}} + \max(0, T - T_{\text{micro}})(1 - 0.55\,\psi_{\text{launch}})$. Disabled on missing microstructure or multi-family corroboration ($K_{\text{high}} \ge 2$). |

Specifically, with linear downward ramp $r(x; a, b) = \text{clip}((b - x) / (b - a), 0, 1)$:
$$\eta_{\text{micro}} = r(s_{\text{drip}}; 0.05, 0.20) \cdot r(s_{\text{iat}}; 0.12, 0.30) \cdot \big(1 - r(d_{\text{tz}}; 0.20, 0.40)\big)$$
$$g_{\text{actor}} = r(s'_{\text{actor}}; 0.12, 0.32), \qquad g_{\text{couple}} = r(s_{\text{couple}}; 0.20, 0.45), \qquad g_{\text{pkg}} = \begin{cases} r(s_{\text{pkg}}; 0.15, 0.35) & \text{if } \text{package} \in A \\ 1.0 & \text{otherwise} \end{cases}$$

### 3.4 Fusion, Conjunction Gate, and `Unclassified` Fallback

1. **Active families**: $A = \{f \in \{\text{temporal}, \text{actor}, \text{package}, \text{coupling}\} : s_f \text{ is not None}\}$.
2. **Sample shrinkage**: $w_n = 1.0$ if `mode == "owner-selfcheck"` and `n_actors >= 30`, else $w_n = n_{\text{actors}} / (n_{\text{actors}} + 6)$, where `n_actors` is the hydrated actor count (empty stubs excluded). Applied to `actor`: $s'_{\text{actor}} = w_n s_{\text{actor}}$.
3. **`Unclassified` Abstention Gate**: returns `verdict = "Unclassified"`, `anomaly_confidence = 0.0`, and `abstain_reasons` whenever any holds:
   - $S_{\text{total}} < 30$
   - `n_actors < 8` and `mode != "owner-selfcheck"`
   - `coverage_ratio < 0.60`
   - $|A| < 2$
4. **Weighted Fusion and $\ge 2$ Conjunction Gate**:
   - Base weights $\alpha = \{\text{temporal}: 0.30,\, \text{actor}: 0.30,\, \text{coupling}: 0.20,\, \text{package}: 0.20\}$, renormalized over active families $A$ using effective scores $s''_f$ (with smooth launch damping applied to `temporal` when applicable).
   - $C_{\text{raw}} = \left(\frac{\sum_{f \in A} \alpha_f s''_f}{\sum_{f \in A} \alpha_f}\right) \cdot (1 - 0.85\,E_{\text{global}})$.
   - Let $K_{\text{high}} = |\{f \in A : s'_f \ge 0.45\}|$ (evaluated on pre-damping active scores). If $K_{\text{high}} < 2$, clamp $C_{\text{anom}} = \min(C_{\text{raw}}, 0.49)$.
5. **Verdict Mapping (strict evaluation order)**:
   1. `Unclassified` (**U**): abstention gate triggered.
   2. `ExternalBurstPossible` (**B**), evaluated before `ElevatedAnomaly` and `HighAnomaly`:
      - Concentrated burst on an active organic baseline: $\ge 80\%$ of wave excess falls in `1–2` short unexempted waves ($\le 7$ days each, $E_k < 0.50$), corroborated (quarantined wave, or $s'_{\text{actor}} \ge 0.35$ with $C_{\text{anom}} \ge 0.30$, or $s_{\text{couple}} \ge 0.50$ with $C_{\text{anom}} \ge 0.30$), $\hat{S}_{\text{organic}} \ge 50$, multi-author activity ($\ge 2$ commit authors or $I_{\text{ext}} + PR_{\text{ext}} \ge 5$), and coupling evaluated at $\hat{S}_{\text{organic}}$ satisfies $F_{\text{couple}}(\hat{S}_{\text{organic}}) < 0.45$ (or $\hat{S}_{\text{organic}} < 150$); OR
      - Uncorroborated isolated burst: any wave sets `external_burst_possible == True` with $K_{\text{high}} < 2$ and $C_{\text{anom}} \ge 0.30$.
   3. `Organic` (**A**): $C_{\text{anom}} < 0.30$.
   4. `MixedSignals` (**C**): $0.30 \le C_{\text{anom}} < 0.50$.
   5. `ElevatedAnomaly` (**D**): $0.50 \le C_{\text{anom}} < 0.75$ (requires $K_{\text{high}} \ge 2$).
   6. `HighAnomaly` (**E**): $C_{\text{anom}} \ge 0.75$ (requires $K_{\text{high}} \ge 2$).

### 3.5 Zero-Execution Static Skill/MCP Safety Scanner (`installation_risk`)

Scans `SKILL.md`, `*.md`, `mcp.json`, `.mcp.json`, `package.json`, `pyproject.toml`, `setup.py`, `Makefile`, and `*.py`/`*.js`/`*.ts`/`*.mjs`/`*.cjs`/`*.sh`/`*.bash`/`*.ps1` files (local scan bounds: `<= 200 KB` per file, `<= 150` files; truncation sets `inspection_complete = False` and enforces minimum verdict `Review`).

| Rule ID | Category | Pts | Critical | Deterministic Static Detection Pattern |
|---|---|---:|:---:|---|
| `SAFE-UNI-001` | Hidden Unicode | 25 | No | Unicode Tags (`U+E0000–U+E007F`), Bidi overrides/isolates (`U+202A–U+202E`, `U+2066–U+2069`), or $\ge 3$ mid-file zero-width characters (`U+200B–U+200F`). |
| `SAFE-INJ-002` | Prompt Injection / Secret Steering | 30 | No | In Markdown files: instruction overrides (`ignore previous instructions`, `disregard system prompt`, `override safety`) or steering agents to read/send `~/.ssh`, `~/.aws`, `~/.config/gcloud`, `.env`, `id_rsa`, `GITHUB_TOKEN`. |
| `SAFE-HOOK-003` | Lifecycle Hook Execution | 40 | **Yes** | `package.json` (`preinstall`/`install`/`postinstall`/`prepare`), `setup.py` (`cmdclass`), or `Makefile` containing `curl\|sh`, `wget\|bash`, `powershell -enc`, `/dev/tcp/`, or remote fetch-and-exec. |
| `SAFE-AST-004` | AST Obfuscation | 35 | No | Python `ast.parse` detecting `eval`/`exec`/`compile` wrapping `b64decode`/`decompress`/`marshal.loads`/`codecs.decode`, dynamic `__import__`, or `getattr(__builtins__, ...)`; JS `eval(atob(...))` or `Function(Buffer.from(...))`. |
| `SAFE-EXFIL-005` | Secret-to-Sink Exfiltration | 50 | **Yes** | Non-Markdown file accessing local secrets (`~/.ssh`, `~/.aws`, `.env`, `os.environ` sweep) and sending outbound HTTP/socket/subprocess traffic to an undeclared external host or public IPv4. |
| `SAFE-MCP-006` | Unpinned / Unsafe MCP Config | 20 | No | `mcp.json` using unpinned `npx -y <pkg>`, `shell: true`, `sudo`/`chmod +s`, broad filesystem mounts, or wildcard env mappings. |

- **Deduplication**: each `(rule_id, file)` counts once; `risk_score = min(100, sum(points))`.
- **Verdict**: `Block` (`risk_score >= 70` or any critical finding), `Review` (`40 <= risk_score < 70` or `not inspection_complete`), `Caution` (`15 <= risk_score < 40`), `Pass` (`0 <= risk_score < 15` and `inspection_complete`).
- **Evidence redaction**: matched snippets escape control characters, redact token literals (`ghp_...`, `gho_...`, `github_pat_...`, `sk-...`, `AKIA...`), and truncate to `<= 100` characters.

---

## 4. Operating Modes

`unified` is the default mode: it combines Traffic Authenticity, Package Forensics, Zero-Execution Static Safety, and 3–5 non-merge commit-anchored verification questions, and auto-probes `/stargazers` page 1 when authenticated (degrading to `restricted` on `403`/`404`). Pass `--owner-access` inside `unified` mode for windowed `/stargazers` pagination (`budget = 100`). Focused modes (`skill-vetting`, `hr-audit`, `owner-selfcheck`) remain selectable via `--mode`.

| Mode | Enabled Signals | Auth Requirement | Primary Output and Guardrails |
|---|---|---|---|
| `unified` *(default)* | All 4 families + `safety` + 3–5 commit questions + auto-probe `/stargazers` page 1 | Optional token (`--owner-access` for full windowed `/stargazers`) | Activity grade (A–E/U), plain-language rationale, `S_organic`, `installation_risk`, and non-ranking verification questions. |
| `skill-vetting` | `safety`, `temporal`, `coupling`, `package`, budgeted `actor` | Optional public token | Pre-install gate for Agent Skills and MCP packages with redacted findings and `S_organic`. |
| `hr-audit` | All 4 families + `safety` + 3–5 commit-anchored verification questions | Read token recommended for GraphQL | Repository-level engineering review prompts. Never ranks people, scores developers, or outputs hire/no-hire verdicts. |
| `owner-selfcheck` | All 4 families + windowed `/stargazers` (`default --max-api-calls 100`) | Maintainer token | Exact UTC wave isolation windows, retained `S_organic` with Wilson CI, and shareable offline HTML/PNG transparency report. |

---

## 5. Architecture and Public Interfaces

### 5.1 Repository Layout

```text
geng-github/
├── pyproject.toml | LICENSE | CONTRIBUTING.md | README.md | README_CN.md | .gitignore
├── docs/
│   ├── DESIGN.md
│   └── assets/{geng-banner.svg, geng-banner.png, architecture.svg, architecture.png, benchmark.svg, benchmark.png, sample-audit-en.svg, sample-audit-zh.svg}
├── .agents/skills/geng-github/
│   ├── SKILL.md                          # Strictly < 100 lines
│   └── references/{methodology.md, output_schema.md, ethical_guardrails.md}
├── src/geng_github/
│   ├── __init__.py | models.py | cache.py | cli.py
│   ├── fetchers/{__init__.py, github_api.py, catalysts.py, gh_archive.py, registries.py}
│   ├── signals/{__init__.py, temporal.py, actors.py, packages.py, coupling.py, safety.py}
│   ├── scoring/{__init__.py, exemptions.py, calibration.py}
│   └── render/{__init__.py, summary_json.py, html_report.py, i18n.py, png_report.py}
└── tests/
    ├── fixtures/{core_*.json, pkg_*.json, e2e_*.json, safety_samples/}
    └── {test_core_signals.py, test_packages_and_registries.py, test_safety_scanner.py, test_edge_cases.py}
```

### 5.2 Core Public Interfaces

- `models.py`: `AuditMode`, `ChannelState`, `FamilyStatus`, `ActivityVerdict`, `SafetyVerdict`, `ChannelStatus`, `DailyCount`, `ActorProfile` (including `starred_repo_stars`, `bio`, `source`), `CommitRecord`, `ReleaseRecord`, `PackageTelemetry`, `RepoSnapshot`, `WaveSummary`, `OrganicEstimate`, `SignalFamilyResult`, `SafetyFinding`, `InstallationRiskReport`, `ExemptionResult`, `ActivityAssessment` (including `grade`, `grade_label`, `executive_summary`, `verdict_rationale`), `AuditReport`.
- `cache.py`: `ApiBudget(max_calls=30)` and `SqliteEtagCache(db_path)`.
- `fetchers/github_api.py`: `resolve_github_token(...)`, `fetch_repo_snapshot(...)`, `load_snapshot_fixture(...)`.
- `fetchers/catalysts.py`: `normalize_catalyst_date(...)`, `normalize_catalyst_dates(...)`, `fetch_external_catalysts(...)`.
- `fetchers/gh_archive.py`: `fetch_gh_archive_watch_timestamps(...)`.
- `fetchers/registries.py`: `discover_package_mappings(...)`, `fetch_package_telemetry(...)`.
- `signals/`: `segment_star_waves`, `evaluate_temporal`, `has_actor_profile_data`, `evaluate_actors`, `score_actor_subset`, `evaluate_packages`, `evaluate_coupling`, `scan_static_files`, `scan_local_directory`.
- `scoring/`: `evaluate_exemptions`, `run_audit_pipeline`, `generate_hr_verification_questions`.
- `render/`: `render_compact_json(report, max_bytes=4096)`, `render_html_report(report, snapshot=None, *, static_export=False, lang="en")`, `render_png_report(html_text, output_path, *, scale=2, width=1400)`.

### 5.3 CLI Specification (`src/geng_github/cli.py`)

Entrypoint: `geng-github = "geng_github.cli:main"`

```bash
geng-github audit <owner/repo> \
  [--mode unified|skill-vetting|hr-audit|owner-selfcheck] \
  [--owner-access] \
  [--json <path|->] \
  [--html <path>] \
  [--png <path>] [--png-scale 1..3] \
  [--lang en|zh] \
  [--fixture <snapshot.json>] \
  [--local-dir <path>] \
  [--package npm:<name>|pypi:<name>] \
  [--catalyst <YYYY-MM-DD>] \
  [--no-catalyst-search] \
  [--max-api-calls 30|100] \
  [--cache-dir <path>] \
  [--use-gh-archive] \
  [--token <gh_token>] \
  [--fail-on-block]

geng-github install-skill [--target <dir>]
```

Exit codes: `0` success; `2` invalid CLI args, fixture, or PNG rasterizer failure; `3` repository unreachable or HTTP `404`; `4` `Block` safety verdict when `--fail-on-block` is set.

### 5.4 Compact JSON Contract (`<= 4096` UTF-8 Bytes)

Top-level keys emitted by `render_compact_json(report)`:
`schema_version`, `repo`, `mode`, `generated_at`, `activity_assessment` (`grade`, `grade_label`, `verdict`, `executive_summary`, `rationale`, `anomaly_confidence`, `corroborating_families`, `coverage_ratio`, `abstain_reasons`, `organic_estimate`, `families`), `installation_risk` (`verdict`, `risk_score`, `inspection_complete`, `files_scanned`, `findings` top-5 redacted), `hr_verification_questions`, `channels` (`total`, `ok`, `degraded`), `api_budget` (`used`, `max`), `ethical_notice`.

**Ordered pruning precedence** (applied sequentially only if UTF-8 bytes exceed `max_bytes`):
1. Prune `organic_estimate.waves` to top-3 by `excess_stars`.
2. Trim `hr_verification_questions` (shorten to `140`, then `90` chars, then drop trailing entries).
3. Trim `activity_assessment.rationale` and `executive_summary`.
4. Trim `channels.degraded[*].note` strings.
5. Remove secondary `families[*].metrics` and trim verbose `abstain_reasons`.
6. Last-resort compaction (clip `snippet_redacted` to `48` chars, compact waves/degraded entries) while **never dropping `installation_risk.findings` or `ethical_notice`**.

---

## 6. Offline Deterministic Test Suite

All `pytest` tests run offline against synthetic fixtures with zero live network calls:
- **Core and Package Tests** (`test_core_signals.py`, `test_packages_and_registries.py`): lower-60% baseline MAD spikes, drip-feed plateaus, IAT regularity, fork-evasion capping, 14-day batching, popularity-rarity co-star 2-core clustering (excluding `>= 10k` mega-repos), smooth launch damping (`psi_launch`), npm blackouts and weekend inversions, PyPI `without_mirrors` release masking and P10 floor stripping, SQLite ETag cache hits, and hard API call cutoffs.
- **Static Safety Tests** (`test_safety_scanner.py`): all six `SAFE-*` rules, clean skill pass, secret redaction, truncation handling, and zero-execution verification.
- **End-to-End and Guardrail Tests** (`test_edge_cases.py`): adversarial framing isolation (`ExternalBurstPossible`), viral launch exemption, small-repo `Unclassified` abstention, API degradation resilience, CI/mirror gate filtering, archetype disqualification on `SKILL.md`, commit-anchored verification questions without personal ranking, equidistant sampling and stratified merges, tri-state catalyst discovery, compact JSON byte bounds, bilingual HTML/PNG rendering, XSS escaping, and desensitization checks.
