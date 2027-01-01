"""Deterministic, stdlib-only Gitea CLI tools."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("agent-skills")
except PackageNotFoundError:
    __version__ = "1.0.0"

__all__ = ["__version__"]
