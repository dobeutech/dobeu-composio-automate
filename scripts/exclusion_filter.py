#!/usr/bin/env python3
r"""Drop customer repos and Netlify projects from a list before anything loops over it (DTS-1653, DTS-1666).

In Python:
    for repo in allowed(repos, load_exclusions(os.environ.get("EXCLUSION_ZONE_JSON"))): ...

In a shell, with a JSON array on stdin:
    gh repo list OWNER --limit 1000 --json nameWithOwner \
      | doppler run -p dobeu-core -c prd -- python3 scripts/exclusion_filter.py

Every customer identifier comes from EXCLUSION_ZONE_JSON in Doppler, so this public repository names none. A missing or
malformed value stops the run, because a run that can't read the list can't know what it must not touch.
"""
from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import unquote

ZONE_ENV: Final[str] = "EXCLUSION_ZONE_JSON"
GITHUB_KEYS: Final[frozenset[str]] = frozenset({"github", "github_repos"})
NETLIFY_KEYS: Final[frozenset[str]] = frozenset({"netlify", "netlify_uuids", "netlify_project_uuids"})
NOTE_KEYS: Final[frozenset[str]] = frozenset({"dts_enforcement_issue", "version"})
FREE_TEXT_KEYS: Final[frozenset[str]] = frozenset({"description"})  # prose, so a short repo name can match by chance
GIT_SUFFIX: Final[str] = ".git"
REPO: Final[re.Pattern[str]] = re.compile(r"(?:[A-Za-z0-9-]+/)?([A-Za-z0-9._-]+)")
NETLIFY_ID: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
EXIT_REFUSED: Final[int] = 2


class ExclusionZoneError(ValueError):
    """The list of customer work is missing or unreadable, so no run may start."""


@dataclass(frozen=True)
class Exclusions:
    """One pattern that matches any excluded repo name or Netlify id as a whole word."""

    pattern: re.Pattern[str]


def load_exclusions(raw: str | None) -> Exclusions:
    """The identifiers in EXCLUSION_ZONE_JSON. Raises ExclusionZoneError when the value can't be trusted."""
    zone: dict[str, Any] = _parse_zone(raw)
    repos: list[str] = [_repo_name(entry) for entry in _entries(zone, GITHUB_KEYS)]
    sites: list[str] = [_netlify_id(entry) for entry in _entries(zone, NETLIFY_KEYS)]
    if not repos and not sites:
        raise ExclusionZoneError(f"{ZONE_ENV} lists no repos and no Netlify projects")
    words: str = "|".join(re.escape(word) for word in (*repos, *sites))
    return Exclusions(re.compile(rf"(?:(?<![A-Za-z0-9_-])|(?<=--))(?:{words})(?![A-Za-z0-9_-])", re.IGNORECASE))


def allowed(items: Iterable[Any], exclusions: Exclusions) -> Iterator[Any]:
    """Yield only the items that are safe to work on. An item with no text to check is dropped, not passed."""
    return (item for item in items if _is_clear(item, exclusions))


def _is_clear(item: Any, exclusions: Exclusions) -> bool:
    texts: list[str] = [text for text in _texts(item) if text.strip()]
    return bool(texts) and not any(exclusions.pattern.search(unquote(text)) for text in texts)


def _texts(value: Any) -> Iterator[str]:
    """Every text in a record that can identify a repo or site, at any depth."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, child in value.items():
            if "/" in str(key):  # a listing keyed by owner/name
                yield str(key)
            if key not in FREE_TEXT_KEYS:
                yield from _texts(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _texts(child)


def _parse_zone(raw: str | None) -> dict[str, Any]:
    if raw is None or not raw.strip():
        raise ExclusionZoneError(f"{ZONE_ENV} is not set")
    try:
        zone: Any = json.loads(raw, object_pairs_hook=_unique)
    except json.JSONDecodeError as error:
        raise ExclusionZoneError(f"{ZONE_ENV} is not valid JSON") from error
    if not isinstance(zone, dict):
        raise ExclusionZoneError(f"{ZONE_ENV} is not a JSON object")
    unknown: list[str] = sorted(zone.keys() - GITHUB_KEYS - NETLIFY_KEYS - NOTE_KEYS)
    if unknown:
        raise ExclusionZoneError(f"{ZONE_ENV} has an unknown key: {', '.join(unknown)}")
    return zone


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """JSON keeps only the last of two equal keys, which would lose the first list without a word."""
    zone: dict[str, Any] = dict(pairs)
    if len(zone) != len(pairs):
        raise ExclusionZoneError(f"{ZONE_ENV} repeats a key")
    return zone


def _entries(zone: dict[str, Any], keys: frozenset[str]) -> list[str]:
    values: list[Any] = [zone[key] for key in sorted(keys) if key in zone]
    if not all(isinstance(value, list) for value in values):
        raise ExclusionZoneError(f"{ZONE_ENV} needs a list under each of its GitHub and Netlify keys")
    entries: list[Any] = [entry for value in values for entry in value]
    if not all(isinstance(entry, str) for entry in entries):
        raise ExclusionZoneError(f"{ZONE_ENV} holds an entry that is not text")
    return entries


def _repo_name(entry: str) -> str:
    """The name without its owner, because a repo keeps its name when it moves to another owner."""
    match: re.Match[str] | None = REPO.fullmatch(entry.removesuffix(GIT_SUFFIX))
    if match is None:
        raise ExclusionZoneError(f"{ZONE_ENV} holds a GitHub entry that is not owner/name")
    return match.group(1)


def _netlify_id(entry: str) -> str:
    if NETLIFY_ID.fullmatch(entry) is None:
        raise ExclusionZoneError(f"{ZONE_ENV} holds a Netlify entry that is not a project id")
    return entry


def _read_items(text: str) -> list[Any]:
    try:
        items: Any = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError("stdin is not valid JSON") from error
    if not isinstance(items, list):
        raise ValueError("stdin is not a JSON array")
    return items


def main() -> int:
    try:
        exclusions: Exclusions = load_exclusions(os.environ.get(ZONE_ENV))
        items: list[Any] = _read_items(sys.stdin.read())
    except ValueError as error:
        print(f"exclusion filter: refused, {error}", file=sys.stderr)
        return EXIT_REFUSED
    kept: list[Any] = list(allowed(items, exclusions))
    print(json.dumps(kept))
    print(f"exclusion filter: {len(kept)} kept, {len(items) - len(kept)} excluded", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
