"""SQLite session journal and independent, lossless one-second telemetry blocks."""

from __future__ import annotations

import json
import math
import sqlite3
import struct
from collections.abc import Iterator
from contextlib import contextmanager
from itertools import islice
from pathlib import Path
from types import TracebackType
from typing import Any, TypedDict

from .attempts import GOALS, project
from .protocol import Fields

_SCHEMA = """
CREATE TABLE sessions (
    id INTEGER PRIMARY KEY,
    uid TEXT NOT NULL,
    profile TEXT NOT NULL,
    hz INTEGER NOT NULL CHECK(hz > 0),
    metadata TEXT NOT NULL,
    mode TEXT NOT NULL,
    UNIQUE(uid, profile, hz, mode)
);
CREATE TABLE laps (
    session_id INTEGER NOT NULL REFERENCES sessions ON DELETE CASCADE,
    number INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    end_s REAL NOT NULL,
    time_ms INTEGER,
    reasons TEXT NOT NULL,
    metadata TEXT NOT NULL,
    PRIMARY KEY(session_id, number)
);
CREATE TABLE chunks (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions ON DELETE CASCADE,
    lap INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    start_s REAL NOT NULL,
    end_s REAL NOT NULL,
    min_distance_m REAL NOT NULL,
    max_distance_m REAL NOT NULL,
    sample_count INTEGER NOT NULL CHECK(sample_count > 0),
    schema_version INTEGER NOT NULL,
    codec TEXT NOT NULL,
    payload BLOB NOT NULL
);
CREATE INDEX chunks_time ON chunks(session_id, end_s);
CREATE INDEX chunks_order ON chunks(session_id, lap, id);
CREATE INDEX chunks_distance ON chunks(session_id, lap, min_distance_m, max_distance_m);
PRAGMA user_version=1;
"""
_CODEC = "zstd-1"
_VERSION = 1
_MAX_BLOCK_BYTES = 4 * 1024**2


class Profile(TypedDict):
    profile: str
    platform: str
    device: str
    model: str


DEFAULT_PROFILE: Profile = {
    "profile": "local",
    "platform": "unknown",
    "device": "unknown",
    "model": "",
}


class SessionOpenError(Exception):
    pass


class SessionNotFoundError(ValueError):
    pass


def _json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def _edited_goal(context: dict[str, Any], goal: str) -> dict[str, Any]:
    return {
        **context,
        "original_goal": context["goal"],
        "original_goal_source": context["goal_source"],
        "goal": goal,
        "goal_source": "user",
    }


def _encode(samples: list[Fields]) -> bytes:
    import zstandard as zstd

    # Each column has a type per row. A dot omits the value instead of inventing a zero.
    layout: dict[str, str] = {}
    payload = bytearray()
    for name in dict.fromkeys(key for sample in samples for key in sample):
        types = []
        values = []
        for sample in samples:
            if name not in sample:
                types.append(".")
                continue
            value = sample[name]
            if isinstance(value, str) or not math.isfinite(value):
                raise ValueError(f"Expected a finite numeric value for {name}")
            if isinstance(value, int):
                code = "B" if 0 <= value < 256 else "H" if 0 <= value < 65536 else "q"
            elif (
                abs(value) < 3.402823466385289e38
                and struct.unpack("<f", struct.pack("<f", value))[0] == value
            ):
                code = "f"
            else:
                code = "d"
            types.append(code)
            values.append(value)
        layout[name] = "".join(types)
        payload.extend(struct.pack("<" + layout[name].replace(".", ""), *values))
    raw = _json(layout).encode() + b"\n" + payload
    if len(raw) > _MAX_BLOCK_BYTES:
        raise ValueError("Oversized telemetry block")
    return zstd.ZstdCompressor(level=1, write_checksum=True).compress(raw)


def _decode(row: sqlite3.Row) -> list[Fields]:
    import zstandard as zstd

    if row["schema_version"] != _VERSION or row["codec"] != _CODEC:
        raise ValueError("Unsupported telemetry block format")
    payload = row["payload"]
    try:
        if not 0 < zstd.frame_content_size(payload) <= _MAX_BLOCK_BYTES:
            raise ValueError("Invalid telemetry block size")
        raw = zstd.ZstdDecompressor().decompress(payload, allow_extra_data=False)
    except zstd.ZstdError as exc:
        raise ValueError("Corrupt telemetry block") from exc
    schema, _, body = raw.partition(b"\n")
    layout = json.loads(schema)
    count = row["sample_count"]
    if not isinstance(layout, dict) or not 0 < count <= len(body):
        raise ValueError("Invalid telemetry block header")
    samples: list[Fields] = [{} for _ in range(count)]
    offset = 0
    for name, types in layout.items():
        if not isinstance(types, str) or len(types) != count or set(types) - set("BHqfd."):
            raise ValueError("Invalid telemetry column")
        column = struct.Struct("<" + types.replace(".", ""))
        if offset + column.size > len(body):
            raise ValueError("Truncated telemetry column")
        values = iter(column.unpack_from(body, offset))
        offset += column.size
        for sample, code in zip(samples, types, strict=True):
            if code != ".":
                sample[name] = next(values)
    if offset != len(body):
        raise ValueError("Unexpected trailing telemetry data")
    return samples


# Internal cache generation is independent of the report JSON schema.
_REPORT_GENERATION = 4


class Store:
    """One connection per writer. Use atomic() to replace a full offline import."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.execute("PRAGMA foreign_keys=ON")
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise ValueError(f"Unsupported database version {version}")
            tables = {
                r[0]
                for r in self._db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
            if (version == 0 and tables) or (
                version == 1 and not {"sessions", "laps", "chunks"} <= tables
            ):
                raise ValueError("Not a telemetry database")
            if version == 0:
                # Match typical one-second payloads before enabling WAL (ADR 003).
                self._db.execute("PRAGMA page_size=2048")
            self._db.execute("PRAGMA journal_mode=WAL")
            if version == 0:
                self._db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "COMMIT;")
        except BaseException:
            self._db.close()
            raise

    def __enter__(self) -> Store:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._db.close()

    @contextmanager
    def atomic(self, *, immediate: bool = False) -> Iterator[None]:
        """SQLite savepoints also compose with the surrounding import transaction."""
        if immediate and not self._db.in_transaction:
            self._db.execute("BEGIN IMMEDIATE")
            with self._db:
                yield
            return
        self._db.execute("SAVEPOINT operation")
        try:
            yield
        except BaseException:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK TO operation")
                self._db.execute("RELEASE operation")
            raise
        else:
            self._db.execute("RELEASE operation")

    def prepare_reports(self) -> None:
        """Optional derived data. Install outside the snapshot on existing v1 databases."""
        with self.atomic(immediate=True):
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS corner_reports ("
                "sid INTEGER, lap INTEGER, version INTEGER, body TEXT, PRIMARY KEY(sid,lap))"
            )
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS report_epoch (id INTEGER PRIMARY KEY, rev INTEGER)"
            )
            self._db.execute("INSERT OR IGNORE INTO report_epoch VALUES(1,0)")
            for event in ("INSERT", "UPDATE", "DELETE"):
                row = "NEW" if event == "INSERT" else "OLD"
                self._db.execute(f"""CREATE TRIGGER IF NOT EXISTS reports_lap_{event}
                    AFTER {event} ON laps BEGIN
                    UPDATE report_epoch SET rev=rev+1;
                    DELETE FROM corner_reports WHERE sid>{row}.session_id
                        OR (sid={row}.session_id AND lap>={row}.number);
                    END""")
            self._db.execute("""CREATE TRIGGER IF NOT EXISTS reports_goal
                AFTER UPDATE OF metadata ON sessions
                WHEN json_extract(OLD.metadata,'$._goal_override') IS NOT
                     json_extract(NEW.metadata,'$._goal_override')
                BEGIN UPDATE report_epoch SET rev=rev+1;
                DELETE FROM corner_reports WHERE sid>=OLD.id; END""")

    def report_revision(self) -> int:
        return int(self._db.execute("SELECT rev FROM report_epoch WHERE id=1").fetchone()[0])

    def save_report(self, sid: int, lap: int, revision: int, body: str) -> bool:
        # The writer may have corrected a lap while the reader computed the report.
        return (
            self._db.execute(
                "REPLACE INTO corner_reports SELECT ?,?,?,? FROM report_epoch WHERE rev=?",
                (sid, lap, _REPORT_GENERATION, body, revision),
            ).rowcount
            == 1
        )

    def saved_report(self, sid: int, lap: int) -> str | None:
        row = self._db.execute(
            "SELECT body FROM corner_reports WHERE sid=? AND lap=? AND version=?",
            (sid, lap, _REPORT_GENERATION),
        ).fetchone()
        return str(row[0]) if row else None

    def sessions(self) -> list[int]:
        return [r[0] for r in self._db.execute("SELECT id FROM sessions ORDER BY id")]

    def profile(self) -> Profile:
        if self._db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_profile'"
        ).fetchone():
            row = self._db.execute("SELECT value FROM local_profile WHERE id=1").fetchone()
            if row is not None:
                data: Profile = json.loads(row["value"])
                return data
        return DEFAULT_PROFILE.copy()

    def save_profile(self, profile: Profile) -> Profile:
        with self.atomic():
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS local_profile ("
                "id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)"
            )
            self._db.execute(
                "INSERT INTO local_profile VALUES(1, ?) "
                "ON CONFLICT(id) DO UPDATE SET value=excluded.value",
                (_json(profile),),
            )
        return profile

    def lookup(self, uid: str, profile: str, hz: int, mode: str | None = None) -> int | None:
        row = self._db.execute(
            "SELECT id FROM sessions WHERE uid=? AND profile=? AND hz=? AND mode=?",
            (uid, profile, hz, mode or str(hz)),
        ).fetchone()
        return int(row[0]) if row else None

    def start(self, uid: str, profile: str, hz: int, metadata: dict[str, object]) -> int:
        allow_replace = self._db.in_transaction and bool(metadata.get("replace_existing"))
        with self.atomic():
            mode = str(metadata.get("mode", hz))
            session_id = self.lookup(uid, profile, hz, mode)
            if session_id is not None:
                if (
                    not allow_replace
                    or json.loads(self._session(session_id)["metadata"]).get("source") == "udp"
                ):
                    raise ValueError(
                        "Session already exists. Use --replace for offline replacement"
                    )
                self._db.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            cursor = self._db.execute(
                "INSERT INTO sessions(id, uid, profile, hz, metadata, mode) VALUES(?,?,?,?,?,?)",
                (session_id, uid, profile, hz, _json(metadata), mode),
            )
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def append(self, session_id: int, lap: int, revision: int, samples: list[Fields]) -> None:
        if not samples:
            return
        times = [float(s["session_time_s"]) for s in samples]
        distances = [float(s["distance_m"]) for s in samples]
        if max(times) - min(times) > 1:
            raise ValueError("Telemetry block exceeds one second")
        if any(s["lap"] != lap for s in samples):
            raise ValueError("Telemetry block spans multiple laps")
        self._db.execute(
            """INSERT INTO chunks(session_id, lap, revision, start_s, end_s,
               min_distance_m, max_distance_m, sample_count, schema_version, codec, payload)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                session_id,
                lap,
                revision,
                min(times),
                max(times),
                min(distances),
                max(distances),
                len(samples),
                _VERSION,
                _CODEC,
                _encode(samples),
            ),
        )

    def restart(self, session_id: int, number: int) -> None:
        """The preceding finish and next lap start may have the same timestamp."""
        with self.atomic():
            self._db.execute(
                "DELETE FROM chunks WHERE session_id=? AND lap>=?", (session_id, number)
            )
            self._db.execute(
                "DELETE FROM laps WHERE session_id=? AND number>=?", (session_id, number)
            )

    def rollback(self, session_id: int, target_s: float) -> None:
        if not math.isfinite(target_s):
            raise ValueError("Invalid rollback target")
        with self.atomic():
            args = (session_id, target_s)
            self._db.execute("DELETE FROM laps WHERE session_id=? AND end_s>?", args)
            self._db.execute("DELETE FROM chunks WHERE session_id=? AND start_s>?", args)
            split = self._db.execute(
                "SELECT * FROM chunks WHERE session_id=? AND end_s>? ORDER BY id", args
            ).fetchall()
            for row in split:
                kept = [s for s in _decode(row) if float(s["session_time_s"]) <= target_s]
                self._db.execute("DELETE FROM chunks WHERE id=?", (row["id"],))
                self.append(session_id, row["lap"], row["revision"], kept)

    def finish_lap(
        self,
        session_id: int,
        lap: int,
        revision: int,
        end_s: float,
        time_ms: int | None,
        reasons: list[str],
        metadata: dict[str, object],
    ) -> None:
        # Cache the view, never discard earlier crossings or original reasons.
        session = json.loads(self._session(session_id)["metadata"])
        view = self._project(session_id, lap, session, metadata, reasons, time_ms, end_s)
        metadata = {**metadata, "_attempt_v1": view}
        self._db.execute(
            """INSERT OR REPLACE INTO laps(session_id, number, revision, end_s, time_ms,
               reasons, metadata) VALUES(?,?,?,?,?,?,?)""",
            (session_id, lap, revision, end_s, time_ms, _json(reasons), _json(metadata)),
        )

    def _session(self, session_id: int) -> sqlite3.Row:
        row = self._db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            raise SessionNotFoundError(f"Unknown session {session_id}")
        assert isinstance(row, sqlite3.Row)
        return row

    def finish(self, session_id: int, metadata: dict[str, object]) -> None:
        with self.atomic():
            merged = json.loads(self._session(session_id)["metadata"]) | metadata
            self._db.execute(
                "UPDATE sessions SET metadata=? WHERE id=?", (_json(merged), session_id)
            )

    def set_goal(self, session_id: int, goal: str, lap: int | None = None) -> dict[str, object]:
        if goal not in GOALS:
            raise ValueError("Invalid goal")
        # Serialize read/modify/write with other goal edits and the capture writer.
        self._db.execute("BEGIN IMMEDIATE")
        try:
            session = json.loads(self._session(session_id)["metadata"])
            if session.get("imported"):
                raise PermissionError
            if not session.get("reason"):
                raise SessionOpenError
            if lap is None:
                session["_goal_override"] = goal
                self._db.execute(
                    "UPDATE sessions SET metadata=? WHERE id=?", (_json(session), session_id)
                )
            else:
                row = self._db.execute(
                    "SELECT metadata FROM laps WHERE session_id=? AND number=?", (session_id, lap)
                ).fetchone()
                if row is None:
                    raise LookupError(lap)
                metadata = json.loads(row["metadata"])
                metadata["_goal_override"] = goal
                self._db.execute(
                    "UPDATE laps SET metadata=? WHERE session_id=? AND number=?",
                    (_json(metadata), session_id, lap),
                )
            result = self.summary(session_id)
            self._db.commit()
        except BaseException:
            self._db.rollback()
            raise
        return result

    def _project(
        self,
        sid: int,
        number: int,
        session: dict[str, Any],
        metadata: dict[str, Any],
        reasons: list[str],
        time_ms: int | None,
        end_s: float,
    ) -> dict[str, Any]:
        rows = []
        for block in self._blocks(sid, number):
            for point in _decode(block):
                point["_revision"] = block["revision"]
                rows.append(point)
        return project(rows, session, metadata, reasons, time_ms, end_s)

    def _view(self, sid: int, lap: sqlite3.Row, session: dict[str, Any]) -> dict[str, Any]:
        metadata = json.loads(lap["metadata"])
        cached = metadata.pop("_attempt_v1", None)
        if isinstance(cached, dict):
            return cached
        return self._project(
            sid,
            lap["number"],
            session,
            metadata,
            json.loads(lap["reasons"]),
            lap["time_ms"],
            lap["end_s"],
        )

    def lap_result(self, session_id: int, number: int) -> tuple[bool, list[str]]:
        """Return the same decision to WebSocket clients and history readers."""
        lap = self._db.execute(
            "SELECT * FROM laps WHERE session_id=? AND number=?", (session_id, number)
        ).fetchone()
        if lap is None:
            return False, ["unavailable"]
        view = self._view(session_id, lap, json.loads(self._session(session_id)["metadata"]))
        return bool(lap["time_ms"] and view["count"] and not view["reasons"]), view["reasons"]

    def summary(self, session_id: int) -> dict[str, object]:
        row = self._session(session_id)
        session = json.loads(row["metadata"])
        session.setdefault("goal", "unknown")
        session.setdefault("goal_source", "unknown")
        goal = session.pop("_goal_override", None)
        laps = []
        completed = 0
        valid_times: list[int] = []
        for lap in self._db.execute(
            "SELECT * FROM laps WHERE session_id=? ORDER BY number", (session_id,)
        ):
            item = dict(lap)
            item.pop("session_id")
            view = self._view(session_id, lap, session)
            meta = json.loads(item["metadata"])
            meta.pop("_attempt_v1", None)
            lap_goal = meta.pop("_goal_override", goal)
            context = view["context"]
            segments = view["segments"]
            if lap_goal is not None:
                context = _edited_goal(context, lap_goal)
                segments = [_edited_goal(segment, lap_goal) for segment in segments]
            item.update(
                metadata=meta | context,
                sample_count=view["count"],
                segments=segments,
                raw_reasons=json.loads(item["reasons"]),
                reasons=view["reasons"],
                sporting_valid=view["sporting_valid"],
                telemetry_complete=view["telemetry_complete"],
            )
            item["valid"] = (
                not item["reasons"] and (item["time_ms"] or 0) > 0 and bool(item["sample_count"])
            )
            if (item["time_ms"] or 0) > 0:
                completed += 1
                if item["valid"]:
                    valid_times.append(item["time_ms"])
            laps.append(item)
        return {
            "session_id": session_id,
            "uid": row["uid"],
            "profile": row["profile"],
            "hz": row["hz"],
            "metadata": _edited_goal(session, goal) if goal is not None else session,
            "laps": laps,
            "stats": {
                "completed": completed,
                "valid": len(valid_times),
                "best_ms": min(valid_times) if valid_times else None,
                "mean_ms": sum(valid_times) / len(valid_times) if valid_times else None,
            },
        }

    def samples(
        self, session_id: int, lap: int, *, include_revision: bool = False
    ) -> Iterator[Fields]:
        raw = (
            self.exchange_samples(session_id, lap)
            if include_revision
            else self.raw_samples(session_id, lap)
        )
        result = self._db.execute(
            "SELECT * FROM laps WHERE session_id=? AND number=?", (session_id, lap)
        ).fetchone()
        if result is None or not result["time_ms"]:
            yield from raw
            return
        view = self._view(session_id, result, json.loads(self._session(session_id)["metadata"]))
        yield from islice(raw, view["start"], view["start"] + view["count"])

    def _blocks(self, session_id: int, lap: int) -> Iterator[sqlite3.Row]:
        yield from self._db.execute(
            "SELECT * FROM chunks WHERE session_id=? AND lap=? ORDER BY id", (session_id, lap)
        )

    def raw_samples(self, session_id: int, lap: int) -> Iterator[Fields]:
        """Every retained sample, including the pit and preparation portions."""
        for row in self._blocks(session_id, lap):
            yield from _decode(row)

    def exchange_header(self, sid: int) -> dict[str, Any]:
        row = self._session(sid)
        return {
            "uid": row["uid"],
            "profile": row["profile"],
            "hz": row["hz"],
            "metadata": json.loads(row["metadata"]),
        }

    def exchange_laps(self, sid: int, number: int | None) -> Iterator[dict[str, Any]]:
        """Yield recorded inputs only. Never transfer a cached analysis."""
        for row in self._db.execute(
            "SELECT * FROM laps WHERE session_id=? AND (? IS NULL OR number=?) ORDER BY number",
            (sid, number, number),
        ):
            lap = dict(row)
            lap.pop("session_id")
            lap["metadata"] = json.loads(row["metadata"])
            lap["metadata"].pop("_attempt_v1", None)
            lap["reasons"] = json.loads(row["reasons"])
            yield lap

    def exchange_samples(self, sid: int, number: int) -> Iterator[Fields]:
        for block in self._blocks(sid, number):
            for point in _decode(block):
                yield {**point, "revision": block["revision"]}
