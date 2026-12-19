import { useEffect, useState } from "react";
import type {
  CornerCoverage,
  RecurrenceKind,
  RecurrencesResponse,
} from "../../../packages/contracts/recurrences";
import "./recurrences.css";

const en = {
  title: "Recurring patterns",
  rankingTitle: "Valid-lap recurring patterns",
  coverageTitle: "All-attempt corner coverage",
  coverageExplanation:
    "Only fully measured corners count, including on unfinished laps, invalid laps and laps with gaps. Observation counts use distinct laps. Skipped laps have insufficient coverage for this corner.",
  coverageMissing: "Corner coverage unavailable.",
  coverageEmpty: "No mapped corners available.",
  passes: "Observed passes",
  filterLap: "Filter passes by lap",
  allLaps: "All laps",
  skippedReason: "Insufficient corner coverage",
  skipped: "Skipped laps",
  noSkipped: "None",
  noRepeat: "No repeated observations.",
  incomplete: "Unfinished",
  carriedTitle: "Confirmed penalty carryovers (source → affected lap)",
  carried: "Game penalty carried from lap",
  noEvents: "No observations detected",
  status: {
    valid: "Valid",
    invalid: "Invalid",
    gap: "Gap",
    invalid_gap: "Invalid with gap",
  },
  invalidation: {
    none: "No invalidation observed",
    before: "Invalidated before corner",
    during: "Invalidated during corner",
    after: "Invalidated after corner",
    at_start: "Invalid from lap start",
    unknown: "Invalidation timing unknown",
  },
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
      {response === undefined ? (
        <p role="status">{en.loading}</p>
      ) : response === null ? (
        <p role="alert">
          {en.error}{" "}
          <button onClick={() => again((v) => v + 1)}>{en.retry}</button>
        </p>
      ) : (
        <>
          <h3>{en.rankingTitle}</h3>
          <p>{en.explanation}</p>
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
          {!!response.carried_laps?.length && (
            <p>
              {en.carriedTitle} ·{" "}
              {response.carried_laps
                .map((lap) => [lap - 1, lap].join(" → "))
                .join(", ")}
            </p>
          )}
          <Coverage coverage={response.coverage} />
        </>
      )}
    </div>
  );
}

function eventLabel(kind: string) {
  return en.kinds[kind as RecurrenceKind] ?? kind;
}

function Coverage({ coverage }: { coverage?: CornerCoverage[] }) {
  const [lapFilter, setLapFilter] = useState("");
  const laps = [
    ...new Set(
      coverage?.flatMap((corner) => [
        ...corner.passes.map((pass) => pass.lap),
        ...corner.skipped_laps,
      ]),
    ),
  ].sort((a, b) => a - b);
  return (
    <section className="recurrences-coverage">
      <h3>{en.coverageTitle}</h3>
      <p>{en.coverageExplanation}</p>
      {laps.length > 0 && (
        <label className="recurrences-filter">
          {en.filterLap}
          <select
            value={lapFilter}
            onChange={(event) => setLapFilter(event.target.value)}
          >
            <option value="">{en.allLaps}</option>
            {laps.map((lap) => (
              <option key={lap} value={lap}>
                {en.lap} {lap}
              </option>
            ))}
          </select>
        </label>
      )}
      {coverage === undefined ? (
        <p role="status">{en.coverageMissing}</p>
      ) : coverage.length === 0 ? (
        <p role="status">{en.coverageEmpty}</p>
      ) : (
        coverage.map((corner) => {
          const eventLaps = new Map<string, Set<number>>();
          for (const pass of corner.passes) {
            for (const event of pass.events) {
              const laps = eventLaps.get(event) ?? new Set<number>();
              laps.add(pass.lap);
              eventLaps.set(event, laps);
            }
          }
          const repeats = [...eventLaps].filter(([, laps]) => laps.size >= 3);
          const selectedPasses = corner.passes.filter(
            (pass) => !lapFilter || pass.lap === Number(lapFilter),
          );
          const skipped = corner.skipped_laps.filter(
            (lap) => !lapFilter || lap === Number(lapFilter),
          );
          return (
            <details
              className="recurrences-corner"
              key={`${corner.corner_id}-${lapFilter}`}
              open={lapFilter ? true : undefined}
            >
              <summary>
                <strong>
                  {en.corner} {corner.corner_id}
                </strong>
                <span>
                  {en.passes}: {corner.passes.length} · {en.skipped}:{" "}
                  {corner.skipped_laps.length}
                </span>
                <span>
                  {repeats.length
                    ? repeats
                        .map(
                          ([kind, laps]) =>
                            `${eventLabel(kind)} · ${laps.size}/${corner.passes.length} ${en.frequency}`,
                        )
                        .join(" / ")
                    : en.noRepeat}
                </span>
              </summary>
              <ul className="recurrences-passes">
                {selectedPasses.map((pass) => (
                  <li key={pass.lap}>
                    <strong>
                      {en.lap} {pass.lap} ·{" "}
                      {pass.incomplete
                        ? [
                            en.incomplete,
                            ...(pass.status === "valid"
                              ? []
                              : [en.status[pass.status]]),
                          ].join(" · ")
                        : en.status[pass.status]}
                    </strong>
                    <span>{en.invalidation[pass.invalidation]}</span>
                    {pass.carry_from != null && (
                      <span>
                        {en.carried} {pass.carry_from}
                      </span>
                    )}
                    <span>
                      {pass.events.length
                        ? [...new Set(pass.events)].map(eventLabel).join(", ")
                        : en.noEvents}
                    </span>
                  </li>
                ))}
              </ul>
              <p>
                {en.skipped}:{" "}
                {skipped.length
                  ? `${skipped.join(", ")} · ${en.skippedReason}`
                  : en.noSkipped}
              </p>
            </details>
          );
        })
      )}
    </section>
  );
}
