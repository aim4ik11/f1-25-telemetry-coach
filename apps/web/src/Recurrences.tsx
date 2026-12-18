import { useEffect, useState } from "react";
import type { RecurrencesResponse } from "../../../packages/contracts/recurrences";
import "./recurrences.css";

const en = {
  title: "Recurring patterns",
  explanation:
    "Repeated telemetry observations on at least three valid laps within 50 m. These signals alone cannot establish driving errors.",
  severityExplanation:
    "Typical and baseline speeds are the medians of lap minimum speeds within the same 140 m window, comparing laps with the pattern against at least three control laps without it. Score = 100 × max(0, 1 − typical / baseline) × hits / analyzed laps.",
  priority: "Priority",
  typical: "Typical minimum",
  baseline: "Baseline minimum",
  controls: "Control laps",
  window: "Window",
  score: "Score",
  unavailable: "Severity unavailable.",
  valid: "Valid laps",
  excluded: "Excluded laps",
  analyzed: "Analyzed laps",
  loading: "Analyzing session…",
  error: "Could not load recurring patterns. Check the connection.",
  retry: "Retry",
  empty: "No recurring patterns detected.",
  insufficient: "Fewer than three valid laps were analyzed.",
  corner: "Corner",
  distance: "Track distance",
  lap: "Lap",
  frequency: "analyzed laps",
  driving: "View driving analysis",
  kinds: {
    traction_loss: "Traction loss",
    oversteer: "Oversteer",
    wheelspin: "Wheelspin",
    understeer: "Understeer",
    off_track: "Surface contact",
  },
};

type Props = {
  url: string;
  token: string;
  disabled: boolean;
  selectLap: (lap: number) => void;
};

export function Recurrences({ url, token, disabled, selectLap }: Props) {
  const [open, setOpen] = useState(false);
  return (
    <section className="recurrences">
      <button
        className="recurrences-toggle"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        {en.title}
        <span aria-hidden="true">{open ? "−" : "+"}</span>
      </button>
      {open && (
        <RecurrencesContent
          key={url + token}
          url={url}
          token={token}
          disabled={disabled}
          selectLap={selectLap}
        />
      )}
    </section>
  );
}

function RecurrencesContent({ url, token, disabled, selectLap }: Props) {
  const [response, setResponse] = useState<RecurrencesResponse | null>();
  const [retry, again] = useState(0);
  useEffect(() => {
    const request = new AbortController();
    setResponse(undefined);
    fetch(url, {
      headers: { Authorization: "Bearer " + token },
      signal: request.signal,
    })
      .then((r) => {
        if (!r.ok) throw Error();
        return r.json();
      })
      .then((data: RecurrencesResponse) => {
        if (!request.signal.aborted) setResponse(data);
      })
      .catch(() => {
        if (!request.signal.aborted) setResponse(null);
      });
    return () => request.abort();
  }, [url, token, retry]);
  return (
    <div className="recurrences-content">
      <p>{en.explanation}</p>
      {response === undefined ? (
        <p role="status">{en.loading}</p>
      ) : response === null ? (
        <p role="alert">
          {en.error}{" "}
          <button onClick={() => again((v) => v + 1)}>{en.retry}</button>
        </p>
      ) : (
        <>
          <dl className="recurrences-counts">
            {[
              [en.valid, response.valid_laps],
              [en.excluded, response.excluded_laps],
              [en.analyzed, response.analyzed_laps],
            ].map(([label, count]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{count}</dd>
              </div>
            ))}
          </dl>
          {response.patterns.length === 0 && (
            <p role="status">
              {response.analyzed_laps < 3 ? en.insufficient : en.empty}
            </p>
          )}
          {response.patterns.length > 0 && <p>{en.severityExplanation}</p>}
          <ul className="recurrences-patterns">
            {response.patterns.map((pattern, index) => (
              <li
                key={index}
                className={
                  pattern.priority != null ? "recurrences-priority" : undefined
                }
              >
                <h3>
                  {pattern.priority != null && (
                    <span className="recurrences-priority-label">
                      {en.priority} {pattern.priority}
                    </span>
                  )}
                  {en.kinds[pattern.kind]} ·{" "}
                  {pattern.corner_id === null
                    ? en.distance
                    : `${en.corner} ${pattern.corner_id}`}
                  {` · ${pattern.hits.length}/${response.analyzed_laps} ${en.frequency}`}
                </h3>
                {pattern.severity ? (
                  <dl className="recurrences-severity">
                    {[
                      [
                        en.typical,
                        `${pattern.severity.typical_kmh.toFixed(1)} km/h`,
                      ],
                      [
                        en.baseline,
                        `${pattern.severity.baseline_kmh.toFixed(1)} km/h`,
                      ],
                      [en.controls, pattern.severity.controls],
                      [
                        en.window,
                        `${Math.round(pattern.severity.start_m)}–${Math.round(pattern.severity.end_m)} m`,
                      ],
                      [en.score, pattern.severity.score.toFixed(2)],
                    ].map(([label, value]) => (
                      <div key={label}>
                        <dt>{label}</dt>
                        <dd>{value}</dd>
                      </div>
                    ))}
                  </dl>
                ) : (
                  <p>{en.unavailable}</p>
                )}
                <ul className="recurrences-hits">
                  {pattern.hits.map((hit, hitIndex) => (
                    <li key={hitIndex}>
                      <button
                        disabled={disabled}
                        onClick={() => selectLap(hit.lap)}
                        aria-label={`${en.driving} · ${en.lap} ${hit.lap} · ${Math.round(hit.distance_m)} m`}
                      >
                        {en.lap} {hit.lap} · {Math.round(hit.distance_m)} m
                      </button>
                    </li>
                  ))}
                </ul>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
