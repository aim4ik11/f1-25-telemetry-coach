import type {
  Sample,
  Session,
  Lap,
  Live,
} from "../../../packages/contracts/dashboard";
import { en as t } from "./en";
export const dash = "—";
export const fmt = (n: number | null | undefined, d = 0) =>
  n == null ? dash : n.toFixed(d);
export function clock(n?: number | null) {
  if (n == null || !Number.isFinite(n) || n < 0) return dash;
  const ms = Math.round(n);
  return (
    Math.floor(ms / 60000) +
    ":" +
    ((ms % 60000) / 1000).toFixed(3).padStart(6, "0")
  );
}
const tracks: Record<number, string> = {
  3: t.bahrain,
  6: t.montreal,
  7: t.silverstone,
  10: t.spa,
  11: t.monza,
  16: t.interlagos,
};
export const track = (m: Session["metadata"]) =>
  m.track_id == null
    ? "F1 25"
    : (tracks[m.track_id] ?? t.track + " " + m.track_id);
export const mode = (m: Session["metadata"]) =>
  m.session_type === 18
    ? t.tt
    : m.session_type === 4
      ? t.practice
      : t.session + " " + (m.session_type ?? dash);
export function replayLaps(s?: Session): Lap[] {
  return (
    s?.laps.filter(
      ({ time_ms, sample_count, reasons, metadata, telemetry_complete }) => {
        const { role } = metadata;
        return (
          time_ms != null &&
          Number.isFinite(time_ms) &&
          time_ms > 0 &&
          sample_count >= 2 &&
          telemetry_complete !== false &&
          role !== "in_lap" &&
          role !== "out_lap" &&
          role !== "pit" &&
          !reasons.some(
            (reason) =>
              reason === "pit" ||
              reason === "incomplete" ||
              reason === "ambiguous_boundary",
          )
        );
      },
    ) ?? []
  );
}
export const ranked = (s?: Session) =>
  replayLaps(s)
    .filter((l) => l.valid)
    .sort((a, b) => a.time_ms! - b.time_ms!);
export const firstLap = (s?: Session) => ranked(s)[0] ?? replayLaps(s)[0];
export const duration = (l: Lap | undefined, a: Sample[]) =>
  l?.time_ms ??
  (a.length ? (a.at(-1)!.session_time_s - a[0].session_time_s) * 1000 : 0);
export function nearest(a: Sample[], key: string, target: number) {
  let left = 0,
    right = a.length - 1;
  while (left < right) {
    const mid = (left + right) >>> 1;
    if (a[mid][key]! < target) left = mid + 1;
    else right = mid;
  }
  return left > 0 && target - a[left - 1][key]! < a[left][key]! - target
    ? left - 1
    : left;
}
export function history(prev: Live[], next: Live) {
  const last = prev.at(-1);
  if (
    !last ||
    last.session_id !== next.session_id ||
    last.sample.session_time_s > next.sample.session_time_s
  )
    return [next];
  return [
    ...prev
      .slice(-300)
      .filter(
        (p) => next.sample.session_time_s - p.sample.session_time_s <= 30,
      ),
    next,
  ];
}
export const isPoint = (
  s: Sample,
): s is Sample & { x_m: number; z_m: number } => s.x_m != null && s.z_m != null;
// Rotate the longest axis towards the horizontal, preserving the circuit aspect ratio.
export function circuit(a: Sample[]) {
  const p = a.filter(isPoint);
  if (!p.length) return;
  const x = p.reduce((n, s) => n + s.x_m, 0) / p.length,
    z = p.reduce((n, s) => n + s.z_m, 0) / p.length;
  let xx = 0,
    zz = 0,
    xz = 0;
  for (const s of p) {
    xx += (s.x_m - x) ** 2;
    zz += (s.z_m - z) ** 2;
    xz += (s.x_m - x) * (s.z_m - z);
  }
  const theta = Math.atan2(2 * xz, xx - zz) / 2;
  const c = Math.cos(theta),
    b = Math.sin(theta);
  const rotate = (s: (typeof p)[number]) => [
    s.x_m * c + s.z_m * b,
    s.z_m * c - s.x_m * b,
  ];
  const points = p.map(rotate),
    xs = points.map((v) => v[0]),
    ys = points.map((v) => v[1]);
  const left = Math.min(...xs),
    top = Math.min(...ys),
    w = Math.max(...xs) - left,
    h = Math.max(...ys) - top;
  const scale = Math.min(470 / Math.max(1, w), 198 / Math.max(1, h));
  const project = (s: (typeof p)[number]) => {
    const [u, v] = rotate(s);
    return [260 + (u - left - w / 2) * scale, 120 + (v - top - h / 2) * scale];
  };
  return {
    points: p.map((s, i) => {
      const prev = p[i - 1];
      const cut =
        !prev ||
        prev.lap !== s.lap ||
        Math.hypot(s.x_m - prev.x_m, s.z_m - prev.z_m) > 15 ||
        (prev.distance_m != null &&
          s.distance_m != null &&
          Math.abs(prev.distance_m - s.distance_m) > 15);
      return { d: s.distance_m, xy: project(s), cut };
    }),
    project,
  };
}

// Session best remains visible, even when its trace is unsuitable for a delta.
export function allowTrace(
  best: Lap,
  lap: Lap | undefined,
  live: Live | undefined,
) {
  const compound = live ? live.sample.compound : lap?.metadata.compound;
  if (best.metadata.compound == null || compound !== best.metadata.compound)
    return false;
  if (live) return live.valid === true && live.sample.lap !== best.number;
  return (
    !!lap?.valid &&
    lap.number !== best.number &&
    lap.metadata.goal === best.metadata.goal
  );
}

export function singleAttempt(lap: Lap) {
  if (lap.reasons.includes("ambiguous_boundary")) return false;
  const segments = lap.segments ?? [];
  return (
    segments.length < 2 ||
    (!!lap.time_ms && segments.at(-1)?.count === lap.sample_count)
  );
}
