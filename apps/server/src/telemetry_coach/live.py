"""One bounded UDP queue, one core writer and nonblocking notifications to the UI."""

from __future__ import annotations

import asyncio
import queue
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from .archive import open_capture
from .capture import Datagram, read_capture
from .core import Core, Lap
from .power import SleepGuard
from .protocol import HEADER, SIZES, Fields
from .store import Profile, Store

Message = dict[str, object]
IDLE_SECONDS = 5
SLEEP_IDLE_SECONDS = 30


class Ingest(asyncio.DatagramProtocol):
    """The event loop accepts UDP. Only the worker touches Core and its SQLite writer."""

    def __init__(
        self,
        notify: Callable[[Message], None],
        db: Path,
        simulation: Path | None,
        next_profile: Callable[[Store], Profile],
        goal: str = "unknown",
    ) -> None:
        self.loop = asyncio.get_running_loop()
        self.notify = notify
        self.db = db
        self.simulation = simulation
        self.next_profile = next_profile
        self.goal = goal
        self.stopping = threading.Event()
        self.subscribed = threading.Event()
        self.pending: queue.Queue[Datagram] = queue.Queue(maxsize=1024)
        self.sender: str | None = None
        self.last_packet = 0.0
        self.drops = 0
        self.received_sample = False
        self.origin_ns = time.monotonic_ns()
        self.epoch_ns = time.time_ns()

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        now = time.monotonic()
        if self.sender != addr[0] and now - self.last_packet < IDLE_SECONDS and self.sender:
            return
        if len(data) >= HEADER.size:
            fmt, _, _, _, version, kind, *_ = HEADER.unpack_from(data)
            if fmt == 2025 and version == 1 and kind < len(SIZES) and len(data) == SIZES[kind]:
                if kind == 1:
                    self.sender = addr[0]
                if self.sender == addr[0]:
                    self.last_packet = now
        try:
            self.pending.put_nowait(Datagram(time.monotonic_ns() - self.origin_ns, data))
        except queue.Full:
            self.drops += 1

    def _packets(self, core: Core, guard: SleepGuard) -> Iterator[Datagram]:
        if not self.simulation:
            while not self.stopping.is_set() or not self.pending.empty():
                try:
                    yield self.pending.get(timeout=0.1)
                except queue.Empty:
                    core.flush_pending()
                    self._update_sleep_guard(core, guard)
            return

        # A recorded session may start with minutes of menu navigation.
        self.subscribed.wait()
        anchor = None
        with open_capture(self.simulation) as stream:
            for packet in read_capture(stream):
                if self.stopping.is_set():
                    break
                if anchor is None:
                    self.epoch_ns = time.time_ns() - packet.elapsed_ns
                    if self.received_sample:
                        anchor = time.monotonic_ns() - packet.elapsed_ns
                if anchor is not None:
                    delay = (anchor + packet.elapsed_ns - time.monotonic_ns()) / 1e9
                    if delay > 0 and self.stopping.wait(delay):
                        break
                yield packet

    def _update_sleep_guard(self, core: Core, guard: SleepGuard) -> None:
        if self.simulation:
            return
        last_ns = core.meta.get("last_ns")
        active = (
            bool(core.uid)
            and not core.error
            and not self.stopping.is_set()
            and isinstance(last_ns, int)
            and time.monotonic_ns() - self.origin_ns - last_ns < SLEEP_IDLE_SECONDS * 1_000_000_000
        )
        guard.set_active(active)

    def _send(self, **message: object) -> None:
        self.loop.call_soon_threadsafe(self.notify, message)

    def run(self) -> None:
        with Store(self.db) as store:
            self._consume(store)

    def _consume(self, store: Store) -> None:
        def sample(values: Fields, frame_ns: int, lap_time_ms: int) -> None:
            self.received_sample = True
            self._send(
                type="live",
                sample=values,
                session_id=core.sid,
                track_id=core.meta.get("track_id"),
                valid=(
                    core.active is not None
                    and core.active.live_valid
                    and int(values["lap"]) > 0
                    and float(values["distance_m"]) >= 0
                    and not values["pit"]
                    and not values["lap_invalid"]
                    and values.get("driver_status") not in (2, 3)
                ),
                lap_time_ms=lap_time_ms,
                received_ms=(self.epoch_ns + frame_ns) / 1e6,
            )

        def lap_closed(lap: Lap) -> None:
            valid, reasons = lap.live_valid and bool(lap.time_ms), sorted(lap.flags)
            if not core.error:
                try:
                    valid, reasons = store.lap_result(core.sid, lap.number)
                except (sqlite3.Error, OSError) as exc:
                    core.error = str(exc)
            self._send(
                type="lap_closed",
                session_id=core.sid,
                lap=lap.number,
                valid=valid,
                time_ms=lap.time_ms,
                reasons=reasons,
            )

        core = Core(
            store,
            source="simulation" if self.simulation else "udp",
            live=True,
            goal=self.goal,
            next_profile=lambda: self.next_profile(store),
            on_sample=sample,
            on_rewind=lambda sid: self._send(type="rewind", session_id=sid),
            on_lap_closed=lap_closed,
        )
        with SleepGuard() as guard:
            self._consume_packets(core, store, guard)
        self._send(type="status", status="ended")

    def _consume_packets(self, core: Core, store: Store, guard: SleepGuard) -> None:
        warned = False
        last_format = last_pause = -float("inf")
        try:
            for packet in self._packets(core, guard):
                self._update_sleep_guard(core, guard)
                data = packet.data
                if len(data) >= HEADER.size and int.from_bytes(data[:2], "little") != 2025:
                    if time.monotonic() - last_format >= 1:
                        last_format = time.monotonic()
                        self._send(type="status", status="format")
                    continue
                last_format = -float("inf")
                uid = core.uid
                try:
                    core.feed(packet)
                except (sqlite3.Error, OSError, ValueError) as exc:
                    # A duplicate UID must not overwrite an existing user session.
                    core.error = str(exc)
                if core.uid and core.uid != uid:
                    warned = False
                    if not core.error:
                        try:
                            store.finish(core.sid, core.meta)
                        except (sqlite3.Error, OSError) as exc:
                            core.error = str(exc)
                    self._send(type="status", status="live", session_id=core.sid)
                elif uid and not core.uid:
                    self._send(type="status", status="ended")
                if not core.paused or not core.uid:
                    last_pause = -float("inf")
                elif (
                    not core.error
                    and core.meta.get("last_ns") == packet.elapsed_ns
                    and time.monotonic() - last_pause >= 1
                ):
                    last_pause = time.monotonic()
                    self._send(type="status", status="paused", session_id=core.sid)
                if core.error and not warned:
                    self._send(type="status", status="error", error="storage")
                    warned = True
                self._update_sleep_guard(core, guard)
        finally:
            core.close()

    def stop(self) -> None:
        self.stopping.set()
        self.subscribed.set()
