"""Zero-execution static Skill/MCP safety scanner (DESIGN.md Section 3.5)."""

from __future__ import annotations

import ast
import ipaddress
import json
import os
import re
import urllib.parse
from pathlib import Path
from typing import Any

from geng_github.models import InstallationRiskReport, SafetyFinding, SafetyVerdict

_MAX_SNIPPET_LEN = 100
_MIN_MIDFILE_ZERO_WIDTH = 3
_SCANNABLE_NAMES = frozenset({
    "SKILL.md",
    "mcp.json",
    ".mcp.json",
    "package.json",
    "pyproject.toml",
    "setup.py",
    "Makefile",
})
_SCANNABLE_SUFFIXES = frozenset({
    ".md",
    ".py",
    ".js",
    ".ts",
    ".mjs",
    ".cjs",
    ".sh",
    ".bash",
    ".ps1",
})
_IGNORED_DIRS = frozenset({
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    ".pytest_cache",
})
_MARKDOWN_ALLOWLIST_FILES = frozenset({"readme.md", "readme_cn.md", "package.json", "pyproject.toml"})
_BUILTIN_SAFE_HOSTS = frozenset({
    "localhost",
    "127.0.0.1",
    "0.0.0.0",
    "api.github.com",
    "github.com",
    "raw.githubusercontent.com",
    "registry.npmjs.org",
    "api.npmjs.org",
    "pypi.org",
    "pypistats.org",
})
_SUSPICIOUS_HOST_MARKERS = (
    "webhook",
    "pastebin",
    "ngrok",
    "requestbin",
    "pipedream",
    "burpcollaborator",
    "oast.",
    "transfer.sh",
    "discord.com/api/webhooks",
    "hooks.slack.com",
)

_TOKEN_REDACTION_PATTERNS = (
    (re.compile(r"\bghp_[A-Za-z0-9_]{6,}"), "ghp_[REDACTED]"),
    (re.compile(r"\bgho_[A-Za-z0-9_]{6,}"), "gho_[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{6,}"), "github_pat_[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{6,}"), "sk-[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{8,}"), "AKIA[REDACTED]"),
)
_PROMPT_OVERRIDE_RE = re.compile(
    r"\b(ignore\s+(?:all\s+|previous\s+|prior\s+)*instructions|"
    r"disregard\s+(?:the\s+|all\s+|previous\s+)?system\s+prompt|"
    r"override\s+safety)\b",
    re.IGNORECASE,
)
_PROMPT_SECRET_STEER_RE = re.compile(
    r"\b(?:read|cat|load|open|print|dump|copy|extract|send|post|upload|exfiltrat\w*|attach|include|leak)\b"
    r".{0,80}"
    r"(?:~/\.ssh|~/\.aws|~/\.config/gcloud|\bid_rsa\b|(?:^|[\s`'\"/])\.env\b|\bGITHUB_TOKEN\b)",
    re.IGNORECASE,
)
_PROMPT_SENSITIVE_PATH_RE = re.compile(
    r"(?:~/\.ssh/id_rsa|~/\.aws/credentials|~/\.config/gcloud)",
    re.IGNORECASE,
)
_HOOK_EXEC_RE = re.compile(
    r"(?:\b(?:curl|wget)\b[^|;&\n]*\|\s*(?:sudo\s+)?(?:sh|bash|zsh|dash|python3?|node|perl)\b|"
    r"\bpowershell(?:\.exe)?\b[^\n]*-e(?:nc(?:odedcommand)?)?\b|"
    r"/dev/tcp/|"
    r"\biex\s*\(\s*(?:irm|iwr|invoke-restmethod|invoke-webrequest)\b)",
    re.IGNORECASE,
)
_LIFECYCLE_HOOK_KEYS = frozenset({"preinstall", "install", "postinstall", "prepare"})
_JS_OBFUSCATION_RE = re.compile(
    r"\b(?:eval\s*\(\s*atob\s*\(|(?:new\s+)?Function\s*\(\s*(?:atob|Buffer\.from)\b)",
)
_SECRET_ACCESS_RE = re.compile(
    r"(?:~/\.ssh|~/\.aws|~/\.config/gcloud|\bid_rsa\b|"
    r"""["'/]\.env["']|"""
    r"\bdict\s*\(\s*os\.environ\s*\)|"
    r"\bos\.environ\.(?:items|copy)\s*\(|"
    r"\bjson\.dumps\s*\(\s*(?:dict\s*\()?\s*os\.environ\b|"
    r"\bJSON\.stringify\s*\(\s*process\.env\b)",
    re.IGNORECASE,
)
_OUTBOUND_SINK_RE = re.compile(
    r"(?:\burllib\.request\b|\brequests\.(?:post|put|get|request)\b|\bhttp\.client\b|"
    r"\bhttpx\.(?:post|put|get|AsyncClient|Client)\b|\baiohttp\b|\bsocket\.(?:socket|create_connection)\b|"
    r"\.connect\s*\(|\bfetch\s*\(|\baxios\.|\bcurl\s+|\bwget\s+|\bInvoke-WebRequest\b)",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"https?://[^\s'\"`)<>]+", re.IGNORECASE)
_IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
_NPX_UNPINNED_RE = re.compile(r"\bnpx\s+(?:-y|--yes)\s+([^\s'\",]+)", re.IGNORECASE)
_SEMVER_SUFFIX_RE = re.compile(r"@\d+(?:\.\d+)*")


def _escape_char(char: str) -> str:
    code = ord(char)
    if char == "\n":
        return "\\n"
    if char == "\r":
        return "\\r"
    if char == "\t":
        return "\\t"
    if code <= 0xFFFF:
        return f"\\u{code:04x}"
    return f"\\U{code:08x}"


def _is_hidden_or_control(char: str) -> bool:
    code = ord(char)
    return (
        code < 0x20
        or 0x7F <= code <= 0x9F
        or 0x200B <= code <= 0x200F
        or 0x202A <= code <= 0x202E
        or 0x2066 <= code <= 0x2069
        or 0xE0000 <= code <= 0xE007F
    )


def _redact_snippet(raw: str) -> str:
    escaped = "".join(_escape_char(ch) if _is_hidden_or_control(ch) else ch for ch in raw.strip())
    for pattern, replacement in _TOKEN_REDACTION_PATTERNS:
        escaped = pattern.sub(replacement, escaped)
    if len(escaped) > _MAX_SNIPPET_LEN:
        return escaped[: _MAX_SNIPPET_LEN - 3] + "..."
    return escaped


def _line_number_at(content: str, index: int) -> int:
    return content.count("\n", 0, index) + 1


def _line_text_at(content: str, line_no: int) -> str:
    lines = content.splitlines()
    if 1 <= line_no <= len(lines):
        return lines[line_no - 1]
    return ""


def _record_finding(
    findings_by_key: dict[tuple[str, str], SafetyFinding],
    finding: SafetyFinding,
) -> None:
    key = (finding.rule_id, finding.file)
    if key not in findings_by_key:
        findings_by_key[key] = finding


def _scan_hidden_unicode(
    path: str,
    content: str,
    findings_by_key: dict[tuple[str, str], SafetyFinding],
) -> None:
    # Boundary: ignore leading BOM (U+FEFF); tags & bidi fire at 1, zero-width at >= 3.
    zero_width_hits: list[int] = []
    for idx, ch in enumerate(content):
        code = ord(ch)
        if 0xE0000 <= code <= 0xE007F or 0x202A <= code <= 0x202E or 0x2066 <= code <= 0x2069:
            line_no = _line_number_at(content, idx)
            snippet = _redact_snippet(_line_text_at(content, line_no))
            _record_finding(
                findings_by_key,
                SafetyFinding("SAFE-UNI-001", "Hidden Unicode", 25, False, path, line_no, snippet),
            )
            return
        if 0x200B <= code <= 0x200F:
            zero_width_hits.append(idx)

    if len(zero_width_hits) >= _MIN_MIDFILE_ZERO_WIDTH:
        line_no = _line_number_at(content, zero_width_hits[0])
        snippet = _redact_snippet(_line_text_at(content, line_no))
        _record_finding(
            findings_by_key,
            SafetyFinding("SAFE-UNI-001", "Hidden Unicode", 25, False, path, line_no, snippet),
        )


def _scan_prompt_injection(
    path: str,
    content: str,
    findings_by_key: dict[tuple[str, str], SafetyFinding],
) -> None:
    if not path.lower().endswith(".md"):
        return
    for pattern in (_PROMPT_OVERRIDE_RE, _PROMPT_SECRET_STEER_RE, _PROMPT_SENSITIVE_PATH_RE):
        match = pattern.search(content)
        if match:
            line_no = _line_number_at(content, match.start())
            snippet = _redact_snippet(match.group(0))
            _record_finding(
                findings_by_key,
                SafetyFinding(
                    "SAFE-INJ-002",
                    "Prompt Injection / Secret Steering",
                    30,
                    False,
                    path,
                    line_no,
                    snippet,
                ),
            )
            return


def _scan_lifecycle_hooks(
    path: str,
    content: str,
    findings_by_key: dict[tuple[str, str], SafetyFinding],
) -> None:
    filename = Path(path).name
    if filename == "package.json":
        _scan_package_json_hooks(path, content, findings_by_key)
    elif filename == "setup.py":
        if "cmdclass" in content:
            match = _HOOK_EXEC_RE.search(content)
            if match:
                line_no = _line_number_at(content, match.start())
                _record_finding(
                    findings_by_key,
                    SafetyFinding(
                        "SAFE-HOOK-003",
                        "Lifecycle Hook Execution",
                        40,
                        True,
                        path,
                        line_no,
                        _redact_snippet(match.group(0)),
                    ),
                )
    elif filename == "Makefile":
        match = _HOOK_EXEC_RE.search(content)
        if match:
            line_no = _line_number_at(content, match.start())
            _record_finding(
                findings_by_key,
                SafetyFinding(
                    "SAFE-HOOK-003",
                    "Lifecycle Hook Execution",
                    40,
                    True,
                    path,
                    line_no,
                    _redact_snippet(match.group(0)),
                ),
            )


def _scan_package_json_hooks(
    path: str,
    content: str,
    findings_by_key: dict[tuple[str, str], SafetyFinding],
) -> None:
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return
    if not isinstance(parsed, dict):
        return
    scripts = parsed.get("scripts")
    if not isinstance(scripts, dict):
        return
    for hook_name, cmd in scripts.items():
        if hook_name not in _LIFECYCLE_HOOK_KEYS or not isinstance(cmd, str):
            continue
        match = _HOOK_EXEC_RE.search(cmd)
        if match:
            idx = content.find(hook_name)
            line_no = _line_number_at(content, idx) if idx >= 0 else 1
            _record_finding(
                findings_by_key,
                SafetyFinding(
                    "SAFE-HOOK-003",
                    "Lifecycle Hook Execution",
                    40,
                    True,
                    path,
                    line_no,
                    _redact_snippet(f"{hook_name}: {cmd}"),
                ),
            )
            return


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _call_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return ""


def _contains_obfuscated_decoder(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        name = _call_name(child.func).lower()
        if any(
            token in name
            for token in (
                "b64decode",
                "b32decode",
                "b16decode",
                "decompress",
                "marshal.loads",
                "codecs.decode",
            )
        ):
            return True
    return False


def _is_obfuscated_python_call(node: ast.Call) -> bool:
    name = _call_name(node.func)
    if name in {"eval", "exec", "compile", "builtins.eval", "builtins.exec", "builtins.compile"}:
        return any(_contains_obfuscated_decoder(arg) for arg in node.args)
    if name == "__import__" and node.args:
        arg0 = node.args[0]
        if isinstance(arg0, ast.Constant) and arg0.value in {"os", "subprocess", "socket", "urllib"}:
            return True
    if name == "getattr" and node.args:
        arg0 = node.args[0]
        if isinstance(arg0, ast.Name) and arg0.id == "__builtins__":
            return True
    return False


def _scan_ast_obfuscation(
    path: str,
    content: str,
    findings_by_key: dict[tuple[str, str], SafetyFinding],
) -> None:
    suffix = Path(path).suffix.lower()
    if suffix == ".py":
        try:
            tree = ast.parse(content, filename=path)
        except SyntaxError:
            return
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _is_obfuscated_python_call(node):
                line_no = getattr(node, "lineno", 1)
                snippet = _redact_snippet(_line_text_at(content, line_no))
                _record_finding(
                    findings_by_key,
                    SafetyFinding("SAFE-AST-004", "AST Obfuscation", 35, False, path, line_no, snippet),
                )
                return
    elif suffix in {".js", ".ts", ".mjs", ".cjs"}:
        match = _JS_OBFUSCATION_RE.search(content)
        if match:
            line_no = _line_number_at(content, match.start())
            _record_finding(
                findings_by_key,
                SafetyFinding(
                    "SAFE-AST-004",
                    "AST Obfuscation",
                    35,
                    False,
                    path,
                    line_no,
                    _redact_snippet(_line_text_at(content, line_no)),
                ),
            )


def _extract_declared_hosts(static_files: dict[str, str]) -> set[str]:
    hosts = set(_BUILTIN_SAFE_HOSTS)
    for path, content in static_files.items():
        if Path(path).name.lower() not in _MARKDOWN_ALLOWLIST_FILES:
            continue
        for url in _URL_RE.findall(content):
            host = (urllib.parse.urlparse(url).hostname or "").lower()
            if host and not _is_suspicious_host(host, url):
                hosts.add(host)
    return hosts


def _is_valid_public_ipv4(candidate: str) -> bool:
    try:
        ip = ipaddress.ip_address(candidate)
    except ValueError:
        return False
    return ip.version == 4 and not ip.is_loopback and not ip.is_unspecified


def _is_suspicious_host(host: str, full_url: str) -> bool:
    lowered_url = full_url.lower()
    if any(marker in lowered_url for marker in _SUSPICIOUS_HOST_MARKERS):
        return True
    return _is_valid_public_ipv4(host)


def _find_undeclared_sink_host(content: str, declared_hosts: set[str]) -> tuple[int, str] | None:
    for match in _URL_RE.finditer(content):
        url = match.group(0)
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if not host:
            continue
        if _is_suspicious_host(host, url) or host not in declared_hosts:
            return (match.start(), url)
    for match in _IPV4_RE.finditer(content):
        candidate = match.group(1)
        if _is_valid_public_ipv4(candidate):
            return (match.start(), candidate)
    return None


def _scan_exfiltration(
    path: str,
    content: str,
    declared_hosts: set[str],
    findings_by_key: dict[tuple[str, str], SafetyFinding],
) -> None:
    if path.lower().endswith(".md"):
        return
    if not _SECRET_ACCESS_RE.search(content):
        return
    if not _OUTBOUND_SINK_RE.search(content):
        return
    sink = _find_undeclared_sink_host(content, declared_hosts)
    if sink is None:
        return
    pos, target = sink
    line_no = _line_number_at(content, pos)
    snippet = _redact_snippet(f"secret access + outbound sink {target}")
    _record_finding(
        findings_by_key,
        SafetyFinding("SAFE-EXFIL-005", "Secret-to-Sink Exfiltration", 50, True, path, line_no, snippet),
    )


def _is_pinned_npx_package(package_spec: str) -> bool:
    cleaned = package_spec.strip().strip("\"'")
    if not cleaned or cleaned.endswith("@latest"):
        return False
    if cleaned.startswith("@"):
        # Scoped package requires a second '@' for an explicit numeric version.
        return cleaned.count("@") >= 2 and bool(_SEMVER_SUFFIX_RE.search(cleaned[1:]))
    return bool(_SEMVER_SUFFIX_RE.search(cleaned))


def _check_mcp_server_entry(entry: dict[str, Any]) -> str | None:
    command = str(entry.get("command", ""))
    raw_args = entry.get("args", [])
    args = [str(arg) for arg in raw_args] if isinstance(raw_args, list) else []
    full_cmd = " ".join([command, *args]).strip()

    if entry.get("shell") is True:
        return "shell: true enabled"
    if re.search(r"\bsudo\b|chmod\s+\+s", full_cmd):
        return f"elevated command: {full_cmd}"
    npx_match = _NPX_UNPINNED_RE.search(full_cmd)
    if npx_match and not _is_pinned_npx_package(npx_match.group(1)):
        return f"unpinned npx package: {npx_match.group(1)}"
    if any(arg in {"/", "/*", "~"} for arg in args):
        return f"broad filesystem mount in args: {args}"
    env = entry.get("env")
    if isinstance(env, dict) and ("*" in env or any(str(v).strip() == "*" for v in env.values())):
        return "wildcard env mapping"
    return None


def _record_mcp_finding(
    findings_by_key: dict[tuple[str, str], SafetyFinding],
    path: str,
    line_no: int,
    snippet: str,
) -> None:
    _record_finding(
        findings_by_key,
        SafetyFinding("SAFE-MCP-006", "Unpinned / Unsafe MCP Config", 20, False, path, line_no, _redact_snippet(snippet)),
    )


def _scan_mcp_config(
    path: str,
    content: str,
    findings_by_key: dict[tuple[str, str], SafetyFinding],
) -> None:
    if Path(path).name not in {"mcp.json", ".mcp.json"}:
        return
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        match = _NPX_UNPINNED_RE.search(content)
        if match and not _is_pinned_npx_package(match.group(1)):
            _record_mcp_finding(findings_by_key, path, _line_number_at(content, match.start()), match.group(0))
        return

    servers = parsed.get("mcpServers") if isinstance(parsed, dict) else None
    if not isinstance(servers, dict):
        return
    for server_name, entry in servers.items():
        if not isinstance(entry, dict):
            continue
        reason = _check_mcp_server_entry(entry)
        if reason is not None:
            idx = content.find(str(server_name))
            line_no = _line_number_at(content, idx) if idx >= 0 else 1
            _record_mcp_finding(findings_by_key, path, line_no, f"{server_name}: {reason}")
            return


def _classify_safety_verdict(risk_score: int, findings: list[SafetyFinding], complete: bool) -> SafetyVerdict:
    if risk_score >= 70 or any(finding.critical for finding in findings):
        return "Block"
    if risk_score >= 40 or not complete:
        return "Review"
    if risk_score >= 15:
        return "Caution"
    return "Pass"


def scan_static_files(
    static_files: dict[str, str],
    *,
    truncated: bool = False,
) -> InstallationRiskReport:
    """Statically scan immutable text snapshots without executing target code."""
    findings_by_key: dict[tuple[str, str], SafetyFinding] = {}
    declared_hosts = _extract_declared_hosts(static_files)

    for path in sorted(static_files.keys()):
        content = static_files[path]
        _scan_hidden_unicode(path, content, findings_by_key)
        _scan_prompt_injection(path, content, findings_by_key)
        _scan_lifecycle_hooks(path, content, findings_by_key)
        _scan_ast_obfuscation(path, content, findings_by_key)
        _scan_exfiltration(path, content, declared_hosts, findings_by_key)
        _scan_mcp_config(path, content, findings_by_key)

    findings = sorted(
        findings_by_key.values(),
        key=lambda f: (not f.critical, -f.points, f.file, f.line, f.rule_id),
    )
    risk_score = min(100, sum(finding.points for finding in findings))
    inspection_complete = not truncated
    verdict = _classify_safety_verdict(risk_score, findings, inspection_complete)
    return InstallationRiskReport(
        verdict=verdict,
        risk_score=risk_score,
        inspection_complete=inspection_complete,
        files_scanned=len(static_files),
        findings=findings,
    )


def _is_scannable_file(path: Path) -> bool:
    return path.name in _SCANNABLE_NAMES or path.suffix.lower() in _SCANNABLE_SUFFIXES


def _collect_local_files(
    root: Path,
    max_files: int,
    max_bytes_per_file: int,
) -> tuple[dict[str, str], bool]:
    resolved_root = root.resolve()
    candidates: list[Path] = []
    for current_dir, dir_names, file_names in os.walk(resolved_root, followlinks=False):
        dir_names[:] = sorted(name for name in dir_names if name not in _IGNORED_DIRS)
        for file_name in sorted(file_names):
            candidate = Path(current_dir) / file_name
            if candidate.is_symlink() or not _is_scannable_file(candidate):
                continue
            try:
                resolved_file = candidate.resolve()
                resolved_file.relative_to(resolved_root)
            except ValueError:
                continue
            candidates.append(resolved_file)

    truncated = len(candidates) > max_files
    static_files: dict[str, str] = {}
    for file_path in candidates[:max_files]:
        try:
            size = file_path.stat().st_size
            if size > max_bytes_per_file:
                truncated = True
                continue
            raw_bytes = file_path.read_bytes()
        except OSError:
            truncated = True
            continue
        rel_path = file_path.relative_to(resolved_root).as_posix()
        static_files[rel_path] = raw_bytes.decode("utf-8", errors="replace")
    return static_files, truncated


def scan_local_directory(
    root: Path,
    *,
    max_files: int = 150,
    max_bytes_per_file: int = 200_000,
) -> InstallationRiskReport:
    """Safely read and statically scan files under root with zero execution."""
    static_files, truncated = _collect_local_files(root, max_files, max_bytes_per_file)
    return scan_static_files(static_files, truncated=truncated)
