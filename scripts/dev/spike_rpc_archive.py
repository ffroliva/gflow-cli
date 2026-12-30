"""Read-only report over explicitly supplied saved RPC inventory JSON files.

Pre-registered reading: sort by parsed UTC ``first_seen``. Report the observed
span separately from coverage. A consecutive pair is comparable only when its
predecessor link, module set, IDs, and stored deltas validate; otherwise reject
the archive rather than count it as unchanged or bridge across it. ID changes
are set changes, not evidence of renames. These files cannot establish module
identity or descriptor stability, and this report makes no four-week claim.

Only synthetic archive metadata is read by the tests. The script performs no
network, profile, credential, or raw-payload access.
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
    last_seen: str | None
    comparable_pairs: int
    changed_pairs: int
    added_events: int
    removed_events: int
    net_change: int


def _strings(value: object, *, ids: bool = False, sorted_values: bool = True) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError("invalid archive")
    items = list(value)
    if any(not item or (ids and not _ID.fullmatch(item)) for item in items):
        raise ValueError("invalid archive")
    if len(items) != len(set(items)) or (sorted_values and items != sorted(items)):
        raise ValueError("invalid archive")
    return items


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("invalid archive")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("invalid archive") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("invalid archive")
    return parsed.astimezone(UTC)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    record: dict[str, object] = {}
    for key, value in pairs:
        if key in record:
            raise ValueError("invalid archive")
        record[key] = value
    return record


def build_report(root: Path) -> Report:
    """Validate one explicit archive directory and summarize consecutive first-seen builds."""
    if not root.is_dir():
        raise ValueError("invalid archive")
    builds: list[tuple[datetime, dict[str, object], set[str], set[str]]] = []
    labels: set[str] = set()
    times: set[datetime] = set()
    try:
        for path in sorted(root.glob("*.json")):
            record = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
            if not isinstance(record, dict):
                raise ValueError("invalid archive")
            label = record.get("build")
            if not isinstance(label, str) or not label or label in labels:
                raise ValueError("invalid archive")
            labels.add(label)
            first_seen = _timestamp(record.get("first_seen"))
            if first_seen in times:
                raise ValueError("invalid archive")
            times.add(first_seen)
            modules = _strings(record.get("modules"), sorted_values=False)
            ids = _strings(record.get("ids"), ids=True)
            if not modules or not ids:
                raise ValueError("invalid archive")
            missing = _strings(record.get("catalog_missing"), ids=True)
            added = _strings(record.get("added"), ids=True)
            removed = _strings(record.get("removed"), ids=True)
            previous = record.get("previous_build")
            if previous is not None and not isinstance(previous, str):
                raise ValueError("invalid archive")
            record["previous_build"] = previous
            record["added"] = added
            record["removed"] = removed
            record["catalog_missing"] = missing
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
    net_change = len(builds[-1][3]) - len(builds[0][3]) if builds else 0
    return Report(
        len(builds),
        first,
        last,
        max(0, len(builds) - 1),
        changed_pairs,
        added_events,
        removed_events,
        net_change,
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
    print(f"Last seen: {report.last_seen or 'n/a'}")
    print(f"Comparables: {report.comparable_pairs}")
    print(f"Changed pairs: {report.changed_pairs}")
    print(f"Added events: {report.added_events}")
    print(f"Removed events: {report.removed_events}")
    print(f"Net change: {report.net_change:+d}" if report.net_change else "Net change: 0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
