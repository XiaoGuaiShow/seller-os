"""Application version helpers."""
from __future__ import annotations

import subprocess
import logging
from pathlib import Path

logger = logging.getLogger("seller_os.core.version")


def runtime_root() -> Path:
    return Path(__file__).resolve().parents[3]


_CACHED: str | None = None


def _git_tag(root: Path) -> str:
    """Latest tag reachable from HEAD on a git checkout, or '' if unavailable."""
    if not (root / ".git").exists():
        return ""
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "describe", "--tags", "--abbrev=0"],
            capture_output=True, text=True, timeout=3,
        )
        return (out.stdout or "").strip()
    except Exception:
        return ""


def app_version() -> str:
    """Local build identifier for health checks, diagnostics and backup metadata."""
    root = runtime_root()
    tag = _git_tag(root)
    if tag:
        return tag
    global _CACHED
    if _CACHED is not None:
        return _CACHED
    try:
        value = (root / "VERSION").read_text(encoding="utf-8").strip()
        if value:
            _CACHED = value
            return value
    except Exception:
        logger.debug("value = 失败（旁路，已忽略）", exc_info=True)
    _CACHED = "dev"
    return _CACHED
