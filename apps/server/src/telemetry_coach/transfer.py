"""Desktop JSON exchange v1. Validate all inputs before opening a write transaction."""

import hashlib
import json
import math
import re
from typing import Any

from .attempts import GOALS, _quality
from .protocol import Fields
from .store import SessionNotFoundError, Store

MAX_BYTES = 64 * 1024**2
_HEADER = {"version", "uid", "profile", "hz", "metadata", "laps"}
_LAP = {"number", "revision", "end_s", "time_ms", "reasons", "metadata", "samples"}
_RESERVED = {
    "imported",
    "import_version",
    "original_uid",
    "original_source",
    "original_reason",
    "original_mode",
    "replace_existing",
    "valid",
    "sporting_valid",
    "telemetry_complete",
}
_CHANNEL = re.compile("[a-z][a-z0-9_]{0,63}")
_LIMITS = {
    "throttle": (0, 1),
    "brake": (0, 1),
    "steer": (-1, 1),
    "speed_kmh": (0, 65535),
    "gear": (-1, 8),
    "pit": (0, 2),
    "lap_invalid": (0, 1),
    "distance_m": (0, 65535),
}


def _encode(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def export_record(store: Store, sid: int, lap: int | None = None) -> bytes:
    with store.atomic():
        try:
            record = store.exchange_header(sid)
        except SessionNotFoundError as exc:
            raise KeyError(sid) from exc
        meta = record["metadata"]
        meta.pop("replace_existing", None)
        if meta.pop("imported", False):
            record["uid"] = meta.pop("original_uid")
            meta.pop("import_version")
            for key in ("source", "mode", "reason"):
                meta.pop(key)
                original = meta.pop("original_" + key)
                if original is not None:
                    meta[key] = original
        record.update(version=1, laps=[])
        size = len(_encode(record))
        for item in store.exchange_laps(sid, lap):
            item["samples"] = []
            size += len(_encode(item)) + 1
            for point in store.exchange_samples(sid, item["number"]):
                size += len(_encode(point)) + 1
                if size > MAX_BYTES:
                    raise ValueError("Exchange file too large")
                item["samples"].append(point)
            record["laps"].append(item)
        if not record["laps"]:
            raise KeyError(lap)
        _validate(record)
        result = _encode(record)
        if len(result) > MAX_BYTES:
            raise ValueError("Exchange file too large")
        return result


def _check(condition: object) -> None:
    if not condition:
        raise ValueError("Invalid exchange data")


def _integer(value: Any, low: int = 0, high: int = 2**32 - 1) -> None:
    _check(type(value) is int and low <= value <= high)


def _number(value: Any) -> None:
    _check(type(value) in (int, float) and math.isfinite(value) and abs(value) < 2**63)


def _metadata(meta: Any) -> None:
    _check(isinstance(meta, dict) and len(meta) <= 128)
    for name, value in meta.items():
        _check(name not in _RESERVED and (_CHANNEL.fullmatch(name) or name == "_goal_override"))
        if name == "stats":
            _check(isinstance(value, dict) and len(value) <= 256)
            for key, n in value.items():
                _check(len(key) <= 64 and key.isprintable())
                _integer(n, 0, 2**63 - 1)
        elif name in ("goal", "_goal_override"):
            _check(value in GOALS)
        elif name in ("source", "mode", "reason", "goal_source", "device", "model", "platform"):
            _check(isinstance(value, str) and len(value) <= 256 and value.isprintable())
        elif name == "flashback":
            _check(type(value) is bool)
        elif name == "valid_flags":
            _integer(value, 0, 255)
        elif name == "track_id":
            _integer(value, -1, 255)
        elif name == "track_length_m" and value is not None:
            _number(value)
            _check(0 < value <= 65535)
        elif value is not None:
            _number(value)


def _validate(record: Any) -> None:
    _check(isinstance(record, dict) and record.keys() == _HEADER)
    _integer(record["version"], 1, 1)
    uid = record["uid"]
    _check(isinstance(uid, str) and re.fullmatch("0|[1-9][0-9]{0,19}", uid) and int(uid) < 2**64)
    profile = record["profile"]
    _check(
        isinstance(profile, str)
        and profile.strip()
        and len(profile) <= 256
        and profile.isprintable()
    )
    _check(type(record["hz"]) is int and record["hz"] in (20, 60))
    _metadata(record["metadata"])
    laps = record["laps"]
    _check(isinstance(laps, list) and 1 <= len(laps) <= 255)
    previous = 0
    channels: set[str] = set()
    for lap in laps:
        _check(isinstance(lap, dict) and lap.keys() == _LAP)
        _integer(lap["number"], previous + 1, 255)
        previous = lap["number"]
        _integer(lap["revision"])
        _number(lap["end_s"])
        if lap["time_ms"] is not None:
            _integer(lap["time_ms"], 1)
        reasons = lap["reasons"]
        _check(isinstance(reasons, list) and len(reasons) <= 64)
        _check(all(isinstance(r, str) and _CHANNEL.fullmatch(r) for r in reasons))
        _metadata(lap["metadata"])
        for key in ("track_id", "track_length_m"):
            original = record["metadata"].get(key)
            local = lap["metadata"].get(key)
            _check(local is None or original is None or local == original)
        _check(isinstance(lap["samples"], list))
        if not lap["samples"]:
            _check(lap["time_ms"] is None and "incomplete" in reasons)
        last = -math.inf
        revision = 0
        for point in lap["samples"]:
            _check(
                isinstance(point, dict)
                and {"session_time_s", "distance_m", "lap", "overall_frame"} <= point.keys()
            )
            channels.update(point)
            _check(len(channels) <= 160)
            _integer(point["lap"], previous, previous)
            _integer(point.get("revision", lap["revision"]), revision, lap["revision"])
            revision = point.get("revision", lap["revision"])
            _integer(point["overall_frame"])
            for name, value in point.items():
                _check(_CHANNEL.fullmatch(name) and name not in _RESERVED)
                _number(value)
                if name in _LIMITS:
                    low, high = _LIMITS[name]
                    _check(low <= value <= high)
            _check(last < point["session_time_s"] <= lap["end_s"])
            last = point["session_time_s"]


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(items)
    _check(len(result) == len(items))
    return result


def import_record(store: Store, data: bytes) -> int:
    _check(0 < len(data) <= MAX_BYTES)
    try:
        record = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
        _validate(record)
        digest = hashlib.sha256(_encode(record)).digest()
    except (RecursionError, OverflowError) as exc:
        raise ValueError("Invalid exchange data") from exc
    # Rebuild missing quality flags before writing. project() recomputes these
    # on the timed suffix when an observed crossing isolates a practice lap.
    for lap in record["laps"]:
        length = lap["metadata"].get("track_length_m") or record["metadata"].get("track_length_m")
        rows = lap["samples"]
        if not rows:
            continue
        reasons = set(lap["reasons"])
        reasons.update(_quality(rows, length or 0))
        if not length or len(rows) < 2 or rows[-1]["distance_m"] > length + 15:
            reasons.add("incomplete")
        lap["reasons"] = sorted(reasons)
    uid = str(int.from_bytes(digest[:8], "big"))
    mode = "import:" + digest.hex()
    profile, hz = record["profile"], record["hz"]
    meta = record["metadata"]
    meta.update(original_uid=record["uid"], imported=True, import_version=1)
    for key in ("mode", "source", "reason"):
        meta["original_" + key] = meta.get(key)
    meta.update(mode=mode, source="import", reason="import")
    with store.atomic():
        if store.lookup(uid, profile, hz, mode) is not None:
            raise FileExistsError("Already imported")
        sid = store.start(uid, profile, hz, meta)
        for lap in record["laps"]:
            _write_lap(store, sid, lap)
        return sid


def _write_lap(store: Store, sid: int, lap: dict[str, Any]) -> None:
    block: list[Fields] = []
    revision = 0
    number = lap["number"]
    for point in lap["samples"]:
        current = point.pop("revision", lap["revision"])
        if block and (
            current != revision
            or len(block) >= 128
            or point["session_time_s"] - float(block[0]["session_time_s"]) >= 1
        ):
            store.append(sid, number, revision, block)
            block = []
        revision = current
        block.append(point)
    store.append(sid, number, revision, block)
    store.finish_lap(
        sid, number, lap["revision"], lap["end_s"], lap["time_ms"], lap["reasons"], lap["metadata"]
    )
