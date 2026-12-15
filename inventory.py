"""Compare CSV asset inventories and record differences in a local SQLite journal."""
from __future__ import annotations

import argparse
from contextlib import closing
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sqlite3
import sys
from typing import NamedTuple

MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 20000


class Snapshot(NamedTuple):
    fields: tuple[str, ...]
    assets: dict[str, dict[str, str]]


def read_snapshot(path: Path, id_column: str) -> Snapshot:
    with path.open("rb") as handle:
        content = handle.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise ValueError(f"Snapshot exceeds 8 MiB: {path}")
    reader = csv.reader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
    headers = next(reader, [])
    if (not 1 <= len(headers) <= 64 or any(not h.strip() for h in headers)
            or len(set(headers)) != len(headers) or id_column not in headers):
        raise ValueError(f"CSV needs unique nonempty column names including {id_column!r}")
    i = headers.index(id_column)
    fields = tuple(sorted(h for h in headers if h != id_column))
    assets = {}
    for row in reader:
        if not row:
            continue
        if len(row) != len(headers):
            raise ValueError(f"Invalid column count around line {reader.line_num}")
        key = row[i]
        if not key or key != key.strip() or len(key) > 256:
            raise ValueError(f"Invalid asset identifier around line {reader.line_num}")
        if key in assets:
            raise ValueError(f"Duplicate asset identifier around line {reader.line_num}")
        if len(assets) >= MAX_ROWS:
            raise ValueError("Snapshot exceeds 20,000 assets")
        assets[key] = {h: v for h, v in zip(headers, row) if h != id_column}
    return Snapshot(fields, assets)


def compare(before: Snapshot, after: Snapshot, show_values: bool = False) -> dict:
    old_keys, new_keys = before.assets.keys(), after.assets.keys()
    changes = []
    for asset in sorted(old_keys & new_keys):
        old, new = before.assets[asset], after.assets[asset]
        changed_fields = [f for f in sorted(old.keys() | new.keys()) if old.get(f) != new.get(f)]
        if changed_fields:
            item = {"id": asset, "fields": changed_fields}
            if show_values:
                item["before"] = {f: old.get(f) for f in changed_fields}
                item["after"] = {f: new.get(f) for f in changed_fields}
            changes.append(item)
    columns_added, columns_removed = sorted(set(after.fields) - set(before.fields)), sorted(set(before.fields) - set(after.fields))
    return {"added": sorted(new_keys - old_keys), "removed": sorted(old_keys - new_keys),
            "changed": changes, "columns_added": columns_added, "columns_removed": columns_removed,
            "has_changes": bool(changes or old_keys != new_keys or columns_added or columns_removed)}


def open_journal(path: Path):
    return sqlite3.connect(path, isolation_level=None, timeout=5)


def initialize(db):
    db.execute("CREATE TABLE IF NOT EXISTS snapshots (scope TEXT PRIMARY KEY, id_column TEXT NOT NULL, data TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, scope TEXT NOT NULL, captured_at TEXT NOT NULL, payload TEXT NOT NULL)")
    db.execute("CREATE INDEX IF NOT EXISTS journal_scope_order ON events (scope, id)")


def now_utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def record(path: Path, scope: str, id_column: str, snapshot: Snapshot) -> dict:
    with closing(open_journal(path)) as db:
        initialize(db)
        db.execute("BEGIN IMMEDIATE")
        try:
            latest = db.execute("SELECT id_column, data FROM snapshots WHERE scope = ?", (scope,)).fetchone()
            if latest is None:
                prior = Snapshot((), {})
            else:
                if latest[0] != id_column:
                    raise ValueError("This scope already uses a different identity column")
                fields, assets = json.loads(latest[1])
                prior = Snapshot(tuple(fields), assets)
            result = compare(prior, snapshot)
            saved = latest is None or result["has_changes"]
            if saved:
                at = now_utc()
                result["baseline_created"] = latest is None
                db.execute("INSERT INTO snapshots VALUES (?, ?, ?) "
                           "ON CONFLICT(scope) DO UPDATE SET data=excluded.data",
                           (scope, id_column, json.dumps(snapshot, sort_keys=True)))
                event = db.execute("INSERT INTO events (scope, captured_at, payload) VALUES (?, ?, ?)",
                                   (scope, at, json.dumps(result, sort_keys=True)))
                result["event_id"] = event.lastrowid
                result["captured_at"] = at
            db.commit()
        except BaseException:
            db.rollback()
            raise
    result.update(recorded=saved, scope=scope)
    return result


def history(path: Path, scope: str, limit: int) -> list[dict]:
    if not path.is_file():
        raise ValueError("Journal file does not exist")
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute("SELECT id, captured_at, payload FROM events WHERE scope = ? ORDER BY id DESC LIMIT ?",
                          (scope, limit)).fetchall()
    return [dict(json.loads(payload), event_id=i, captured_at=at, scope=scope) for i, at, payload in rows]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("compare")
    c.add_argument("before", type=Path)
    c.add_argument("after", type=Path)
    c.add_argument("--id-column", default="asset_id")
    c.add_argument("--show-values", action="store_true")
    r = sub.add_parser("record")
    r.add_argument("snapshot", type=Path)
    r.add_argument("--id-column", default="asset_id")
    h = sub.add_parser("history")
    h.add_argument("--limit", type=int, default=20)
    for item in (r, h):
        item.add_argument("--db", type=Path, required=True)
        item.add_argument("--scope", default="default")
    args = parser.parse_args(argv)
    try:
        if args.command == "compare":
            report = compare(read_snapshot(args.before, args.id_column), read_snapshot(args.after, args.id_column),
                             args.show_values)
        else:
            if not args.scope.strip() or len(args.scope) > 80:
                raise ValueError("Choose a scope between 1 and 80 characters")
            if args.command == "record":
                report = record(args.db, args.scope, args.id_column, read_snapshot(args.snapshot, args.id_column))
            else:
                if not 1 <= args.limit <= 1000:
                    raise ValueError("History limit must be 1–1000")
                report = history(args.db, args.scope, args.limit)
    except (ValueError, OSError, sqlite3.Error, csv.Error) as exc:
        print(f"inventory-change-log: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
