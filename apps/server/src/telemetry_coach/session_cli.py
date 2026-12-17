"""CLI boundary for the local SQLite session journal."""

from __future__ import annotations

import argparse
import json
import signal
import socket
import sys
import threading
import time
from pathlib import Path

from .archive import open_capture
from .attempts import GOALS
from .capture import Datagram, read_capture
from .core import Core
from .receiver import record
from .store import Store


def configure(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    offline = commands.add_parser("ingest", help="Import F1CAP files into SQLite atomically")
    offline.add_argument("paths", type=Path, nargs="+")
    offline.add_argument("--replace", action="store_true", help="Replace matching offline sessions")
    live = commands.add_parser("listen", help="Record live player samples directly to SQLite")
    live.add_argument("--bind", default="0.0.0.0")
    live.add_argument("--port", type=int, default=20777)
    live.add_argument("--duration", type=float, default=0, help="Seconds, 0 until Ctrl+C")
    history = commands.add_parser("history", help="List stored sessions and laps as JSON")
    history.add_argument(
        "--raw", action="store_true", help="Include all crossings for this game lap"
    )
    history.add_argument("--session", type=int)
    history.add_argument("--lap", type=int, help="Print samples as JSON lines (requires --session)")
    for sub in (offline, live, history):
        sub.add_argument("--db", type=Path, default=Path("local/telemetry.sqlite"))
    for sub in (offline, live):
        sub.add_argument("--goal", choices=GOALS, default="unknown")
        sub.add_argument("--profile", default="local")
        sub.add_argument("--platform", default="unknown")
        sub.add_argument(
            "--device",
            choices=("wheel", "gamepad", "keyboard", "other", "unknown"),
            default="unknown",
        )
        sub.add_argument("--model", default="")
        sub.add_argument("--rate", choices=("20", "60", "mixed"), default="20")


def _engine(store: Store, args: argparse.Namespace, source: str) -> Core:
    return Core(
        store,
        profile=args.profile,
        goal=args.goal,
        device=args.device,
        model=args.model,
        platform=args.platform,
        hz=20 if args.rate == "20" else 60,
        mixed=args.rate == "mixed",
        source=source,
        live=args.command == "listen",
        replace_existing=getattr(args, "replace", False),
    )


def _listen(args: argparse.Namespace) -> int:
    if not 1 <= args.port <= 65535:
        raise ValueError("Invalid port")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((args.bind, args.port))
        with Store(args.db) as store:
            core = _engine(store, args, "udp")
            stop = threading.Event()
            last = time.monotonic()
            quiet = False
            warned = False

            def observe(packet: Datagram) -> None:
                nonlocal last, quiet, warned
                last = time.monotonic()
                if quiet:
                    print("UDP resumed", file=sys.stderr)
                    quiet = False
                core.feed(packet)
                if core.error and not warned:
                    warned = True
                    print(f"Storage failed, live buffer only: {core.error}", file=sys.stderr)

            def idle() -> None:
                nonlocal quiet
                if not quiet and time.monotonic() - last >= 5:
                    print("No UDP for 5 seconds. Waiting for resume.", file=sys.stderr)
                    quiet = True

            previous = signal.signal(signal.SIGINT, lambda *_: stop.set())
            try:
                print(
                    f"Listening on {args.bind}:{args.port} -> {args.db}",
                    file=sys.stderr,
                    flush=True,
                )
                count, dropped = record(sock, None, stop, args.duration, observe, idle)
            finally:
                signal.signal(signal.SIGINT, previous)
                ids = core.close()
            print(
                json.dumps(
                    {"sessions": ids, "received": count, "dropped": dropped, "error": core.error}
                )
            )
            return 0 if ids and not dropped and core.error is None else 1


def run(args: argparse.Namespace) -> int:
    import zstandard  # noqa: F401 - fail before opening the socket or the database

    if args.command == "listen":
        return _listen(args)
    if args.command == "history" and not args.db.is_file():
        raise ValueError("Database does not exist")
    with Store(args.db) as store:
        if args.command == "ingest":
            ids: list[int] = []
            with store.atomic():
                for path in args.paths:
                    engine = _engine(store, args, path.name)
                    with open_capture(path) as stream:
                        for packet in read_capture(stream):
                            engine.feed(packet)
                    imported = engine.close()
                    if not imported or set(imported).intersection(ids):
                        raise ValueError(f"No session or duplicate input in {path}")
                    ids.extend(imported)
        elif args.lap is not None:
            if args.session is None:
                raise ValueError("--lap requires --session")
            read = store.raw_samples if args.raw else store.samples
            samples = read(args.session, args.lap)
            first = next(samples, None)
            if first is None:
                raise ValueError("No samples for requested lap")
            print(json.dumps(first))
            for sample in samples:
                print(json.dumps(sample))
            return 0
        else:
            ids = [args.session] if args.session is not None else store.sessions()
        print(json.dumps([store.summary(sid) for sid in ids], indent=2, ensure_ascii=False))
        return 0
