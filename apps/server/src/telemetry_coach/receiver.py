"""Receive IPv4 UDP without waiting for capture storage or packet inspection."""

import math
import socket
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from queue import Empty, Full, Queue
from threading import Event
from typing import BinaryIO

from .capture import Datagram, write_capture

_QUEUE_CAPACITY = 1024
_POLL_SECONDS = 0.05


def record(
    sock: socket.socket,
    stream: BinaryIO | None,
    stop: Event,
    duration: float,
    observe: Callable[[Datagram], None],
    idle: Callable[[], None] | None = None,
) -> tuple[int, int]:
    """Record until stopped or duration expires (zero means unlimited).

    Return the count written and the number dropped by the application queue.
    The caller owns the bound socket and the buffered binary stream.
    """
    if not math.isfinite(duration) or duration < 0:
        raise ValueError("Duration must be finite and nonnegative")

    pending: Queue[Datagram] = Queue(maxsize=_QUEUE_CAPACITY)
    abort = Event()

    def receive() -> int:
        dropped = 0
        start_ns = time.monotonic_ns()
        while not stop.is_set() and not abort.is_set():
            if duration and (time.monotonic_ns() - start_ns) / 1e9 >= duration:
                break
            try:
                data = sock.recv(65_535)
            except TimeoutError:
                continue
            elapsed_ns = time.monotonic_ns() - start_ns
            if duration and elapsed_ns / 1e9 >= duration:
                break
            try:
                pending.put_nowait(Datagram(elapsed_ns, data))
            except Full:
                dropped += 1
        return dropped

    def packets() -> Iterator[Datagram]:
        # Only the receiver enqueues. Once it exits, drain all accepted packets.
        while not receiver.done() or not pending.empty():
            try:
                packet = pending.get(timeout=_POLL_SECONDS)
            except Empty:
                if idle is not None:
                    idle()
                continue
            yield packet
            observe(packet)

    previous_timeout = sock.gettimeout()
    sock.settimeout(_POLL_SECONDS)
    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="udp") as pool:
            receiver = pool.submit(receive)
            try:
                if stream is None:
                    written = sum(1 for _ in packets())
                else:
                    written = write_capture(stream, packets())
            finally:
                # A failed write must also terminate an unlimited receiver.
                abort.set()
            return written, receiver.result()
    finally:
        sock.settimeout(previous_timeout)
