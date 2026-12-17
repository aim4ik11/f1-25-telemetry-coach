"""Diagnostic decoder checks against EA's Data Output from F1 25 v3."""

import struct

import pytest

from telemetry_coach.protocol import Decoder

# Independent fixture lengths in packet ID order from EA's per-packet tables.
LENGTHS = (1349, 753, 1285, 45, 1284, 1133, 1352, 1239, 1042, 954, 1041, 1460, 231, 273, 101, 1131)
SESSION = 2**64 - 17


def packet(kind: int, *, player: int = 0, uid: int = SESSION) -> bytearray:
    data = bytearray(LENGTHS[kind])
    struct.pack_into(
        "<H5BQfIIBB", data, 0, 2025, 25, 1, 5, 1, kind, uid, 51.5, 353, 700, player, 255
    )
    return data


@pytest.mark.parametrize("kind", range(16))
def test_exact_size_only_and_ignored_packets(kind: int) -> None:
    decoder = Decoder()
    data = bytes(packet(kind))
    for bad in (data[:-1], data + b"x"):
        result = decoder.decode(bad)
        assert result["status"] == "invalid"
        assert result["reason"] == "length"
    expected = "ignored" if kind in (5, 8, 9, 10, 12, 15) else "decoded"
    assert decoder.decode(data)["status"] == expected


@pytest.mark.parametrize("kind", [0, 2, 6, 7])
@pytest.mark.parametrize("index", [22, 255])
def test_bad_car_index_never_reads_another_field(kind: int, index: int) -> None:
    result = Decoder().decode(bytes(packet(kind, player=index)))
    assert result["status"] == "invalid"
    assert result["reason"] == "player_index"


def test_session_and_header_keep_exact_uid_and_signed_track_id() -> None:
    data = packet(1)
    struct.pack_into("<BbbBHBb", data, 29, 0, 39, 20, 50, 5793, 18, -1)
    result = Decoder().decode(bytes(data))
    assert result["session_uid"] == str(SESSION)
    assert result["session_time_s"] == 51.5
    assert (result["frame"], result["overall_frame"]) == (353, 700)
    assert (result["track_length_m"], result["session_type"], result["track_id"]) == (5793, 18, -1)


def test_lap_last_slot_uses_correct_stride_offsets_and_signed_distance() -> None:
    data = packet(2, player=21)
    offset = 29 + 21 * 57
    struct.pack_into("<II", data, offset, 90_543, 1_145)
    struct.pack_into("<fff", data, offset + 20, -8.25, 5800.0, 0.0)
    data[offset + 32 : offset + 38] = bytes([12, 4, 2, 3, 0, 1])
    data[-2:] = bytes([1, 19])
    result = Decoder().decode(bytes(data))
    assert result["last_lap_ms"] == 90_543
    assert result["current_lap_ms"] == 1_145
    assert result["distance_m"] == -8.25
    assert (result["lap"], result["pit"], result["lap_invalid"]) == (4, 2, 1)
    assert (result["pb_index"], result["rival_index"]) == (1, 19)


def test_flashback_event_and_ghost_channels_are_session_scoped() -> None:
    decoder = Decoder()
    lap = packet(2)
    lap[-2:] = bytes([3, 5])
    car = packet(6)
    struct.pack_into("<Hfff", car, 29 + 3 * 60, 284, 0.75, -0.5, 0.125)
    struct.pack_into("<Hfff", car, 29 + 5 * 60, 140, 0.0, 0.5, 1.0)
    assert "pb_speed_kmh" not in decoder.decode(bytes(car))
    decoder.decode(bytes(lap))
    result = decoder.decode(bytes(car))
    assert (result["pb_speed_kmh"], result["pb_throttle"], result["pb_brake"]) == (284, 0.75, 0.125)
    assert (result["rival_speed_kmh"], result["rival_brake"]) == (140, 1)
    event = packet(3)
    struct.pack_into("<4sIf", event, 29, b"FLBK", 237, 43.125)
    result = decoder.decode(bytes(event))
    assert result["event"] == "FLBK"
    assert (result["flashback_frame"], result["flashback_time_s"]) == (237, 43.125)
    assert "pb_speed_kmh" not in decoder.decode(bytes(car))
    decoder.decode(bytes(lap))
    struct.pack_into("<Q", car, 7, SESSION - 1)
    assert "rival_speed_kmh" not in decoder.decode(bytes(car))


def test_unavailable_or_player_ghost_is_absent() -> None:
    decoder = Decoder()
    lap = packet(2)
    lap[-2:] = bytes([255, 0])
    decoder.decode(bytes(lap))
    result = decoder.decode(bytes(packet(6)))
    assert "pb_speed_kmh" not in result
    assert "rival_speed_kmh" not in result


@pytest.mark.parametrize(("offset", "reason"), [(15, "time"), (31, "nonfinite")])
def test_nonfinite_float_rejected_before_json(offset: int, reason: str) -> None:
    car = packet(6)
    struct.pack_into("<f", car, offset, float("nan"))
    result = Decoder().decode(bytes(car))
    assert result["status"] == "invalid"
    assert result["reason"] == reason
