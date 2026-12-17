"""Standalone analysis has no reference dependency and never edits history."""

import asyncio
from pathlib import Path

from test_dashboard import dashboard
from test_transfer import record

from telemetry_coach.store import Store


def test_standalone_analysis(tmp_path: Path) -> None:
    with Store(tmp_path / "sessions.sqlite") as db:
        sid = record(db)
        db.finish(sid, {"reason": "session_end"})
        before = db.summary(sid)

    async def run() -> None:
        async with dashboard(tmp_path) as (client, token):
            base = f"/api/sessions/{sid}/laps"
            headers = {"Authorization": f"Bearer {token}"}
            path = base + "/2/driving"
            assert (await client.get(path)).status == 401
            for number in [1, 3]:
                response = await client.get(f"{base}/{number}/driving", headers=headers)
                assert response.status == 404
            async with client.get(path, headers=headers) as response:
                assert response.status == 200
                data = await response.json()
                assert data["events"] == []
                assert data["missing"]
                assert response.headers["Cache-Control"] == "no-store"

    asyncio.run(run())
    with Store(tmp_path / "sessions.sqlite") as db:
        assert db.summary(sid) == before
