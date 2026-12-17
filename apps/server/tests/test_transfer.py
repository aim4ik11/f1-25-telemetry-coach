"""FR-23/24. Synthetic exchanges between separate SQLite databases."""

import json
from pathlib import Path

import pytest

from telemetry_coach import transfer
from telemetry_coach.store import Store

UID = str(2**64 - 17)


def record(store: Store) -> int:
    sid = store.start(UID, "Driver", 20, {"track_id": 11, "source": "udp", "track_length_m": 100})
    for lap in (1, 2):
        store.append(
            sid,
            lap,
            0,
            [
                {
                    "lap": lap,
                    "distance_m": i * 5,
                    "session_time_s": lap - 1 + i / 20,
                    "overall_frame": lap * 100 + i,
                    "speed_kmh": 180,
                    "throttle": 0.75,
                    "gear": 5,
                }
                for i in range(21)
            ],
        )
        store.finish_lap(
            sid, lap, 0, float(lap), 1000, ["pit"] if lap == 1 else [], {"compound": 16}
        )
    return sid


@pytest.mark.parametrize("lap", [None, 2])
def test_exchange_preserves_source_and_local_collision(tmp_path: Path, lap: int | None) -> None:
    path = tmp_path / "target.sqlite"
    with Store(tmp_path / "source.sqlite") as src, Store(path) as dst:
        sid = record(src)
        local = dst.start(UID, "Driver", 20, {"track_id": 7, "source": "udp"})
        before = dst.summary(local)
        data = transfer.export_record(src, sid, lap)
        assert json.loads(data)["uid"] == UID
        remote = transfer.import_record(dst, data)
        assert remote != local
        with pytest.raises(FileExistsError):
            transfer.import_record(dst, data)
    with Store(path) as dst, Store(tmp_path / "source.sqlite") as src:
        assert set(dst.sessions()) == {local, remote}
        assert dst.summary(local) == before
        assert dst.lookup(UID, "Driver", 20) == local
        summary = dst.summary(remote)
        meta = summary["metadata"]
        assert meta["imported"] is True
        assert (meta["source"], meta["original_uid"], meta["import_version"]) == ("import", UID, 1)
        assert meta["track_id"] == 11
        expected = [(1, False), (2, True)] if lap is None else [(2, True)]
        assert [(x["number"], x["valid"]) for x in summary["laps"]] == expected
        for number, _ in expected:
            assert list(dst.samples(remote, number)) == list(src.samples(sid, number))
            item = summary["laps"][number - 1 if lap is None else 0]
            assert item["time_ms"] == 1000
            assert item["metadata"]["compound"] == 16


@pytest.mark.parametrize(
    "damage", ["truncated", "version", "missing", "nan", "duplicate", "oversize", "uid"]
)
def test_invalid_exchange_never_partially_writes(
    tmp_path: Path, damage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Store(tmp_path / "source.sqlite") as src:
        data = transfer.export_record(src, record(src), None)
    doc = json.loads(data)
    match damage:
        case "version":
            doc["version"] = 2
        case "missing":
            del doc["laps"][-1]["samples"]
        case "nan":
            doc["laps"][-1]["samples"][-1]["distance_m"] = float("nan")
        case "duplicate":
            doc["laps"].append(doc["laps"][-1])
        case "uid":
            doc["uid"] = int(UID)
    payload = json.dumps(doc).encode()
    if damage == "truncated":
        payload = payload[:-1]
    if damage == "oversize":
        monkeypatch.setattr(transfer, "MAX_BYTES", len(payload) - 1)
    with Store(tmp_path / "target.sqlite") as dst:
        local = record(dst)
        before = dst.summary(local)
        with pytest.raises(ValueError):
            transfer.import_record(dst, payload)
        assert dst.sessions() == [local]
        assert dst.summary(local) == before


@pytest.mark.parametrize("damage", ["middle", "start", "finish", "gap"])
def test_import_rechecks_distance_without_recorded_reasons(tmp_path: Path, damage: str) -> None:
    with Store(tmp_path / "source.sqlite") as src:
        doc = json.loads(transfer.export_record(src, record(src), 2))
    lap = doc["laps"][0]
    points = lap["samples"]
    assert lap["reasons"] == []
    if damage == "middle":
        lap["samples"] = points[9:11]
    elif damage == "start":
        del points[:4]
    elif damage == "finish":
        del points[-4:]
    else:
        del points[6:9]
    with Store(tmp_path / "target.sqlite") as dst:
        sid = transfer.import_record(dst, json.dumps(doc).encode())
        item = dst.summary(sid)["laps"][0]
        assert item["valid"] is False
        assert item["telemetry_complete"] is False
        assert set(item["reasons"]) & {"gap", "partial_start"}


@pytest.mark.parametrize("damage", ["empty", "no_frame"])
def test_import_requires_samples_and_ui_fields(tmp_path: Path, damage: str) -> None:
    with Store(tmp_path / "source.sqlite") as src:
        doc = json.loads(transfer.export_record(src, record(src), 2))
    points = doc["laps"][0]["samples"]
    if damage == "empty":
        points.clear()
    else:
        del points[-1]["overall_frame"]
    with Store(tmp_path / "target.sqlite") as dst:
        with pytest.raises(ValueError):
            transfer.import_record(dst, json.dumps(doc).encode())
        assert not dst.sessions()


def test_exchange_preserves_empty_unfinished_final_lap(tmp_path: Path) -> None:
    with Store(tmp_path / "source.sqlite") as src:
        sid = record(src)
        src.finish_lap(sid, 3, 0, 2.0, None, ["gap", "incomplete"], {})
        data = transfer.export_record(src, sid)
        stats = src.summary(sid)["stats"]
    with Store(tmp_path / "target.sqlite") as dst:
        remote = transfer.import_record(dst, data)
        summary = dst.summary(remote)
        assert summary["stats"] == stats
        assert [lap["sample_count"] for lap in summary["laps"]] == [21, 21, 0]
        last = summary["laps"][-1]
        assert last["valid"] is False
        assert last["reasons"] == ["gap", "incomplete"]
        assert transfer.export_record(dst, remote) == data
        empty = transfer.export_record(dst, remote, 3)
        single = transfer.import_record(dst, empty)
        assert dst.summary(single)["stats"]["completed"] == 0
        assert transfer.export_record(dst, single) == empty
        doc = json.loads(empty)
        doc["laps"][0]["reasons"] = []
        with pytest.raises(ValueError):
            transfer.import_record(dst, json.dumps(doc).encode())
