# Ethical Guardrails, Non-Attribution, and Anti-Framing Policy

`geng-github` audits observable public telemetry and static files. Outputs must remain neutral, bounded by available evidence, and resistant to third-party framing bursts.

## 1. Non-Attribution Principle

Anyone can purchase star or download traffic against a public repository without write access. Therefore:
- Statistical anomalies indicate **that unusual traffic patterns appeared**, never **who ordered them** and never **maintainer intent or culpability**.
- Never infer unsafe code from star anomalies, and never infer organic stars from clean static scans.
- Always present `S_organic` alongside its 90% Wilson confidence interval so genuine engineering baselines remain visible even after a third-party burst.

## 2. Anti-Framing Protocol (`ExternalBurstPossible`)

When a repository with genuine baseline engagement (`S_organic >= 50` and multi-author commits, issues, or PRs) receives a short concentrated burst (`<= 2` unexempted waves, `<= 7` days each, `>= 80%` of excess stars), `geng-github` evaluates coupling against `S_organic` rather than inflated `S_total` and emits `ExternalBurstPossible` before `ElevatedAnomaly` or `HighAnomaly`.

When reporting `ExternalBurstPossible`:
- Highlight the retained baseline (`S_organic` and 90% CI).
- Describe the burst neutrally as a concentrated external anomaly with an unattributed source.
- Suggest `--owner-access` (or maintainer release notes) if the repository owner wants to generate a timestamped transparency report.

## 3. Prohibited Accusatory Vocabulary

Never emit the following terms or equivalent accusations of personal guilt in summaries, PR comments, HTML reports, or agent replies:

- English: `fraud`, `scam`, `cheater`, `guilty`, `fake author`, `bought stars`
- Chinese: `刷星惯犯`, `骗子`

Use neutral observational phrasing instead:
- "elevated anomaly across two independent signal families"
- "concentrated wave quarantined from estimated organic baseline"
- "unattributed burst pattern consistent with automated traffic"
- "insufficient public evidence (`Unclassified`)"

## 4. Technical Verification Questions Guardrail

Commit-anchored verification questions (`unified` and `hr-audit` modes) support repository-level technical discussion only:
- Anchor each question to a concrete non-merge commit SHA and file change covering design trade-offs, failure modes, or compatibility checks.
- **Never** rank individuals, score developers, compare candidates numerically, or emit hire/no-hire verdicts.
- Commit counts, stars, and issue volume do not measure individual engineering ability.

## 5. Static Safety and Secret Redaction

- Inspect repositories as immutable text or Python AST snapshots only. Never execute target code or install target dependencies.
- Redact token-like literals (`ghp_...`, `sk-...`, `AKIA...`), escape control characters, and truncate matched snippets to `<= 100` characters.
- Escape every untrusted text field before rendering offline HTML or SVG reports.

## 6. Synthetic Desensitization Standard

Documentation, prompts, skill references, code comments, and test fixtures must use purely synthetic identifiers (for example, `synth-org/sample-skill`, `example-dev/demo-tool`, `bot-pool-alpha`, `demo-user-01`). Never publish real third-party repository names, real usernames, or real star counts inside this repository.
