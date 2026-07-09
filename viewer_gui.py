#!/usr/bin/env python3
"""
viewer_gui.py — LVS Viewer GUI entry point  ·  Locusta 2.0.0
AGPL v3 · ArcticWinter

No elevation, no installer behaviour. Sets safe offline runtime defaults and
starts the Qt application against a working directory (argument 1, or the
script folder).

CLI usage (headless, no Qt) lives in viewer_cli.py.
"""

from __future__ import annotations

import sys
from pathlib import Path

from viewer_cli import configure_offline_env, script_dir


def main() -> int:
    app_dir = script_dir()
    configure_offline_env(app_dir)

    working_dir = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else app_dir

    from PyQt6.QtWidgets import QApplication
    from viewer_app import ViewerWindow, APP_TITLE

    app = QApplication(sys.argv)
    app.setApplicationName(APP_TITLE)
    win = ViewerWindow(str(working_dir))
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
