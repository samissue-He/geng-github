# Contributing to geng-github

Thank you for your interest in contributing to **geng-github** ("GitHub 耿同学"). This project aims to keep post-July-2026 GitHub star/traffic authenticity auditing and pre-install Skill/MCP safety scanning statistically rigorous, zero-execution, non-accusatory, and strictly offline-testable.

---

## 1. Issue-First Policy

To avoid wasted effort on misaligned statistical, ethical, or safety-scanner changes, please align before writing large patches:

- **Small Documentation & Bug Fixes (Direct PR Allowed)**: Typos, formatting fixes, broken relative links, documentation clarifications under 25 changed lines, or well-isolated bug fixes backed by offline unit tests may be submitted directly via a Pull Request.
- **Signal Formulas, Exemption Gates, Calibration, Safety Rules, or Skill Changes (Issue First)**: Before modifying `.agents/skills/geng-github/SKILL.md`, `src/geng_github/models.py`, `src/geng_github/signals/`, `src/geng_github/scoring/`, `src/geng_github/render/summary_json.py`, or `docs/DESIGN.md`, open a GitHub Issue describing:
  1. The concrete false-positive mode, evasion vector, framing edge case, or observability degradation you observed (using purely synthetic examples);
  2. Why existing formulas, conjunction gates, exemption gates, or static rules miss it;
  3. The deterministic offline test criterion you propose adding under `tests/`.
  Wait for maintainer discussion and alignment before opening the PR.
- **New Signal Families or Registry Fetchers**: Proposals to add data channels or external package registries should start with an Issue documenting the public endpoint, partial-observability failure behavior (`null` vs `0`), API budget cost under `--max-api-calls`, and ETag caching plan.

### Mandatory GitHub Labels for Issues

Every GitHub Issue **must** have at least one matching repository label assigned before submission—do not open unlabeled issues:

- **Primary labels**: `bug` (defects, crashes, regressions), `enhancement` (features, detector/exemption/safety rule improvements, new channels), `documentation` (docs, `README`, or `SKILL.md` updates), `question` (usage/design questions), `accessibility` (HTML report accessibility barriers).
- **Web UI**: Select at least one matching label in the right-hand **Labels** sidebar before clicking **Create**. Contributors without GitHub triage permissions who cannot attach labels directly must state the intended label (e.g., `Requested label: bug`) at the top of the issue body so maintainers can apply it immediately.
- **GitHub CLI (`gh`)**: Verify existing labels with `gh label list` and always pass `-l <label>` (e.g., `gh issue create -l bug ...`).

---

## 2. Fork & Local Development Workflow

1. **Fork & Clone**: Fork the repository on GitHub, clone your fork locally, and install in editable mode with the sole dev dependency (`pytest`):
   ```bash
   git clone https://github.com/<your-username>/geng-github.git
   cd geng-github
   python3 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"
   ```
   `geng-github` has **zero external runtime dependencies** (Python `>=3.10` standard library only). Do not add runtime packages for tasks achievable with stdlib modules.
2. **Create a feature branch**:
   ```bash
   git checkout -b fix/short-descriptive-name
   ```
3. **Sync the local Agent Skill for testing**:
   ```bash
   geng-github install-skill --target ~/.agents/skills/geng-github
   ```
4. **Keep commits focused and atomic**: Separate core detector or scanner changes from documentation updates or fixture additions. Never commit `.venv/`, SQLite caches (`*.sqlite3`), local API tokens, or generated scratch reports outside tracked fixture paths.

---

## 3. Repository & Engineering Standards

### Skill & Documentation Hygiene
- **`SKILL.md` Conciseness**: Keep `.agents/skills/geng-github/SKILL.md` concise and under 100 lines (`wc -l < 100`; hard test ceiling `< 200`) so it loads cleanly into agent context via progressive disclosure. Place detailed formulas, JSON schema contracts, and ethical rules inside `.agents/skills/geng-github/references/`.
- **Bilingual Parity**: Keep `README.md` (English) and `README_CN.md` (Simplified Chinese) synchronized whenever CLI flags, operating modes, safety rules, signal families, or architecture change.
- **Zero Placeholders**: Do not merge files containing unfinished placeholder markers or broken relative links.

### Ethical, Non-Attribution & Desensitization Hygiene
- **Non-Attribution & Anti-Framing**: Never introduce prohibited accusatory terms (listed in [`.agents/skills/geng-github/references/ethical_guardrails.md`](.agents/skills/geng-github/references/ethical_guardrails.md)) in code outputs, HTML reports, skill prompts, or documentation. Detected anomalies describe observable traffic patterns only—never maintainer intent.
- **Strict Verdict Separation**: Keep `activity_assessment` and `installation_risk` completely independent. Never blend star counts or traffic scores into the static safety score, and never infer malware from star anomalies.
- **No Candidate Ranking**: `unified` and `hr-audit` modes output repository-level engineering signals and commit-anchored verification questions only. Never add candidate scoring, ranking, or hire/no-hire verdicts.
- **100% Synthetic Desensitization**: Never commit real third-party GitHub repository names, real usernames, real star counts, real prior audit dumps, or leaked credentials anywhere in code, docs, references, or test fixtures. Use synthetic identifiers only (e.g., `synth-org/sample-skill`, `example-dev/demo-tool`, `demo-user-01`).
- **Zero-Execution Static Safety**: Never execute, `import`, `pip install`, `npm install`, or spawn MCP servers from audited targets. All scanning uses immutable text and `ast.parse`.

### Code & Test Standards
- **Python 3.10+ Stdlib Only**: Follow `pyproject.toml` (`requires-python = ">=3.10"`). Keep functions small, cohesive, and explicit about boundary validation and specific exception handling.
- **Offline Self-Contained HTML & Bounded JSON**: `render_html_report` must emit zero external `<script>`, `<link>`, or CDN URLs and escape every untrusted value with `html.escape`. `render_compact_json` must guarantee `<= 4096` UTF-8 bytes while preserving `installation_risk.findings` and `ethical_notice`.
- **Deterministic Offline Tests**: All tests under `tests/` must run 100% offline with zero live network calls and fixed synthetic fixtures.

---

## 4. AI-Assisted Contributions

AI coding and research assistants may be used to draft issues, detectors, tests, or documentation updates, provided you:
1. Understand every statistical assumption, exemption gate, safety rule, and line of code in your PR;
2. Verify all claims, CLI commands, and offline `pytest` runs locally rather than relying on generated summaries;
3. Disclose AI assistance briefly in your Pull Request description if substantial portions were generated.

---

## 5. Pre-PR Verification Checklist

Before submitting a Pull Request, run all local checks from the repository root and confirm every check passes:

```bash
# 1. Run the full offline test suite
PYTHONPATH=src python3 -m pytest -q

# 2. Verify SKILL.md stays concise (<100 lines)
wc -l .agents/skills/geng-github/SKILL.md

# 3. Verify zero unfinished placeholder markers in tracked docs and skill files
grep -rnE '\b(TO''DO|TB''D)\b' README.md README_CN.md CONTRIBUTING.md .agents/skills/geng-github/ || true
```

If your PR modifies `signals/`, `scoring/`, `render/summary_json.py`, or `.agents/skills/geng-github/SKILL.md`, also include in your PR description:
- Exact `pytest -q` pass/skip output;
- Before/after behavior on synthetic edge-case fixtures (e.g., viral launch, adversarial burst, CI mirror noise, `Unclassified` fallback);
- Confirmation that the compact JSON digest remains `<= 4096` UTF-8 bytes and contains zero accusatory terms.
