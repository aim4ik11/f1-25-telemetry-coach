"""Authenticated exchange via a real loopback server and a synthetic database."""

import asyncio
from pathlib import Path

from test_dashboard import dashboard
from test_transfer import record

from telemetry_coach.store import Store


def test_exchange_routes(tmp_path: Path) -> None:
    with Store(tmp_path / "sessions.sqlite") as db:
        sid = record(db)
        db.finish(sid, {"reason": "session_end"})

    async def run() -> None:
        async with dashboard(tmp_path) as (client, token):
            lap = f"/api/sessions/{sid}/laps/2"
            headers = {"Authorization": f"Bearer {token}"}
            for path in [lap + "/export", lap + "/compare"]:
                assert (await client.get(path)).status == 401
            assert (await client.post("/api/import")).status == 401
            assert (await client.post("/api/import", headers=headers, data=b"bad")).status == 400
            assert (await client.get(lap + "/compare?session=1", headers=headers)).status == 400
            assert (
                await client.get(lap + "/compare?session=1&lap=2", headers=headers)
            ).status == 400
            async with client.get(lap + "/export", headers=headers) as response:
                assert response.status == 200
                data = await response.read()
            replies = await asyncio.gather(
                *(client.post("/api/import", headers=headers, data=data) for _ in range(2))
            )
            assert sorted(r.status for r in replies) == [200, 409]
            success = next(r for r in replies if r.status == 200)
            imported = (await success.json())["session_id"]
            path = f"/api/sessions/{imported}/goal"
            assert (await client.patch(path, headers=headers, json={"goal": "push"})).status == 403
            async with client.get(
                lap + f"/compare?session={imported}&lap=2", headers=headers
            ) as result:
                assert result.status == 200
                body = await result.json()
                assert body["points"] and not body["eligible"]
            async with client.get(lap + "/compare", headers=headers) as result:
                assert (await result.json())["reference"] is None

    asyncio.run(run())
