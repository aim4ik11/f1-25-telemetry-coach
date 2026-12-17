"""Regression check for the optional offline benchmark."""

import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from telemetry_coach.archive import compress_capture
from telemetry_coach.capture import Datagram, write_capture


def test_benchmark_reads_uppercase_archive_and_samples_by_kind(tmp_path: Path) -> None:
    pytest.importorskip("lz4.frame")
    script = Path(__file__).resolve().parents[3] / "tools/benchmark_storage.py"
    source = tmp_path / "synthetic.f1cap"
    packets = []
    for ns in (0, 1, 50_000_000):
        for kind, size in ((6, 1352), (7, 1239)):
            payload = struct.pack("<H5B", 2025, 25, 1, 0, 1, kind)
            packets.append(Datagram(ns, payload.ljust(size, b"\0")))
    with source.open("wb") as stream:
        write_capture(stream, packets)
    archive = compress_capture(source).rename(tmp_path / "UPPER.ZST")
    output = subprocess.check_output(
        [sys.executable, str(script), "--repeats", "1", str(archive)], timeout=15
    )
    results = json.loads(output)["sessions"][0]["results"]
    assert len(results) == 95
    for item in results:
        if item["layout"] == "raw":
            assert item["source_bytes"] == source.stat().st_size
        else:
            assert item["source_bytes"] == {"full": 525, "mixed": 440, "20": 350}[item["hz"]]
