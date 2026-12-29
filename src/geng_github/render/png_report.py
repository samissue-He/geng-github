"""Zero-dependency high-DPI PNG exporter for geng-github HTML reports and SVGs."""

from __future__ import annotations

import html
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_DEFAULT_MAC_CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
_HEIGHT_MARKER_RE = re.compile(r"GENG_HEIGHT=(\d+)")
_HEIGHT_MEASURE_SCRIPT = (
    "<script>"
    "(function(){"
    "function report(){"
    "var root=document.querySelector('main,svg')||document.body;"
    "var rect=root.getBoundingClientRect();"
    "var raw=Math.max(document.body.scrollHeight||0,Math.ceil(rect.bottom+(parseFloat(getComputedStyle(document.body).paddingBottom)||0)));"
    "document.title='GENG_HEIGHT='+Math.max(200,raw);"
    "}"
    "if(document.readyState==='complete'){report();}else{window.addEventListener('load',report);}"
    "})();"
    "</script>"
)
_VIEWBOX_RE = re.compile(
    r'viewBox\s*=\s*["\']\s*[-+]?\d*\.?\d+[\s,]+[-+]?\d*\.?\d+[\s,]+(\d*\.?\d+)[\s,]+(\d*\.?\d+)\s*["\']',
    re.IGNORECASE,
)


def _find_chrome_binary() -> str | None:
    if _DEFAULT_MAC_CHROME.is_file():
        return str(_DEFAULT_MAC_CHROME)
    for name in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _read_png_dimensions(png_path: Path) -> tuple[int, int]:
    header = png_path.read_bytes()[:24]
    if len(header) < 24 or header[:8] != _PNG_MAGIC or header[12:16] != b"IHDR":
        raise RuntimeError(f"Generated file is not a valid PNG image: {png_path}")
    width, height = struct.unpack(">II", header[16:24])
    return int(width), int(height)


def _validate_render_params(scale: int, width: int) -> tuple[int, int]:
    clamped_scale = max(1, min(3, int(scale)))
    clamped_width = max(640, min(3200, int(width)))
    return clamped_scale, clamped_width


def _inject_height_probe(html_text: str) -> str:
    lower = html_text.lower()
    idx = lower.rfind("</body>")
    if idx != -1:
        return f"{html_text[:idx]}{_HEIGHT_MEASURE_SCRIPT}{html_text[idx:]}"
    return f"{html_text}{_HEIGHT_MEASURE_SCRIPT}"


def _measure_chrome_height(
    chrome_bin: str,
    probe_html: Path,
    profile_dir: Path,
    width: int,
) -> int:
    # Measure with a short viewport so scrollHeight reflects content height, not viewport padding.
    cmd = [
        chrome_bin,
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        f"--user-data-dir={profile_dir}",
        "--virtual-time-budget=2000",
        f"--window-size={width},200",
        "--dump-dom",
        probe_html.as_uri(),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
    match = _HEIGHT_MARKER_RE.search(proc.stdout)
    if match:
        return max(200, min(12000, int(match.group(1)) + 4))
    return 1800


def _render_with_chrome(
    chrome_bin: str,
    html_text: str,
    output_path: Path,
    scale: int,
    width: int,
) -> bool:
    with tempfile.TemporaryDirectory(prefix="geng_png_") as tmp_dir:
        tmp = Path(tmp_dir)
        profile_dir = tmp / "profile"
        profile_dir.mkdir()
        probe_html = tmp / "probe.html"
        source_html = tmp / "report.html"
        probe_html.write_text(_inject_height_probe(html_text), encoding="utf-8")
        source_html.write_text(html_text, encoding="utf-8")

        height = _measure_chrome_height(chrome_bin, probe_html, profile_dir, width)
        cmd = [
            chrome_bin,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={profile_dir}",
            "--hide-scrollbars",
            "--virtual-time-budget=2500",
            f"--force-device-scale-factor={scale}",
            f"--window-size={width},{height}",
            f"--screenshot={output_path}",
            source_html.as_uri(),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
        if proc.returncode != 0 or not output_path.is_file():
            return False
    _read_png_dimensions(output_path)
    return True


def _render_with_playwright_cli(
    html_text: str,
    output_path: Path,
    scale: int,
    width: int,
) -> bool:
    playwright_bin = shutil.which("playwright")
    if not playwright_bin:
        return False
    with tempfile.TemporaryDirectory(prefix="geng_pw_") as tmp_dir:
        source_html = Path(tmp_dir) / "report.html"
        source_html.write_text(html_text, encoding="utf-8")
        cmd = [
            playwright_bin,
            "screenshot",
            "--full-page",
            f"--viewport-size={width},900",
            f"--device-scale-factor={scale}",
            source_html.as_uri(),
            str(output_path),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
        except OSError:
            return False
        if proc.returncode != 0 or not output_path.is_file():
            return False
    _read_png_dimensions(output_path)
    return True


def _render_with_qlmanage(html_text: str, output_path: Path, width: int) -> bool:
    qlmanage_bin = shutil.which("qlmanage")
    sips_bin = shutil.which("sips")
    if not qlmanage_bin or not sips_bin:
        return False
    with tempfile.TemporaryDirectory(prefix="geng_ql_") as tmp_dir:
        tmp = Path(tmp_dir)
        source_html = tmp / "report.html"
        source_html.write_text(html_text, encoding="utf-8")
        proc = subprocess.run(
            [qlmanage_bin, "-t", "-s", str(width), "-o", str(tmp), str(source_html)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        candidate = tmp / "report.html.png"
        if proc.returncode != 0 or not candidate.is_file():
            return False
        sips_proc = subprocess.run(
            [sips_bin, "-s", "format", "png", str(candidate), "--out", str(output_path)],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if sips_proc.returncode != 0 or not output_path.is_file():
            return False
    _read_png_dimensions(output_path)
    return True


def render_png_report(
    html_text: str,
    output_path: Path,
    *,
    scale: int = 2,
    width: int = 1400,
) -> Path:
    """Rasterize self-contained HTML into a high-DPI PNG without Python third-party deps."""
    safe_scale, safe_width = _validate_render_params(scale, width)
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    chrome_bin = _find_chrome_binary()
    if chrome_bin and _render_with_chrome(chrome_bin, html_text, target, safe_scale, safe_width):
        return target
    if _render_with_playwright_cli(html_text, target, safe_scale, safe_width):
        return target
    if _render_with_qlmanage(html_text, target, safe_width * safe_scale):
        return target

    raise RuntimeError(
        "No headless rasterizer available to export PNG. Install Google Chrome/Chromium "
        "(or fix `playwright` CLI) and retry `geng-github audit ... --png <path>`."
    )


def render_svg_to_png(
    svg_path: Path,
    output_path: Path,
    *,
    width: int = 1400,
    scale: int = 2,
    background: str = "#FFFFFF",
) -> Path:
    """Wrap a local SVG in a zero-margin HTML page and rasterize it to high-DPI PNG."""
    svg_source = Path(svg_path).read_text(encoding="utf-8")
    match = _VIEWBOX_RE.search(svg_source)
    aspect_css = ""
    if match:
        vb_w = float(match.group(1))
        vb_h = float(match.group(2))
        if vb_w > 0 and vb_h > 0:
            est_h = max(120, round(width * (vb_h / vb_w)))
            aspect_css = f"height:{est_h}px;"
    safe_bg = html.escape(background, quote=True)
    wrapper = (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'/>"
        f"<style>*{{box-sizing:border-box}}html,body{{margin:0;padding:0;background:{safe_bg};overflow:hidden}}"
        f"main{{width:{int(width)}px;{aspect_css}display:block}}"
        "svg{display:block;width:100%;height:auto}</style></head>"
        f"<body><main>{svg_source}</main></body></html>"
    )
    return render_png_report(wrapper, output_path, scale=scale, width=width)
