---
name: geng-github
description: Audit GitHub repositories for post-July-2026 star and traffic authenticity, net organic stars, commit-anchored engineering signals, and zero-execution Skill/MCP static safety in one unified pass.
---

# geng-github

Audit GitHub repositories or local Skill/MCP folders with one CLI call. The tool uses Python `>=3.10` standard library only. It outputs compact JSON (`<= 4096` UTF-8 bytes), bilingual offline HTML, and high-DPI PNG sheets.

## Execution Workflow (Single-Run Default)

1. Run **one** `geng-github audit` command with `--json -`. Add `--html`, `--png`, or `--lang zh` in that same command when the user asks for visual reports.
2. Parse the JSON stdout directly. Do not run extra status commands or re-run the CLI without new inputs. Read `references/*.md` only when the user asks for formula, schema, or policy details.
3. Run **zero** web searches by default. The CLI filters `>= 10k`-star mega-repos and applies smooth organic-burst damping. It queries public HN, Reddit, and Bluesky APIs only on unexempted spikes when `actor < 0.50`.
4. Run **at most one** web search only when Step 1 returns Grade `B` or `C`, `corroborating_families <= 1`, `families.actor.score < 0.45`, and an unexempted non-drip spike (`exemption_factor < 0.50`).
   - Query once for community posts near the wave month (for example: `"<owner>/<repo>" reddit OR hn OR zhihu OR v2ex OR blog <YYYY-MM>`).
   - Accept only community posts, threads, or articles. Reject automated GitHub Trending trackers, mirrors, and scraper indexes.
   - If a verified post date falls within `[-1d, +4d]` of the wave, run the CLI once more with `--catalyst YYYY-MM-DD`. The warm SQLite cache uses `0` extra GitHub API calls.
5. Report `installation_risk` and `activity_assessment` as separate sections. Include `abstain_reasons`, degraded channels, generated file paths, and `ethical_notice`.

## CLI Usage

Run `geng-github` (or `PYTHONPATH=src python3 -m geng_github.cli`):

```bash
# Default unified audit (JSON stdout, optional HTML/PNG)
geng-github audit synth-org/sample-skill --json - --lang en --html out.html --png out.png

# Local directory zero-execution static scan
geng-github audit synth-org/sample-skill --local-dir ./path/to/skill --json -

# Maintainer self-audit with windowed /stargazers pagination (budget 100)
geng-github audit example-dev/demo-tool --owner-access --max-api-calls 100 --json -

# Warm-cache re-check with a verified external post date
geng-github audit synth-org/sample-skill --catalyst 2026-12-13 --json -
```

Key flags:
- `--json <path|->`: Write compact JSON (`<= 4096` bytes) to a file or stdout.
- `--html <path>`, `--png <path>`, `--png-scale <1..3>`, `--lang en|zh`: Write offline bilingual HTML or Retina PNG.
- `--owner-access`: Enable windowed `/stargazers` pagination inside `unified` mode.
- `--mode unified|skill-vetting|hr-audit|owner-selfcheck`: Select `unified` (default) or a focused preset.
- `--package npm:<name>|pypi:<name>`: Override registry package detection.
- `--catalyst <YYYY-MM-DD>` (repeatable): Supply verified external post dates (withheld when `actor >= 0.50`).
- `--no-catalyst-search`, `--max-api-calls <N>`, `--cache-dir <path>`, `--use-gh-archive`, `--token <gh_token>`, `--fail-on-block`.

## Mandatory Rules

1. **Keep verdicts separate**: Report `activity_assessment` and `installation_risk` independently. Never combine them into one score.
2. **Do not attribute intent**: Describe observable traffic and static patterns only. Never claim maintainer intent, purchaser identity, or personal guilt. Subtract quarantined waves to preserve `S_organic`.
3. **Preserve partial observability**: Treat missing, `403`, and `404` channels as `null`, not `0`. Report `coverage_ratio`, `channels.degraded`, and `Unclassified` abstentions accurately.
4. **Never execute target code**: Read target files as text or Python AST only. Never run, import, install, or open audited code or MCP servers.
5. **Never rank people**: Use commit-anchored questions for repository review only. Never score developers or give hire/no-hire verdicts.
6. **Respect API budgets**: Keep live requests within `--max-api-calls` (`30` default, `100` with `--owner-access`). Static raw fetches stay outside the API budget (`15` files or `512 KB` max).

## Rating Scales and Exit Codes

- **Activity Grades**: **A** Natural Organic (`C < 0.30`). **B** External Burst Possible (short burst on an organic baseline). **C** Mixed Signals (`0.30–0.49` or `< 2` families `>= 0.45`). **D** Elevated Anomaly (`0.50–0.74` and `>= 2` families `>= 0.45`). **E** High Anomaly (`>= 0.75` and `>= 2` families `>= 0.45`). **U** Unclassified (`< 30` stars, `< 8` actors, `< 2` active families, or `< 60%` coverage).
- **Static Safety**: `Pass` (`0–14`), `Caution` (`15–39`), `Review` (`40–69` or truncated scan), `Block` (`>= 70` or any critical finding).
- **Exit Codes**: `0` completed, `2` invalid arguments, fixture, or PNG rasterizer failure, `3` repo unreachable or `404`, `4` `Block` verdict with `--fail-on-block`.

## On-Demand References

Read a reference only when needed:
- Formulas, co-star 2-core graph, burst damping, and exemption gates: [references/methodology.md](references/methodology.md)
- Compact JSON fields and pruning order: [references/output_schema.md](references/output_schema.md)
- Non-attribution policy and banned accusatory terms: [references/ethical_guardrails.md](references/ethical_guardrails.md)
