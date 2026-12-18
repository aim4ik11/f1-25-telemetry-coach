"""Loopback HTTP/WebSocket server and lifetime management for the desktop shell."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import signal
import socket
import sqlite3
import sys
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import web

from .annotations import AnnotationUnavailable
from .annotations import annotations as annotation_dataset
from .attempts import GOALS
from .comparison import compare
from .driving import analyze
from .live import IDLE_SECONDS, Ingest, Message
from .recurrences import report as recurrence_report
from .store import DEFAULT_PROFILE, Profile, SessionNotFoundError, SessionOpenError, Store
from .transfer import MAX_BYTES, export_record, import_record

_HOST = "127.0.0.1"
_PUBLIC = {".js", ".css", ".svg", ".png", ".ico", ".webp", ".jpg", ".woff", ".woff2", ".ttf"}
_DEVICES = ("wheel", "gamepad", "keyboard", "other", "unknown")


def _local_ip() -> str:
    # Let the OS choose a source interface without transmitting any packets.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            return str(probe.getsockname()[0])
        except OSError:
            return _HOST


def _matches(value: object, expected: str) -> bool:
    return isinstance(value, str) and value.isascii() and secrets.compare_digest(value, expected)


@web.middleware
async def _guard(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    if request.transport is None:
        raise web.HTTPForbidden()
    _, port = request.transport.get_extra_info("sockname")
    host = f"{_HOST}:{port}"
    if request.headers.getall("Host", []) != [host]:
        raise web.HTTPForbidden()
    if request.headers.getall("Origin", []) not in ([], [f"http://{host}"]):
        raise web.HTTPForbidden()
    return await handler(request)


class Dashboard:
    def __init__(self, args: argparse.Namespace) -> None:
        self.web_root = args.web.resolve()
        self.token = secrets.token_urlsafe(32)
        self.clients: dict[web.WebSocketResponse, deque[Message]] = {}
        self.current: Message | None = None
        self.last_data = 0.0
        self.generation = secrets.token_hex(8)
        self.status: Message = {"status": "waiting"}
        self.udp_port = args.udp_port
        self.ip = _local_ip()
        self.profile_flags = {
            key: value for key in DEFAULT_PROFILE if (value := getattr(args, key, None)) is not None
        }
        self.profile_lock = threading.Lock()
        self.import_lock = asyncio.Lock()
        self.report_epoch = 0
        self.last_report: tuple[int, int, str] | None = None
        self.pending_reports: dict[tuple[int, int], None] = {}
        self.report_task: asyncio.Task[None] | None = None
        self.ingest = Ingest(
            self.update,
            args.db,
            args.simulate,
            self._next_profile,
            goal=args.goal,
        )

    def app(self) -> web.Application:
        app = web.Application(middlewares=[_guard])
        app.router.add_get("/health", self.health)
        app.router.add_get("/api/profile", self.profile)
        app.router.add_put("/api/profile", self.profile)
        app.router.add_get("/api/sessions", self.history)
        app.router.add_get(r"/api/sessions/{sid:[0-9]+}", self.history)
        app.router.add_patch(r"/api/sessions/{sid:[0-9]+}/goal", self.history)
        app.router.add_get(r"/api/sessions/{sid:[0-9]+}/laps/{lap:[0-9]+}", self.history)
        app.router.add_post("/api/import", self.exchange)
        item = r"/api/sessions/{sid:[0-9]+}"
        lap = item + r"/laps/{lap:[0-9]+}"
        app.router.add_get(item + "/export", self.exchange)
        app.router.add_get(item + "/recurrences", self.recurrences)
        app.router.add_get(lap + "/export", self.exchange)
        app.router.add_get(lap + "/compare", self.exchange)
        app.router.add_get(lap + "/report", self.exchange)
        app.router.add_get(lap + "/annotations", self.annotations)
        app.router.add_put(lap + "/annotations", self.annotations)
        app.router.add_get(lap + "/driving", self.driving)
        app.router.add_get("/ws", self.websocket)
        app.router.add_get("/{path:.*}", self.static)
        return app

    async def health(self, request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    async def static(self, request: web.Request) -> web.StreamResponse:
        tail = request.match_info["path"] or "index.html"
        file = (self.web_root / tail).resolve()
        if (
            not file.is_relative_to(self.web_root)
            or not file.is_file()
            or (tail != "index.html" and file.suffix.lower() not in _PUBLIC)
        ):
            raise web.HTTPNotFound()
        return web.FileResponse(
            file,
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": (
                    "default-src 'self'; connect-src 'self' ws://127.0.0.1:*; "
                    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"
                ),
            },
        )

    def _authorize(self, request: web.Request) -> None:
        if not _matches(request.headers.get("Authorization"), f"Bearer {self.token}"):
            raise web.HTTPUnauthorized()

    @staticmethod
    async def _body(request: web.Request) -> dict[str, object]:
        try:
            data = await request.json()
        except ValueError as exc:
            raise web.HTTPBadRequest(text="Invalid JSON") from exc
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text="Expected a JSON object")
        return data

    def _next_profile(self, store: Store) -> Profile:
        with self.profile_lock:
            saved = store.profile()
            return {
                "profile": self.profile_flags.get("profile", saved["profile"]),
                "platform": self.profile_flags.get("platform", saved["platform"]),
                "device": self.profile_flags.get("device", saved["device"]),
                "model": self.profile_flags.get("model", saved["model"]),
            }

    def _profile(self, profile: Profile | None) -> str:
        with Store(self.ingest.db) as store:
            if profile is None:
                return json.dumps(self._next_profile(store))
            with self.profile_lock:
                saved = store.save_profile(profile)
                self.profile_flags.clear()
            return json.dumps(saved)

    async def profile(self, request: web.Request) -> web.Response:
        self._authorize(request)
        profile = None
        if request.method == "PUT":
            data = await self._body(request)
            name, platform, device, model = (
                data.get("profile"),
                data.get("platform"),
                data.get("device"),
                data.get("model"),
            )
            if not (
                data.keys() == DEFAULT_PROFILE.keys()
                and isinstance(name, str)
                and name.strip()
                and isinstance(platform, str)
                and platform.strip()
                and isinstance(device, str)
                and device in _DEVICES
                and isinstance(model, str)
            ):
                raise web.HTTPBadRequest(text="Invalid profile")
            try:
                for value in (name, platform, model):
                    value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise web.HTTPBadRequest(text="Invalid profile") from exc
            profile = Profile(profile=name, platform=platform, device=device, model=model)
        try:
            result = await asyncio.to_thread(self._profile, profile)
        except (sqlite3.Error, OSError, ValueError) as exc:
            raise web.HTTPServiceUnavailable(text="Profile unavailable") from exc
        return _json_response(result)

    def _query(self, sid: int | None, lap: int | None, goal: str | None = None) -> str:
        # Own SQLite connection and JSON serialization off the UDP event loop.
        with Store(self.ingest.db) as store:
            if sid is None:
                rows = [store.summary(i) for i in reversed(store.sessions())]
                return json.dumps(rows, allow_nan=False)
            if goal is not None:
                return json.dumps(store.set_goal(sid, goal, lap), allow_nan=False)
            if lap is None:
                return json.dumps(store.summary(sid), allow_nan=False)
            values = list(store.samples(sid, lap))
            if not values:
                raise LookupError
            return json.dumps(values, allow_nan=False)

    async def history(self, request: web.Request) -> web.Response:
        self._authorize(request)
        sid, lap = None, None
        if "sid" in request.match_info:
            lap_text = request.match_info.get("lap")
            if len(request.match_info["sid"]) > 19 or (lap_text is not None and len(lap_text) > 3):
                raise web.HTTPNotFound()
            sid = int(request.match_info["sid"])
            lap = int(lap_text) if lap_text is not None else None
            if sid > 2**63 - 1:
                raise web.HTTPNotFound()
        goal = None
        if request.method == "PATCH":
            data = await self._body(request)
            requested_goal = data.get("goal")
            if (
                not isinstance(requested_goal, str)
                or requested_goal not in GOALS
                or data.keys() - {"goal", "lap"}
            ):
                raise web.HTTPBadRequest(text="Invalid goal")
            goal = requested_goal
            if "lap" in data:
                requested_lap = data["lap"]
                if type(requested_lap) is not int or not 0 <= requested_lap <= 999:
                    raise web.HTTPBadRequest(text="Invalid lap")
                lap = requested_lap
        try:
            result = await asyncio.to_thread(self._query, sid, lap, goal)
            if goal is not None:
                self.invalidate_reports()
        except (LookupError, SessionNotFoundError) as exc:
            raise web.HTTPNotFound() from exc
        except PermissionError as exc:
            raise web.HTTPForbidden(text="Imported records are read-only") from exc
        except SessionOpenError as exc:
            raise web.HTTPConflict(text="Session is still open") from exc
        except (sqlite3.Error, OSError, ValueError) as exc:
            raise web.HTTPServiceUnavailable(text="History unavailable") from exc
        return _json_response(result)

    def _recurrences(self, sid: int) -> str:
        with Store(self.ingest.db) as store, store.atomic():
            return json.dumps(recurrence_report(store, sid), allow_nan=False, separators=(",", ":"))

    async def recurrences(self, request: web.Request) -> web.Response:
        self._authorize(request)
        try:
            sid = int(request.match_info["sid"])
            if not 0 < sid < 2**63:
                raise ValueError
            result = await asyncio.to_thread(self._recurrences, sid)
        except (SessionNotFoundError, LookupError) as exc:
            raise web.HTTPNotFound() from exc
        except ValueError as exc:
            raise web.HTTPBadRequest() from exc
        except (sqlite3.Error, OSError) as exc:
            raise web.HTTPServiceUnavailable() from exc
        return _json_response(result)

    def _driving(self, sid: int, number: int) -> str:
        with Store(self.ingest.db) as store, store.atomic():
            playable, reasons = store.lap_result(sid, number)
            if not playable and set(reasons) != {"invalid"}:
                raise LookupError
            rows = list(store.samples(sid, number, include_revision=True))
        if not rows:
            raise LookupError
        return json.dumps(analyze(rows), allow_nan=False, separators=(",", ":"))

    async def driving(self, request: web.Request) -> web.Response:
        self._authorize(request)
        try:
            sid, number = int(request.match_info["sid"]), int(request.match_info["lap"])
            if not (0 < sid < 2**63 and 0 <= number <= 999):
                raise ValueError
            result = await asyncio.to_thread(self._driving, sid, number)
        except (SessionNotFoundError, LookupError) as exc:
            raise web.HTTPNotFound() from exc
        except ValueError as exc:
            raise web.HTTPBadRequest() from exc
        except (sqlite3.Error, OSError) as exc:
            raise web.HTTPServiceUnavailable() from exc
        return _json_response(result)

    def _exchange(
        self,
        data: bytes | None,
        sid: int,
        lap: int | None,
    ) -> web.Response:
        with Store(self.ingest.db) as store:
            if data is not None:
                return _json_response(json.dumps({"session_id": import_record(store, data)}))
            filename = f"session-{sid}" + ("" if lap is None else f"-lap-{lap}")
            return web.Response(
                body=export_record(store, sid, lap),
                content_type="application/octet-stream",
                headers={
                    "Content-Disposition": f'attachment; filename="{filename}.apex"',
                    "Cache-Control": "no-store",
                },
            )

    async def annotations(self, request: web.Request) -> web.Response:
        self._authorize(request)
        try:
            sid, lap = int(request.match_info["sid"]), int(request.match_info["lap"])
            if sid >= 2**63 or lap > 999:
                raise ValueError("Invalid request.")
            ref_sid = ref_lap = None
            if request.query:
                if len(request.query) != 2 or set(request.query) != {"session", "lap"}:
                    raise ValueError("Invalid reference identifiers.")
                session_text, lap_text = request.query["session"], request.query["lap"]
                if not all(
                    value.isascii() and value.isdecimal() for value in (session_text, lap_text)
                ):
                    raise ValueError("Invalid reference identifiers.")
                ref_sid, ref_lap = int(session_text), int(lap_text)
                if not (0 < ref_sid < 2**63 and 0 < ref_lap <= 999):
                    raise ValueError("Invalid reference identifiers.")
            update = await request.json() if request.method == "PUT" else None
            if request.method == "PUT" and not isinstance(update, dict):
                raise ValueError("Invalid annotation.")
            result = await asyncio.to_thread(
                annotation_dataset,
                self.ingest.db,
                sid,
                lap,
                update,
                ref_sid=ref_sid,
                ref_lap=ref_lap,
            )
        except (SessionNotFoundError, KeyError) as exc:
            raise web.HTTPNotFound() from exc
        except AnnotationUnavailable as exc:
            raise web.HTTPConflict(text=str(exc)) from exc
        except (ValueError, OverflowError) as exc:
            raise web.HTTPBadRequest(text=str(exc)) from exc
        except (sqlite3.Error, OSError) as exc:
            raise web.HTTPServiceUnavailable() from exc
        return _json_response(json.dumps(result, allow_nan=False))

    async def exchange(self, request: web.Request) -> web.Response:
        self._authorize(request)
        params = request.match_info
        comparison = request.path.endswith("/compare")
        try:
            sid = int(params.get("sid", "0"))
            lap = int(params["lap"]) if "lap" in params else None
            if sid >= 2**63 or (lap is not None and lap > 999):
                raise ValueError
            ref = None
            if request.query:
                if (
                    not comparison
                    or len(request.query) != 2
                    or set(request.query) != {"session", "lap"}
                ):
                    raise ValueError
                ref = (int(request.query["session"]), int(request.query["lap"]))
                if not (0 < ref[0] < 2**63 and 0 <= ref[1] <= 999):
                    raise ValueError
            if request.method == "POST":
                if request.headers.get("Content-Encoding", "identity") != "identity":
                    raise web.HTTPUnsupportedMediaType()
                async with self.import_lock:
                    data = await request.clone(client_max_size=MAX_BYTES + 1).read()
                    return await asyncio.to_thread(self._exchange, data, sid, lap)
            if request.path.endswith("/report") and lap is not None:
                return _json_response(await asyncio.to_thread(self._saved, sid, lap))
            if comparison and lap is not None:
                cached = self.last_report
                if ref is None and cached and cached[:2] == (sid, lap):
                    return _json_response(cached[2])
                epoch = self.report_epoch
                payload, _ = await asyncio.to_thread(self._report, sid, lap, ref)
                if self.report_epoch != epoch:
                    raise web.HTTPConflict(text="Session changed. Retry comparison.")
                return _json_response(payload)
            return await asyncio.to_thread(self._exchange, None, sid, lap)
        except (SessionNotFoundError, KeyError) as exc:
            raise web.HTTPNotFound() from exc
        except FileExistsError as exc:
            raise web.HTTPConflict(text="Already imported") from exc
        except (ValueError, OverflowError) as exc:
            raise web.HTTPBadRequest(text="Invalid request or unsupported recording") from exc

    def _saved(self, sid: int, lap: int) -> str:
        with Store(self.ingest.db) as store:
            store.prepare_reports()
            saved = store.saved_report(sid, lap)
        if saved is not None:
            return saved
        return json.dumps(self._report(sid, lap)[1], allow_nan=False)

    def _report(
        self, sid: int, lap: int, reference: tuple[int, int] | None = None
    ) -> tuple[str, Message]:
        with Store(self.ingest.db) as store:
            store.prepare_reports()
            with store.atomic():
                revision = store.report_revision()
                result = compare(store, sid, lap, *(reference or (None, None)))
                valid, _ = store.lap_result(sid, lap)
            reason = None
            if not valid:
                reason = "invalid_lap"
            elif not result["reference"]:
                reason = "reference_missing"
            elif not result["points"]:
                reason = "insufficient_data"
            elif not result["corners"]:
                reason = "track_not_in_catalog"
            compact: Message = {k: v for k, v in result.items() if k != "points"}
            compact.update(type="report", session_id=sid, lap=lap, version=1, reason=reason)
            if reference is None and not store.save_report(
                sid, lap, revision, json.dumps(compact, allow_nan=False)
            ):
                raise web.HTTPConflict(text="Session changed. Retry comparison.")
        return json.dumps(result, allow_nan=False, separators=(",", ":")), compact

    def invalidate_reports(self) -> None:
        self.report_epoch += 1
        self.last_report = None
        # Re-read pending targets on a fresh snapshot after a goal change or rewind.

    def _notify_report(self, sid: int, lap: int, reason: object, corners: object) -> None:
        self.update(dict(type="report", session_id=sid, lap=lap, reason=reason, corners=corners))

    async def _prepare_reports(self) -> None:
        while self.pending_reports:
            key = next(iter(self.pending_reports))
            epoch = self.report_epoch
            try:
                payload, compact = await asyncio.to_thread(self._report, *key)
            except (LookupError, SessionNotFoundError):
                if epoch == self.report_epoch:
                    del self.pending_reports[key]
                    self._notify_report(*key, "invalid_lap", [])
                continue
            except (ValueError, sqlite3.Error, OSError, web.HTTPConflict):
                if epoch == self.report_epoch:
                    del self.pending_reports[key]
                    self._notify_report(*key, "coach_error", [])
                continue
            # A different lap may have closed while computing. Retry any still valid
            # queued target on the next snapshot, including the one in progress.
            if epoch == self.report_epoch:
                del self.pending_reports[key]
                self.last_report = (*key, payload)
                self._notify_report(*key, compact["reason"], compact["corners"])

    def update(self, message: Message) -> None:
        kind = message["type"]
        if kind == "live":
            self.current = message
            self.last_data = time.monotonic()
            if "error" not in self.status:
                self.update(
                    {"type": "status", "status": "live", "session_id": message["session_id"]}
                )
            return
        if kind == "lap_closed":
            self.report_epoch += 1
            self.last_report = None
            sid, lap = message["session_id"], message["lap"]
            for outbox in self.clients.values():
                outbox.append(message)
            if isinstance(sid, int) and isinstance(lap, int):
                key = (sid, lap)
                if not message.get("valid"):
                    self.pending_reports.pop(key, None)
                    self._notify_report(*key, "invalid_lap", [])
                elif key not in self.pending_reports and len(self.pending_reports) >= 128:
                    self._notify_report(*key, "coach_error", [])
                else:
                    self.pending_reports[key] = None
                    if self.report_task is None or self.report_task.done():
                        self.report_task = asyncio.create_task(self._prepare_reports())
            return
        if kind == "rewind":
            self.invalidate_reports()
            self.current = None
            self.generation = secrets.token_hex(8)
            message = {**message, "generation": self.generation}
        if kind == "status":
            self.last_data = time.monotonic()
            state = {k: v for k, v in message.items() if k != "type"}
            if state == self.status:
                return
            self.status = state
            if self.current and (
                state["status"] in ("format", "ended", "error")
                or (
                    state["status"] in ("paused", "live")
                    and state["session_id"] != self.current["session_id"]
                )
            ):
                self.current = None
            self.last_data = time.monotonic()
        for outbox in self.clients.values():
            outbox.append(message)

    def expire(self) -> None:
        if (
            self.status["status"] in ("format", "live", "paused")
            and time.monotonic() - self.last_data >= IDLE_SECONDS
        ):
            waiting: Message = {"type": "status", "status": "waiting"}
            if "session_id" in self.status:
                waiting["session_id"] = self.status["session_id"]
            self.update(waiting)

    async def _publish(self, ws: web.WebSocketResponse, outbox: deque[Message]) -> None:
        previous = None
        while not ws.closed:
            while outbox:
                await ws.send_json(outbox.popleft())
            if self.current and self.current is not previous:
                previous = self.current
                if self.status["status"] in ("paused", "waiting"):
                    await ws.send_json({**previous, "frozen": True})
                elif self.status["status"] == "live":
                    await ws.send_json(previous)
            await asyncio.sleep(0.1)

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(max_msg_size=4096, heartbeat=20, timeout=1)
        await ws.prepare(request)
        try:
            data = await ws.receive_json(timeout=4)
        except (TypeError, ValueError, TimeoutError):
            data = None
        if not (
            isinstance(data, dict)
            and data.get("type") == "subscribe"
            and _matches(data.get("token"), self.token)
        ):
            await ws.close(code=1008)
            return ws
        self.expire()
        await ws.send_json(
            {
                "type": "hello",
                "generation": self.generation,
                "version": 1,
                "udp_port": self.udp_port,
                "ip": self.ip,
                **self.status,
            }
        )
        outbox: deque[Message] = deque(maxlen=32)
        self.clients[ws] = outbox
        self.ingest.subscribed.set()
        writer = asyncio.create_task(self._publish(ws, outbox))
        try:
            async for _ in ws:
                await ws.close(code=1008)
        finally:
            self.clients.pop(ws, None)
            writer.cancel()
            with suppress(asyncio.CancelledError, ConnectionError):
                await writer
        return ws


def _json_response(result: str) -> web.Response:
    return web.Response(
        text=result, content_type="application/json", headers={"Cache-Control": "no-store"}
    )


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        # os.kill(pid, 0) terminates Windows processes. Query the process handle instead.
        import ctypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x100000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            return bool(kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 258)
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


async def serve(args: argparse.Namespace) -> None:
    if not (args.web / "index.html").is_file():
        raise ValueError("Missing web build (index.html)")
    if args.simulate and not args.simulate.is_file():
        raise ValueError("Missing simulation capture")
    dashboard = Dashboard(args)
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    if args.stop_on_eof:

        def watch_pipe() -> None:
            os.read(sys.stdin.fileno(), 1)
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(stop.set)

        threading.Thread(target=watch_pipe, daemon=True).start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))
    runner = web.AppRunner(dashboard.app(), access_log=None, shutdown_timeout=2)
    transport = None
    worker = None
    try:
        if not args.simulate:
            transport, _ = await loop.create_datagram_endpoint(
                lambda: dashboard.ingest,
                local_addr=("0.0.0.0", args.udp_port),
                family=socket.AF_INET,
            )
            dashboard.udp_port = transport.get_extra_info("sockname")[1]
        with Store(args.db):
            pass
        await runner.setup()
        site = web.TCPSite(runner, _HOST, args.port)
        await site.start()
        worker = asyncio.create_task(asyncio.to_thread(dashboard.ingest.run))
        url = f"http://{_HOST}:{runner.addresses[0][1]}/#token={dashboard.token}"
        print(json.dumps({"url": url, "pid": os.getpid()}), flush=True)
        while not stop.is_set() and (not args.parent_pid or _alive(args.parent_pid)):
            if worker.done():
                worker.result()
            dashboard.expire()
            await asyncio.sleep(0.1)
    finally:
        if transport:
            transport.close()
        dashboard.ingest.stop()
        await asyncio.gather(*(ws.close(code=1001) for ws in list(dashboard.clients)))
        await runner.cleanup()
        if worker:
            await worker
        if dashboard.report_task:
            await dashboard.report_task


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--web", type=Path, required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--udp-port", type=int, default=20777)
    parser.add_argument("--stop-on-eof", action="store_true")
    parser.add_argument("--parent-pid", type=int)
    parser.add_argument("--simulate", type=Path)
    parser.add_argument("--device", choices=_DEVICES)
    parser.add_argument("--goal", choices=GOALS, default="unknown")
    parser.add_argument("--profile")
    parser.add_argument("--platform")
    parser.add_argument("--model")
    args = parser.parse_args()
    if not all(0 <= n <= 65535 for n in (args.port, args.udp_port)):
        parser.error("Ports must be in 0..65535")
    if args.parent_pid is not None and not 0 < args.parent_pid < 2**31:
        parser.error("Invalid parent PID")
    if args.profile is not None and not args.profile.strip():
        parser.error("Empty profile")
    try:
        if args.simulate:
            with TemporaryDirectory() as root:
                args.db = Path(root) / "simulation.sqlite"
                asyncio.run(serve(args))
        else:
            asyncio.run(serve(args))
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"Dashboard unavailable: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
