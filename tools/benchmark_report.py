"""Measure NFR-2 on full synthetic laps with SQLite writes and Live updates."""

import argparse
import asyncio
import json
import math
import platform
import sys
import tempfile
import threading
from pathlib import Path
from statistics import median
from time import perf_counter, time
from unittest.mock import patch

from aiohttp import ClientSession, web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/server/src"))

from telemetry_coach import segments
from telemetry_coach.dashboard import Dashboard
from telemetry_coach.store import Store

TRACK_LENGTH = 5798
HZ = 60
BATCH = 2
SEED_BATCH = 60
WARMUP_SAMPLES = 17
CORNERS = [
    dict(id=index + 1, start_m=start, apex_m=start + 50, end_m=start + 100)
    for index, start in enumerate(range(200, 5200, 250))
]
PROFILE = {
    "track_id": 11,
    "track_length_m": TRACK_LENGTH,
    "device": "wheel",
    "session_type": 5,
    "goal": "push",
    "role": "player",
    "formula": 0,
    "team_id": 2,
    "compound": 16,
    "visual_compound": 16,
    "game_year": 25,
    "game_major": 1,
    "game_minor": 0,
    "packet_format": 2025,
    **dict.fromkeys(
        (
            "traction_control",
            "anti_lock_brakes",
            "steering_assist",
            "braking_assist",
            "gearbox_assist",
            "pit_assist",
            "pit_release_assist",
            "ers_assist",
            "drs_assist",
            "dynamic_racing_line",
        ),
        0,
    ),
}


def sample(lap: int, distance: float, elapsed_ms: int, speed: int) -> dict:
    offset = (distance - 200) % 250
    return {
        "lap": lap,
        "distance_m": distance,
        "session_time_s": lap * 300 + elapsed_ms / 1000,
        "current_lap_ms": elapsed_ms,
        "speed_kmh": speed,
        "brake": 0.6 if 10 <= offset <= 30 else 0.0,
        "throttle": 0.8 if offset >= 70 else 0.0,
        "gear": 4,
        "steer": 0.1,
    }


def seed(path: Path, trial: int) -> int:
    with Store(path) as store:
        store.prepare_reports()
        # Each pair has identical comparison context and its own profile.
        sid = store.start(str(trial), f"Benchmark {trial}", HZ, PROFILE)
        for lap, speed, ms_per_m in ((1, 90, 40), (2, 72, 50)):
            elapsed_ms = TRACK_LENGTH * ms_per_m
            times = range(math.ceil(elapsed_ms * HZ / 1000))
            rows = [
                sample(lap, tick * 1000 / HZ / ms_per_m, round(tick * 1000 / HZ), speed)
                for tick in times
            ]
            rows.append(sample(lap, TRACK_LENGTH, elapsed_ms, speed))
            for index in range(0, len(rows), SEED_BATCH):
                store.append(sid, lap, 0, rows[index : index + SEED_BATCH])
            store.finish_lap(sid, lap, 0, lap * 300 + elapsed_ms / 1000, elapsed_ms, [], {})
        assert store.saved_report(sid, 2) is None
        return sid


def write_next_lap(server: Dashboard, sid: int, stop: threading.Event, marks: dict) -> int:
    written = 0
    batch = []
    with Store(server.ingest.db) as store:
        started = perf_counter()
        while not stop.is_set():
            row = sample(3, written / HZ * 20, round(written / HZ * 1000), 72)
            batch.append(row)
            if written == WARMUP_SAMPLES - 1:
                marks["start"] = perf_counter()
                valid, reasons = store.lap_result(sid, 2)
                assert valid, reasons
                marks["closed_unix_ms"] = time() * 1000
                server.ingest._send(
                    type="lap_closed",
                    session_id=sid,
                    lap=2,
                    valid=valid,
                    reasons=reasons,
                    time_ms=TRACK_LENGTH * 50,
                )
            if len(batch) == BATCH:
                store.append(sid, 3, 0, batch)
                marks["commits"].append(perf_counter())
                batch.clear()
            marks["live"].append(perf_counter())
            server.ingest._send(
                type="live",
                session_id=sid,
                sample=row,
                track_id=PROFILE["track_id"],
                valid=True,
                lap_time_ms=row["current_lap_ms"],
                received_ms=time() * 1000,
            )
            written += 1
            if stop.wait(max(0, started + written / HZ - perf_counter())):
                break
    return written


def verify(corners: list[dict]) -> None:
    assert len(corners) == len(CORNERS)
    for expected, corner in zip(CORNERS, corners, strict=True):
        assert all(corner[key] == value for key, value in expected.items()), corner
        # 100 m at 20 m/s versus 25 m/s gives exactly one second of loss.
        for key in ("elapsed_delta_s", "speed_delta_s"):
            assert math.isclose(corner[key], 1, abs_tol=0.01), corner
        assert corner["apex_speed_a_kmh"] == 72 and corner["apex_speed_b_kmh"] == 90
        coaching = corner["coaching"]
        assert coaching["code"] == "low_apex_speed" and coaching["advice"], coaching
        assert math.isclose(coaching["facts"]["elapsed_delta_s"], 1, abs_tol=0.01)


async def measure(server: Dashboard, origin: str, repeats: int) -> list[dict]:
    results = []
    report_intervals: dict[int, tuple[float, float]] = {}
    report = server._report

    def timed_report(sid: int, lap: int):
        entered = perf_counter()
        try:
            return report(sid, lap)
        finally:
            report_intervals[sid] = (entered, perf_counter())

    with patch.object(server, "_report", timed_report):
        async with (
            ClientSession(headers={"Authorization": f"Bearer {server.token}"}) as client,
            client.ws_connect(origin + "/ws") as socket,
        ):
            await socket.send_json({"type": "subscribe", "token": server.token})
            assert (await socket.receive_json(timeout=5))["type"] == "hello"
            for trial in range(1, repeats + 1):
                sid = await asyncio.to_thread(seed, server.ingest.db, trial)
                assert server.last_report is None or server.last_report[:2] != (sid, 2)
                marks = {"commits": [], "live": []}
                stop = threading.Event()
                writer = asyncio.create_task(
                    asyncio.to_thread(write_next_lap, server, sid, stop, marks)
                )
                received_live = 0
                lap_closed_seen = False
                try:
                    async with asyncio.timeout(6):
                        while True:
                            frame = await socket.receive_json()
                            if frame.get("session_id") != sid:
                                continue
                            if frame["type"] == "lap_closed" and frame["lap"] == 2:
                                lap_closed_seen = True
                            if (
                                frame["type"] == "live"
                                and lap_closed_seen
                                and frame["received_ms"] >= marks["closed_unix_ms"]
                            ):
                                received_live += 1
                            if frame["type"] == "report" and frame["lap"] == 2:
                                ws_received = perf_counter()
                                break
                        async with client.get(
                            f"{origin}/api/sessions/{sid}/laps/2/report"
                        ) as response:
                            response.raise_for_status()
                            complete = await response.json()
                            report_received = perf_counter()
                finally:
                    stop.set()
                    sent_live = await writer
                assert frame["reason"] is None and complete["reason"] is None, frame
                assert complete["reference"] == {"session_id": sid, "number": 1}, complete[
                    "reference"
                ]
                assert frame["corners"] == complete["corners"]
                verify(frame["corners"])
                batches = sum(marks["start"] <= mark <= ws_received for mark in marks["commits"])
                report_start, report_end = report_intervals[sid]
                writes_during_analysis = sum(
                    report_start <= mark <= report_end for mark in marks["commits"]
                )
                live_during_analysis = sum(
                    report_start <= mark <= report_end for mark in marks["live"]
                )
                assert lap_closed_seen
                assert writes_during_analysis > 0 and live_during_analysis > 0, (
                    trial,
                    writes_during_analysis,
                    live_during_analysis,
                    report_end - report_start,
                )
                elapsed = report_received - marks["start"]
                assert elapsed <= 5, elapsed
                results.append(
                    {
                        "trial": trial,
                        "websocket_ms": round((ws_received - marks["start"]) * 1000, 3),
                        "report_ms": round(elapsed * 1000, 3),
                        "sqlite_batches_before_websocket": batches,
                        "live_updates_produced": sent_live,
                        "live_frames_after_close_before_report": received_live,
                        "analysis_ms": round((report_end - report_start) * 1000, 3),
                        "sqlite_batches_during_analysis": writes_during_analysis,
                        "live_updates_during_analysis": live_during_analysis,
                        "live_updates_hz": round((sent_live - WARMUP_SAMPLES) / elapsed, 1),
                    }
                )
    return results


async def run(root: Path, repeats: int) -> list[dict]:
    catalog = dict(version=1, track_id=11, track_length_m=TRACK_LENGTH, corners=CORNERS)
    (root / "monza.draft.json").write_text(json.dumps(catalog), encoding="utf-8")
    with patch.object(segments, "_TRACK_DIR", root):
        server = Dashboard(
            argparse.Namespace(
                web=root,
                db=root / "report.sqlite",
                simulate=None,
                udp_port=0,
                goal="push",
            )
        )
        runner = web.AppRunner(server.app())
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            origin = f"http://127.0.0.1:{runner.addresses[0][1]}"
            return await measure(server, origin, repeats)
        finally:
            if server.report_task:
                await server.report_task
            await runner.cleanup()


def summary(values: list[float]) -> dict:
    return {
        "min": min(values),
        "median": median(values),
        "p95": sorted(values)[math.ceil(len(values) * 0.95) - 1],
        "max": max(values),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=20)
    args = parser.parse_args()
    if args.repeats < 10:
        parser.error("--repeats must be at least 10")
    with tempfile.TemporaryDirectory(prefix="f1-report-") as directory:
        rows = asyncio.run(run(Path(directory), args.repeats))
    print(
        json.dumps(
            {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "corners": len(CORNERS),
                "samples_per_reference_lap": math.ceil(TRACK_LENGTH * 40 * HZ / 1000) + 1,
                "samples_per_target_lap": math.ceil(TRACK_LENGTH * 50 * HZ / 1000) + 1,
                "seed_batch_samples": SEED_BATCH,
                "target_live_hz": HZ,
                "sqlite_batch_samples": BATCH,
                "websocket_ms": summary([row["websocket_ms"] for row in rows]),
                "report_ms": summary([row["report_ms"] for row in rows]),
                "trials": rows,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
