"""Loopback integration tests for desktop readiness, access, live data and shutdown."""

import asyncio
import json
import socket
import struct
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import aiohttp

from telemetry_coach.store import Store

SERVER_SRC = Path(__file__).resolve().parents[1] / "src"


@asynccontextmanager
async def dashboard(tmp_path: Path) -> AsyncIterator[tuple[aiohttp.ClientSession, str]]:
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html>Dashboard fixture</html>", encoding="utf-8")
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "telemetry_coach.dashboard",
        "--db",
        str(tmp_path / "sessions.sqlite"),
        "--web",
        str(web),
        "--port",
        "0",
        "--udp-port",
        "0",
        "--stop-on-eof",
        stdin=asyncio.subprocess.PIPE,
        cwd=SERVER_SRC,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        assert proc.stdout is not None
        ready = json.loads(await asyncio.wait_for(proc.stdout.readline(), 10))
        assert ready["pid"] == proc.pid
        url = urlsplit(ready["url"])
        assert url.scheme == "http" and url.hostname == "127.0.0.1" and url.port
        assert url.path == "/" and not url.query
        (token,) = parse_qs(url.fragment)["token"]
        assert token
        async with aiohttp.ClientSession(
            base_url=f"http://{url.netloc}", timeout=aiohttp.ClientTimeout(total=5)
        ) as client:
            yield client, token
    finally:
        if proc.returncode is None:
            assert proc.stdin is not None
            proc.stdin.close()
            try:
                assert await asyncio.wait_for(proc.wait(), 8) == 0
            except TimeoutError:
                proc.kill()
                await proc.wait()
                raise


def test_desktop_auth_and_history(tmp_path: Path) -> None:
    with Store(tmp_path / "sessions.sqlite") as db:
        sid = db.start("18446744073709551614", "driver", 20, {"track_id": 11})
        db.append(
            sid, 1, 0, [{"lap": 1, "session_time_s": 1.0, "distance_m": 5.0, "overall_frame": 77}]
        )
        db.finish_lap(sid, 1, 0, 95.0, 94_000, [], {})
        db.finish(sid, {"reason": "session_end"})
        summary = db.summary(sid)
        samples = list(db.samples(sid, 1))

    async def check() -> None:
        async with dashboard(tmp_path) as (client, token):
            async with client.get("/health") as response:
                assert response.status == 200 and token not in await response.text()
            async with client.get("/") as response:
                assert response.status == 200 and "Dashboard fixture" in await response.text()
            for path, expected in (
                ("/api/sessions", [summary]),
                (f"/api/sessions/{sid}/laps/1", samples),
            ):
                for headers in ({}, {"Authorization": "Bearer bad-token"}):
                    async with client.get(path, headers=headers) as response:
                        assert response.status in (401, 403)
                async with client.get(
                    path, headers={"Authorization": f"Bearer {token}"}
                ) as response:
                    assert response.status == 200
                    assert await response.json() == expected
            for key, value in (("Host", "other.invalid"), ("Origin", "http://other.invalid")):
                headers = {"Authorization": f"Bearer {token}", key: value}
                async with client.get("/api/sessions", headers=headers) as response:
                    assert 400 <= response.status < 500
            async with client.ws_connect("/ws") as ws:
                await ws.send_json({"type": "subscribe", "token": "bad-token"})
                message = await ws.receive(timeout=3)
                assert message.type == aiohttp.WSMsgType.CLOSE and message.data == 1008

    asyncio.run(check())


def send_frame(sender: socket.socket, port: int, tick: int, uid: int = 555) -> None:
    for kind, size in ((1, 753), (2, 1285), (6, 1352)):
        if kind == 1 and tick:
            continue
        data = bytearray(size)
        struct.pack_into(
            "<H5BQfIIBB", data, 0, 2025, 25, 1, 0, 1, kind, uid, tick / 20, tick, tick, 0, 255
        )
        if kind == 1:
            struct.pack_into("<HBb", data, 33, 5793, 1, 11)
        elif kind == 2:
            struct.pack_into("<I", data, 33, tick * 50)
            struct.pack_into("<f", data, 49, tick * 3.0)
            data[62] = 1
            data[-2:] = b"\xff\xff"
        else:
            struct.pack_into("<HfffBbH", data, 29, 216, 0.75, -0.5, 0.0, 0, 5, 9000)
        sender.sendto(data, ("127.0.0.1", port))


def test_websocket_live_rate_and_final_flush(tmp_path: Path) -> None:
    async def check() -> None:
        async with dashboard(tmp_path) as (client, token), client.ws_connect("/ws") as ws:
            await ws.send_json({"type": "subscribe", "token": token})
            hello = await ws.receive_json(timeout=3)
            assert hello["type"] == "hello" and hello["status"] == "waiting"
            port = hello["udp_port"]
            assert 0 < port <= 65535
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                sender.sendto(struct.pack("<H", 2024).ljust(753, b"\0"), ("127.0.0.1", port))
                async with asyncio.timeout(3):
                    while True:
                        warning = await ws.receive_json()
                        if warning.get("status") == "format":
                            break
                loop = asyncio.get_running_loop()
                start = loop.time()
                for tick in range(16):
                    send_frame(sender, port, tick)
                    await asyncio.sleep(0.025)
                frames = []
                async with asyncio.timeout(4):
                    while not frames or frames[-1] < 14:
                        message = await ws.receive_json()
                        if message["type"] == "live":
                            sample = message["sample"]
                            assert sample["speed_kmh"] == 216 and sample["gear"] == 5
                            frames.append(sample["overall_frame"])
                # Count over the whole interval so event-loop jitter cannot compress intervals.
                assert 1 <= len(frames) <= 1 + (loop.time() - start) * 10

    asyncio.run(check())
    with Store(tmp_path / "sessions.sqlite") as db:
        (sid,) = db.sessions()
        assert db.summary(sid)["uid"] == "555"
        assert [s["overall_frame"] for s in db.samples(sid, 1)] == list(range(16))


def test_duplicate_then_new_session_and_rewind(tmp_path: Path) -> None:
    with Store(tmp_path / "sessions.sqlite") as db:
        db.start("555", "local", 20, {})

    async def check() -> None:
        async with dashboard(tmp_path) as (client, token), client.ws_connect("/ws") as ws:
            await ws.send_json({"type": "subscribe", "token": token})
            port = (await ws.receive_json())["udp_port"]
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                send_frame(sender, port, 0)
                assert (await ws.receive_json(timeout=3))["status"] == "error"
                for tick in range(8):
                    send_frame(sender, port, tick, 556)
                async with asyncio.timeout(4):
                    while (await ws.receive_json())["type"] != "live":
                        pass
                    event = struct.pack(
                        "<H5BQfIIBB4sIf",
                        2025,
                        25,
                        1,
                        0,
                        1,
                        3,
                        556,
                        0.1,
                        8,
                        8,
                        0,
                        255,
                        b"FLBK",
                        2,
                        0.1,
                    )
                    sender.sendto(event.ljust(45, b"\0"), ("127.0.0.1", port))
                    while (await ws.receive_json())["type"] != "rewind":
                        pass

    asyncio.run(check())
    with Store(tmp_path / "sessions.sqlite") as db:
        assert [db.summary(s)["uid"] for s in db.sessions()] == ["555", "556"]


def test_pause_silence_resume_and_end(tmp_path: Path) -> None:
    async def check() -> None:
        async with dashboard(tmp_path) as (client, token), client.ws_connect("/ws") as ws:
            await ws.send_json({"type": "subscribe", "token": token})
            port = (await ws.receive_json())["udp_port"]
            address = ("127.0.0.1", port)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
                for tick in range(5):
                    send_frame(sender, port, tick)
                async with asyncio.timeout(12):
                    while (await ws.receive_json())["type"] != "live":
                        pass
                    packet = bytearray(753)
                    struct.pack_into(
                        "<H5BQfIIBB", packet, 0, 2025, 25, 1, 0, 1, 1, 555, 0.2, 5, 5, 0, 255
                    )
                    packet[43] = 1
                    sender.sendto(packet, address)
                    while (await ws.receive_json()).get("status") != "paused":
                        pass
                    await asyncio.sleep(2)
                    sender.sendto(b"bad", address)
                    waiting = await ws.receive_json(timeout=5)
                    if waiting["type"] == "live":
                        assert waiting["frozen"] is True
                        waiting = await ws.receive_json(timeout=4.5)
                    assert waiting["status"] == "waiting" and waiting["session_id"] == 1
                    async with client.ws_connect("/ws") as second:
                        await second.send_json({"type": "subscribe", "token": token})
                        assert (await second.receive_json())["status"] == "waiting"
                        assert (await second.receive_json())["sample"]["overall_frame"] == 4
                    packet[43] = 0
                    sender.sendto(packet, address)
                    for tick in range(6, 10):
                        send_frame(sender, port, tick)
                    assert (await ws.receive_json())["status"] == "live"
                    assert (await ws.receive_json())["sample"]["overall_frame"] >= 6
                    packet[6] = 3
                    packet[29:33] = b"SEND"
                    sender.sendto(packet[:45], address)
                    while (await ws.receive_json()).get("status") != "ended":
                        pass

    asyncio.run(check())
