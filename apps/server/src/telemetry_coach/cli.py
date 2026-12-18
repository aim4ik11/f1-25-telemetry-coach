"""Local capture and deterministic diagnostics. Replay does not send UDP."""

import argparse
import json
import math
import signal
import socket
import sqlite3
import sys
import threading
import time
from collections import Counter
from pathlib import Path

from . import session_cli
from .archive import compress_capture, open_capture
from .capture import Datagram, read_capture, replay
from .power import SleepGuard
from .protocol import Decoder
from .receiver import record


class Diagnostics:
    def __init__(self, jsonl: bool = False) -> None:
        self.decoder = Decoder()
        self.jsonl = jsonl
        self.counts: Counter[str] = Counter()
        self.first_ns: int | None = None
        self.last_ns = 0
        self.last_print = -1_000_000_000
        self.telemetry = 0
        self.session_uid: str | None = None
        self.last_seen: dict[str, int | float | str] = {}

    def observe(self, packet: Datagram) -> None:
        fields = self.decoder.decode(packet.data)
        if self.jsonl:
            print(
                json.dumps({"elapsed_ns": packet.elapsed_ns, **fields}, allow_nan=False), flush=True
            )
        status = str(fields["status"])
        self.counts[str(fields.get("reason", status))] += 1
        if status == "decoded":
            uid = str(fields["session_uid"])
            event = fields.get("event")
            if uid != self.session_uid or event in ("SSTA", "FLBK", "SEND"):
                self.last_seen.clear()
                self.session_uid = uid
            if fields["packet_id"] == 6:
                if self.first_ns is None:
                    self.first_ns = packet.elapsed_ns
                self.last_ns = packet.elapsed_ns
                self.telemetry += 1
            for key in ("track_id", "lap", "speed_kmh", "gear", "pb_index", "rival_index"):
                if key in fields:
                    self.last_seen[key] = fields[key]
            if event is not None:
                label = str(event) if event in ("FLBK", "SSTA", "SEND") else "other"
                self.counts["event_" + label] += 1
        if not self.jsonl and packet.elapsed_ns - self.last_print >= 1_000_000_000:
            self.last_print = packet.elapsed_ns
            print(
                f"{packet.elapsed_ns / 1e9:.2f}s {self.last_seen} {dict(self.counts)}",
                file=sys.stderr,
            )

    def report(self) -> None:
        print(f"Counts: {dict(self.counts)}. Last observed: {self.last_seen}", file=sys.stderr)
        if self.first_ns is not None and self.last_ns > self.first_ns:
            rate = (self.telemetry - 1) * 1e9 / (self.last_ns - self.first_ns)
            print(f"Mean Car Telemetry receive rate: {rate:.2f} Hz", file=sys.stderr)
        if self.counts["format"]:
            print("Unexpected UDP format. Select F1 25 (2025) in game.", file=sys.stderr)


def _record(args: argparse.Namespace) -> int:
    if not 1 <= args.port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    if not math.isfinite(args.duration) or args.duration < 0:
        raise ValueError("Duration must be finite and nonnegative")
    stop = threading.Event()
    diag = Diagnostics()
    path: Path = args.path
    if path.suffix.lower() == ".zst":
        raise ValueError("Record to a raw .f1cap file, then use compress")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((args.bind, args.port))
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
            try:
                print(
                    f"Listening on {args.bind}:{args.port} -> {path}. Ctrl+C to finish.",
                    file=sys.stderr,
                    flush=True,
                )
                with SleepGuard() as guard:
                    guard.set_active(True)
                    next_check = time.monotonic() + 1

                    def check_guard() -> None:
                        nonlocal next_check
                        now = time.monotonic()
                        if now >= next_check:
                            guard.set_active(True)
                            next_check = now + 1

                    def observe(packet: Datagram) -> None:
                        check_guard()
                        diag.observe(packet)

                    written, dropped = record(
                        sock, stream, stop, args.duration, observe, check_guard
                    )
            finally:
                signal.signal(signal.SIGINT, previous)
    diag.report()
    print(f"Saved {written} datagrams. Queue drops: {dropped}.", file=sys.stderr)
    if not written:
        print("No UDP received. Check game settings, LAN address and firewall.", file=sys.stderr)
    return 0 if written and not dropped else 1


def _step() -> None:
    print("Press Enter for next packet", file=sys.stderr)
    input()


def _replay(args: argparse.Namespace) -> int:
    diag = Diagnostics(args.jsonl or args.step)
    with open_capture(args.path) as stream:
        for packet in replay(
            read_capture(stream),
            speed=args.speed,
            drop_every=args.drop_every,
            step=_step if args.step else None,
        ):
            diag.observe(packet)
    diag.report()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="telemetry")
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("record", help="Save raw IPv4 UDP to a new file")
    capture.add_argument("path", type=Path)
    capture.add_argument("--bind", default="0.0.0.0")
    capture.add_argument("--port", type=int, default=20777)
    capture.add_argument("--duration", type=float, default=0, help="Seconds, 0 until Ctrl+C")
    compress = commands.add_parser("compress", help="Create a verified .zst copy of a raw capture")
    compress.add_argument("path", type=Path)
    play = commands.add_parser("replay", help="Replay locally through the diagnostic decoder")
    play.add_argument("path", type=Path)
    play.add_argument("--speed", type=float, default=1, help="Time multiplier, 0 for no waits")
    play.add_argument("--drop-every", type=int, default=0, help="Skip each Nth datagram")
    play.add_argument("--step", action="store_true", help="Wait for Enter instead of timing")
    play.add_argument("--jsonl", action="store_true", help="Print one diagnostic record per packet")
    session_cli.configure(commands)
    args = parser.parse_args(argv)
    try:
        if args.command in ("ingest", "listen", "history"):
            return session_cli.run(args)
        if args.command == "compress":
            archive = compress_capture(args.path)
            print(f"Verified archive: {archive}", file=sys.stderr)
            return 0
        return _record(args) if args.command == "record" else _replay(args)
    except ImportError as exc:
        if exc.name != "zstandard":
            raise
        print("Error: Zstandard requires zstandard. Run uv sync in apps/server.", file=sys.stderr)
        return 2
    except (sqlite3.Error, OSError, ValueError, OverflowError, EOFError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
