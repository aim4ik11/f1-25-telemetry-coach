import { useEffect, useMemo, useState } from "react";
import type {
  Comparison,
  ComparisonCorner,
  ComparisonPoint,
  CornerCoaching,
  Lap,
  Session,
} from "../../../packages/contracts/dashboard";
import { clock, dash, fmt, mode, replayLaps, track } from "./data";
import { en as strings } from "./en";
import "./compare.css";
import { CornerMap } from "./CornerMap";

const en = {
  finish: "Finish delta",
  compare: "Compare laps",
  ref: "Reference",
  auto: "Automatic",
  loading: "Finding a reference…",
  error: "Comparison unavailable. Check the recording and connection.",
  retry: "Retry",
  none: "No compatible reference",
  distance: "Distance",
  fastest: "Fastest previous lap",
  manual: "Manual selection",
  median: "Typical pace · nearest to median",
  imported: "Imported",
  local: "Local",
  delta: "Δ time · s",
  map: "Racing lines",
  only: "For visual comparison only",
  lap: "Lap",
  noMap: "Position unavailable",
  ahead: "Negative delta means the selected lap is ahead.",
  oppositeSigns: "Opposite signs · use timed delta",
  channels: {
    speed_kmh: "Speed · km/h",
    throttle: "Throttle · %",
    brake: "Brake · %",
    steer: "Steering · %",
    ers_j: "ERS store · MJ",
  },
};
const coachLabels = {
  classes: {
    late_brake: "Late braking",
    early_brake: "Early braking",
    early_throttle: "Early throttle",
    late_throttle: "Late throttle",
    low_apex_speed: "Low apex speed",
    excess_steer: "Excess steering",
    wrong_gear: "Gear choice",
    unstable: "Instability",
    no_significant_loss: "No significant loss",
  },
  reasons: {
    ineligible_reference: "Reference ineligible for coaching",
    strategic_goal: "Strategic goal",
    insufficient_data: "Insufficient telemetry",
    ambiguous_evidence: "Conflicting evidence",
    no_matching_rule: "No supported classification",
  },
  strategy:
    "A strategic goal can account for the differences. Measured values are available below.",
  confidence: {
    low: "Low confidence",
    medium: "Medium confidence",
    high: "High confidence",
  },
  evidence: "Measured evidence",
  unavailable: "Coaching unavailable",
  facts: {
    brake_active_at_start_a: "Brake active at entry · A",
    brake_active_at_start_b: "Brake active at entry · B",
    throttle_active_at_apex_a: "Throttle active at apex · A",
    throttle_active_at_apex_b: "Throttle active at apex · B",
    linked_start_m: "Linked corners · start · m",
    linked_end_m: "Linked corners · end · m",
    linked_elapsed_delta_s: "Linked corners · A − B · s",
    elapsed_delta_s: "Elapsed time · A − B · s",
    brake_onset_delta_m: "Brake onset · A − B · m",
    throttle_onset_delta_m: "Throttle onset · A − B · m",
    min_speed_delta_kmh: "Minimum speed · A − B · km/h",
    peak_abs_steer_delta: "Peak steering magnitude · A − B · percentage points",
    peak_brake_delta: "Peak brake input · A − B · percentage points",
    peak_abs_lateral_g_delta: "Peak lateral acceleration magnitude · A − B · g",
    gear_a: "Gear · A",
    gear_b: "Gear · B",
    front_slip_share_a: "Distance above front slip threshold · A · %",
    front_slip_share_b: "Distance above front slip threshold · B · %",
    front_slip_share_delta:
      "Distance share above front slip threshold · A − B · percentage points",
    front_slip_threshold_rad: "Front slip threshold · rad",
    min_speed_a_kmh: "Minimum speed · A · km/h",
    min_speed_b_kmh: "Minimum speed · B · km/h",
    min_speed_a_m: "Minimum speed position · A · m",
    min_speed_b_m: "Minimum speed position · B · m",
    brake_onset_a_m: "Brake onset · A · m",
    brake_onset_b_m: "Brake onset · B · m",
    throttle_onset_a_m: "Throttle onset · A · m",
    throttle_onset_b_m: "Throttle onset · B · m",
    peak_abs_steer_a: "Peak steering magnitude · A · %",
    peak_abs_steer_b: "Peak steering magnitude · B · %",
    peak_brake_a: "Peak brake input · A · %",
    peak_brake_b: "Peak brake input · B · %",
    peak_abs_lateral_g_a: "Peak lateral acceleration magnitude · A · g",
    peak_abs_lateral_g_b: "Peak lateral acceleration magnitude · B · g",
    post_throttle_steer_growth_a:
      "Steering increase after throttle onset · A · percentage points",
    post_throttle_steer_growth_b:
      "Steering increase after throttle onset · B · percentage points",
    post_throttle_slip_growth_rad_a:
      "Front slip increase after throttle onset · A · rad",
    post_throttle_slip_growth_rad_b:
      "Front slip increase after throttle onset · B · rad",
  },
} satisfies Record<string, string | Record<string, string>>;
const percentageFacts = new Set([
  "peak_abs_steer_delta",
  "peak_brake_delta",
  "front_slip_share_a",
  "front_slip_share_b",
  "front_slip_share_delta",
  "peak_abs_steer_a",
  "peak_abs_steer_b",
  "peak_brake_a",
  "peak_brake_b",
  "post_throttle_steer_growth_a",
  "post_throttle_steer_growth_b",
]);
function coachingLabel(labels: Record<string, string>, key: string | null) {
  return key && Object.hasOwn(labels, key) ? labels[key] : undefined;
}
type Props = { sessions: Session[]; session: Session; lap: Lap; token: string };
function label(s: Session, l: Lap) {
  return [
    s.metadata.imported ? en.imported : en.local,
    s.profile,
    track(s.metadata),
    mode(s.metadata) + " #" + s.session_id,
    en.lap + " " + l.number,
    clock(l.time_ms),
  ].join(" · ");
}
const metrics = [
  ["delta_ms", en.delta, 0.001, 3],
  ...Object.entries(en.channels).map(
    ([k, v]) =>
      [
        k,
        v,
        k === "ers_j" ? 1e-6 : k === "speed_kmh" ? 1 : 100,
        k === "ers_j" ? 3 : 0,
      ] as const,
  ),
] as const;
const sides = ["a", "b"] as const;
function coordinate(rows: ComparisonPoint[], i: number) {
  return (
    (1000 * (rows[i].distance_m - rows[0].distance_m)) /
    (rows[rows.length - 1].distance_m - rows[0].distance_m)
  );
}
function plot(rows: ComparisonPoint[], key: string, factor: number) {
  const values = sides.map((side) =>
    rows.map((r) => {
      const v =
        key === "delta_ms" ? (side === "a" ? r.delta_ms : 0) : r[side][key];
      return v == null ? undefined : v * factor;
    }),
  );
  const nums = values.flat().filter((v): v is number => v != null);
  const low = Math.min(0, ...nums),
    high = Math.max(0, ...nums);
  const paths = values.map((series) => {
    let pen = false,
      d = "";
    series.forEach((v, i) => {
      if (v == null) {
        pen = false;
        return;
      }
      const x = coordinate(rows, i);
      const y = 55 - (50 * (v - low)) / (high - low || 1);
      d +=
        (pen &&
        !rows[i].break_before &&
        rows[i].distance_m - rows[i - 1].distance_m === 1
          ? "L"
          : "M") +
        x.toFixed(1) +
        " " +
        y.toFixed(1);
      pen = true;
    });
    return d;
  });
  return { values, paths };
}
function roundedDelta(value: number) {
  return Number(value.toFixed(3));
}
function delta(value: number | null) {
  if (value == null) return dash;
  const rounded = roundedDelta(value);
  return (rounded > 0 ? "+" : "") + rounded.toFixed(3) + " s";
}
function apexSpeed(value: number | null) {
  return value == null ? dash : fmt(value, 1) + " km/h";
}
function CornerAdvice({
  coaching,
  turn,
}: {
  coaching: CornerCoaching;
  turn: string;
}) {
  const { code, advice, reason, confidence } = coaching;
  const recommendation = code && code !== "no_significant_loss" ? advice : null;
  const title =
    coachingLabel(coachLabels.classes, code) ??
    coachingLabel(coachLabels.reasons, reason) ??
    coachLabels.unavailable;
  const confidenceLabel = coachingLabel(coachLabels.confidence, confidence);
  const facts = Object.entries(coaching.facts).filter(([, value]) =>
    Number.isFinite(value),
  );
  return (
    <div className="cmp-coaching">
      <div className="cmp-coaching-heading">
        <strong>{title}</strong>
        {confidenceLabel && <small>{confidenceLabel}</small>}
      </div>
      {recommendation && <p className="cmp-advice">{recommendation}</p>}
      {facts.length > 0 && (
        <details className="cmp-evidence">
          <summary aria-label={turn + " · " + coachLabels.evidence}>
            {coachLabels.evidence}
          </summary>
          <dl>
            {facts.map(([key, value]) => (
              <div key={key}>
                <dt>
                  {coachingLabel(coachLabels.facts, key) ??
                    key.replaceAll("_", " ")}
                </dt>
                <dd>
                  {key.includes("_active_at_")
                    ? value
                      ? "Yes"
                      : "No"
                    : fmt(percentageFacts.has(key) ? value * 100 : value, 3)}
                </dd>
              </div>
            ))}
          </dl>
        </details>
      )}
    </div>
  );
}
function CornerBreakdown({
  corners,
  distance,
  apexIndices,
  move,
}: {
  corners: ComparisonCorner[];
  distance?: number;
  apexIndices: Map<number, number>;
  move?: (index: number) => void;
}) {
  const labels = strings.corners;
  const current = corners.find(
    ({ start_m, end_m }) =>
      distance != null && distance >= start_m && distance < end_m,
  );
  return (
    <section className="cmp-corners" aria-label={labels.title}>
      <header>
        <h3>{labels.title}</h3>
        {!!corners.length && <small>{labels.provisional}</small>}
      </header>
      {corners.length ? (
        <>
          {corners.some(
            ({ coaching }) => coaching?.reason === "strategic_goal",
          ) && <p className="cmp-coaching-note">{coachLabels.strategy}</p>}
          <ul>
            {corners.map((corner) => {
              const apexIndex = apexIndices.get(Math.round(corner.apex_m));
              const { elapsed_delta_s: elapsed, speed_delta_s: estimate } =
                corner;
              const oppositeSigns =
                elapsed != null &&
                estimate != null &&
                roundedDelta(elapsed) * roundedDelta(estimate) < 0;
              return (
                <li key={corner.id}>
                  <button
                    type="button"
                    aria-current={current === corner ? "location" : undefined}
                    disabled={apexIndex == null || !move}
                    onClick={() => {
                      if (apexIndex != null) move?.(apexIndex);
                    }}
                  >
                    <span className="cmp-corner-name">
                      <strong>
                        {labels.turn} {corner.id}
                      </strong>
                      <small>
                        {fmt(corner.start_m)}–{fmt(corner.end_m)} m
                      </small>
                      {apexIndex == null && <small>{labels.unavailable}</small>}
                    </span>
                    <span className="cmp-corner-elapsed">
                      <small>{labels.elapsed}</small>
                      <strong>{delta(corner.elapsed_delta_s)}</strong>
                    </span>
                    <span>
                      <small>{labels.estimate}</small>
                      {delta(corner.speed_delta_s)}
                      {oppositeSigns && (
                        <small className="cmp-corner-conflict">
                          {en.oppositeSigns}
                        </small>
                      )}
                    </span>
                    <span>
                      <small>{labels.apexA}</small>
                      <b className="line0">
                        {apexSpeed(corner.apex_speed_a_kmh)}
                      </b>
                    </span>
                    <span>
                      <small>{labels.apexB}</small>
                      <b className="line1">
                        {apexSpeed(corner.apex_speed_b_kmh)}
                      </b>
                    </span>
                  </button>
                  {corner.coaching && (
                    <CornerAdvice
                      coaching={corner.coaching}
                      turn={labels.turn + " " + corner.id}
                    />
                  )}
                </li>
              );
            })}
          </ul>
          <small>{labels.gap}</small>
        </>
      ) : (
        <p>{labels.empty}</p>
      )}
    </section>
  );
}
function Charts({
  rows,
  corners,
}: {
  rows: ComparisonPoint[];
  corners: ComparisonCorner[];
}) {
  const [index, move] = useState(0);
  const i = Math.min(index, rows.length - 1);
  function scrub(ev: React.PointerEvent<SVGSVGElement>) {
    const box = ev.currentTarget.getBoundingClientRect();
    const x = ((ev.clientX - box.left) * 1000) / box.width;
    let lo = 0,
      hi = rows.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (coordinate(rows, mid) < x) lo = mid + 1;
      else hi = mid;
    }
    move(lo);
  }
  const apexIndices = useMemo(
    () => new Map(rows.map(({ distance_m }, i) => [distance_m, i])),
    [rows],
  );
  const series = useMemo(
    () =>
      metrics.map(([key, title, factor, precision]) => ({
        key,
        title,
        precision,
        ...plot(rows, key, factor),
      })),
    [rows],
  );
  return (
    <>
      <div className="cmp-grid">
        <div>
          <div className="cmp-map">
            <b>{en.map}</b>
            <strong>{fmt(rows[i].distance_m)} m</strong>
          </div>
          <CornerMap
            rows={rows}
            corners={corners}
            distance={rows[i].distance_m}
            onSelect={(_, index) => move(index)}
          />
          <input
            aria-label={en.distance}
            type="range"
            min="0"
            max={rows.length - 1}
            value={i}
            onChange={(ev) => move(Number(ev.target.value))}
          />
          <small>{en.ahead}</small>
        </div>
        <div>
          {series.map(({ key, title, precision, values, paths }) => (
            <div key={key} className="cmp-row">
              <div>
                {title}
                <div>
                  {values.map((vs, j) =>
                    key === "delta_ms" && j ? null : (
                      <b className={"line" + j} key={j}>
                        {fmt(vs[i], precision)}
                      </b>
                    ),
                  )}
                </div>
              </div>
              <svg
                viewBox="0 0 1000 60"
                preserveAspectRatio="none"
                onPointerMove={scrub}
                onPointerDown={scrub}
              >
                {paths.map((d, j) => (
                  <path className={"line" + j} key={j} d={d} />
                ))}
                <line
                  x1={coordinate(rows, i)}
                  x2={coordinate(rows, i)}
                  y1="0"
                  y2="60"
                  stroke="white"
                  vectorEffect="non-scaling-stroke"
                />
              </svg>
            </div>
          ))}
        </div>
      </div>
      <CornerBreakdown
        corners={corners}
        distance={rows[i].distance_m}
        apexIndices={apexIndices}
        move={move}
      />
    </>
  );
}
function Selection({ sessions, session, lap, token }: Props) {
  const [ref, pick] = useState("");
  const [data, set] = useState<Comparison | null>();
  const [retry, again] = useState(0);
  const path =
    "/api/sessions/" +
    session.session_id +
    "/laps/" +
    lap.number +
    "/compare" +
    ref;
  useEffect(() => {
    const req = new AbortController();
    set(undefined);
    fetch(path, {
      signal: req.signal,
      headers: { Authorization: "Bearer " + token },
    })
      .then((r) => {
        if (!r.ok) throw Error();
        return r.json();
      })
      .then((v) => {
        if (!req.signal.aborted) set(v);
      })
      .catch(() => {
        if (!req.signal.aborted) set(null);
      });
    return () => req.abort();
  }, [path, token, retry, sessions]);
  const b = sessions.find((x) => x.session_id === data?.reference?.session_id);
  const other = b?.laps.find((x) => x.number === data?.reference?.number);
  return (
    <div className="cmp">
      <label>
        {en.ref}
        <select
          aria-label={en.ref}
          value={ref}
          onChange={(ev) => {
            set(undefined);
            pick(ev.target.value);
          }}
        >
          <option value="">{en.auto}</option>
          {sessions
            .filter(
              (s) =>
                s.metadata.track_id != null &&
                s.metadata.track_id >= 0 &&
                s.metadata.track_id === session.metadata.track_id &&
                s.metadata.track_length_m === session.metadata.track_length_m,
            )
            .flatMap((s) =>
              replayLaps(s)
                .filter((l) => l.valid && l !== lap)
                .map((l) => (
                  <option
                    key={s.session_id + "-" + l.number}
                    value={"?session=" + s.session_id + "&lap=" + l.number}
                  >
                    {label(s, l)}
                  </option>
                )),
            )}
        </select>
      </label>
      {data === null ? (
        <p>
          {en.error}{" "}
          <button onClick={() => again((x) => x + 1)}>{en.retry}</button>
        </p>
      ) : !data ? (
        <p>{en.loading}</p>
      ) : (
        <>
          <p>
            {en[data.strategy]} ·{" "}
            {other?.time_ms && lap.time_ms ? (
              <strong>
                {en.finish}{" "}
                {(lap.time_ms > other.time_ms ? "+" : "") +
                  fmt((lap.time_ms - other.time_ms) / 1000, 3)}{" "}
                s
              </strong>
            ) : (
              en.none
            )}
          </p>
          {!!data.reasons.length && (
            <p>
              {data.reasons
                .map((reason) => reason.replaceAll("_", " "))
                .join(" · ")}
            </p>
          )}
          {b && other && (
            <>
              <div className="cmp-tags">
                {(
                  [
                    [session, lap],
                    [b, other],
                  ] as const
                ).map(([s, l], j) => (
                  <div className={"line" + j} key={j}>
                    {label(s, l)}
                    <br />
                    {enSectors(l)}
                  </div>
                ))}
              </div>
              {!data.eligible && <small>{en.only}</small>}
              {data.points.length > 1 ? (
                <Charts
                  key={path}
                  rows={data.points}
                  corners={data.corners ?? []}
                />
              ) : (
                <CornerBreakdown
                  corners={data.corners ?? []}
                  apexIndices={
                    new Map(
                      data.points.map(({ distance_m }, i) => [distance_m, i]),
                    )
                  }
                />
              )}
            </>
          )}
        </>
      )}
    </div>
  );
}
function enSectors(l: Lap) {
  return [1, 2, 3]
    .map((i) => {
      const ms = l.metadata[`sector${i}_ms`];
      return "S" + i + " " + (ms == null ? "—" : fmt(ms / 1000, 3));
    })
    .join(" · ");
}
export function Compare(props: Props) {
  const [open, toggle] = useState(false);
  return (
    <details
      className="cmp-panel"
      onToggle={(ev) => toggle(ev.currentTarget.open)}
    >
      <summary>{en.compare}</summary>
      {open && <Selection {...props} />}
    </details>
  );
}
