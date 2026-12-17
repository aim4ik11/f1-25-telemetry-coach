"""Player channels for the session core, separate from the stable v0.1 replay output.

Offsets refer to packed EA F1 25 v3 structures, little-endian. Wheel arrays use
the game order, rear left, rear right, front left, front right.
"""

from math import isfinite
from struct import Struct, unpack_from

from .protocol import CAR_COUNT, HEADER, SIZES, Fields

_WHEELS = ("rl", "rr", "fl", "fr")
_ASSISTS = (
    "steering_assist",
    "braking_assist",
    "gearbox_assist",
    "pit_assist",
    "pit_release_assist",
    "ers_assist",
    "drs_assist",
    "dynamic_racing_line",
)
_HISTORY = Struct("<IHBHBHBB")


def _sectors(data: bytes, start: int, count: int) -> Fields:
    sectors: Fields = {}
    for i in range(count):
        ms, minutes = unpack_from("<HB", data, start + i * 3)
        if minutes or ms:
            sectors[f"sector{i + 1}_ms"] = minutes * 60_000 + ms
    return sectors


def history_lap(data: bytes, lap: int) -> Fields:
    """Return one completed player lap from a Session History packet, numbered from one."""
    if len(data) != SIZES[11] or data[5:7] != b"\x01\x0b" or data[:2] != b"\xe9\x07":
        return {}
    if data[27] >= CAR_COUNT or data[29] != data[27] or not 1 <= lap <= min(data[30], 100):
        return {}
    start = 36 + (lap - 1) * _HISTORY.size
    time_ms = unpack_from("<I", data, start)[0]
    if not time_ms:
        return {}
    return {"time_ms": time_ms, "valid_flags": data[start + 13], **_sectors(data, start + 4, 3)}


def _session(data: bytes) -> Fields:
    weather, track_temp, air_temp = unpack_from("<Bbb", data, HEADER.size)
    sector2, sector3 = unpack_from("<ff", data, len(data) - 8)
    # After the fixed-capacity marshal-zone and weather-forecast arrays.
    assists = dict(zip(_ASSISTS, data[685:693], strict=True))
    return {
        "weather": weather,
        "track_temp_c": track_temp,
        "air_temp_c": air_temp,
        "formula": data[37],
        "game_paused": data[43],
        "sector2_start_m": sector2,
        "sector3_start_m": sector3,
        **assists,
    }


def _telemetry(data: bytes, start: int) -> Fields:
    result: Fields = {"clutch": data[start + 14], "drs": data[start + 18]}
    brakes = unpack_from("<4H", data, start + 22)
    pressures = unpack_from("<4f", data, start + 40)
    for i, wheel in enumerate(_WHEELS):
        result[f"brake_temp_{wheel}_c"] = brakes[i]
        result[f"tyre_surface_{wheel}_c"] = data[start + 30 + i]
        result[f"tyre_inner_{wheel}_c"] = data[start + 34 + i]
        result[f"pressure_{wheel}_psi"] = pressures[i]
        result[f"surface_{wheel}"] = data[start + 56 + i]
    return result


def _extra(data: bytes, kind: int, player: int) -> Fields:
    if kind == 1:
        return _session(data)
    if kind == 13:
        # Keep raw wheel slip angles (radians assumed, no conversion).
        values = unpack_from("<8f", data, HEADER.size + 64)
        slip: Fields = {}
        for i, wheel in enumerate(_WHEELS):
            slip[f"slip_ratio_{wheel}"] = values[i]
            slip[f"slip_angle_{wheel}_rad"] = values[4 + i]
        return slip
    if player >= CAR_COUNT:
        return {}
    if kind == 0:
        lateral, longitudinal, vertical = unpack_from("<fff", data, HEADER.size + 60 * player + 36)
        return {"lateral_g": lateral, "longitudinal_g": longitudinal, "vertical_g": vertical}
    if kind == 2:
        offset = HEADER.size + 57 * player
        return {
            "sector": data[offset + 36],
            "driver_status": data[offset + 44],
            **_sectors(data, offset + 8, 2),
        }
    if kind == 4:
        return {"team_id": data[HEADER.size + 1 + 57 * player + 3]}
    if kind == 6:
        return _telemetry(data, HEADER.size + 60 * player)
    if kind == 7:
        offset = HEADER.size + 55 * player
        harvested_mguk, harvested_mguh, deployed = unpack_from("<3f", data, offset + 42)
        return {
            "traction_control": data[offset],
            "anti_lock_brakes": data[offset + 1],
            "fuel_kg": unpack_from("<f", data, offset + 5)[0],
            "visual_compound": data[offset + 26],
            "tyre_age_laps": data[offset + 27],
            "ers_j": unpack_from("<f", data, offset + 37)[0],
            "ers_mode": data[offset + 41],
            "ers_harvested_mguk_j": harvested_mguk,
            "ers_harvested_mguh_j": harvested_mguh,
            "ers_deployed_j": deployed,
        }
    return {}


def enrich(data: bytes, fields: Fields) -> Fields:
    """Extend a successfully decoded datagram, omitting unavailable optional channels."""
    if fields.get("status") != "decoded" or len(data) < HEADER.size:
        return fields
    kind = data[6]
    if kind >= len(SIZES) or len(data) != SIZES[kind] or kind != fields.get("packet_id"):
        return fields
    extra = _extra(data, kind, data[27])
    return {**fields, **{k: v for k, v in extra.items() if not isinstance(v, float) or isfinite(v)}}
