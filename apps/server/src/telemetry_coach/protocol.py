"""F1 25 v3 diagnostic decoder. Offsets and supported fields: docs/telemetry-protocol.md."""

import math
from struct import Struct, unpack_from

HEADER = Struct("<H5BQfIIBB")
SIZES = (1349, 753, 1285, 45, 1284, 1133, 1352, 1239, 1042, 954, 1041, 1460, 231, 273, 101, 1131)
IGNORED = frozenset({5, 8, 9, 10, 12, 15})
CAR_COUNT = 22
CAR = Struct("<HfffxbH")
Fields = dict[str, int | float | str]


def _car(data: bytes, index: int, prefix: str = "") -> Fields:
    speed, throttle, steer, brake, gear, rpm = CAR.unpack_from(data, HEADER.size + index * 60)
    return {
        prefix + "speed_kmh": speed,
        prefix + "gear": gear,
        prefix + "rpm": rpm,
        prefix + "throttle": throttle,
        prefix + "steer": steer,
        prefix + "brake": brake,
    }


def _payload(data: bytes, kind: int, player: int) -> Fields:
    start = HEADER.size
    if kind == 1:
        length, mode, track = unpack_from("<HBb", data, start + 4)
        return {"track_id": track, "track_length_m": length, "session_type": mode}
    if kind == 2:
        offset = start + 57 * player
        last, current, distance, lap, pit, invalid = unpack_from("<II12xf9xBB2xB", data, offset)
        return {
            "lap": lap,
            "distance_m": distance,
            "last_lap_ms": last,
            "current_lap_ms": current,
            "pit": pit,
            "lap_invalid": invalid,
            "pb_index": data[-2],
            "rival_index": data[-1],
        }
    if kind == 3:
        event = data[start : start + 4].decode("ascii", "replace")
        if event == "PENA":
            return {
                "event": event,
                "penalty_code": data[start + 4],
                "penalty_vehicle": data[start + 6],
                "penalty_lap": data[start + 9],
            }
        if event == "FLBK":
            frame, timestamp = unpack_from("<If", data, start + 4)
            return {"event": event, "flashback_frame": frame, "flashback_time_s": timestamp}
        return {"event": event}
    if kind == 6:
        return _car(data, player)
    if kind == 0:
        x, y, z = unpack_from("<fff", data, start + 60 * player)
        return {"x_m": x, "y_m": y, "z_m": z}
    if kind == 4:
        return {"active_cars": data[start]}
    if kind == 7:
        return {"compound": data[start + 55 * player + 25]}
    if kind == 11:
        return {"history_car": data[start], "history_laps": data[start + 1]}
    if kind == 13:
        return {"suspension_rl_m": unpack_from("<f", data, start)[0]}
    if kind == 14:
        return {
            key: unpack_from("<I", data, start + 24 * i + 2)[0]
            for i, key in enumerate(("session_best_ms", "personal_best_ms", "rival_ms"))
        }
    return {}


class Decoder:
    """One instance per stream. Use Lap Data indices only within their session."""

    def __init__(self) -> None:
        self._session: int | None = None
        self._ghosts = b""

    def decode(self, data: bytes) -> Fields:
        if len(data) < HEADER.size:
            return {"status": "invalid", "reason": "short_header", "size": len(data)}
        fmt, year, major, minor, version, kind, uid, time_s, frame, overall, player, secondary = (
            HEADER.unpack_from(data)
        )
        base: Fields = {
            "packet_id": kind,
            "size": len(data),
            "packet_format": fmt,
            "packet_version": version,
        }
        if fmt != 2025:
            return {**base, "status": "invalid", "reason": "format"}
        if kind >= len(SIZES):
            return {**base, "status": "unknown"}
        if version != 1:
            return {**base, "status": "invalid", "reason": "version"}
        if len(data) != SIZES[kind]:
            return {**base, "status": "invalid", "reason": "length"}
        if not math.isfinite(time_s):
            return {**base, "status": "invalid", "reason": "time"}
        base.update(
            session_uid=str(uid),
            session_time_s=time_s,
            frame=frame,
            overall_frame=overall,
            player_index=player,
            secondary_index=secondary,
            game_year=year,
            game_major=major,
            game_minor=minor,
        )
        if kind in IGNORED:
            return {**base, "status": "ignored"}
        if player >= CAR_COUNT and kind in (0, 2, 6, 7):
            return {**base, "status": "invalid", "reason": "player_index"}
        fields = _payload(data, kind, player)
        if kind == 6 and uid == self._session:
            for index, prefix in zip(self._ghosts, ("pb_", "rival_"), strict=False):
                if index < CAR_COUNT and index != player:
                    fields.update(_car(data, index, prefix))
        if any(isinstance(v, float) and not math.isfinite(v) for v in fields.values()):
            return {**base, "status": "invalid", "reason": "nonfinite"}
        if uid != self._session or fields.get("event") in ("FLBK", "SSTA", "SEND"):
            self._session, self._ghosts = uid, b""
        if kind == 2:
            self._ghosts = data[-2:]
        return {**base, "status": "decoded", **fields}
