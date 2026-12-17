"""Rebuild attempt views in a new private SQLite copy, checking source blocks."""

import argparse
import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/server/src"))
from telemetry_coach.store import Store


def fingerprint(db: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for row in db.execute("SELECT id,session_id,lap,revision,payload FROM chunks ORDER BY id"):
        digest.update(str(row[:4]).encode())
        digest.update(row[4])
    return digest.hexdigest()


def rebuild(source: Path, output: Path) -> list[dict[str, object]]:
    source = source.resolve(strict=True)
    output.parent.mkdir(exist_ok=True, parents=True)
    output.touch(mode=0o600, exist_ok=False)
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(output)) as dest,
    ):
        src.backup(dest)
        original = fingerprint(dest)
        dest.row_factory = sqlite3.Row
        laps = dest.execute("SELECT * FROM laps ORDER BY session_id, number").fetchall()
    with Store(output) as store, store.atomic():
        for lap in laps:
            metadata = json.loads(lap["metadata"])
            metadata.pop("_attempt_v1", None)
            store.finish_lap(
                lap["session_id"],
                lap["number"],
                lap["revision"],
                lap["end_s"],
                lap["time_ms"],
                json.loads(lap["reasons"]),
                metadata,
            )
    with closing(sqlite3.connect(output)) as dest:
        if (
            fingerprint(dest) != original
            or dest.execute("PRAGMA integrity_check").fetchone() != ("ok",)
            or dest.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise ValueError("Reprocessing integrity check failed")
    with Store(output) as store:
        return [store.summary(sid) for sid in store.sessions()]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(rebuild(args.source, args.output), indent=2, allow_nan=False))
