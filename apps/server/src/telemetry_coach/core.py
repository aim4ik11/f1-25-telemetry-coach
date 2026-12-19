"""One session timeline for live UDP and fast offline imports."""

from __future__ import annotations

import sqlite3
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypeVar

from .attempts import PRACTICE, is_crossing
from .capture import Datagram
from .channels import enrich, history_lap
from .protocol import CAR_COUNT, Decoder, Fields
from .store import Profile, Store

T = TypeVar("T")
FRAME_TYPES = (0, 2, 6, 7, 13)
TIME_TRIAL = 18
CONDITIONS = (
    "weather",
    "track_temp_c",
    "air_temp_c",
    "formula",
    "team_id",
    "game_major",
    "game_minor",
    "game_year",
    "session_type",
    "packet_format",
    "ers_assist",
    "gearbox_assist",
)
HEADER_KEYS = frozenset(
    {
        "status",
        "packet_id",
        "packet_format",
        "packet_version",
        "size",
        "session_uid",
        "session_time_s",
        "frame",
        "overall_frame",
        "player_index",
        "secondary_index",
        "game_year",
        "game_major",
        "game_minor",
    }
)


def _slot(seconds: float) -> int:
    # Float32 game timestamps may fall just below an exact 50 ms boundary.
    position = seconds * 20
    nearest = round(position)
    return (
        nearest if abs(nearest - position) <= max(1e-5, abs(position) * 2**-24) else int(position)
    )


@dataclass
class Lap:
    number: int
    start: float
    revision: int
    flags: dict[str, float] = field(default_factory=dict)
    attempt_flags: list[tuple[float, dict[str, float]]] = field(default_factory=list)
    metadata: dict[str, object] = field(default_factory=dict)
    last_distance: float | None = None
    last_time: float | None = None
    end: float | None = None
    time_ms: int | None = None

    def flag(self, reason: str, now: float) -> None:
        self.flags.setdefault(reason, now)
        if self.attempt_flags:
            self.attempt_flags[-1][1].setdefault(reason, now)

    @property
    def live_valid(self) -> bool:
        return not (self.attempt_flags[-1][1] if self.attempt_flags else self.flags)


class Core:
    """Single consumer. UDP reception runs independently of this object."""

    def __init__(
        self,
        store: Store,
        profile: str = "local",
        device: str = "wheel",
        platform: str = "PS5",
        hz: int = 20,
        *,
        source: str = "replay",
        live: bool = False,
        mixed: bool = False,
        replace_existing: bool = False,
        model: str = "",
        goal: str = "unknown",
        next_profile: Callable[[], Profile] | None = None,
        on_sample: Callable[[Fields, int, int], None] | None = None,
        on_rewind: Callable[[int], None] | None = None,
        on_lap_closed: Callable[[Lap], None] | None = None,
    ) -> None:
        if not profile.strip() or hz not in (20, 60) or (mixed and hz != 60):
            raise ValueError("Provide a profile and use 20 or 60 Hz (mixed requires 60 Hz)")
        self.on_sample = on_sample
        self.on_rewind = on_rewind
        self.on_lap_closed = on_lap_closed
        self.store = store
        self.profile = profile
        self.next_profile = next_profile
        self.hz = hz
        self.mixed = mixed
        self.live = live
        self.context: dict[str, object] = {
            "model": model,
            "goal": goal,
            "goal_source": "user" if goal != "unknown" else "unknown",
            "replace_existing": replace_existing and not live,
            "device": device,
            "platform": platform,
            "source": source,
            "mode": "mixed" if mixed else str(hz),
        }
        self.ids: list[int] = []
        self.closed: set[str] = set()
        self.decoder = Decoder()
        self.error: str | None = None
        self.recent: deque[Fields] = deque(maxlen=30 * hz)
        self.total: Counter[str] = Counter()
        self._reset()

    def _reset(self) -> None:
        self.uid = ""
        self.penalties: list[dict[str, int | float]] = []
        self.history: bytes | None = None
        self.sid = 0
        self.meta: dict[str, object] = {}
        self.stats: Counter[str] = Counter()
        self.active: Lap | None = None
        self.laps: dict[int, Lap] = {}
        self.block: list[Fields] = []
        self.channels: dict[int, Fields] = {}
        self.pending: dict[int, Fields] = {}
        self.backward_frames: deque[tuple[dict[int, Fields], int]] = deque(maxlen=12)
        self.history_frame = -1
        self.overall = -1
        self.frame_ns = 0
        self.last_lap_ns = -1
        self.last_game = -1.0
        self.last_slot = -1
        self.last_live_only_slot = -1
        self.pre_lap = False
        self.revision = 0
        self.paused = False
        self.last_rollback_frame = -1
        self.rewind_frame_limit: int | None = None
        self.first_after_rewind = False
        self.recent.clear()

    def _write(self, fn: Callable[..., T], *args: object) -> T | None:
        if self.error is not None:
            return None
        try:
            return fn(*args)
        except (sqlite3.Error, OSError) as exc:
            if not self.live:
                raise
            self.error = str(exc)
            return None

    def feed(self, packet: Datagram) -> None:
        fields = self.decoder.decode(packet.data)
        status = str(fields["status"])
        self.total[status] += 1
        if status != "decoded":
            if self.uid:
                self.stats[status] += 1
            return
        kind = int(fields["packet_id"])
        uid = str(fields["session_uid"])
        if kind == 1 and uid != self.uid:
            if uid in self.closed:
                return
            self._end("session_change")
            self._reset()
            self.error = None
            try:
                context = self.context
                if self.next_profile is not None:
                    profile = self._write(self.next_profile)
                    if profile is not None:
                        self.profile = profile["profile"]
                        context = {
                            **context,
                            "device": profile["device"],
                            "platform": profile["platform"],
                            "model": profile["model"],
                        }
                self.meta.update(context, started_ns=packet.elapsed_ns)
                self.sid = self._write(self.store.start, uid, self.profile, self.hz, self.meta) or 0
            except ValueError as exc:
                if not self.live:
                    raise
                self.closed.add(uid)
                self.error = str(exc)
                return
            self.uid = uid
            if self.sid:
                self.ids.append(self.sid)
        if uid != self.uid:
            return
        self.stats["decoded"] += 1
        self.meta["last_ns"] = packet.elapsed_ns
        if kind == 3:
            event = fields["event"]
            if event == "PENA":
                code = int(fields["penalty_code"])
                frame = int(fields["overall_frame"])
                penalty_lap = int(fields["penalty_lap"])
                if (
                    fields["player_index"] == fields["penalty_vehicle"]
                    and int(fields["player_index"]) < CAR_COUNT
                    and 10 <= code <= 15
                    and penalty_lap > 0
                    and frame > self.last_rollback_frame
                ):
                    entry = {
                        "lap": penalty_lap,
                        "code": code,
                        "frame": frame,
                        "time_s": float(fields["session_time_s"]),
                    }
                    if entry not in self.penalties:
                        if len(self.penalties) < 1024:
                            self.penalties.append(entry)
                        else:
                            self.stats["penalties_dropped"] += 1
            elif event == "SEND":
                self._end("session_end")
            elif event == "FLBK":
                self._flashback(fields)
            return
        if kind == 11 and fields.get("history_car") == fields.get("player_index"):
            stamp = int(fields["overall_frame"])
            if stamp >= max(self.history_frame, self.last_rollback_frame):
                self.history_frame = stamp
                self.history = packet.data
                for lap in self.laps.values():
                    if self._sync_history(lap):
                        self._save_lap(lap)
                        if self.on_lap_closed:
                            self.on_lap_closed(lap)
            return
        if kind not in (*FRAME_TYPES, 1, 4):
            return
        fields = enrich(packet.data, fields)
        if kind == 1:
            if fields.get("game_paused"):
                self._emit()
            self.paused = bool(fields.get("game_paused"))
            self.meta.update(
                {
                    k: v
                    for k, v in fields.items()
                    if k not in HEADER_KEYS
                    or k in ("game_year", "game_major", "game_minor", "packet_format")
                }
            )
            return
        if kind == 4:
            if "team_id" in fields:
                self.meta["team_id"] = fields["team_id"]
            return
        overall = int(fields["overall_frame"])
        if overall < max(self.overall, self.last_rollback_frame):
            self.stats["out_of_order"] += 1
            return
        if (
            overall == self.last_rollback_frame
            and self.rewind_frame_limit is not None
            and int(fields["frame"]) >= self.rewind_frame_limit
        ):
            self.stats["out_of_order"] += 1
            return
        if overall > self.overall:
            self._emit()
            if self.overall >= 0:
                self.stats["missing_frames"] += overall - self.overall - 1
            self.overall = overall
            self.frame_ns = packet.elapsed_ns
        if kind in self.pending:
            self.stats["duplicates"] += 1
            return
        self.pending[kind] = fields

    def _flashback(self, fields: Fields) -> None:
        overall = int(fields["overall_frame"])
        if overall <= self.last_rollback_frame:
            return
        target = float(fields["flashback_time_s"])
        old_frame = int(fields["frame"])
        target_frame = int(fields["flashback_frame"])

        # The marker determines what to discard. The bounded buffer determines
        # only how much of the resumed branch can be recovered.
        def resumed(values: Fields) -> bool:
            return (
                int(values["overall_frame"]) >= overall
                and target_frame <= int(values["frame"]) < old_frame
                and target <= float(values["session_time_s"]) < self.last_game
            )

        buffered = [(group, ns) for group, ns in self.backward_frames if resumed(group[2])]
        missing_resume = (
            overall < self.overall and not buffered and not any(map(resumed, self.pending.values()))
        )
        self.rewind_frame_limit = old_frame if target_frame < old_frame else None
        if overall <= self.overall:
            pending = {
                kind: values
                for kind, values in self.pending.items()
                if float(values["session_time_s"]) >= target
                and (self.rewind_frame_limit is None or int(values["frame"]) < old_frame)
            }
            self.pending = {}
        else:
            self._emit()
            pending = {}
        self._rewind(target, marker=overall)
        self.last_rollback_frame = overall
        if missing_resume:
            self.stats["missing_resume"] += 1
            if self.active:
                self.active.flag("missing_resume", target)
        self.first_after_rewind = True
        current_ns = self.frame_ns
        for group, ns in buffered:
            self.pending = group
            self.frame_ns = ns
            self._emit()
        self.frame_ns = current_ns
        self.pending = pending

    def _emit(self) -> None:
        incoming, self.pending = self.pending, {}
        if not incoming:
            return
        self.channels.update(incoming)
        if 2 not in incoming:
            return
        lapdata = incoming[2]
        t = float(lapdata["session_time_s"])
        x = float(lapdata["distance_m"])
        number = int(lapdata["lap"])
        if self.paused:
            return
        if (
            self.active
            and self.meta.get("session_type") == TIME_TRIAL
            and number == self.active.number
            and x < -15
            and self.active.last_distance is not None
        ):
            # Time Trial restarts can keep both the session UID and lap number.
            self.last_rollback_frame = self.overall
            self.rewind_frame_limit = None
            self._rewind(self.active.start - 1e-6, restart=True)
            self.channels.update(incoming)
        if t < self.last_game:
            self.stats["backwards_time"] += 1
            # Preserve recent resumed frames until their delayed FLBK arrives.
            self.backward_frames.append((incoming, self.frame_ns))
            return
        if (
            number < 1
            or x < 0
            or (
                not self.active
                and (
                    lapdata.get("driver_status") == 3
                    or (lapdata["pit"] and not lapdata.get("driver_status"))
                )
            )
        ):
            self.pre_lap = True
            slot = _slot(t)
            if self.on_sample and slot != self.last_live_only_slot:
                sample = self._assemble_sample(lapdata, slot, live_only=True)
                if sample is not None:
                    self.last_live_only_slot = slot
                    self.on_sample(sample, self.frame_ns, int(lapdata["current_lap_ms"]))
            return
        self.last_live_only_slot = -1
        lap = self.active
        new_attempt = (
            lap is not None
            and lap.number == number
            and self.meta.get("session_type") in PRACTICE
            and lap.last_distance is not None
            and lap.last_time is not None
            and t > lap.last_time
            and (not lap.attempt_flags or lap.last_time >= lap.attempt_flags[-1][0])
            and is_crossing(lap.last_distance, x, float(str(self.meta["track_length_m"])))
        )
        if new_attempt:
            assert lap is not None
            lap.attempt_flags.append((t, {}))
            self.last_slot = -1
        if self.pre_lap or new_attempt or (lap is not None and lap.number != number):
            for kind in (6, 7):
                if kind not in incoming:
                    self.channels.pop(kind, None)
            self.pre_lap = False
        if self.last_lap_ns >= 0 and self.frame_ns - self.last_lap_ns >= 5_000_000_000:
            if t - self.last_game > 0.15:
                self.stats["timeouts"] += 1
                if self.active:
                    self.active.flag("timeout", t)
            else:
                self.stats["pauses"] += 1
        self.last_lap_ns = self.frame_ns
        self.last_game = t
        if self.active and self.active.number != number:
            if number < self.active.number:
                return
            self._finish_lap(
                int(lapdata["last_lap_ms"]) if number == self.active.number + 1 else 0, t
            )
        if self.active is None:
            self.active = Lap(number, t, self.revision)
            self.laps[number] = self.active
            self.last_slot = -1

        lap = self.active
        if lapdata["lap_invalid"]:
            lap.flag("invalid", t)
        if lapdata["pit"] or lapdata.get("driver_status") in (2, 3):
            lap.flag("pit", t)
        for k in ("sector1_ms", "sector2_ms"):
            if k in lapdata:
                lap.metadata[k] = lapdata[k]
        slot = _slot(t)
        if self.hz == 20 and slot == self.last_slot and not self.first_after_rewind:
            return
        sample = self._assemble_sample(lapdata, slot)
        if sample is None or (lap.last_time is not None and t <= lap.last_time):
            return
        if lap.last_distance is None and x > 15:
            lap.flag("partial_start", t)
        if lap.last_distance is not None and x - lap.last_distance > 15:
            lap.flag("gap", t)
        self.first_after_rewind = False
        self.last_slot = slot
        lap.last_distance = x
        lap.last_time = t
        for key in ("compound", "tyre_age_laps", "traction_control", "anti_lock_brakes"):
            if key in sample:
                lap.metadata[key] = sample[key]
        if self.block and t - float(self.block[0]["session_time_s"]) >= 1:
            self._flush()
        self.block.append(sample)
        while self.recent and float(self.recent[0]["session_time_s"]) < t - 30:
            self.recent.popleft()
        self.recent.append(sample)
        if self.on_sample:
            self.on_sample(sample, self.frame_ns, int(lapdata["current_lap_ms"]))

    def _assemble_sample(
        self, lapdata: Fields, slot: int, *, live_only: bool = False
    ) -> Fields | None:
        t = float(lapdata["session_time_s"])
        sample: Fields = {
            "session_time_s": t,
            "overall_frame": lapdata["overall_frame"],
            "current_lap_ms": lapdata["current_lap_ms"],
            "distance_m": lapdata["distance_m"],
            "lap": lapdata["lap"],
            "pit": lapdata["pit"],
            "lap_invalid": lapdata["lap_invalid"],
        }
        if "driver_status" in lapdata:
            sample["driver_status"] = lapdata["driver_status"]
        for key in CONDITIONS:
            value = self.meta.get(key)
            if isinstance(value, (int, float)):
                sample[key] = value
        for kind in FRAME_TYPES:
            if kind == 2:
                continue
            if self.mixed and kind in (7, 13) and slot == self.last_slot and not live_only:
                if kind == 7:
                    sample["status_skipped"] = 1
                continue
            values = self.channels.get(kind)
            if (
                not values
                or values["player_index"] != lapdata["player_index"]
                or not 0 <= t - float(values["session_time_s"]) < (0.1 if kind == 13 else 0.15)
            ):
                if kind == 6:
                    if not live_only:
                        self.stats["no_telemetry"] += 1
                    return None
                continue
            if kind in (6, 13) and "overall_frame" in values:
                key = "slip_frame" if kind == 13 else "telemetry_frame"
                sample[key] = values["overall_frame"]
            for key, value in values.items():
                if key not in HEADER_KEYS and not key.startswith(("pb_", "rival_")):
                    sample["suspension_rl_raw" if key == "suspension_rl_m" else key] = value
        return sample

    def flush_pending(self) -> None:
        """Publish the last assembled frame during a break in datagrams."""
        self._emit()

    def _flush(self) -> None:
        if self.active and self.block:
            self._write(
                self.store.append, self.sid, self.active.number, self.active.revision, self.block
            )
            self.block = []

    def _finish_lap(self, ms: int, end: float) -> None:
        lap = self.active
        if not lap:
            return
        self._flush()
        if not ms:
            lap.flag("incomplete", end)
        if lap.last_distance is None or (
            ms and float(str(self.meta["track_length_m"])) - lap.last_distance > 15
        ):
            lap.flag("gap", end)
        if ms and "sector2_ms" in lap.metadata and "sector1_ms" in lap.metadata:
            sector3 = (
                ms - int(str(lap.metadata["sector1_ms"])) - int(str(lap.metadata["sector2_ms"]))
            )
            if sector3 > 0:
                lap.metadata["sector3_ms"] = sector3
        lap.end = end
        lap.time_ms = ms or None
        self._sync_history(lap)
        self._save_lap(lap)
        if self.on_lap_closed:
            self.on_lap_closed(lap)
        self.active = None

    def _sync_history(self, lap: Lap) -> bool:
        if not self.history or not lap.time_ms or lap.end is None:
            return False
        actual = history_lap(self.history, lap.number)
        if actual.pop("time_ms", None) != lap.time_ms:
            return False
        if all(lap.metadata.get(k) == v for k, v in actual.items()):
            return False
        lap.metadata.update(actual)
        if not int(actual["valid_flags"]) & 1:
            lap.flag("invalid", lap.end)
        return True

    def _save_lap(self, lap: Lap) -> None:
        assert lap.end is not None
        self._write(
            self.store.finish_lap,
            self.sid,
            lap.number,
            lap.revision,
            lap.end,
            lap.time_ms,
            sorted(lap.flags),
            {
                **lap.metadata,
                "track_length_m": self.meta.get("track_length_m"),
                "session_type": self.meta.get("session_type"),
            },
        )

    def _rewind(self, target: float, *, restart: bool = False, marker: int | None = None) -> None:
        self.penalties = [
            event
            for event in self.penalties
            if (
                event["time_s"] < target
                and (not restart or not self.active or event["lap"] < self.active.number)
            )
            or (marker is not None and event["frame"] > marker and event["time_s"] >= target)
        ]
        self._flush()
        if restart and self.active:
            self._write(self.store.restart, self.sid, self.active.number)
        else:
            self._write(self.store.rollback, self.sid, target)
        self.stats["restarts" if restart else "flashbacks"] += 1
        self.history = None
        self.history_frame = -1
        self.backward_frames.clear()
        self.revision += 1
        self.laps = {k: v for k, v in self.laps.items() if v.start <= target}
        self.active = None if restart or not self.laps else self.laps[max(self.laps)]
        self.last_game = target
        self.last_lap_ns = -1
        self.last_slot = -1
        self.last_live_only_slot = -1
        self.pre_lap = False
        self.channels.clear()
        while self.recent and float(self.recent[-1]["session_time_s"]) > target:
            self.recent.pop()
        if self.active:
            lap = self.active
            lap.end = None
            lap.time_ms = None
            lap.revision = self.revision
            lap.flags = {k: v for k, v in lap.flags.items() if v <= target}
            lap.attempt_flags = [
                (start, {k: v for k, v in flags.items() if v <= target})
                for start, flags in lap.attempt_flags
                if start <= target
            ]
            lap.metadata = {"flashback": True}
            lap.last_time = lap.last_distance = None
            if not self.error:
                for sample in self.store.raw_samples(self.sid, lap.number):
                    lap.last_time = float(sample["session_time_s"])
                    lap.last_distance = float(sample["distance_m"])
                    self.last_slot = _slot(lap.last_time)

        if self.on_rewind:
            self.on_rewind(self.sid)

    def _end(self, reason: str) -> None:
        if not self.uid:
            return
        self._emit()
        self._finish_lap(0, self.last_game)
        if self.penalties:
            self.meta["player_penalties"] = sorted(self.penalties, key=lambda e: e["frame"])
        self.meta.update(reason=reason, stats=dict(self.stats))
        self._write(self.store.finish, self.sid, self.meta)
        self.closed.add(self.uid)
        self.uid = ""

    def close(self) -> list[int]:
        self._end("stream_end")
        return list(self.ids)
