"""Reproduce the v0.2 storage, sampling and ghost checks with local PS5 archives."""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import struct
import sys
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path
from statistics import median

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/server/src"))
from telemetry_coach.archive import open_capture
from telemetry_coach.capture import read_capture
from telemetry_coach.channels import history_lap
from telemetry_coach.core import Core
from telemetry_coach.protocol import HEADER, SIZES, Fields
from telemetry_coach.store import Store


def reference(paths: list[Path]) -> tuple[dict[str, dict[int, Fields]], Counter[str]]:
    history: dict[str, dict[int, Fields]] = {}
    ghosts: Counter[str] = Counter()
    for path in paths:
        active = None
        frames: dict[int, bytes] = {}
        with open_capture(path) as f:
            for packet in read_capture(f):
                data = packet.data
                if len(data) < 29:
                    continue
                fmt, _, _, _, ver, kind, uid, _, _, frame, player, _ = HEADER.unpack_from(data)
                if fmt != 2025 or ver != 1 or kind >= len(SIZES) or len(data) != SIZES[kind]:
                    continue
                # After exit the menu can echo old history under an unrelated UID.
                if kind == 1:
                    active = uid
                if uid != active:
                    continue
                if kind == 11 and data[29] == player:
                    completed = {
                        i: h
                        for i in range(1, min(100, data[30]) + 1)
                        if (h := history_lap(data, i))
                    }
                    if completed:
                        history[str(uid)] = completed
                if kind in (0, 2):
                    frames[kind] = data
                if kind != 6 or len(frames) != 2:
                    continue
                if any(b[7:15] != data[7:15] or b[23:27] != data[23:27] for b in frames.values()):
                    continue
                for role, i in zip(("pb", "rival"), frames[2][-2:], strict=True):
                    if i >= 22 or i == player:
                        continue
                    ghosts[role] += 1
                    speed = struct.unpack_from("<H", data, 29 + 60 * i)[0]
                    if speed > 400:
                        ghosts[role + "_over400"] += 1
                        motion = (
                            math.hypot(*struct.unpack_from("<fff", frames[0], 41 + 60 * i)) * 3.6
                        )
                        if abs(motion - speed) < 3:
                            ghosts[role + "_confirmed"] += 1
    return history, ghosts


def edges(samples: list[Fields], key: str, threshold: float) -> list[tuple[float, float]]:
    return [
        (float(b["session_time_s"]), float(b["distance_m"]))
        for a, b in zip(samples, samples[1:], strict=False)
        if float(a[key]) <= threshold < float(b[key])
    ]


def compare(
    full: list[Fields], other: list[Fields], errors: dict[str, list[float]], counts: Counter[str]
) -> None:
    for key, threshold in (("brake", 0.2), ("throttle", 0.5)):
        remaining = edges(other, key, threshold)
        for t, x in edges(full, key, threshold):
            counts[key + "_total"] += 1
            pair = min(remaining, key=lambda p: abs(p[0] - t), default=None)
            if pair and abs(pair[0] - t) <= 0.15:
                remaining.remove(pair)
                errors[key + "_m"].append(abs(pair[1] - x))
                errors[key + "_ms"].append(abs(pair[0] - t) * 1000)
            else:
                counts[key + "_unmatched"] += 1
        counts[key + "_extra"] += len(remaining)

    def peak(rows: list[Fields]) -> float | None:
        return max(
            (
                abs(float(s[k]))
                for s in rows
                for k in ("slip_angle_fl_rad", "slip_angle_fr_rad")
                if k in s
            ),
            default=None,
        )

    expected, measured = peak(full), peak(other)
    if expected is None or measured is None:
        counts["laps_without_slip"] += 1
    elif expected == 0:
        counts["zero_reference_slip"] += 1
    else:
        errors["front_slip_peak_relative_pct"].append(100 * abs(expected - measured) / expected)
    errors["min_speed_kmh"].append(
        abs(min(int(s["speed_kmh"]) for s in full) - min(int(s["speed_kmh"]) for s in other))
    )


def validate(paths: list[Path], root: Path) -> dict[str, object]:
    history, ghosts = reference(paths)
    if not history:
        raise ValueError("No completed laps in Session History")
    result: dict[str, object] = {"ghosts": ghosts}
    base = {}
    for mode in ("60", "mixed", "20"):
        db = root / (mode + ".sqlite")
        with Store(db) as store, store.atomic():
            for path in paths:
                core = Core(store, hz=20 if mode == "20" else 60, mixed=mode == "mixed")
                with open_capture(path) as f:
                    for packet in read_capture(f):
                        core.feed(packet)
                if not core.close():
                    raise ValueError("No sessions in capture")
        counts: Counter[str] = Counter()
        errors: dict[str, list[float]] = {
            k: []
            for k in (
                "brake_m",
                "brake_ms",
                "throttle_m",
                "throttle_ms",
                "front_slip_peak_relative_pct",
                "min_speed_kmh",
            )
        }
        seen = set()
        with Store(db) as store:
            for sid in store.sessions():
                summary = store.summary(sid)
                uid = summary["uid"]
                for lap in summary["laps"]:
                    number = lap["number"]
                    rows = list(store.samples(sid, number))
                    counts["samples"] += len(rows)
                    if len(rows) != lap["sample_count"] or any(
                        a["session_time_s"] >= b["session_time_s"]
                        or a["overall_frame"] >= b["overall_frame"]
                        for a, b in zip(rows, rows[1:], strict=False)
                    ):
                        raise ValueError(f"Bad sample order in session {sid}, lap {number}")
                    if not lap["time_ms"]:
                        counts["incomplete"] += 1
                        continue
                    target = history[uid][number]
                    seen.add((uid, number))
                    if (
                        lap["time_ms"] != target["time_ms"]
                        or lap["valid"] != bool(target["valid_flags"] & 1)
                        or any(
                            lap["metadata"].get(k) != v
                            for k, v in target.items()
                            if k.startswith("sector")
                        )
                    ):
                        raise ValueError(f"History mismatch in session {sid}, lap {number}")
                    counts["completed"] += 1
                    if not lap["valid"]:
                        continue
                    counts["valid"] += 1
                    if mode == "60":
                        base[uid, number] = rows
                    else:
                        compare(base[uid, number], rows, errors, counts)
        if seen != {(u, n) for u, laps in history.items() for n in laps}:
            raise ValueError("Missing or unexpected completed laps")
        with closing(sqlite3.connect(db)) as conn:
            if (
                conn.execute("PRAGMA integrity_check").fetchone() != ("ok",)
                or conn.execute("PRAGMA foreign_key_check").fetchone()
            ):
                raise ValueError("Database integrity check failed")
            counts["chunks"], span = conn.execute(
                "SELECT COUNT(*),MAX(end_s-start_s) FROM chunks"
            ).fetchone()
            if span > 1:
                raise ValueError("Block too long")
        result[mode] = {
            "bytes": db.stat().st_size,
            "counts": counts,
            "errors": {
                k: {
                    "median": round(median(v), 4),
                    "p95": round(sorted(v)[math.ceil(0.95 * len(v)) - 1], 4),
                    "max": round(max(v), 4),
                }
                for k, v in errors.items()
                if v
            },
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+")
    with tempfile.TemporaryDirectory() as work:
        print(json.dumps(validate(parser.parse_args().paths, Path(work)), indent=2))
