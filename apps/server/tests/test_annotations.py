"""Blind manual annotations (SDD §18), using isolated synthetic Monza laps."""

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from test_corners import start_monza_session, store_corner_lap
from test_dashboard import dashboard

from telemetry_coach import annotations as annotation_module
from telemetry_coach.annotations import annotations
from telemetry_coach.store import Store


def test_blind_annotation_roundtrip_and_validation(tmp_path: Path) -> None:
    with Store(tmp_path / "sessions.sqlite") as db:
        sid = start_monza_session(db)
        for number, speed, timing in ((1, 90, 40), (2, 72, 50), (3, 65, 55)):
            store_corner_lap(db, sid, number, speed, timing)
        db.finish(sid, {"reason": "session_end"})
        samples = list(db.raw_samples(sid, 2))

    path = f"/api/sessions/{sid}/laps/2/annotations"
    other_path = f"/api/sessions/{sid}/laps/3/annotations"

    async def check() -> dict:
        async with dashboard(tmp_path) as (client, token):
            headers = {"Authorization": f"Bearer {token}"}
            async with client.get(path, headers=headers) as response:
                assert response.status == 200
                data = await response.json()
            assert data["version"] == 1
            assert isinstance(data["dataset"], str) and data["dataset"]
            assert data["session_id"] == sid
            assert data["lap"] == 2
            assert data["track_id"] == 11
            assert data["goal"] == "push"
            assert data["reference"]["session_id"] == sid
            assert data["reference"]["number"] == 1
            assert data["labels"] == []
            assert [corner["id"] for corner in data["corners"]] == list(range(1, 12))
            assert data["corners"][0]["elapsed_delta_s"] == pytest.approx(1.8)
            assert all(
                not {"coaching", "facts", "advice", "code", "secondary"} & corner.keys()
                for corner in data["corners"]
            )
            point = next(p for p in data["points"] if p["distance_m"] == 934)
            assert point["a"]["speed_kmh"] == 72
            assert point["b"]["speed_kmh"] == 90
            body = {
                "dataset": data["dataset"],
                "corner_id": 2,
                "code": "wrong_gear",
                "note": "Review shift",
            }
            for method in ("GET", "PUT"):
                for unauthorized in ({}, {"Authorization": "Bearer invalid"}):
                    async with client.request(
                        method, path, headers=unauthorized, json=body
                    ) as response:
                        assert response.status in (401, 403)

            for changes, status in (
                ({"dataset": "stale"}, 409),
                ({"corner_id": True}, 400),
                ({"corner_id": 12}, 400),
                ({"corner_id": 0}, 400),
                ({"code": "unknown"}, 400),
                ({"note": 123}, 400),
                ({"note": "x" * 501}, 400),
            ):
                async with client.put(path, headers=headers, json={**body, **changes}) as response:
                    assert response.status == status
            async with client.get(path, headers=headers) as response:
                assert (await response.json())["labels"] == []

            for code in (
                "late_brake",
                "early_brake",
                "early_throttle",
                "late_throttle",
                "low_apex_speed",
                "excess_steer",
                "wrong_gear",
                "unstable",
                "no_significant_loss",
                "uncertain",
            ):
                async with client.put(
                    path, headers=headers, json={**body, "code": code}
                ) as response:
                    assert response.status == 200
                    assert (await response.json())["labels"] == [
                        {"corner_id": 2, "code": code, "note": body["note"]}
                    ]
            first = {"corner_id": 1, "code": "late_brake", "note": "Late"}
            async with client.put(path, headers=headers, json={**body, **first}) as response:
                assert response.status == 200
                labels = (await response.json())["labels"]
                assert labels == [
                    first,
                    {"corner_id": 2, "code": "uncertain", "note": body["note"]},
                ]
            async with client.get(other_path, headers=headers) as response:
                assert response.status == 200
                other = await response.json()
                assert other["dataset"] != data["dataset"]
                assert other["labels"] == []
            for missing, status in ((1, 409), (99, 404)):
                async with client.get(
                    f"/api/sessions/{sid}/laps/{missing}/annotations", headers=headers
                ) as response:
                    assert response.status == status
            async with client.get(path, headers=headers) as response:
                assert await response.json() == {**data, "labels": labels}
            return {**data, "labels": labels}

    expected = asyncio.run(check())
    (tmp_path / "web" / "index.html").unlink()
    (tmp_path / "web").rmdir()

    async def reopen() -> None:
        async with dashboard(tmp_path) as (client, token):
            headers = {"Authorization": f"Bearer {token}"}
            async with client.get(path, headers=headers) as response:
                assert response.status == 200
                assert await response.json() == expected
            async with client.put(
                path,
                headers=headers,
                json={"dataset": expected["dataset"], "corner_id": 2, "code": None, "note": ""},
            ) as response:
                assert response.status == 200
                assert (await response.json())["labels"] == expected["labels"][:1]

    asyncio.run(reopen())
    with Store(tmp_path / "sessions.sqlite") as db:
        assert list(db.raw_samples(sid, 2)) == samples


def test_concurrent_report_preparation_and_annotations(tmp_path: Path) -> None:
    db_path = tmp_path / "sessions.sqlite"
    with Store(db_path) as db:
        sid = start_monza_session(db)
        store_corner_lap(db, sid, 1, 90, 40)
        store_corner_lap(db, sid, 2, 72, 50)
        db.finish(sid, {"reason": "session_end"})
        db.prepare_reports()
    expected = annotations(db_path, sid, 2)
    barrier = Barrier(4, timeout=10)

    def prepare() -> None:
        with Store(db_path) as db:
            for _ in range(10):
                barrier.wait()
                db.prepare_reports()

    def read_annotations() -> None:
        for _ in range(10):
            barrier.wait()
            assert annotations(db_path, sid, 2) == expected

    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(prepare) for _ in range(3)]
        futures.append(executor.submit(read_annotations))
        for future in futures:
            future.result(timeout=30)


def test_goal_change_invalidates_annotation_dataset(tmp_path: Path) -> None:
    db_path = tmp_path / "sessions.sqlite"
    with Store(db_path) as db:
        sid = start_monza_session(db)
        store_corner_lap(db, sid, 1, 90, 40)
        store_corner_lap(db, sid, 2, 72, 50)
        db.finish(sid, {"reason": "session_end"})
    path = f"/api/sessions/{sid}/laps/2/annotations"

    async def check() -> None:
        async with dashboard(tmp_path) as (client, token):
            headers = {"Authorization": f"Bearer {token}"}
            async with client.get(path, headers=headers) as response:
                assert response.status == 200
                before = await response.json()
            body = {
                "dataset": before["dataset"],
                "corner_id": 1,
                "code": "late_brake",
                "note": "",
            }
            async with client.put(path, headers=headers, json=body) as response:
                assert response.status == 200
                assert len((await response.json())["labels"]) == 1
            async with client.patch(
                f"/api/sessions/{sid}/goal", headers=headers, json={"goal": "qualifying"}
            ) as response:
                assert response.status == 200
            async with client.get(path, headers=headers) as response:
                assert response.status == 200
                after = await response.json()
                assert after["goal"] == "qualifying"
                assert after["dataset"] != before["dataset"]
                assert after["reference"] == before["reference"]
                assert after["labels"] == []
            async with client.put(path, headers=headers, json=body) as response:
                assert response.status == 409
            async with client.get(path, headers=headers) as response:
                assert await response.json() == after

    asyncio.run(check())


def test_annotation_update_allows_concurrent_writer_and_retries_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "sessions.sqlite"
    with Store(db_path) as db:
        sid = start_monza_session(db)
        store_corner_lap(db, sid, 1, 90, 40)
        store_corner_lap(db, sid, 2, 72, 50)
        db.finish(sid, {"reason": "session_end"})
    with sqlite3.connect(db_path) as writer:
        writer.execute("CREATE TABLE unrelated_write (value INTEGER)")
    dataset = annotations(db_path, sid, 2)["dataset"]
    original = annotation_module.compare
    calls = 0

    def compare_and_commit(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        result = original(*args, **kwargs)
        calls += 1
        if calls == 1:
            # Commit after comparison has read the snapshot and before its label write.
            with sqlite3.connect(db_path, timeout=0.1) as writer:
                writer.execute("INSERT INTO unrelated_write VALUES (42)")
        return result

    monkeypatch.setattr(annotation_module, "compare", compare_and_commit)
    label = {"corner_id": 1, "code": "late_brake", "note": "Concurrent commit"}
    assert annotations(db_path, sid, 2, {"dataset": dataset, **label}) == {"labels": [label]}
    assert calls >= 2
    assert annotations(db_path, sid, 2)["labels"] == [label]
    with sqlite3.connect(db_path) as writer:
        assert writer.execute("SELECT value FROM unrelated_write").fetchall() == [(42,)]


def test_fixed_annotations_use_explicit_pair_and_isolate_labels(tmp_path: Path) -> None:
    db_path = tmp_path / "sessions.sqlite"
    with Store(db_path) as db:
        sid = start_monza_session(db)
        store_corner_lap(db, sid, 1, 72, 50)
        store_corner_lap(db, sid, 2, 80, 45)
        store_corner_lap(db, sid, 3, 90, 40)
        db.finish(sid, {"reason": "session_end"})
        metadata = db.summary(sid)["metadata"]
        assert isinstance(metadata, dict)
        other = db.start("2", "Driver", 20, metadata)
        store_corner_lap(db, other, 1, 100, 36)
        db.finish(other, {"reason": "session_end"})
        foreign = db.start("3", "Other driver", 20, metadata)
        store_corner_lap(db, foreign, 1, 100, 36)
        mismatch = db.start("4", "Driver", 20, {**metadata, "traction_control": 1})
        store_corner_lap(db, mismatch, 1, 100, 36)
        imported = db.start("6", "Driver", 20, {**metadata, "imported": True})
        store_corner_lap(db, imported, 1, 100, 36)
        invalid = db.start("5", "Driver", 20, metadata)
        store_corner_lap(db, invalid, 1, 100, 36)
        db.finish_lap(invalid, 1, 0, 508.728, 208728, ["invalid"], {})
        assert not db.lap_result(invalid, 1)[0]

    async def check() -> None:
        async with dashboard(tmp_path) as (client, token):
            headers = {"Authorization": f"Bearer {token}"}
            path = f"/api/sessions/{sid}/laps"

            async def get(target: int, query: str = "", status: int = 200) -> dict:
                async with client.get(
                    f"{path}/{target}/annotations{query}", headers=headers
                ) as response:
                    assert response.status == status
                    return await response.json() if status == 200 else {}

            await get(1, status=409)
            auto = await get(2)
            assert auto["reference"] == {"session_id": sid, "number": 1}
            assert (await get(2, f"?session={sid}&lap=1"))["dataset"] == auto["dataset"]
            later = await get(1, f"?session={sid}&lap=3")
            assert later["reference"] == {"session_id": sid, "number": 3}
            point = next(p for p in later["points"] if p["distance_m"] == 934)
            assert point["delta_ms"] == pytest.approx(9340)
            fixed = f"?session={other}&lap=1"
            first = await get(1, fixed)
            second = await get(2, fixed)
            assert first["reference"] == second["reference"] == {"session_id": other, "number": 1}
            assert (
                len({first["dataset"], second["dataset"], later["dataset"], auto["dataset"]}) == 4
            )
            assert all(
                not {"coaching", "advice", "confidence", "facts", "secondary"} & c.keys()
                for c in first["corners"]
            )
            label = {"corner_id": 1, "code": "uncertain", "note": "Fixed reference"}
            body = {"dataset": first["dataset"], **label}
            for query, status in ((fixed, 200), (f"?session={sid}&lap=3", 409)):
                async with client.put(
                    f"{path}/1/annotations{query}", headers=headers, json=body
                ) as response:
                    assert response.status == status
                    if status == 200:
                        assert (await response.json())["labels"] == [label]
            assert (await get(1, fixed))["labels"] == [label]
            assert (await get(1, f"?session={sid}&lap=3"))["labels"] == []
            assert (await get(2, fixed))["labels"] == []
            assert await get(2) == auto
            for query in ("?session=1", "?lap=1", "?session=bad&lap=1", "?session=0&lap=1"):
                await get(1, query, 400)
            for reference, lap in (
                (sid, 1),
                (foreign, 1),
                (mismatch, 1),
                (invalid, 1),
                (imported, 1),
            ):
                async with client.get(
                    f"{path}/1/annotations?session={reference}&lap={lap}", headers=headers
                ) as response:
                    assert response.status in (400, 409)
            async with client.get(f"{path}/1/compare{fixed}", headers=headers) as response:
                assert response.status == 200
                manual = await response.json()
                assert manual["strategy"] == "manual"
                assert manual["eligible"] is False
                assert manual["reference"] == first["reference"]
            assert annotations(db_path, sid, 1, ref_sid=other, ref_lap=1) == {
                **first,
                "labels": [label],
            }

    asyncio.run(check())
