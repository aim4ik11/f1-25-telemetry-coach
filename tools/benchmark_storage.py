"""Offline v0.1.1 benchmark. Use only on trusted, local F1 25 recordings."""

import argparse
import hashlib
import io
import json
import platform
import sqlite3
import struct
import sys
import zlib
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from statistics import median
from time import perf_counter_ns, process_time_ns
from typing import NamedTuple

import lz4.frame
import zstandard as zstd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/server/src"))
from telemetry_coach.archive import open_capture
from telemetry_coach.capture import read_capture
from telemetry_coach.protocol import SIZES

Transform = Callable[[bytes], bytes]
SECOND = 1_000_000_000
STRIDES = {0: 60, 2: 57, 6: 60, 7: 55}


class Codec(NamedTuple):
    name: str
    encode: Transform
    decode: Transform


def codecs() -> Iterator[Codec]:
    yield Codec("lz4", lz4.frame.compress, lz4.frame.decompress)
    for level in (1, 3, 6):
        yield Codec(
            f"zstd-{level}",
            zstd.ZstdCompressor(level=level).compress,
            zstd.ZstdDecompressor().decompress,
        )
    yield Codec("zlib-3", lambda data: zlib.compress(data, 3), zlib.decompress)


def project(raw: bytes, mode: str) -> list[tuple[int, bytes]]:
    """One-player diagnostic projection, no semantic reassembly or interpolation."""
    rows = []
    previous: dict[int, int] = {}
    for packet in read_capture(io.BytesIO(raw)):
        data, ns = packet.data, packet.elapsed_ns
        if len(data) < 29 or data[:2] != struct.pack("<H", 2025) or data[5] != 1:
            raise ValueError("Expected valid 2025 packets")
        kind, player = data[6], data[27]
        if kind >= len(SIZES) or len(data) != SIZES[kind]:
            raise ValueError("Unexpected packet size or ID")
        if kind in STRIDES:
            if player >= 22:
                raise ValueError("Invalid car index")
            size = STRIDES[kind]
            start = 29 + size * player
            payload = data[start : start + size]
        elif kind in (1, 3, 13, 14) or (kind == 11 and data[29] == player):
            payload = data[29:]
        else:
            continue
        if (mode == "20" and kind in (0, 2, 6, 7, 13)) or (mode == "mixed" and kind in (7, 13)):
            slot = ns // 50_000_000
            if previous.get(kind) == slot:
                continue
            previous[kind] = slot
        rows.append((ns, struct.pack("<QB", ns, kind) + data[7:28] + payload))
    return rows


def blocks(rows: list[tuple[int, bytes]], seconds: int, grouped: bool) -> list[bytes]:
    # Timestamp and packet kind remain in each record. Grouping is a layout experiment.
    result = []
    buckets: dict[int, bytearray] = defaultdict(bytearray)
    last = -1
    for ns, row in rows:
        key = ns // (seconds * SECOND)
        if key != last and buckets:
            result.append(b"".join(buckets.values()))
            buckets.clear()
        buckets[row[8] if grouped else 0].extend(row)
        last = key
    if buckets:
        result.append(b"".join(buckets.values()))
    return result


def sqlite_size(values: list[bytes]) -> int:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA page_size=4096")
        db.execute("CREATE TABLE chunks(id INTEGER PRIMARY KEY, payload BLOB NOT NULL)")
        db.executemany("INSERT INTO chunks(payload) VALUES (?)", ((v,) for v in values))
        db.commit()
        return int(db.execute("PRAGMA page_count").fetchone()[0]) * 4096


def timed(fn: Transform, values: list[bytes]) -> tuple[list[bytes], float, float]:
    start = perf_counter_ns()
    cpu = process_time_ns()
    result = [fn(v) for v in values]
    return result, (perf_counter_ns() - start) / 1e6, (process_time_ns() - cpu) / 1e6


def measure(values: list[bytes], codec: Codec, repeats: int, sqlite: bool) -> dict[str, object]:
    runs = []
    for _ in range(repeats):
        encoded, w, wcpu = timed(codec.encode, values)
        decoded, r, rcpu = timed(codec.decode, encoded)
        if decoded != values:
            raise ValueError(f"{codec.name} failed roundtrip")
        del decoded
        runs.append((w, r, wcpu, rcpu))
    data: dict[str, object] = {
        "codec": codec.name,
        "blocks": len(values),
        "bytes": sum(map(len, encoded)),
        "source_bytes": sum(map(len, values)),
    }
    for i, field in enumerate(("encode_ms", "decode_ms", "encode_cpu_ms", "decode_cpu_ms")):
        data[field] = round(median(run[i] for run in runs), 3)
    if sqlite:
        data["sqlite_bytes"] = sqlite_size(encoded)
    return data


def benchmark(path: Path, repeats: int) -> dict[str, object]:
    with open_capture(path) as stream:
        raw = stream.read()
    results = []
    for codec in codecs():
        results.append({"layout": "raw", **measure([raw], codec, repeats, False)})
    for mode in ("full", "mixed", "20"):
        rows = project(raw, mode)
        for seconds, grouped in (
            (1, False),
            (5, False),
            (10, False),
            (1, True),
            (5, True),
            (10, True),
        ):
            values = blocks(rows, seconds, grouped)
            for codec in codecs():
                results.append(
                    {
                        "layout": "grouped" if grouped else "arrival",
                        "hz": mode,
                        "seconds": seconds,
                        **measure(values, codec, repeats, True),
                    }
                )
        del rows
    return {"raw_sha256": hashlib.sha256(raw).hexdigest(), "results": results}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    report = {
        "system": platform.system(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "zstd": zstd.__version__,
        "lz4": lz4.__version__,
        "zlib": zlib.ZLIB_RUNTIME_VERSION,
        "repeats": args.repeats,
        "sessions": [benchmark(p, args.repeats) for p in args.files],
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
