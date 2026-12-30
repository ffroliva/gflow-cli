"""Read-only report over explicitly supplied saved RPC inventory JSON files.

The canary records a build once. Compare consecutive builds in UTC first-seen
order and reject gaps, inconsistent ID deltas or changes to the module set.
The latest timestamp says when the last new build appeared. Repeated nightly
observations leave no file, so the archive cannot establish coverage, renames
or descriptor stability. No network or profile access is needed.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

_ID = re.compile(r"[A-Za-z0-9]{4,7}\Z")


@dataclass(frozen=True)
class Report:
    build_count: int
    first_seen: str | None
    latest_first_seen: str | None
    comparable_pairs: int
    changed_pairs: int
    added_events: int
    removed_events: int
    net_change: int


def _strings(value: object, *, ids: bool = False, sorted_values: bool = True) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError("invalid archive")
    items = list(value)
    if any(not item.strip() or (ids and not _ID.fullmatch(item)) for item in items):
        raise ValueError("invalid archive")
    if len(items) != len(set(items)) or (sorted_values and items != sorted(items)):
        raise ValueError("invalid archive")
    return items


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("invalid archive")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z").astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise ValueError("invalid archive") from exc


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    record: dict[str, object] = {}
    for key, value in pairs:
        if key in record:
            raise ValueError("invalid archive")
        record[key] = value
    return record


def build_report(root: Path) -> Report:
    """Validate one explicit archive directory and summarize consecutive first-seen builds."""
    builds: list[tuple[datetime, dict[str, object], set[str], set[str]]] = []
    labels: set[str] = set()
    times: set[datetime] = set()
    try:
        if not root.is_dir():
            raise ValueError("invalid archive")
        # glob suppresses directory read failures and can make a denied archive look empty.
        for path in root.iterdir():
            if not path.match("*.json"):
                continue
            record = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
            if not isinstance(record, dict):
                raise ValueError("invalid archive")
            label = record.get("build")
            if not isinstance(label, str) or not label.strip() or label in labels:
                raise ValueError("invalid archive")
            labels.add(label)
            first_seen = _timestamp(record.get("first_seen"))
            if first_seen in times:
                raise ValueError("invalid archive")
            times.add(first_seen)
            modules = _strings(record.get("modules"), sorted_values=False)
            ids = _strings(record.get("ids"), ids=True)
            # The canary preserves catalogue order for missing IDs, unlike the inventory.
            missing = _strings(record.get("catalog_missing"), ids=True, sorted_values=False)
            if not modules or not ids or set(missing).intersection(ids):
                raise ValueError("invalid archive")
            if not {"previous_build", "added", "removed"} <= record.keys():
                raise ValueError("invalid archive")
            builds.append((first_seen, record, set(modules), set(ids)))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid archive") from exc

    builds.sort(key=lambda item: item[0])
    added_events = removed_events = changed_pairs = 0
    prior_label: str | None = None
    prior_ids: set[str] | None = None
    prior_modules: set[str] | None = None
    for _, record, modules, ids in builds:
        if prior_modules is not None and modules != prior_modules:
            raise ValueError("invalid archive")
        expected_added = sorted(ids - prior_ids) if prior_ids is not None else []
        expected_removed = sorted(prior_ids - ids) if prior_ids is not None else []
        if record["previous_build"] != prior_label:
            raise ValueError("invalid archive")
        if record["added"] != expected_added or record["removed"] != expected_removed:
            raise ValueError("invalid archive")
        if prior_ids is not None:
            changed_pairs += int(bool(expected_added or expected_removed))
            added_events += len(expected_added)
            removed_events += len(expected_removed)
        prior_label = str(record["build"])
        prior_ids = ids
        prior_modules = modules

    first = builds[0][0].isoformat() if builds else None
    last = builds[-1][0].isoformat() if builds else None
    return Report(
        len(builds),
        first,
        last,
        max(0, len(builds) - 1),
        changed_pairs,
        added_events,
        removed_events,
        added_events - removed_events,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "inventory_dir", type=Path, help="explicit directory of saved inventory JSON files"
    )
    args = parser.parse_args(argv)
    try:
        report = build_report(args.inventory_dir)
    except ValueError:
        print("error: invalid archive", file=sys.stderr)
        return 2
    print(f"Builds: {report.build_count}")
    print(f"First seen: {report.first_seen or 'n/a'}")
    print(f"Newest build first seen: {report.latest_first_seen or 'n/a'}")
    print(f"Comparable pairs: {report.comparable_pairs}")
    print(f"Changed pairs: {report.changed_pairs}")
    print(f"Added events: {report.added_events}")
    print(f"Removed events: {report.removed_events}")
    print(f"Net change: {report.net_change:+d}" if report.net_change else "Net change: 0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
