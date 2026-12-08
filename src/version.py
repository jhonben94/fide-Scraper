"""Versión compartida por OpenAPI y el panel de administración."""
from pathlib import Path

VERSION = (Path(__file__).resolve().parents[1] / "VERSION").read_text(encoding="utf-8").strip()
