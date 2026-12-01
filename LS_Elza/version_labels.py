"""Stable user-facing labels for internally SemVer-tracked Elza releases."""

from __future__ import annotations

import re


_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def visible_elza_core_version(version: str) -> str:
    """Use compact major/minor labels only for zero-patch Core releases."""
    value = str(version or "").strip()
    match = _SEMVER.fullmatch(value)
    if match and match.group(3) == "0":
        return f"{match.group(1)}.{match.group(2)}"
    return value
