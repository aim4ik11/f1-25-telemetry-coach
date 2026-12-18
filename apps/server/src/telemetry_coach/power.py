"""Prevent macOS idle system sleep during active telemetry capture."""

import os
import subprocess
import sys
from types import TracebackType


class SleepGuard:
    def __init__(self) -> None:
        self.process: subprocess.Popen[bytes] | None = None
        self.unavailable = False

    def __enter__(self) -> "SleepGuard":
        return self

    def set_active(self, active: bool) -> None:
        if not active:
            self.close()
            return
        if sys.platform != "darwin" or self.unavailable:
            return
        if self.process is not None:
            if self.process.poll() is None:
                return
            self.process = None
            self._warn()
            return
        try:
            self.process = subprocess.Popen(
                ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            self._warn()

    def _warn(self) -> None:
        self.unavailable = True
        print("Unable to prevent macOS idle sleep during capture.", file=sys.stderr)

    def close(self) -> None:
        process, self.process = self.process, None
        if process is None:
            return
        try:
            process.terminate()
            try:
                process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=0.5)
        except (OSError, subprocess.TimeoutExpired):
            if not self.unavailable:
                self._warn()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
