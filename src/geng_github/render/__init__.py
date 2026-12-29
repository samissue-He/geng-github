"""Offline renderers for compact LLM JSON digests, interactive HTML, and high-DPI PNG."""

from geng_github.render.html_report import render_html_report
from geng_github.render.png_report import render_png_report, render_svg_to_png
from geng_github.render.summary_json import render_compact_json

__all__ = ["render_compact_json", "render_html_report", "render_png_report", "render_svg_to_png"]
