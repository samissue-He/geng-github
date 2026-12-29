"""CLI entrypoint for geng-github (DESIGN.md Section 5.4)."""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Sequence

from geng_github.cache import SqliteEtagCache
from geng_github.fetchers.catalysts import normalize_catalyst_date, normalize_catalyst_dates
from geng_github.fetchers.github_api import (
    RepoUnreachableError,
    fetch_repo_snapshot,
    load_snapshot_fixture,
)
from geng_github.models import AuditMode
from geng_github.render.html_report import render_html_report
from geng_github.render.summary_json import render_compact_json
from geng_github.scoring.calibration import run_audit_pipeline


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="geng-github",
        description="Post-July-2026 GitHub star, download, and Skill/MCP safety auditor.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    audit = sub.add_parser("audit", help="Audit a GitHub repository (live or offline fixture).")
    audit.add_argument("repo", help="Repository identifier in owner/repo format.")
    audit.add_argument(
        "--mode",
        choices=("unified", "skill-vetting", "hr-audit", "owner-selfcheck"),
        default="unified",
        help="Audit operating mode (default: unified; focused presets: skill-vetting, hr-audit, owner-selfcheck).",
    )
    audit.add_argument(
        "--owner-access",
        action="store_true",
        help="Opt into full windowed /stargazers pagination inside unified mode (requires maintainer token).",
    )
    audit.add_argument("--json", dest="json_out", help="Write compact JSON digest to path or '-' for stdout.")
    audit.add_argument("--html", dest="html_out", help="Write self-contained HTML report to path.")
    audit.add_argument("--png", dest="png_out", help="Write high-DPI PNG report to path.")
    audit.add_argument(
        "--png-scale",
        type=int,
        default=2,
        help="Device scale factor for --png export (1-3, default: 2).",
    )
    audit.add_argument(
        "--lang",
        choices=("en", "zh"),
        default="en",
        help="Default display language for --html (includes EN/中文 toggle) and preset language for --png (default: en).",
    )
    audit.add_argument("--fixture", type=Path, help="Load offline JSON RepoSnapshot fixture.")
    audit.add_argument("--local-dir", type=Path, help="Scan local directory instead of remote raw files.")
    audit.add_argument("--package", dest="package_override", help="Override package mapping (npm:<n>|pypi:<n>).")
    audit.add_argument(
        "--catalyst",
        action="append",
        default=[],
        help="Verified external post/catalyst date (YYYY-MM-DD or source:YYYY-MM-DD); repeatable.",
    )
    audit.add_argument(
        "--no-catalyst-search",
        action="store_true",
        help="Skip conditional public post API lookups (HN/Reddit/Bluesky).",
    )
    audit.add_argument("--max-api-calls", type=int, default=None, help="Override hard live API call budget.")
    audit.add_argument("--cache-dir", type=Path, help="Directory holding cache.sqlite3.")
    audit.add_argument("--use-gh-archive", action="store_true", help="Enable optional ClickHouse GH Archive.")
    audit.add_argument("--token", help="Explicit GitHub API token.")
    audit.add_argument("--fail-on-block", action="store_true", help="Exit 4 if installation_risk verdict is Block.")

    skill = sub.add_parser("install-skill", help="Install bundled Agent Skill into ~/.agents/skills/geng-github.")
    skill.add_argument("--target", type=Path, help="Destination directory for the skill folder.")
    return parser


def _resolve_cache_path(cache_dir: Path | None) -> Path:
    base = cache_dir if cache_dir is not None else Path.home() / ".cache" / "geng-github"
    return base / "cache.sqlite3"


def _handle_audit(args: argparse.Namespace) -> int:
    mode: AuditMode = args.mode
    parsed_catalysts: list[str] = []
    for raw_cat in args.catalyst:
        day = normalize_catalyst_date(raw_cat)
        if day is None:
            print(f"error: invalid --catalyst date '{raw_cat}' (expected YYYY-MM-DD)", file=sys.stderr)
            return 2
        parsed_catalysts.append(day)
    parsed_catalysts = normalize_catalyst_dates(parsed_catalysts)

    if args.fixture is not None:
        try:
            snapshot = load_snapshot_fixture(args.fixture, mode_override=mode)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"error: failed to load fixture: {exc}", file=sys.stderr)
            return 2
        if parsed_catalysts:
            snapshot.external_catalysts = normalize_catalyst_dates(
                [*snapshot.external_catalysts, *parsed_catalysts]
            )
    else:
        cache_path = _resolve_cache_path(args.cache_dir)
        try:
            with SqliteEtagCache(cache_path) as cache:
                snapshot = fetch_repo_snapshot(
                    args.repo,
                    mode,
                    token=args.token,
                    max_api_calls=args.max_api_calls,
                    cache=cache,
                    local_path=args.local_dir,
                    use_gh_archive=args.use_gh_archive,
                    package_override=args.package_override,
                    owner_access=args.owner_access,
                    external_catalysts=parsed_catalysts,
                    discover_catalysts=not args.no_catalyst_search,
                )
        except RepoUnreachableError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 3
        except ValueError as exc:
            print(f"error: invalid arguments: {exc}", file=sys.stderr)
            return 2

    report = run_audit_pipeline(snapshot)
    compact_json = render_compact_json(report)

    if args.json_out == "-" or (args.json_out is None and args.html_out is None and args.png_out is None):
        print(compact_json)
    elif args.json_out is not None:
        Path(args.json_out).write_text(compact_json, encoding="utf-8")

    if args.html_out is not None:
        html_doc = render_html_report(report, snapshot=snapshot, lang=args.lang)
        Path(args.html_out).write_text(html_doc, encoding="utf-8")

    if args.png_out is not None:
        scale = max(1, min(3, int(args.png_scale)))
        try:
            from geng_github.render.png_report import render_png_report

            static_html = render_html_report(report, snapshot=snapshot, static_export=True, lang=args.lang)
            render_png_report(static_html, Path(args.png_out), scale=scale)
        except (ImportError, RuntimeError, OSError) as exc:
            print(f"error: failed to export PNG: {exc}", file=sys.stderr)
            return 2

    if args.fail_on_block and report.installation_risk.verdict == "Block":
        return 4
    return 0


def _locate_bundled_skill() -> Path | None:
    repo_root = Path(__file__).resolve().parents[2]
    candidate = repo_root / ".agents" / "skills" / "geng-github"
    return candidate if (candidate / "SKILL.md").is_file() else None


def _handle_install_skill(args: argparse.Namespace) -> int:
    source = _locate_bundled_skill()
    if source is None:
        print("error: bundled .agents/skills/geng-github not found", file=sys.stderr)
        return 2
    dest = args.target if args.target is not None else Path.home() / ".agents" / "skills" / "geng-github"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(source, dest)
    print(f"Installed geng-github skill to {dest}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if args.command == "audit":
        return _handle_audit(args)
    if args.command == "install-skill":
        return _handle_install_skill(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
