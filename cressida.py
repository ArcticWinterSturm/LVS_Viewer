#!/usr/bin/env python3
"""
cressida.py — Cressida Entry Point
AGPL v3 · ArcticWinter

Detects venv, sets up paths, launches Qt6 application.
"""

import os
import sys
from pathlib import Path

# ── venv detection ──────────────────────────────────────────────────────────

SCRIPT_DIR = Path(__file__).resolve().parent

# HF cache into install folder, NEVER phone home
_hf_cache = SCRIPT_DIR / ".hf-cache"
os.environ.setdefault("HF_HOME", str(_hf_cache))
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"


def _detect_venv_python() -> str:
    """Return the best Python executable for subprocess calls."""
    for candidate in [
        SCRIPT_DIR / "venv" / "Scripts" / "python.exe",   # Windows
        SCRIPT_DIR / "venv" / "bin" / "python",            # Linux
    ]:
        if candidate.exists():
            return str(candidate)
    return sys.executable


def _ensure_venv_path():
    """If running inside a venv, make sure site-packages are importable."""
    venv_site = SCRIPT_DIR / "venv" / "Lib" / "site-packages"
    if venv_site.is_dir() and str(venv_site) not in sys.path:
        sys.path.insert(0, str(venv_site))


def main():
    _ensure_venv_path()
    venv_python = _detect_venv_python()
    os.environ["CRESSIDA_VENV_PYTHON"] = venv_python

    # Pass working dir from CLI or use cwd
    working_dir = sys.argv[1] if len(sys.argv) > 1 else str(SCRIPT_DIR)

    try:
        from PyQt6.QtWidgets import QApplication
    except ImportError:
        print("Cressida requires PyQt6. Attempting install…")
        import subprocess
        subprocess.check_call(
            [venv_python, "-m", "pip", "install", "PyQt6", "Pillow"],
            cwd=str(SCRIPT_DIR),
        )
        from PyQt6.QtWidgets import QApplication

    from PyQt6.QtCore import Qt

    app = QApplication(sys.argv)
    app.setApplicationName("Cressida")
    app.setApplicationVersion("1.0.0")
    app.setOrganizationName("ArcticWinter")

    # High-DPI support
    app.setStyle("Fusion")

    from cressida_app import CressidaWindow
    window = CressidaWindow(working_dir)
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
