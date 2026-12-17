"""Lossless archive and CLI checks using only synthetic captures."""

import json
import random
import socket
import struct
from pathlib import Path

import pytest
import zstandard as zstd

from telemetry_coach import archive, cli
from telemetry_coach.capture import Datagram, read_capture, write_capture


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "practice.one.f1cap"
    packets = []
    for frame in range(5):
        data = bytearray(1352)
        struct.pack_into("<H5BQfIIBB", data, 0, 2025, 25, 1, 0, 1, 6, 9, 0.1, frame, frame, 0, 255)
        struct.pack_into("<H", data, 29, 250 + frame)
        packets.append(Datagram(frame * 1_000_000, bytes(data)))
    with path.open("wb") as stream:
        write_capture(stream, packets)
    return path


def test_compress_appends_suffix_preserves_source_and_exact_bytes(source: Path) -> None:
    raw = source.read_bytes()
    target = source.with_name("practice.one.f1cap.zst")
    assert cli.main(["compress", str(source)]) == 0
    assert source.read_bytes() == raw
    compressed = target.read_bytes()
    assert zstd.get_frame_parameters(compressed).has_checksum
    assert zstd.ZstdDecompressor().decompress(compressed, max_output_size=len(raw)) == raw
    for path in (source, target):
        with archive.open_capture(path) as stream:
            assert stream.read() == raw


def test_round_trip_across_multiple_compressed_blocks(tmp_path: Path) -> None:
    path = tmp_path / "random.f1cap"
    rng = random.Random(2025)
    packets = [Datagram(i, rng.randbytes(65_507)) for i in range(10)]
    with path.open("wb") as stream:
        write_capture(stream, packets)
    compressed_path = archive.compress_capture(path)
    assert compressed_path == path.with_name("random.f1cap.zst")
    with archive.open_capture(compressed_path) as stream:
        assert list(read_capture(stream)) == packets


@pytest.mark.parametrize("step", [False, True])
@pytest.mark.parametrize("drop", [0, 2])
def test_replay_equivalence(
    source: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    step: bool,
    drop: int,
) -> None:
    compressed_path = archive.compress_capture(source)
    prompts: list[str] = []
    monkeypatch.setattr("builtins.input", lambda: prompts.append("step") or "")
    retained = [i for i in range(5) if not drop or (i + 1) % drop]
    outputs = []
    for path in (source, compressed_path):
        prompts.clear()
        args = ["replay", str(path), "--drop-every", str(drop)]
        args += ["--step"] if step else ["--speed", "0", "--jsonl"]
        assert cli.main(args) == 0
        assert len(prompts) == (len(retained) if step else 0)
        output = capsys.readouterr().out
        rows = [json.loads(line) for line in output.splitlines()]
        assert [row["speed_kmh"] for row in rows] == [250 + i for i in retained]
        assert [row["elapsed_ns"] for row in rows] == [i * 1_000_000 for i in retained]
        outputs.append(output)
    assert outputs[0] == outputs[1]


def test_existing_archive_is_never_replaced(source: Path) -> None:
    original = source.read_bytes()
    target = source.with_name(source.name + ".zst")
    target.write_bytes(b"existing data")
    assert cli.main(["compress", str(source)]) != 0
    assert target.read_bytes() == b"existing data"
    assert source.read_bytes() == original


@pytest.mark.parametrize("damage", ["signature", "inner_crc", "truncated", "trailing"])
def test_invalid_capture_rejected_even_inside_valid_zstandard(source: Path, damage: str) -> None:
    raw = bytearray(source.read_bytes())
    if damage == "signature":
        raw[0] ^= 1
    elif damage == "inner_crc":
        raw[100] ^= 1
    elif damage == "truncated":
        del raw[-1:]
    else:
        raw += b"x"
    source.write_bytes(raw)
    assert cli.main(["compress", str(source)]) != 0
    assert source.read_bytes() == raw
    assert list(source.parent.iterdir()) == [source]

    target = source.with_name(source.name + ".zst")
    target.write_bytes(zstd.ZstdCompressor(write_checksum=True).compress(raw))
    assert cli.main(["replay", str(target), "--speed", "0"]) != 0


@pytest.mark.parametrize("damage", ["bad_magic", "bad_crc", "missing_crc", "last_byte", "extra"])
def test_bad_zstandard_frame_returns_error(source: Path, damage: str) -> None:
    raw = source.read_bytes()
    frame = bytearray(zstd.ZstdCompressor(write_checksum=True).compress(raw))
    if damage == "bad_magic":
        frame[0] ^= 1
    elif damage == "bad_crc":
        frame[-1] ^= 1
    elif damage == "missing_crc":
        del frame[-4:]
    elif damage == "last_byte":
        del frame[-1:]
    else:
        frame += b"x"
    target = source.with_name(source.name + ".zst")
    target.write_bytes(frame)
    assert cli.main(["replay", str(target), "--speed", "0"]) != 0
    assert source.read_bytes() == raw
    assert target.read_bytes() == frame


def test_record_rejects_archive_before_bind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected_bind(*args: object) -> None:
        pytest.fail("Archive paths must be rejected before binding UDP")

    monkeypatch.setattr(socket.socket, "bind", unexpected_bind)
    path = tmp_path / "capture.f1cap.zst"
    assert cli.main(["record", str(path)]) != 0
    assert not path.exists()
