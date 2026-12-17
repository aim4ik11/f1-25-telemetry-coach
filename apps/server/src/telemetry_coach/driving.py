"""Conservative, reference-free observations from one attempt (FR-20a)."""

from dataclasses import dataclass
from math import isfinite
from typing import Literal, TypedDict

from .protocol import Fields

Confidence = Literal["low", "medium", "high"]


class Observation(TypedDict):
    types: list[str]
    start_m: float
    end_m: float
    start_ms: int
    end_ms: int
    independent_frames: bool
    confidence: Confidence
    facts: dict[str, float]
    caution: str


class DrivingEvent(Observation):
    observations: list[Observation]


class DrivingAnalysis(TypedDict):
    events: list[DrivingEvent]
    missing: list[str]


_POSITION = ("distance_m", "current_lap_ms", "speed_kmh")
_FRONT = ("slip_angle_fl_rad", "slip_angle_fr_rad")
_REAR = ("slip_angle_rl_rad", "slip_angle_rr_rad")
_DRIVEN = ("slip_ratio_rl", "slip_ratio_rr")
_SURFACES = ("surface_fl", "surface_fr", "surface_rl", "surface_rr")
_CHANNELS = (*_FRONT, *_REAR, *_DRIVEN, *_SURFACES, "steer", "throttle", "brake")
_IDENTITY = ("session_uid", "lap", "revision", "_revision")
_MIN_SPEED_KMH = 25
_MAX_GAP_MS = 150
_MAX_GAP_M = 15
_MIN_DURATION_MS = {
    "wheelspin": 80,
    "oversteer": 80,
    "understeer": 120,
    "traction_loss": 80,
    "countersteer": 80,
    "off_track": 150,
}
_CAUTION = "Telemetry suggests a possible handling event. Time loss is unknown."
_SURFACE_CAUTION = "Surface contact alone cannot establish a track-limits violation."
_COUNTERSTEER_CAUTION = "Opposite steering during a rear slide may be a correction."


@dataclass(frozen=True)
class _Sample:
    distance_m: float
    lap_ms: int
    source: Fields
    channels: dict[str, float]


@dataclass(frozen=True)
class _Run:
    kind: str
    start: int
    end: int
    facts: dict[str, float]


def _number(row: Fields, key: str) -> float | None:
    value = row.get(key)
    if isinstance(value, (int, float)) and isfinite(value):
        return float(value)
    return None


def _axle(channels: dict[str, float], keys: tuple[str, str]) -> float | None:
    left, right = (channels.get(key) for key in keys)
    if left is None or right is None or left * right < 0:
        return None
    return (left + right) / 2


def _continuous(a: _Sample, b: _Sample) -> bool:
    if (
        not 0 < b.lap_ms - a.lap_ms <= _MAX_GAP_MS
        or not 0 < b.distance_m - a.distance_m <= _MAX_GAP_M
        or any(a.source.get(key) != b.source.get(key) for key in _IDENTITY)
    ):
        return False
    for key in ("overall_frame", "session_time_s"):
        before, after = _number(a.source, key), _number(b.source, key)
        if before is not None and after is not None:
            if after <= before or (key == "session_time_s" and after - before > 0.151):
                return False
    return True


def _evidence(channels: dict[str, float]) -> dict[str, dict[str, float]]:
    evidence: dict[str, dict[str, float]] = {}
    front, rear = _axle(channels, _FRONT), _axle(channels, _REAR)
    steer, throttle = channels.get("steer"), channels.get("throttle")
    left, right = (channels.get(key) for key in _DRIVEN)
    if (
        throttle is not None
        and throttle >= 0.65
        and left is not None
        and right is not None
        and min(left, right) >= 0.18
        and max(left, right) >= 0.24
    ):
        evidence["wheelspin"] = {**{key: channels[key] for key in _DRIVEN}, "throttle": throttle}

    if front is not None and rear is not None:
        angles = {key: channels[key] for key in (*_FRONT, *_REAR)}
        front_abs, rear_abs = abs(front), abs(rear)
        if rear_abs >= 0.075 and rear_abs - front_abs >= 0.043:
            evidence["oversteer"] = angles
            if rear_abs >= 0.10 or "wheelspin" in evidence:
                evidence["traction_loss"] = {**evidence.get("wheelspin", {}), **angles}
            if steer is not None and abs(steer) >= 0.055 and steer * rear < 0:
                evidence["countersteer"] = {**angles, "steer": steer}
        brake = channels.get("brake")
        if (
            brake is not None
            and brake <= 0.15
            and steer is not None
            and abs(steer) >= 0.20
            and steer * front > 0
            and front_abs >= 0.14
            and front_abs - rear_abs >= 0.066
        ):
            evidence["understeer"] = {**angles, "steer": steer, "brake": brake}

    off_surface = {key for key in _SURFACES if channels.get(key) in (4, 7)}
    if {"surface_fl", "surface_rl"} <= off_surface or {"surface_fr", "surface_rr"} <= off_surface:
        evidence["off_track"] = {
            **{key: channels[key] for key in _SURFACES if key in off_surface},
            "off_surface_wheels": float(len(off_surface)),
        }
    return evidence


def _peak_facts(target: dict[str, float], observed: dict[str, float]) -> None:
    for key, value in observed.items():
        if key not in target or abs(value) > abs(target[key]):
            target[key] = value


def _runs(samples: list[_Sample], surface: bool) -> list[_Run]:
    active: dict[str, _Run] = {}
    completed: list[_Run] = []

    for index in range(len(samples) + 1):
        evidence = _evidence(samples[index].channels) if index < len(samples) else {}
        evidence = {k: v for k, v in evidence.items() if (k == "off_track") == surface}
        for kind in active.keys() - evidence.keys():
            run = active.pop(kind)
            elapsed_ms = samples[run.end].lap_ms - samples[run.start].lap_ms
            if run.end - run.start >= 2 and elapsed_ms >= _MIN_DURATION_MS[kind]:
                completed.append(run)
        for kind, facts in evidence.items():
            previous = active.get(kind)
            if previous is None:
                active[kind] = _Run(kind, index, index, dict(facts))
            else:
                _peak_facts(previous.facts, facts)
                active[kind] = _Run(kind, previous.start, index, previous.facts)

    return sorted(completed, key=lambda run: (run.start, run.end, run.kind))


def _rear_settling(samples: list[_Sample], start: int, end: int) -> dict[str, float]:
    peak = 0.0
    settling_since_ms: int | None = None
    throttle_min: float | None = None
    limit_ms = samples[end].lap_ms + 350
    for index in range(start, len(samples)):
        sample = samples[index]
        if sample.lap_ms > limit_ms:
            break
        left, right = (sample.channels.get(key) for key in _REAR)
        if left is None or right is None:
            break
        angle = (abs(left) + abs(right)) / 2
        if index <= end and angle > peak:
            peak = angle
            throttle_min = None
        throttle = sample.channels.get("throttle")
        if throttle is not None:
            throttle_min = throttle if throttle_min is None else min(throttle_min, throttle)
        if index > end and peak - angle >= 0.03 and angle <= 0.06:
            if settling_since_ms is None:
                settling_since_ms = sample.lap_ms
            if sample.lap_ms - settling_since_ms >= 80:
                facts = {
                    "rear_slip_angle_peak_rad": peak,
                    "rear_slip_angle_settled_rad": angle,
                }
                if throttle_min is not None:
                    facts["throttle_min_after_slide"] = throttle_min
                return facts
        else:
            settling_since_ms = None
    return {}


def _event(
    samples: list[_Sample], start: int, end: int, kinds: set[str], facts: dict[str, float]
) -> Observation:
    confidence: Confidence = (
        "medium" if kinds.intersection({"wheelspin", "countersteer"}) else "low"
    )
    caution = [_CAUTION]
    if "off_track" in kinds:
        if kinds == {"off_track"} and facts["off_surface_wheels"] == 4:
            confidence = "high"
        caution.append(_SURFACE_CAUTION)
    if "countersteer" in kinds:
        caution.append(_COUNTERSTEER_CAUTION)
        settling = _rear_settling(samples, start, end)
        if settling:
            facts.update(settling)
            caution.append("Rear slip decreased after the observed event.")
    return {
        "types": [kind for kind in _MIN_DURATION_MS if kind in kinds],
        "start_m": samples[start].distance_m,
        "end_m": samples[end].distance_m,
        "start_ms": samples[start].lap_ms,
        "end_ms": samples[end].lap_ms,
        "confidence": confidence,
        "independent_frames": True,
        "facts": facts,
        "caution": " ".join(caution),
    }


def _source_runs(samples: list[_Sample], surface: bool) -> list[Observation]:
    """Only distinct source packets count. Mixed storage omits some slip rows by design."""
    key = "telemetry_frame" if surface else "slip_frame"
    observations: list[Observation] = []
    stream: list[_Sample] = []

    def flush() -> None:
        for run in _runs(stream, surface):
            item = _event(stream, run.start, run.end, {run.kind}, run.facts)
            window = stream[run.start : run.end + 1]
            sources = [key]
            if "throttle" in run.facts or run.kind in {"understeer", "countersteer"}:
                sources.append("telemetry_frame")
            if any(
                any(source not in row.source for row in window)
                or len({row.source.get(source) for row in window}) < 3
                for source in sources
            ):
                item["caution"] += " Source frame independence unverified."
                item["confidence"] = "low"
                item["independent_frames"] = False
            observations.append(item)
        stream.clear()

    for sample in samples:
        if not surface and sample.source.get("status_skipped") == 1:
            continue
        if stream:
            prev = stream[-1]
            frame = sample.source.get(key)
            if frame is not None and frame == prev.source.get(key):
                continue
            if not _continuous(prev, sample):
                flush()
        stream.append(sample)
    flush()
    return observations


def _events(samples: list[_Sample]) -> list[DrivingEvent]:
    if not samples:
        return []
    results: list[DrivingEvent] = []
    observations = _source_runs(samples, False) + _source_runs(samples, True)
    observations.sort(key=lambda item: (item["start_ms"], item["end_ms"], item["types"]))
    for item in observations:
        if not results or item["start_ms"] > results[-1]["end_ms"]:
            results.append(
                {
                    **item,
                    "types": list(item["types"]),
                    "facts": dict(item["facts"]),
                    "observations": [item],
                }
            )
            continue
        event = results[-1]
        event["observations"].append(item)
        if item["end_ms"] > event["end_ms"]:
            event["end_ms"] = item["end_ms"]
            event["end_m"] = item["end_m"]
        event["types"] = [k for k in _MIN_DURATION_MS if k in event["types"] or k in item["types"]]
        _peak_facts(event["facts"], item["facts"])
        event["independent_frames"] &= item["independent_frames"]
        event["confidence"] = (
            "medium" if event["independent_frames"] and "off_track" not in event["types"] else "low"
        )
        event["caution"] = " ".join(
            dict.fromkeys(
                sentence.strip() + "."
                for obs in event["observations"]
                for sentence in obs["caution"].split(".")
                if sentence.strip()
            )
        )
    return results


def analyze(rows: list[Fields]) -> DrivingAnalysis:
    """Group overlapping observations within continuous moving lap data."""
    events: list[DrivingEvent] = []
    missing: set[str] = set()
    samples: list[_Sample] = []
    if not rows:
        missing.update((*_POSITION, *_CHANNELS))
    for row in rows:
        channels = {
            key: value
            for key in (*_POSITION, *_CHANNELS)
            if (value := _number(row, key)) is not None
        }
        missing.update(key for key in _POSITION if key not in channels)
        distance, lap_ms, speed = (channels.get(key) for key in _POSITION)
        if (
            distance is None
            or distance < 0
            or lap_ms is None
            or lap_ms < 0
            or speed is None
            or speed < _MIN_SPEED_KMH
            or row.get("pit", 0) != 0
        ):
            events.extend(_events(samples))
            samples = []
            continue
        expected = (
            _CHANNELS if row.get("status_skipped") != 1 else (*_SURFACES, "steer", "throttle")
        )
        missing.update(key for key in expected if key not in channels)
        sample = _Sample(distance, int(lap_ms), row, channels)
        if samples and not _continuous(samples[-1], sample):
            events.extend(_events(samples))
            samples = []
        samples.append(sample)
    events.extend(_events(samples))
    return {"events": events, "missing": sorted(missing)}
