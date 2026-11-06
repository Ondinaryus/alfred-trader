"""Spot input validation without importing approval or execution workflows.

Only JSON ambiguity and local path traversal are checked here. These helpers do
not authenticate a source, validate a signature, grant permission or open a file.
"""
from __future__ import annotations

import json
from pathlib import Path
import stat


def strict_json(text: str) -> dict:
    """Decode one object, rejecting duplicate keys and nonfinite JSON constants."""
    def unique(pairs: list[tuple[str, object]]) -> dict:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON field.")
            result[key] = value
        return result

    def reject_constant(token: str) -> None:
        raise ValueError("Nonfinite JSON value.")

    value = json.loads(text, object_pairs_hook=unique, parse_constant=reject_constant)
    if not isinstance(value, dict):
        raise ValueError("JSON object required.")
    return value


def check_path(path: Path) -> None:
    """Reject relative/traversing paths, symlinks and Windows reparse ancestors."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Absolute non-traversing artifact path required.")
    for part in (path, *path.parents):
        if part.is_symlink() or (
            part.exists()
            and getattr(part.lstat(), "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024)
        ):
            raise ValueError("Symlink/reparse traversal rejected.")
