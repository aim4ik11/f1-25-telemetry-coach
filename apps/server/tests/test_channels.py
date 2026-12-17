"""Synthetic F1 25 packets with offsets from EA v3, independent of production layouts."""

import struct

import pytest

from telemetry_coach.channels import enrich, history_lap
from telemetry_coach.protocol import Decoder, Fields


def packet(kind: int, length: int, player: int = 21) -> bytearray:
    data = bytearray(length)
    struct.pack_into("<H5BQfIIBB", data, 0, 2025, 25, 1, 0, 1, kind, 42, 4.5, 1, 1, player, 255)
    return data


def decode(data: bytearray) -> Fields:
    raw = bytes(data)
    original = Decoder().decode(raw)
    assert original["status"] == "decoded"
    result = enrich(raw, original)
    assert original.items() <= result.items()
    return result


def test_session_signed_temperatures_assists_and_sector_boundaries() -> None:
    data = packet(1, 753)
    struct.pack_into("<Bbb", data, 29, 1, 18, -3)
    data[37] = 4
    data[43] = 1
    data[685:693] = bytes([1, 2, 3, 0, 1, 1, 0, 2])
    struct.pack_into("<ff", data, 745, 1897.75, 3727.5)
    result = decode(data)
    assert (result["weather"], result["track_temp_c"], result["air_temp_c"]) == (1, 18, -3)
    assert (result["formula"], result["game_paused"]) == (4, 1)
    assert (result["steering_assist"], result["braking_assist"], result["gearbox_assist"]) == (
        1,
        2,
        3,
    )
    assert (
        result["pit_assist"],
        result["pit_release_assist"],
        result["ers_assist"],
        result["drs_assist"],
        result["dynamic_racing_line"],
    ) == (0, 1, 1, 0, 2)
    assert (result["sector2_start_m"], result["sector3_start_m"]) == (1897.75, 3727.5)


def test_participant_id_in_last_slot_and_missing_player() -> None:
    data = packet(4, 1284)
    data[29] = 22
    data[30 + 57 * 21 + 3] = 9
    assert decode(data)["team_id"] == 9
    data[27] = 255
    assert "team_id" not in decode(data)


def test_motion_g_forces_and_nonfinite_data() -> None:
    data = packet(0, 1349)
    struct.pack_into("<3f", data, 29 + 21 * 60 + 36, -1.5, 2.25, float("inf"))
    result = decode(data)
    assert (result["lateral_g"], result["longitudinal_g"]) == (-1.5, 2.25)
    assert "vertical_g" not in result


def test_lap_partial_sectors_and_driver_state() -> None:
    data = packet(2, 1285)
    start = 29 + 21 * 57
    struct.pack_into("<HBHB", data, start + 8, 425, 1, 0, 0)
    data[start + 36] = 1
    data[start + 44] = 3
    result = decode(data)
    assert result["sector1_ms"] == 60425
    assert "sector2_ms" not in result
    assert (result["sector"], result["driver_status"]) == (1, 3)


def test_lap_history_validates_owner_and_rejects_incomplete_laps() -> None:
    data = packet(11, 1460)
    data[29:31] = bytes([21, 100])
    struct.pack_into("<IHBHBHBB", data, 36 + 14 * 99, 115800, 27000, 0, 1500, 1, 27300, 0, 13)
    assert history_lap(bytes(data), 100) == dict(
        time_ms=115800, sector1_ms=27000, sector2_ms=61500, sector3_ms=27300, valid_flags=13
    )
    for lap in (-1, 0, 1, 101):
        assert not history_lap(bytes(data), lap)
    assert not history_lap(bytes(data[:-1]), 100)
    for index, value in [(29, 20), (30, 99), (5, 2), (6, 2), (0, 0)]:
        other = data.copy()
        other[index] = value
        assert not history_lap(bytes(other), 100)


def test_car_telemetry_order_pressure_and_temperatures() -> None:
    data = packet(6, 1352)
    start = 29 + 21 * 60
    data[start + 14] = 47
    data[start + 18] = 1
    struct.pack_into(
        "<4H4B4BH4f4B",
        data,
        start + 22,
        700,
        721,
        830,
        854,
        90,
        91,
        92,
        93,
        76,
        77,
        78,
        79,
        105,
        24,
        24.5,
        float("nan"),
        26,
        0,
        1,
        2,
        3,
    )
    result = decode(data)
    assert (result["clutch"], result["drs"]) == (47, 1)
    assert (result["brake_temp_rl_c"], result["brake_temp_fr_c"]) == (700, 854)
    assert (result["tyre_surface_fl_c"], result["tyre_inner_rr_c"]) == (92, 77)
    assert result["pressure_rr_psi"] == 24.5
    assert "pressure_fl_psi" not in result
    assert result["surface_fr"] == 3


def test_status_fuel_energy_and_assists() -> None:
    data = packet(7, 1239)
    start = 29 + 21 * 55
    data[start : start + 2] = bytes([2, 1])
    struct.pack_into("<f", data, start + 5, 23.5)
    data[start + 27] = 7
    struct.pack_into("<f", data, start + 37, 3_750_000.0)
    result = decode(data)
    assert (result["fuel_kg"], result["ers_j"], result["tyre_age_laps"]) == (23.5, 3750000, 7)
    assert (result["traction_control"], result["anti_lock_brakes"]) == (2, 1)


def test_motion_ex_wheel_slip() -> None:
    data = packet(13, 273)
    struct.pack_into("<8f", data, 93, 0.25, 0.5, -0.5, 0.75, -0.25, -0.125, 0.125, 0.0625)
    result = decode(data)
    assert (result["slip_angle_fl_rad"], result["slip_angle_fr_rad"]) == (0.125, 0.0625)
    assert (result["slip_ratio_rl"], result["slip_ratio_rr"]) == (0.25, 0.5)


@pytest.mark.parametrize("data", [b"", bytes(29), bytes(100)])
def test_bad_packets_are_not_enriched(data: bytes) -> None:
    result = Decoder().decode(data)
    assert enrich(data, result) == result
