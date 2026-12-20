# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline metadata. Public installs contain no game descriptions or artwork."""
from __future__ import annotations

import json
from pathlib import Path
import sys


def _read(path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return fallback
    except (OSError, ValueError, UnicodeError) as exc:
        print(f"Skipping optional file {path}: {exc}", file=sys.stderr)
        return fallback


def read(root, assets, games):
    """Merge local metadata and map the bundled chart by exact installation ID."""
    result = {}
    for folder in (assets, root):
        table = _read(folder / "catalogue.json", {})
        if not isinstance(table, dict):
            print(f"Expected a JSON object in {folder / 'catalogue.json'}", file=sys.stderr)
            continue
        for ident, fields in table.items():
            if isinstance(fields, dict):
                item = result.setdefault(ident, {})
                item.update(fields)
                if not isinstance(item.get("screenshots"), list):
                    item.pop("screenshots", None)
    installed = {game.id for game in games}
    by_game = {}
    chart = _read(assets / "top100.json", [])
    if isinstance(chart, list):
        for row in chart:
            if not isinstance(row, dict):
                continue
            ident, rank, title = (row.get(k) for k in ("id", "rank", "title"))
            if (not isinstance(ident, str) or ident not in installed or type(rank) is not int
                    or not 1 <= rank <= 100 or not isinstance(title, str)):
                continue
            item = result.setdefault(ident, {})
            # The chart owns rank order. Preserve any user-supplied description.
            by_game.setdefault(ident, {})[rank] = title
            if type(row.get("year")) is int:
                item.setdefault("year", row["year"])
    for ident, ranks in by_game.items():
        fields = result[ident]
        fields["top100_ranks"] = sorted(ranks)
        fields["top100_titles"] = [ranks[r] for r in sorted(ranks)]
        fields["top100_rank"] = min(ranks)
    return result


def image(relative, root):
    """Resolve a relative local picture, never a URL or a path outside the library."""
    if not isinstance(relative, str) or not relative:
        return None
    try:
        path = Path(relative)
        if (path.is_absolute() or ".." in path.parts
                or path.suffix.casefold() not in {".png", ".jpg", ".jpeg", ".webp"}):
            return None
        candidate = (root / path).resolve(strict=True)
        if candidate.is_relative_to(root.resolve()) and candidate.is_file():
            return candidate
    except (OSError, ValueError, RuntimeError):
        pass
    return None
