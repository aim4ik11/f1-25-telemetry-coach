"""Lossless single-frame Zstandard archives for F1CAP recordings."""

from __future__ import annotations

import hashlib
import io
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, BinaryIO

from .capture import read_capture

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer


def _decompress(source: BinaryIO) -> Iterator[bytes]:
    import zstandard as zstd

    # stream_reader can return EOF even when the frame checksum is truncated.
    decoder = zstd.ZstdDecompressor(max_window_size=8 * 1024**2).decompressobj()
    try:
        while not decoder.eof:
            # Limit expanded bytes per call even for extremely compressible packets.
            chunk = source.read(128)
            if not chunk:
                raise ValueError("Truncated Zstandard frame")
            data = decoder.decompress(chunk)
            if data:
                yield data
        if decoder.unused_data or source.read(1):
            raise ValueError("Trailing bytes after Zstandard frame")
    except zstd.ZstdError as exc:
        raise ValueError(f"Invalid Zstandard frame: {exc}") from exc


class _ArchiveReader(io.RawIOBase):
    """Adapt verified frame chunks to the binary reader used by read_capture."""

    def __init__(self, source: BinaryIO, update: Callable[[bytes], None] | None = None):
        super().__init__()
        self._chunks = _decompress(source)
        self._remaining = memoryview(b"")
        self._update = update

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: WriteableBuffer, /) -> int:
        if not self._remaining:
            chunk = next(self._chunks, b"")
            if self._update is not None:
                self._update(chunk)
            self._remaining = memoryview(chunk)

        view = memoryview(buffer).cast("B")
        size = min(len(view), len(self._remaining))
        view[:size] = self._remaining[:size]
        self._remaining = self._remaining[size:]
        return size


@contextmanager
def open_capture(path: Path) -> Iterator[BinaryIO]:
    """Read a raw capture or a .zst archive. Exhaust it to validate the full frame."""
    with path.open("rb") as source:
        if path.suffix.lower() == ".zst":
            with io.BufferedReader(_ArchiveReader(source)) as archive:
                yield archive
        else:
            yield source


def compress_capture(source: Path) -> Path:
    """Publish a verified sibling archive atomically, never overwriting any file."""
    if source.suffix.lower() == ".zst":
        raise ValueError("Compress expects a raw F1CAP recording")
    destination = source.with_name(source.name + ".zst")
    if destination.exists():
        raise FileExistsError(f"Archive already exists: {destination}")

    import zstandard as zstd

    original = hashlib.sha256()
    restored = hashlib.sha256()
    with TemporaryDirectory(dir=source.parent) as temp:
        staging = Path(temp) / destination.name
        compressor = zstd.ZstdCompressor(level=6, write_checksum=True)
        try:
            with source.open("rb") as raw, staging.open("xb") as target:
                with compressor.stream_writer(target, closefd=False) as writer:
                    while chunk := raw.read(1024**2):
                        original.update(chunk)
                        writer.write(chunk)
        except zstd.ZstdError as exc:
            raise ValueError(f"Zstandard compression failed: {exc}") from exc

        with staging.open("rb") as compressed:
            with io.BufferedReader(_ArchiveReader(compressed, restored.update)) as archive:
                for _ in read_capture(archive):
                    pass
        if original.digest() != restored.digest():
            raise ValueError("SHA-256 mismatch after decompression")
        # A same-filesystem link fails atomically if another writer won the race.
        os.link(staging, destination)
    return destination
