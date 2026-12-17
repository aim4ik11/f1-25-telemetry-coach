import "@fontsource/barlow-condensed/600.css";
import { useMemo } from "react";
import { Activity, MapPin, Timer, Flag } from "lucide-react";
import type {
  Sample,
  Session,
  Lap,
} from "../../../packages/contracts/dashboard";
import { nearest, fmt, clock, circuit, isPoint, dash } from "./data";
import { en as t } from "./en";
import "./panels.css";
type Props = {
  samples: Sample[];
  index: number;
  meta: Session["metadata"];
  lap?: Lap;
  best?: Lap;
  live: boolean;
  elapsed: number;
  seek: (index: number) => void;
  referenceSamples?: Sample[];
};
const colors = ["#ae92ff", "#42dbea", "#ffca60"];
const channels = [
  ["speed_kmh", t.speed, 370, "#54ceff"],
  ["throttle", t.throttle, 1, "#bcf94b"],
  ["brake", t.brake, 1, "#ff656c"],
] as const;
const pct = (v?: number) => (v == null ? dash : fmt(v * 100) + "%");
function Instruments({ s }: { s: Sample }) {
  return (
    <section className="instruments">
      <div className="rev">
        {Array.from({ length: 28 }, (_, i) => (
          <i
            key={i}
            style={{
              background:
                s.rpm != null && i < s.rpm / 500
                  ? i < 20
                    ? "#bcf94b"
                    : i < 24
                      ? "#ffd864"
                      : "#ff616a"
                  : undefined,
            }}
          />
        ))}
      </div>
      <div className="pair">
        <span>{fmt(s.rpm)} RPM</span>
        <strong style={{ color: s.drs ? "#bcf94b" : undefined }}>
          DRS {s.drs == null ? dash : s.drs ? "ON" : "OFF"}
        </strong>
      </div>
      <div className="speedRead">
        <b>{fmt(s.speed_kmh)}</b> km/h{" "}
        <div>
          {s.gear === -1 ? "R" : s.gear === 0 ? "N" : fmt(s.gear)}
          <small>{t.gear}</small>
        </div>
      </div>
      {(["throttle", "brake", "steer"] as const).map((k, i) => {
        const v = s[k];
        return (
          <div className="pedal" key={k}>
            <div className="pair">
              {t[k]}
              <b>{pct(v)}</b>
            </div>
            <div className={i === 2 ? "centered" : ""}>
              {v != null && (
                <i
                  style={{
                    background: ["#bcf94b", "#ff656c", "#e5ebf5"][i],
                    left: i === 2 ? Math.min(50, 50 + 50 * v) + "%" : 0,
                    width: Math.abs(v) * (i === 2 ? 50 : 100) + "%",
                  }}
                />
              )}
            </div>
          </div>
        );
      })}
    </section>
  );
}
function MapPanel({ samples, index, meta, lap, live }: Props) {
  const s = samples[index];
  const map = useMemo(() => circuit(samples), [samples]);
  const paths = useMemo(() => {
    const d = ["", "", ""];
    let previousSector = -1;
    map?.points.forEach(({ xy, d: dist, cut }) => {
      const k =
        dist == null
          ? 0
          : dist >= (meta.sector3_start_m ?? Infinity)
            ? 2
            : dist >= (meta.sector2_start_m ?? Infinity)
              ? 1
              : 0;
      const point = xy.map((n) => n.toFixed(1)).join(",");
      d[k] += (cut || previousSector !== k ? " M" : " L") + point;
      previousSector = k;
    });
    return d;
  }, [map, meta.sector2_start_m, meta.sector3_start_m]);
  const car = map && isPoint(s) ? map.project(s) : null;
  return (
    <section className="trackPanel">
      <div className="pair">
        <h3>
          <MapPin />
          {t.position}
        </h3>
        {fmt(s.distance_m)} m
      </div>
      {map ? (
        <svg viewBox="0 0 520 240" className="circuit">
          {paths.map((d, i) => (
            <path
              key={i}
              d={d}
              stroke={colors[i]}
              strokeWidth="5"
              strokeLinecap="round"
              strokeLinejoin="round"
              fill="none"
            />
          ))}
          {!live && Math.abs(map.points[0].d ?? Infinity) < 20 && (
            <Flag
              x={map.points[0].xy[0] - 5}
              y={map.points[0].xy[1] - 22}
              size={19}
              fill="white"
            />
          )}
          {car && (
            <g transform={"translate(" + car.join(" ") + ")"}>
              <circle r="19" fill="#bcf94b44" />
              <circle r="9" stroke="#101214" strokeWidth="3" fill="#bcf94b" />
            </g>
          )}
        </svg>
      ) : (
        <p>{t.noMap}</p>
      )}
      <div className="splits">
        {colors.map((color, i) => (
          <div key={i} style={{ borderColor: color }}>
            <span style={{ color }}>S{i + 1}</span>{" "}
            {fmt(
              lap?.metadata[`sector${i + 1}_ms`] == null
                ? undefined
                : lap.metadata[`sector${i + 1}_ms`]! / 1000,
              3,
            )}
          </div>
        ))}
      </div>
    </section>
  );
}
function Timing({
  samples,
  index,
  best,
  elapsed,
  referenceSamples: ref,
  live,
}: Props) {
  const s = samples[index];
  const delta = useMemo(() => {
    if (!live) {
      if (!ref?.length || s.distance_m == null) return;
      const row = ref[nearest(ref, "distance_m", s.distance_m)];
      return row.delta_ms != null &&
        row.distance_m != null &&
        Math.abs(row.distance_m - s.distance_m) <= 0.5
        ? row.delta_ms / 1000
        : undefined;
    }
    if (
      !Number.isFinite(elapsed) ||
      !ref?.length ||
      !best?.time_ms ||
      s.distance_m == null
    )
      return;
    const i = ref.findIndex(
      (r) => r.distance_m != null && r.distance_m >= s.distance_m!,
    );
    if (i <= 0) return;
    const a = ref[i - 1],
      b = ref[i],
      span = ref.at(-1)!.session_time_s - ref[0].session_time_s;
    if (a.distance_m == null || b.distance_m! <= a.distance_m || span <= 0)
      return;
    const ratio =
      (s.distance_m - a.distance_m) / (b.distance_m! - a.distance_m);
    return (
      (elapsed -
        (best.time_ms *
          (a.session_time_s -
            ref[0].session_time_s +
            ratio * (b.session_time_s - a.session_time_s))) /
          span) /
      1000
    );
  }, [s, elapsed, best, ref, live]);
  return (
    <section className="timing">
      <h3>
        <Timer />
        {t.timing}
      </h3>
      <div className="timer" title={live ? "" : t.approx}>
        {clock(elapsed)}
      </div>
      <div className="pair">
        {t.best}
        <b>{clock(best?.time_ms)}</b>
      </div>
      <div className="pair">
        {t.delta}
        <b
          style={{
            color: delta == null ? "" : delta > 0 ? "#ff7379" : "#bcf94b",
          }}
        >
          {delta != null && ref?.[0]?.estimated === 1 ? "≈ " : ""}
          {delta == null ? dash : (delta > 0 ? "+" : "") + fmt(delta, 3)}
        </b>
      </div>
      <div className="temps">
        {t.tyres}
        <div>
          {["fl", "fr", "rl", "rr"].map((k) => (
            <div key={k}>
              {k.toUpperCase()}
              <b>{fmt(s["tyre_surface_" + k + "_c"])}°</b>
            </div>
          ))}
        </div>
      </div>
      <div className="pair">
        {t.lateral}
        <b>{fmt(s.lateral_g, 2)} G</b>
      </div>
      <div className="pair">
        {t.longitudinal}
        <b>{fmt(s.longitudinal_g, 2)} G</b>
      </div>
    </section>
  );
}
function Graph({
  samples,
  index,
  seek,
  live,
  referenceSamples: ref,
  meta,
}: Props) {
  const s = samples[index],
    n = Math.max(1, samples.length - 1);
  const length = meta.track_length_m;
  const byDistance = useMemo(
    () =>
      !live &&
      !!length &&
      samples.every(
        (a, i) =>
          a.distance_m != null &&
          a.distance_m >= 0 &&
          (!i || a.distance_m >= samples[i - 1].distance_m!),
      ),
    [samples, length, live],
  );
  const curves = useMemo(
    () =>
      channels.map(([key, , max]) => {
        function line(a: Sample[]) {
          let pen = false;
          return a
            .map((p, i) => {
              if (p[key] == null || (byDistance && p.distance_m == null)) {
                pen = false;
                return "";
              }
              const cmd =
                pen &&
                (!byDistance ||
                  Math.abs(p.distance_m! - a[i - 1].distance_m!) <= 15)
                  ? "L"
                  : "M";
              pen = true;
              return (
                cmd +
                ((byDistance ? p.distance_m! / length! : i / n) * 1000).toFixed(
                  2,
                ) +
                " " +
                (97 - (94 * p[key]!) / max).toFixed(2)
              );
            })
            .join(" ");
        }
        return [line(samples), byDistance && ref ? line(ref) : ""];
      }),
    [samples, ref, n, length, byDistance],
  );
  const x = byDistance ? s.distance_m! / length! : index / n;
  return (
    <section className="graphs">
      <div className="pair">
        <h3>
          <Activity />
          {t.telemetry}
        </h3>
        {live ? t.previous : byDistance ? t.distance + " · m" : t.time + " · s"}
        {byDistance && ref?.length ? "  ·  ╌ " + t.reference : ""}
      </div>
      <div
        className="plot"
        onPointerDown={(e) => {
          if (live) return;
          const rect = e.currentTarget.getBoundingClientRect(),
            pos = (e.clientX - rect.left) / rect.width;
          const i = byDistance
            ? samples.findIndex((a) => a.distance_m! >= pos * length!)
            : Math.round(pos * n);
          seek(i < 0 ? n : Math.min(samples.length - 1, i));
        }}
      >
        {channels.map(([key, label, max, color], i) => (
          <div className="trace" key={key}>
            <div>
              {label}
              <b style={{ color }}>
                {max === 1 ? pct(s[key]) : fmt(s[key]) + " km/h"}
              </b>
            </div>
            <svg viewBox="0 0 1000 100" preserveAspectRatio="none">
              {curves[i].map((d, j) => (
                <path
                  key={j}
                  stroke={j ? "#8993a5" : color}
                  strokeDasharray={j ? "4 4" : ""}
                  fill="none"
                  strokeWidth={j ? 1 : 1.75}
                  vectorEffect="non-scaling-stroke"
                  d={d}
                />
              ))}
            </svg>
          </div>
        ))}
        <i style={{ left: x * 100 + "%" }} />
        <div className="axis">
          {Array.from({ length: 9 }, (_, i) => (
            <span key={i}>
              {fmt(
                ((byDistance
                  ? length!
                  : samples[n]?.session_time_s - samples[0].session_time_s ||
                    0) *
                  i) /
                  8,
              )}
            </span>
          ))}
        </div>
      </div>
    </section>
  );
}
export function Panels(props: Props) {
  const s = props.samples[props.index];
  return s ? (
    <div className="panels" data-frame={s.overall_frame}>
      <Instruments s={s} />
      <MapPanel {...props} />
      <Timing {...props} />
      <Graph {...props} />
    </div>
  ) : null;
}
