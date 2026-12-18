import { Annotations } from "./Annotations";
import { Compare } from "./Compare";
import { Driving } from "./Driving";
import { Recurrences } from "./Recurrences";
import { Exchange } from "./Exchange";
import { useEffect, useState } from "react";
import type {
  Lap,
  Session,
  Sample,
} from "../../../packages/contracts/dashboard";
import {
  singleAttempt,
  clock,
  fmt,
  mode,
  track,
  ranked,
  replayLaps,
} from "./data";
import "./history.css";

const en = {
  imported: "Imported",
  annotations: "Label corners",
  session: "Session goal",
  lap: "Lap goal",
  valid: "Valid",
  invalid: "Invalid",
  incomplete: "Incomplete",
  pit: "Pit",
  best: "Best",
  mean: "Average",
  timed: "Timed",
  replay: "Replay",
  failed: "Could not save goal. Try again.",
  pending: "Saving…",
  saved: "Saved",
  open: "Goals can be edited after the session.",
  empty: "No laps recorded.",
  fuel: "Fuel · kg",
  charge: "ERS store · MJ",
  deploy: "Deployed · MJ",
  recover: "Recovered K / H · MJ",
  missing: "— unavailable in this recording",
  partial: "Partial ERS counters",
  tyres: "Tyres · start → end",
  surface: "Surface °C",
  inner: "Inner °C",
  pressure: "Pressure psi",
  error: "Could not load tyre channels.",
  retry: "Retry",
  loading: "Loading…",
  boundary: "Cannot isolate one lap. Tyre and energy changes are unavailable.",
  gap: "Incomplete telemetry",
  noTime: "No recorded lap time",
  few: "Too few samples",
  lapTitle: "Lap",
  time: "Time",
  status: "Status",
  compound: "Tyre",
  age: "Tyre age · laps",
  sectors: ["S1", "S2", "S3"],
};
const goals = {
  unknown: "Unspecified",
  push: "Push",
  qualifying: "Qualifying",
  race_pace: "Race pace",
  tyre_management: "Tyre management",
  energy_management: "Energy management",
  consistency: "Consistency",
  free_practice: "Free practice",
};
const compounds: Record<number, string> = {
  16: "Soft",
  17: "Medium",
  18: "Hard",
  7: "Intermediate",
  8: "Wet",
};
function tyre(l: Lap) {
  const m = l.metadata,
    v = m.visual_compound ?? m.conditions_start?.visual_compound;
  return compounds[v ?? -1] ?? (m.compound == null ? "—" : "#" + m.compound);
}
function Tyres({ url, token }: { url: string; token: string }) {
  const [rows, set] = useState<Sample[] | null>();
  const [retry, again] = useState(0);
  useEffect(() => {
    const request = new AbortController();
    set(undefined);
    fetch(url, {
      headers: { Authorization: "Bearer " + token },
      signal: request.signal,
    })
      .then((r) => {
        if (!r.ok) throw Error();
        return r.json();
      })
      .then((data: Sample[]) => {
        if (!request.signal.aborted) set([data[0], data[data.length - 1]]);
      })
      .catch(() => {
        if (!request.signal.aborted) set(null);
      });
    return () => request.abort();
  }, [url, token, retry]);
  if (!rows)
    return rows === null ? (
      <p>
        {en.error}{" "}
        <button onClick={() => again((v) => v + 1)}>{en.retry}</button>
      </p>
    ) : (
      <p>{en.loading}</p>
    );
  return (
    <table>
      <caption>{en.tyres}</caption>
      <thead>
        <tr>
          <th />
          <th>{en.surface}</th>
          <th>{en.inner}</th>
          <th>{en.pressure}</th>
        </tr>
      </thead>
      <tbody>
        {["fl", "fr", "rl", "rr"].map((w) => (
          <tr key={w}>
            <th>{w.toUpperCase()}</th>
            {[
              "tyre_surface_" + w + "_c",
              "tyre_inner_" + w + "_c",
              "pressure_" + w + "_psi",
            ].map((k) => (
              <td key={k}>
                {rows
                  .map((r) => fmt(r?.[k], k.startsWith("pressure") ? 1 : 0))
                  .join(" → ")}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
function status(l: Lap) {
  if (l.reasons.includes("pit")) return en.pit;
  return !l.time_ms
    ? en.incomplete
    : l.valid
      ? en.valid
      : l.sporting_valid === false
        ? en.invalid
        : l.telemetry_complete === false
          ? en.gap
          : en.invalid;
}
const mj = (value?: number | null) =>
  fmt(value == null ? null : value / 1e6, 3);
type Props = {
  sessions: Session[];
  token: string;
  replay: (id: number, lap: number, startMs?: number) => void;
  updated: (s: Session) => void;
};
export function History({ sessions, token, replay, updated }: Props) {
  const [annotating, setAnnotating] = useState(false);
  const [annotationRefs, setAnnotationRefs] = useState<Record<string, string>>(
    {},
  );
  const [id, choose] = useState<number>();
  const [number, pick] = useState<number>();
  const [evidenceRequest, requestEvidence] = useState(0);
  const [message, notify] = useState("");
  const s = sessions.find((x) => x.session_id === id) ?? sessions[0],
    m = s.metadata;
  const l =
    s.laps.find((x) => x.number === number) ?? ranked(s)[0] ?? s.laps[0];
  const path = "/api/sessions/" + s.session_id;
  const annotationScope = JSON.stringify([
    s.profile,
    m.track_id,
    m.track_length_m,
  ]);
  const annotationRef = annotationRefs[annotationScope] ?? "";
  const annotationCandidates = sessions
    .filter(
      (other) =>
        !other.metadata.imported &&
        other.profile === s.profile &&
        other.metadata.device === m.device &&
        m.track_id != null &&
        m.track_id >= 0 &&
        other.metadata.track_id === m.track_id &&
        other.metadata.track_length_m === m.track_length_m,
    )
    .flatMap((other) =>
      ranked(other)
        .filter(
          (candidate) =>
            (other.session_id !== s.session_id ||
              candidate.number !== l?.number) &&
            ["push", "qualifying"].includes(
              candidate.metadata.goal ?? other.metadata.goal ?? "",
            ),
        )
        .map((candidate) => ({
          value: `?session=${other.session_id}&lap=${candidate.number}`,
          label: `#${other.session_id} · ${en.lapTitle} ${candidate.number} · ${clock(candidate.time_ms)}`,
        })),
    );
  const energy = l?.metadata.energy;
  const canReplay = l != null && replayLaps(s).includes(l);
  const busy = message === en.pending;
  async function save(goal: string, lap?: number) {
    notify(en.pending);
    try {
      const r = await fetch(path + "/goal", {
        method: "PATCH",
        headers: {
          Authorization: "Bearer " + token,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ goal, lap }),
      });
      if (!r.ok) throw Error();
      updated(await r.json());
      notify(en.saved);
    } catch {
      notify(en.failed);
    }
  }
  function goal(label: string, value?: string, lap?: number) {
    return (
      <label>
        {label}
        <select
          aria-label={label}
          disabled={!m.reason || !!m.imported || busy}
          value={value ?? "unknown"}
          onChange={(ev) => save(ev.target.value, lap)}
        >
          {Object.entries(goals).map(([v, name]) => (
            <option key={v} value={v}>
              {name}
            </option>
          ))}
        </select>
      </label>
    );
  }
  const reasons = l
    ? [
        ...new Set([
          ...l.reasons.map((x) => x.replaceAll("_", " ")),
          ...(!l.time_ms ? [en.noTime] : []),
          ...(l.telemetry_complete === false ? [en.gap] : []),
          ...(l.sample_count < 2 ? [en.few] : []),
        ]),
      ]
    : [];
  return (
    <div className="hist">
      <aside className="hist-list">
        {sessions.map((x) => (
          <button
            key={x.session_id}
            aria-pressed={x === s}
            disabled={busy}
            onClick={() => {
              choose(x.session_id);
              pick(undefined);
              requestEvidence(0);
              notify("");
            }}
          >
            <b>
              {track(x.metadata)} · #{x.session_id}
            </b>
            <span>
              {mode(x.metadata)}
              {x.metadata.imported ? " · " + en.imported : ""}
            </span>
            <strong>{clock(x.stats?.best_ms)}</strong>
          </button>
        ))}
      </aside>
      <div className="hist-body">
        <section>
          <div className="hist-top">
            <div>
              <h2>
                {track(m)} · {mode(m)}
              </h2>
              <small>
                {[s.profile, m.platform, m.device, m.model, s.hz + " Hz"]
                  .filter(Boolean)
                  .join(" · ")}
              </small>
            </div>
            {goal(en.session, m.goal)}
            {m.reason && !m.imported && (
              <Exchange token={token} session={s.session_id} />
            )}
          </div>
          <small role="status">{m.reason ? message : en.open}</small>
          <div className="hist-stats">
            {[
              [en.timed, s.stats?.completed],
              [en.valid, s.stats?.valid],
              [en.best, clock(s.stats?.best_ms)],
              [en.mean, clock(s.stats?.mean_ms)],
            ].map(([label, v]) => (
              <div key={label}>
                {label}
                <strong>{v ?? "—"}</strong>
              </div>
            ))}
          </div>
          <div className="hist-laps">
            <div>
              {[
                en.lapTitle,
                en.time,
                ...en.sectors,
                en.compound,
                en.status,
              ].map((x) => (
                <span key={x}>{x}</span>
              ))}
            </div>
            {s.laps.map((x) => (
              <button
                key={x.number}
                disabled={busy}
                aria-pressed={x === l}
                onClick={() => {
                  choose(s.session_id);
                  pick(x.number);
                  requestEvidence(0);
                  notify("");
                }}
              >
                <b>{x.number}</b>
                <strong>{clock(x.time_ms)}</strong>
                {[1, 2, 3].map((i) => (
                  <span key={i}>
                    {x.metadata[`sector${i}_ms`] == null
                      ? "—"
                      : fmt(Number(x.metadata[`sector${i}_ms`]) / 1000, 3)}
                  </span>
                ))}
                <span>{tyre(x)}</span>
                <span>{status(x)}</span>
              </button>
            ))}
            {!l && en.empty}
          </div>
        </section>
        <Recurrences
          key={path}
          url={path + "/recurrences"}
          token={token}
          disabled={busy}
          selectLap={(lap) => {
            choose(s.session_id);
            pick(lap);
            requestEvidence((request) => request + 1);
            setAnnotating(false);
            notify("");
          }}
        />
        {l && (
          <section>
            <div className="hist-top">
              <h2>
                {en.lapTitle} {l.number}
              </h2>
              {goal(en.lap, l.metadata.goal, l.number)}
              {m.reason && !m.imported && (
                <Exchange token={token} session={s.session_id} lap={l.number} />
              )}
              <button
                className="hist-play"
                disabled={!canReplay || busy}
                onClick={() => replay(s.session_id, l.number)}
              >
                {en.replay}
              </button>
            </div>
            {l.valid && (
              <button
                className="annotation-open"
                onClick={() => setAnnotating(true)}
              >
                {en.annotations}
              </button>
            )}
            {l.valid && annotating && (
              <Annotations
                key={"annotations-" + path + "/" + l.number}
                url={path + "/laps/" + l.number + "/annotations"}
                token={token}
                reference={annotationRef}
                candidates={annotationCandidates}
                selectReference={(value) =>
                  setAnnotationRefs((refs) => ({
                    ...refs,
                    [annotationScope]: value,
                  }))
                }
                close={() => setAnnotating(false)}
              />
            )}
            {l.valid && (
              <Compare
                key={path + "/" + l.number}
                sessions={sessions}
                session={s}
                lap={l}
                token={token}
              />
            )}
            {canReplay && (
              <Driving
                key={"driving-" + path + "/" + l.number}
                url={path + "/laps/" + l.number + "/driving"}
                token={token}
                trackLength={m.track_length_m}
                evidenceRequest={evidenceRequest}
                replay={(startMs) => replay(s.session_id, l.number, startMs)}
              />
            )}
            {!singleAttempt(l) && <p>{en.boundary}</p>}
            {reasons.length > 0 && <p>{reasons.join(" · ")}</p>}
            <div className="hist-details">
              <div>
                <p>
                  {en.fuel}
                  <b>
                    {fmt(energy?.fuel_start_kg, 2)} →{" "}
                    {fmt(energy?.fuel_end_kg, 2)}
                  </b>
                </p>
                <p>
                  {en.charge}
                  <b>
                    {mj(energy?.ers_start_j)} → {mj(energy?.ers_end_j)}
                  </b>
                </p>
                <p>
                  {en.deploy}
                  <b>{mj(energy?.ers_deployed_j)}</b>
                </p>
                <p>
                  {en.recover}
                  <b>
                    {mj(energy?.ers_harvested_mguk_j)} /{" "}
                    {mj(energy?.ers_harvested_mguh_j)}
                  </b>
                </p>
                <p>
                  {en.age}
                  <b>
                    {fmt(
                      singleAttempt(l)
                        ? l.metadata.conditions_start?.tyre_age_laps
                        : null,
                    )}{" "}
                    →{" "}
                    {fmt(
                      singleAttempt(l)
                        ? l.metadata.conditions_end?.tyre_age_laps
                        : null,
                    )}
                  </b>
                </p>
                {energy &&
                  !energy.counters_complete &&
                  [
                    energy.ers_deployed_j,
                    energy.ers_harvested_mguk_j,
                    energy.ers_harvested_mguh_j,
                  ].some((v) => v != null) && <small>{en.partial}</small>}
              </div>
              {l.sample_count > 0 && singleAttempt(l) && (
                <Tyres
                  key={path + "/" + l.number}
                  url={path + "/laps/" + l.number}
                  token={token}
                />
              )}
            </div>
            <small>{en.missing}</small>
          </section>
        )}
      </div>
    </div>
  );
}
