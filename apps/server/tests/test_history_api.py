"""Authenticated history and profile tests with synthetic, isolated session data."""

import asyncio
import json
import socket
import sqlite3
from argparse import Namespace
from pathlib import Path
from unittest.mock import AsyncMock

from aiohttp.test_utils import make_mocked_request
from test_dashboard import dashboard, send_frame

from telemetry_coach.dashboard import Dashboard
from telemetry_coach.store import Profile, Store


def test_history_statistics_and_goal_preserve_recorded_attempts(tmp_path: Path) -> None:
    db_path = tmp_path / "sessions.sqlite"
    with Store(db_path) as db:
        sid = db.start("18446744073709551614", "driver", 20, {"track_id": 11, "goal": "push"})
        other = db.start("2", "other", 20, {})
        db.finish(other, {"reason": "session_end"})
        for lap, time_ms, reasons in (
            (1, 94_000, []),
            (2, 88_000, ["invalid"]),
            (3, 92_000, []),
            (4, None, ["incomplete"]),
        ):
            db.append(
                sid,
                lap,
                0,
                [
                    {
                        "lap": lap,
                        "session_time_s": lap * 100.0,
                        "distance_m": 5.0,
                        "overall_frame": lap * 100,
                        "speed_kmh": 210,
                    }
                ],
            )
            db.finish_lap(sid, lap, 0, lap * 100.0 + 1, time_ms, reasons, {})
        db.finish(sid, {"reason": "session_end"})
        raw = [list(db.raw_samples(sid, lap)) for lap in range(1, 5)]

    # A legacy timed lap lacks the cached attempt projection.
    with sqlite3.connect(db_path) as connection:
        connection.execute("UPDATE laps SET metadata='{}' WHERE session_id=? AND number=3", (sid,))

    async def check() -> None:
        async with dashboard(tmp_path) as (client, token):
            headers = {"Authorization": f"Bearer {token}"}
            path = f"/api/sessions/{sid}"
            async with client.get(path, headers=headers) as response:
                assert response.status == 200
                before = await response.json()
            assert before["uid"] == "18446744073709551614"
            assert before["stats"] == {
                "completed": 3,
                "valid": 2,
                "best_ms": 92_000,
                "mean_ms": 93_000,
            }
            assert before["laps"][1]["raw_reasons"] == ["invalid"]
            assert before["laps"][1]["valid"] is False
            async with client.get(f"/api/sessions/{other}", headers=headers) as response:
                assert response.status == 200
                unrelated = await response.json()
            assert unrelated["stats"] == {
                "completed": 0,
                "valid": 0,
                "best_ms": None,
                "mean_ms": None,
            }
            assert unrelated["metadata"]["goal"] == "unknown"

            for body in ({"goal": "qualifying", "lap": 1}, {"goal": "race_pace"}):
                async with client.patch(f"{path}/goal", headers=headers, json=body) as response:
                    assert response.status == 200
                    edited = await response.json()
            assert edited["metadata"]["goal"] == "race_pace"
            assert edited["metadata"]["goal_source"] == "user"
            assert edited["metadata"]["original_goal"] == "push"
            assert edited["laps"][0]["metadata"]["goal"] == "qualifying"
            assert edited["laps"][0]["metadata"]["original_goal"] == "push"
            assert [lap["metadata"]["goal"] for lap in edited["laps"][1:]] == ["race_pace"] * 3

            async with client.get(path, headers=headers) as response:
                assert response.status == 200
                assert await response.json() == edited

            for projection in (edited, before):
                for metadata in [projection["metadata"]] + [
                    context
                    for lap in projection["laps"]
                    for context in [lap["metadata"], *lap["segments"]]
                ]:
                    for key in ("goal", "goal_source", "original_goal", "original_goal_source"):
                        metadata.pop(key, None)
            assert edited == before

            async with client.get(f"/api/sessions/{other}", headers=headers) as response:
                assert await response.json() == unrelated
            async with client.get(f"{path}/laps/1", headers=headers) as response:
                assert response.status == 200
                assert await response.json() == raw[0]

    asyncio.run(check())
    with Store(db_path) as db:
        assert [list(db.raw_samples(sid, lap)) for lap in range(1, 5)] == raw


def test_history_and_profile_reject_unauthorized_or_invalid_requests(tmp_path: Path) -> None:
    with Store(tmp_path / "sessions.sqlite") as db:
        closed = db.start("1", "local", 20, {})
        db.finish(closed, {"reason": "session_end"})
        active = db.start("2", "local", 20, {"source": "udp"})
        baseline = db.summary(closed)

    async def check() -> None:
        async with dashboard(tmp_path) as (client, token):
            headers = {"Authorization": f"Bearer {token}"}
            valid_profile = {"profile": "pilot", "platform": "PS5", "device": "wheel", "model": ""}
            for method, path, body in (
                ("GET", "/api/profile", None),
                ("PUT", "/api/profile", valid_profile),
                ("GET", f"/api/sessions/{closed}", None),
                ("PATCH", f"/api/sessions/{closed}/goal", {"goal": "push"}),
            ):
                for unauthorized in ({}, {"Authorization": "Bearer invalid"}):
                    async with client.request(
                        method, path, headers=unauthorized, json=body
                    ) as response:
                        assert response.status in (401, 403)

            for body in (
                {"goal": "flying"},
                {"goal": "push", "lap": True},
                {"goal": "push", "lap": -1},
                {"goal": "push", "lap": 99},
                [],
            ):
                async with client.patch(
                    f"/api/sessions/{closed}/goal", headers=headers, json=body
                ) as response:
                    assert 400 <= response.status < 500

            for body in ({}, {**valid_profile, "profile": " "}, {**valid_profile, "model": 3}):
                async with client.put("/api/profile", headers=headers, json=body) as response:
                    assert 400 <= response.status < 500
            async with client.put(
                "/api/profile", headers={**headers, "Content-Type": "application/json"}, data="{"
            ) as response:
                assert 400 <= response.status < 500

            async with client.patch(
                f"/api/sessions/{active}/goal", headers=headers, json={"goal": "push"}
            ) as response:
                assert 400 <= response.status < 500
            async with client.get("/api/sessions/999", headers=headers) as response:
                assert response.status == 404
            async with client.get("/api/profile", headers=headers) as response:
                assert response.status == 200
                assert await response.json() == {
                    "profile": "local",
                    "platform": "unknown",
                    "device": "unknown",
                    "model": "",
                }

    asyncio.run(check())
    with Store(tmp_path / "sessions.sqlite") as db:
        assert db.summary(closed) == baseline
        assert db.summary(active)["metadata"]["goal"] == "unknown"


def test_profile_persists_and_only_applies_to_next_capture(tmp_path: Path) -> None:
    selected = {"profile": "pilot", "platform": "PS5", "device": "wheel", "model": "Test wheel"}

    async def check() -> None:
        async with (
            dashboard(tmp_path) as (client, token),
            client.ws_connect("/ws") as ws,
        ):
            headers = {"Authorization": f"Bearer {token}"}
            await ws.send_json({"type": "subscribe", "token": token})
            port = (await ws.receive_json(timeout=3))["udp_port"]
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:

                async def capture(uid: int, session_id: int) -> None:
                    for tick in range(5):
                        send_frame(sender, port, tick, uid)
                    async with asyncio.timeout(4):
                        while True:
                            message = await ws.receive_json()
                            if message["type"] == "live" and message["session_id"] == session_id:
                                return

                await capture(555, 1)
                async with client.put("/api/profile", headers=headers, json=selected) as response:
                    assert response.status == 200
                    assert await response.json() == selected
                await capture(556, 2)

        fixture_index = tmp_path / "web" / "index.html"
        fixture_index.unlink()
        fixture_index.parent.rmdir()
        async with dashboard(tmp_path) as (client, token):
            headers = {"Authorization": f"Bearer {token}"}
            async with client.get("/api/profile", headers=headers) as response:
                assert response.status == 200
                assert await response.json() == selected
            async with client.get("/api/sessions", headers=headers) as response:
                assert response.status == 200
                sessions = await response.json()
            assert len(sessions) == 2
            by_uid = {session["uid"]: session for session in sessions}
            first, second = by_uid["555"], by_uid["556"]
            assert first["profile"] == "local"
            assert second["profile"] == "pilot"
            for key in ("platform", "device", "model"):
                assert second["metadata"][key] == selected[key]
                assert first["metadata"].get(key) != selected[key]

    asyncio.run(check())


def test_profile_put_supersedes_launch_flags(tmp_path: Path) -> None:
    db_path = tmp_path / "sessions.sqlite"
    saved = Profile(profile="pilot", platform="PS5", device="gamepad", model="Controller")
    selected = Profile(profile="new", platform="PC", device="wheel", model="Test wheel")
    with Store(db_path) as db:
        db.save_profile(saved)

    async def check() -> None:
        server = Dashboard(
            Namespace(
                web=tmp_path,
                db=db_path,
                simulate=None,
                udp_port=0,
                goal="unknown",
                profile="launch",
                model="Launch model",
            )
        )
        headers = {"Authorization": f"Bearer {server.token}"}
        get = make_mocked_request("GET", "/api/profile", headers=headers)
        put = make_mocked_request("PUT", "/api/profile", headers=headers)
        expected = {**saved, "profile": "launch", "model": "Launch model"}

        assert json.loads((await server.profile(get)).body) == expected
        with Store(db_path) as db:
            assert db.profile() == saved
            assert server.ingest.next_profile(db) == expected

        put.json = AsyncMock(return_value=selected)
        assert json.loads((await server.profile(put)).body) == selected
        assert json.loads((await server.profile(get)).body) == selected
        with Store(db_path) as db:
            assert db.profile() == selected
            assert server.ingest.next_profile(db) == selected

    asyncio.run(check())
