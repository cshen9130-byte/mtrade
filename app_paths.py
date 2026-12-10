"""Bundled files and per-user data.

Running from source keeps both in the project folder.
An installed build reads version.json and images from the bundle, and writes
settings, logs, and the remembered 融航 path under %LOCALAPPDATA%\\mom_live.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> Path:
    if frozen():
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent


def data_dir() -> Path:
    if not frozen():
        return Path(__file__).resolve().parent
    root = os.environ.get("LOCALAPPDATA") or str(Path.home())
    folder = Path(root) / "mom_live"
    folder.mkdir(parents=True, exist_ok=True)
    return folder
