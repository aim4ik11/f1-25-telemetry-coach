"""A delayed comparison must not resurrect a rewound lap."""

import asyncio
import json
import threading
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import pytest
from test_corners import start_monza_session, store_corner_lap

from telemetry_coach.dashboard import Dashboard
from telemetry_coach.store import Store


@pytest.mark.parametrize("rewind", [True, False])
def test_background_report_and_stale_result(tmp_path: Path, rewind: bool) -> None:
    async def run() -> None:
        path = tmp_path / "sessions.sqlite"
        server = Dashboard(Namespace(web=tmp_path, db=path, simulate=None, udp_port=0, goal="push"))
        with Store(path) as db:
            sid = start_monza_session(db)
            store_corner_lap(db, sid, 1, 90, 40)
            store_corner_lap(db, sid, 2, 72, 50)
        close = {"type": "lap_closed", "session_id": sid, "lap": 2, "valid": True}
        server.update(dict(close, valid=False))
        assert server.report_task is None
        server.update(close)
        await asyncio.wait_for(server.report_task, timeout=5)
        assert server.last_report[:2] == (sid, 2)
        report = json.loads(server.last_report[2])
        assert report["reference"] == {"session_id": sid, "number": 1}
        assert len(report["corners"]) == 11
        assert report["corners"][0]["coaching"]["facts"]["elapsed_delta_s"] > 1
        with Store(path) as db:
            saved = json.loads(db.saved_report(sid, 2))
            assert saved["reference"] == report["reference"]
            assert "points" not in saved and saved["version"] == 1
            old = db.report_revision()
            store_corner_lap(db, sid, 1, 91, 40)
            assert db.saved_report(sid, 2) is None
            assert not db.save_report(sid, 2, old, "stale")
        started = asyncio.Event()
        loop = asyncio.get_running_loop()
        release = threading.Event()

        original = server._report

        def slow(*args: object) -> tuple[str, dict[str, object]]:
            if release.is_set():
                return original(sid, 2)
            loop.call_soon_threadsafe(started.set)
            assert release.wait(3)
            return "stale", {}

        with patch.object(server, "_report", slow):
            server.update(close)
            await asyncio.wait_for(started.wait(), timeout=3)
            server.update(
                {"type": "rewind", "session_id": sid} if rewind else dict(close, valid=False)
            )
            release.set()
            await server.report_task
        if rewind:
            assert json.loads(server.last_report[2])["reference"] is None
        else:
            assert server.last_report is None

    asyncio.run(run())


def test_burst_retries_interrupted_report(tmp_path: Path) -> None:
    async def run() -> None:
        server = Dashboard(
            Namespace(
                web=tmp_path, db=tmp_path / "test.sqlite", simulate=None, udp_port=0, goal="push"
            )
        )
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()
        published = []

        def compute(sid: int, lap: int):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(3)
            return "{}", {"reason": None, "corners": []}

        with (
            patch.object(server, "_report", compute),
            patch.object(server, "_notify_report", lambda sid, lap, *args: published.append(lap)),
        ):
            for lap in range(1, 12):
                server.update(dict(type="lap_closed", session_id=1, lap=lap, valid=True))
                if lap == 1:
                    await asyncio.wait_for(started.wait(), timeout=3)
            release.set()
            await server.report_task
        assert published == list(range(1, 12))

    asyncio.run(run())


@pytest.mark.parametrize("generation", [1, 2, 3])
def test_previous_coaching_generation_is_ignored(tmp_path: Path, generation: int) -> None:
    with Store(tmp_path / "cache.sqlite") as db:
        db.prepare_reports()
        db._db.execute("INSERT INTO corner_reports VALUES(1,2,?,'obsolete')", (generation,))
        assert db.saved_report(1, 2) is None
        assert db.save_report(1, 2, db.report_revision(), "current")
        assert db.saved_report(1, 2) == "current"
