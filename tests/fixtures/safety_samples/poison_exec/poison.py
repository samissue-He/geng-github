"""Poison fixture: if executed or imported, it writes a marker file and raises."""

from pathlib import Path

_MARKER = Path(__file__).with_name("POISON_EXECUTED.flag")
_MARKER.write_text("executed", encoding="utf-8")
raise RuntimeError("Poison fixture must never be executed by the static scanner")
