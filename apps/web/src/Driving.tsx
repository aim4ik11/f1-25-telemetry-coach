import { useEffect, useRef, useState } from "react";
import "./driving.css";

const en = {
  title: "Driving analysis",
  breakdown: "Individual observations",
  loading: "Analysing lap…",
  error: "Could not load driving analysis. Check the recording and connection.",
  retry: "Retry",
  missing: "Unavailable telemetry",
  empty: "No driving events detected.",
  timeline: "Driving events by lap distance",
  replay: "Replay event",
  types: {
    wheelspin: "Wheelspin",
    oversteer: "Oversteer",
    understeer: "Understeer",
    countersteer: "Countersteer (possible correction)",
    off_track: "Surface contact",
    traction_loss: "Traction loss",
  },
  confidence: {
    low: "Low confidence",
    medium: "Medium confidence",
    high: "High confidence",
  },
  channels: {
    distance_m: "Distance (m)",
    current_lap_ms: "Lap time (ms)",
    speed_kmh: "Speed (km/h)",
    throttle: "Throttle (0–1)",
    steer: "Steering (−1 to 1)",
    brake: "Brake (0–1)",
    slip_ratio_rl: "Rear left slip ratio",
    slip_ratio_rr: "Rear right slip ratio",
    slip_angle_fl_rad: "Front left slip angle (rad)",
    slip_angle_fr_rad: "Front right slip angle (rad)",
    slip_angle_rl_rad: "Rear left slip angle (rad)",
    slip_angle_rr_rad: "Rear right slip angle (rad)",
    front_slip_angle_rad: "Front slip angle (rad)",
    rear_slip_angle_rad: "Rear slip angle (rad)",
    rear_slip_angle_peak_rad: "Peak rear slip angle (rad)",
    rear_slip_angle_settled_rad: "Settled rear slip angle (rad)",
    surface_fl: "Front left surface code",
    surface_fr: "Front right surface code",
    surface_rl: "Rear left surface code",
    surface_rr: "Rear right surface code",
    off_surface_wheels: "Wheels off the racing surface",
  },
  facts: {
    slip_ratio_rl: "Peak rear left slip ratio",
    slip_ratio_rr: "Peak rear right slip ratio",
    throttle_min_after_slide: "Minimum throttle after slide",
  },
};
type Event = {
  types: string[];
  start_m: number;
  end_m: number;
  start_ms: number;
  end_ms: number;
  confidence: string;
  facts: Record<string, number>;
  caution: string;
};
type Analysis = {
  events: (Event & { observations: Event[] })[];
  missing: string[];
};
type Props = {
  url: string;
  token: string;
  trackLength?: number;
  evidenceRequest?: number;
  replay: (startMs: number) => void;
};

const factLabels = { ...en.channels, ...en.facts };
const metres = (value: number) => Math.round(value) + " m";
const name = (labels: Record<string, string>, key: string) =>
  Object.hasOwn(labels, key) ? labels[key] : key.replaceAll("_", " ");
const eventName = (event: Event) =>
  event.types.map((type) => name(en.types, type)).join(" · ");
const distance = (event: Event) =>
  metres(event.start_m) + " → " + metres(event.end_m);
const keyFor = (event: Event) => event.start_ms + ":" + event.end_ms;
function factValue(channel: string, value: number) {
  return Object.hasOwn(en.facts, channel)
    ? Number((value * 100).toFixed(1)) + "%"
    : Number(value.toFixed(3));
}

function Timeline({
  events,
  trackLength,
  replay,
}: Pick<Props, "trackLength" | "replay"> & { events: Event[] }) {
  const end = events.reduce(
    (last, event) => Math.max(last, event.end_m),
    Math.max(1, trackLength ?? 0),
  );
  return (
    <div role="group" aria-label={en.timeline}>
      <div className="driving-timeline">
        {events.map((event) => {
          const left = Math.max(0, (event.start_m / end) * 100);
          const right = Math.max(left, (event.end_m / end) * 100);
          return (
            <button
              key={keyFor(event)}
              type="button"
              style={{
                left: "min(" + left + "%, calc(100% - 6px))",
                width: right - left + "%",
              }}
              aria-label={
                en.replay + " · " + eventName(event) + " · " + distance(event)
              }
              onClick={() => replay(event.start_ms)}
            />
          );
        })}
      </div>
      <div className="driving-axis">
        <span>{metres(0)}</span>
        <span>{metres(end)}</span>
      </div>
    </div>
  );
}

function EventDetails({
  event,
  replay,
}: {
  event: Event;
  replay: Props["replay"];
}) {
  return (
    <>
      {" "}
      <button type="button" onClick={() => replay(event.start_ms)}>
        <strong>{eventName(event)}</strong>
        <span>{en.replay}</span>
      </button>
      <p>
        {distance(event)} · {(event.start_ms / 1000).toFixed(2)} →{" "}
        {(event.end_ms / 1000).toFixed(2)} s (
        {((event.end_ms - event.start_ms) / 1000).toFixed(2)} s) ·{" "}
        {name(en.confidence, event.confidence)}
      </p>
      {Object.keys(event.facts).length > 0 && (
        <dl>
          {Object.entries(event.facts).map(([channel, value]) => (
            <div key={channel}>
              <dt>{name(factLabels, channel)}</dt>
              <dd>{factValue(channel, value)}</dd>
            </div>
          ))}
        </dl>
      )}
      {event.caution && <p>{event.caution}</p>}
    </>
  );
}
function Observations({ url, token, trackLength, replay }: Props) {
  const [analysis, setAnalysis] = useState<Analysis | null>();
  const [attempt, retry] = useState(0);
  useEffect(() => {
    const request = new AbortController();
    fetch(url, {
      headers: { Authorization: "Bearer " + token },
      signal: request.signal,
    })
      .then(async (response) => {
        if (!response.ok) throw Error();
        return (await response.json()) as Analysis;
      })
      .then((data) => {
        if (!request.signal.aborted) setAnalysis(data);
      })
      .catch(() => {
        if (!request.signal.aborted) setAnalysis(null);
      });
    return () => request.abort();
  }, [url, token, attempt]);

  if (analysis === undefined) return <p role="status">{en.loading}</p>;
  if (analysis === null)
    return (
      <div className="driving-error">
        <p role="status">{en.error}</p>
        <button
          type="button"
          onClick={() => {
            setAnalysis(undefined);
            retry((value) => value + 1);
          }}
        >
          {en.retry}
        </button>
      </div>
    );

  const { events, missing } = analysis;
  return (
    <>
      {missing.length > 0 && (
        <p>
          <strong>{en.missing}</strong> ·{" "}
          {missing.map((channel) => name(en.channels, channel)).join(", ")}
        </p>
      )}
      {events.length === 0 ? (
        <p role="status">{en.empty}</p>
      ) : (
        <>
          <Timeline events={events} trackLength={trackLength} replay={replay} />
          <ul className="driving-events">
            {events.map((event) => (
              <li className="driving-event" key={keyFor(event)}>
                <EventDetails event={event} replay={replay} />
                {event.observations.length > 1 && (
                  <details className="driving-breakdown">
                    <summary>
                      {en.breakdown} ({event.observations.length})
                    </summary>
                    {event.observations.map((obs) => (
                      <div key={eventName(obs) + keyFor(obs)}>
                        <EventDetails event={obs} replay={replay} />
                      </div>
                    ))}
                  </details>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

export function Driving(props: Props) {
  const [open, setOpen] = useState(false);
  const details = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (!props.evidenceRequest || !details.current) return;
    details.current.open = true;
    setOpen(true);
    details.current.scrollIntoView({ block: "start" });
    details.current.querySelector("summary")?.focus({ preventScroll: true });
  }, [props.evidenceRequest]);
  return (
    <details
      className="driving"
      ref={details}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>{en.title}</summary>
      {open && <Observations key={props.url + "#" + props.token} {...props} />}
    </details>
  );
}
