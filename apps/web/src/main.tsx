import { Exchange } from "./Exchange";
import { useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity,
  Gauge,
  List,
  Pause,
  Play,
  Radio,
  RotateCcw,
  X,
} from "lucide-react";
import "@fontsource-variable/inter";
import "@fontsource/barlow-condensed/700-italic.css";
import type {
  Comparison,
  Connection,
  Event,
  Live,
  Sample,
  Session,
} from "../../../packages/contracts/dashboard";
import {
  allowTrace,
  clock,
  firstLap,
  history,
  mode,
  nearest,
  ranked,
  replayLaps,
  track,
} from "./data";
import { en as t } from "./en";
import { Panels } from "./Panels";
import "./style.css";
import { History } from "./History";
import { Profile } from "./Profile";

const token = new URLSearchParams(location.hash.slice(1)).get("token");
const labels: Record<Connection["status"], string> = {
  connecting: t.connecting,
  offline: t.offline,
  waiting: t.waiting,
  paused: t.paused,
  ended: t.ended,
  error: t.error,
  format: t.format,
  live: t.streaming,
};
const reportReasons: Record<string, string> = {
  reference_missing: "No compatible earlier lap.",
  invalid_lap: "Invalid or incomplete lap.",
  track_not_in_catalog: "No corner map for this track.",
  coach_error: "Analysis unavailable. Retry in Sessions.",
  ineligible_reference:
    "Reference ineligible for coaching. Check the session goal and conditions.",
  insufficient_data: "Insufficient telemetry.",
  strategic_goal: "Strategic driving goal. No attack advice.",
  ambiguous_evidence: "Conflicting evidence.",
  no_matching_rule: "No supported classification.",
};
const copy = {
  noLoss: "No significant loss in measured corners.",
  confidence: "confidence",
  application: "Telemetry Coach",
  game: "F1 25",
  recorded: "Recorded sessions",
  launch: "Open the desktop app to connect to the local server.",
  settings: "UDP settings",
  replayControls: "Replay controls",
  localServer: "Local server",
  historyUnavailable: "Session history is unavailable.",
};

async function load<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(path, {
    headers: { Authorization: "Bearer " + token },
    signal,
  });
  if (!response.ok) throw new Error(t.failed);
  return response.json();
}

function useConnection() {
  const [state, setState] = useState<{
    connection: Connection;
    stream: Live[];
    frozen?: "waiting" | "offline" | "paused";
  }>({
    connection: { status: token ? "connecting" : "offline" },
    stream: [],
  });
  const [report, setReport] = useState<Extract<Event, { type: "report" }>>();
  const [revision, setRevision] = useState(0);
  const [sampleRevision, setSampleRevision] = useState(0);

  useEffect(() => {
    if (!token) return;
    let disposed = false;
    let socket: WebSocket;
    let retry: ReturnType<typeof setTimeout>;
    let attempts = 0;
    let closed: Extract<Event, { type: "lap_closed" }> | undefined;

    function connect() {
      const url = new URL("/ws", location.href);
      url.protocol = location.protocol === "https:" ? "wss:" : "ws:";
      socket = new WebSocket(url);
      socket.onopen = () =>
        socket.send(JSON.stringify({ type: "subscribe", token }));
      socket.onmessage = ({ data }) => {
        let event: Event;
        try {
          event = JSON.parse(data);
        } catch {
          return;
        }
        switch (event.type) {
          case "live":
            setState((previous) => {
              const { connection } = previous;
              const { status } = connection;
              const freeze =
                event.frozen &&
                (status === "paused" || status === "waiting") &&
                (connection.session_id == null ||
                  connection.session_id === event.session_id);
              if (!freeze && (event.frozen || status !== "live"))
                return previous;
              const last = previous.stream.at(-1);
              if (
                (freeze || previous.frozen) &&
                last?.session_id === event.session_id &&
                last.received_ms === event.received_ms &&
                last.sample.overall_frame === event.sample.overall_frame
              )
                return previous;
              return {
                connection,
                stream: history(previous.stream, event),
                frozen: freeze ? status : undefined,
              };
            });
            break;
          case "hello":
          case "status":
            if (event.type === "hello") {
              attempts = 0;
              closed = undefined;
              setReport(undefined);
              setSampleRevision((value) => value + 1);
            }
            setState((previous) => {
              const connection = { ...previous.connection, ...event };
              const last = previous.stream.at(-1);
              if (
                (event.type === "hello" &&
                  event.generation !== previous.connection.generation) ||
                event.status === "ended" ||
                event.status === "format" ||
                event.status === "error" ||
                (last &&
                  event.session_id != null &&
                  event.session_id !== last.session_id)
              )
                return { connection, stream: [] };
              const frozen =
                event.status === "waiting" ||
                event.status === "paused" ||
                event.status === "offline"
                  ? event.status
                  : previous.frozen;
              return { ...previous, connection, frozen };
            });
            setRevision((value) => value + 1);
            break;
          case "rewind":
            closed = undefined;
            setReport(undefined);
            setState(({ connection }) => ({
              connection: { ...connection, generation: event.generation },
              stream: [],
            }));
            setSampleRevision((value) => value + 1);
            setRevision((value) => value + 1);
            break;
          case "report":
            if (
              closed?.session_id === event.session_id &&
              closed.lap === event.lap
            )
              setReport(event);
            break;
          case "lap_closed":
            if (
              closed?.session_id === event.session_id &&
              closed.lap > event.lap
            ) {
              setRevision((value) => value + 1);
              break;
            }
            closed = event;
            setReport(undefined);
            setRevision((value) => value + 1);
            break;
        }
      };
      socket.onclose = ({ code }) => {
        if (disposed) return;
        setState((previous) => ({
          ...previous,
          connection: { ...previous.connection, status: "offline" },
          frozen: "offline",
        }));
        if (code !== 1008) {
          retry = setTimeout(connect, Math.min(8000, 1000 * 2 ** attempts));
          attempts += 1;
        }
      };
    }

    connect();
    return () => {
      disposed = true;
      clearTimeout(retry);
      socket.onmessage = null;
      socket.onopen = null;
      socket.close();
    };
  }, []);

  return { ...state, revision, sampleRevision, report };
}

function App() {
  const { connection, stream, frozen, revision, sampleRevision, report } =
    useConnection();
  const [sessions, setSessions] = useState<Session[]>([]);
  const [historyStatus, setHistoryStatus] = useState<
    "loading" | "ready" | "failed"
  >("loading");
  const [retry, setRetry] = useState(0);
  const [page, setPage] = useState<"dashboard" | "sessions">("dashboard");
  const [livePreference, setLive] = useState<boolean>();
  const [settings, setSettings] = useState(false);
  const [selected, setSelected] = useState<{
    sessionId: number;
    lapNumber?: number;
    eventMs?: number;
  }>();
  const [replay, setReplay] = useState<{
    path: string;
    revision: number;
    samples: Sample[];
  }>();
  const [failedPath, setFailedPath] = useState("");
  const [reference, setReference] = useState<{
    path: string;
    revision: number;
    samples: Sample[];
  }>();
  const [playing, setPlaying] = useState(false);
  const [rate, setRate] = useState(1);
  const [timeMs, setTimeMs] = useState(0);

  useEffect(() => {
    if (!token) return;
    const request = new AbortController();
    load<Session[]>("/api/sessions", request.signal)
      .then((result) => {
        if (request.signal.aborted) return;
        result.sort(
          (a, b) =>
            Number(!!a.metadata.imported) - Number(!!b.metadata.imported),
        );
        setSessions(result);
        setLive((preference) => preference ?? !firstLap(result[0]));
        setHistoryStatus("ready");
      })
      .catch(() => {
        if (!request.signal.aborted) setHistoryStatus("failed");
      });
    return () => request.abort();
  }, [revision, retry]);

  const session =
    sessions.find((item) => item.session_id === selected?.sessionId) ??
    sessions[0];
  const available = useMemo(() => replayLaps(session), [session]);
  const lap = useMemo(
    () =>
      available.find((item) => item.number === selected?.lapNumber) ??
      firstLap(session),
    [session, available, selected?.lapNumber],
  );
  const tip = report?.corners.find(
    (c) => c.coaching?.advice && c.coaching.code !== "no_significant_loss",
  );
  const reason =
    report?.reason ??
    report?.corners.find((c) => c.coaching?.reason)?.coaching?.reason;
  const live = livePreference ?? false;
  const path =
    session && lap
      ? `/api/sessions/${session.session_id}/laps/${lap.number}`
      : "";

  useEffect(() => {
    if (!path || !token) return;
    setFailedPath("");
    setPlaying(false);
    const request = new AbortController();
    load<Sample[]>(path, request.signal)
      .then((samples) => {
        if (request.signal.aborted) return;
        const duration = lap?.time_ms || recordedDuration(samples);
        let initial = duration * 0.45;
        if (
          selected?.eventMs != null &&
          selected.sessionId === session?.session_id &&
          selected.lapNumber === lap?.number
        ) {
          initial = Math.max(0, Math.min(duration, selected.eventMs));
          const span = recordedDuration(samples);
          const frame = samples.find(
            (row) => row.current_lap_ms === selected.eventMs,
          );
          if (frame && span > 0)
            initial =
              (duration *
                (frame.session_time_s - samples[0].session_time_s) *
                1000) /
              span;
        }
        setTimeMs(initial);
        setReplay({ path, revision: sampleRevision, samples });
        setFailedPath("");
        setPlaying(false);
      })
      .catch(() => {
        if (!request.signal.aborted) setFailedPath(path);
      });
    return () => request.abort();
  }, [
    path,
    retry,
    sampleRevision,
    lap?.time_ms,
    selected,
    session?.session_id,
    lap?.number,
  ]);

  const replayLoaded =
    replay?.path === path && replay.revision === sampleRevision;
  const replaySamples = replayLoaded ? replay.samples : [];
  const span = recordedDuration(replaySamples);
  const replayEnd = span && (lap?.time_ms || span);
  const scale = span ? replayEnd / span : 1;
  const replayStart = replaySamples[0]?.session_time_s ?? 0;
  useEffect(() => {
    if (!playing || live || page !== "dashboard" || !replayEnd) return;
    let animation = 0;
    const started = performance.now();
    const offset = timeMs;
    function update(now: number) {
      const next = Math.min(replayEnd, offset + (now - started) * rate);
      setTimeMs(next);
      if (next === replayEnd) setPlaying(false);
      else animation = requestAnimationFrame(update);
    }
    animation = requestAnimationFrame(update);
    return () => cancelAnimationFrame(animation);
    // The effect captures the playhead at the start of each playback segment.
    // The requestAnimationFrame loop owns the playhead until playback pauses.
  }, [playing, live, page, replayEnd, rate]);

  const liveSamples = useMemo(
    () => stream.map((event) => event.sample),
    [stream],
  );
  const latest = stream.at(-1);
  const activeSamples = live ? liveSamples : replaySamples;
  const activeSession = live
    ? sessions.find((item) => item.session_id === latest?.session_id)
    : session;
  const best = useMemo(() => ranked(activeSession)[0], [activeSession]);
  const referencePath =
    !activeSession || activeSession.metadata.imported || page !== "dashboard"
      ? ""
      : live
        ? best && allowTrace(best, undefined, latest)
          ? `/api/sessions/${activeSession.session_id}/laps/${best.number}`
          : ""
        : lap?.valid && path
          ? path + "/compare"
          : "";
  useEffect(() => {
    if (!token || !referencePath) return;
    const request = new AbortController();
    const data = live
      ? load<Sample[]>(referencePath, request.signal)
      : load<Comparison>(referencePath, request.signal).then((result) =>
          result.points.map(({ distance_m, b, delta_ms }, i) => ({
            ...b,
            distance_m,
            delta_ms,
            estimated: Number(result.estimated),
            overall_frame: i,
            session_time_s: b.elapsed_ms / 1000,
            lap: result.reference!.number,
          })),
        );
    data
      .then((samples) => {
        if (!request.signal.aborted)
          setReference({
            path: referencePath,
            revision: sampleRevision,
            samples,
          });
      })
      .catch(() => {
        if (!request.signal.aborted) setReference(undefined);
      });
    return () => request.abort();
  }, [referencePath, sampleRevision, live, retry]);

  const meta = live
    ? {
        ...activeSession?.metadata,
        track_id: latest?.track_id ?? activeSession?.metadata.track_id,
      }
    : (session?.metadata ?? {});
  const index = live
    ? activeSamples.length - 1
    : nearest(
        activeSamples,
        "session_time_s",
        replayStart + timeMs / scale / 1000,
      );
  const elapsed = live ? latest?.lap_time_ms : timeMs;
  const failed = path !== "" && failedPath === path;
  const loading =
    historyStatus === "loading" || Boolean(path && !replayLoaded && !failed);
  const received = activeSamples.length > 0;
  const error = !live && (failed || historyStatus === "failed");

  function openSession(
    sessionId: number,
    lapNumber?: number,
    eventMs?: number,
  ) {
    setSelected({ sessionId, lapNumber, eventMs });
    setLive(false);
    setPlaying(false);
    setPage("dashboard");
  }

  function seek(next: number) {
    setPlaying(false);
    setTimeMs(Math.min(replayEnd, Math.max(0, next)));
  }

  function togglePlay() {
    if (!playing && timeMs >= replayEnd) setTimeMs(0);
    setPlaying((value) => !value);
  }

  return (
    <div className="apex-app">
      <header className="apex-header">
        <div className="apex-shell apex-header-inner">
          <button
            type="button"
            className="apex-brand"
            onClick={() => setPage("dashboard")}
          >
            <span className="apex-brand-icon">
              <Activity size={19} aria-hidden />
            </span>
            <span className="apex-wordmark">APEX</span>
            <span className="apex-product">{copy.application}</span>
          </button>
          <nav className="apex-nav" aria-label="Main navigation">
            <button
              type="button"
              aria-current={page === "dashboard" ? "page" : undefined}
              onClick={() => setPage("dashboard")}
            >
              <Gauge size={16} aria-hidden />
              {t.dashboard}
            </button>
            <button
              type="button"
              aria-current={page === "sessions" ? "page" : undefined}
              onClick={() => {
                setPage("sessions");
                setPlaying(false);
              }}
            >
              <List size={16} aria-hidden />
              {t.sessions}
            </button>
          </nav>
          <button
            type="button"
            className="apex-connection"
            aria-expanded={settings}
            aria-controls="udp-setup"
            data-status={connection.status}
            onClick={() => setSettings((value) => !value)}
          >
            <span className="apex-dot" aria-hidden />
            {labels[connection.status]}
            <Radio size={16} aria-hidden />
          </button>
        </div>
      </header>

      <main className="apex-shell apex-main">
        {settings && (
          <section id="udp-setup" className="apex-setup">
            <header>
              <h2>{t.connection}</h2>
              <button
                className="apex-icon"
                type="button"
                aria-label={t.close}
                onClick={() => setSettings(false)}
              >
                <X size={18} />
              </button>
            </header>
            <p>{t.setup}</p>
            <dl>
              <div>
                <dt>{t.ip}</dt>
                <dd>{connection.ip ?? "—"}</dd>
              </div>
              <div>
                <dt>{t.port}</dt>
                <dd>{connection.udp_port ?? "—"}</dd>
              </div>
              <div>
                <dt>{copy.localServer}</dt>
                <dd>{labels[connection.status]}</dd>
              </div>
            </dl>
          </section>
        )}

        {page === "sessions" ? (
          <section aria-labelledby="sessions-heading">
            <div className="apex-heading">
              <div>
                <h1 id="sessions-heading">{t.sessions}</h1>
                <p>{copy.recorded}</p>
              </div>
              {token && (
                <div className="hist-actions">
                  <Exchange
                    token={token}
                    refresh={() => setRetry((v) => v + 1)}
                  />
                  <Profile token={token} />
                </div>
              )}
            </div>
            {token && sessions.length > 0 && (
              <History
                sessions={sessions}
                token={token}
                replay={openSession}
                updated={(item) => {
                  setSessions((prev) =>
                    prev.map((s) =>
                      s.session_id === item.session_id ? item : s,
                    ),
                  );
                  setRetry((v) => v + 1);
                }}
              />
            )}
            {historyStatus === "failed" ? (
              <div className="apex-empty">
                <p>{copy.historyUnavailable}</p>
                <button
                  type="button"
                  onClick={() => setRetry((value) => value + 1)}
                >
                  {t.retry}
                </button>
              </div>
            ) : (
              sessions.length === 0 && (
                <div className="apex-empty">
                  <p>
                    {token && historyStatus === "loading"
                      ? t.loading
                      : t.noSessions}
                  </p>
                </div>
              )
            )}
          </section>
        ) : (
          <section aria-labelledby="dashboard-heading">
            <div className="apex-heading">
              <div>
                <h1 id="dashboard-heading">{t.dashboard}</h1>
                <p>
                  {activeSession
                    ? `${track(meta)} · ${mode(meta)}`
                    : latest?.track_id != null && live
                      ? track(meta)
                      : copy.game}
                </p>
              </div>
              <div className="apex-modes" role="group" aria-label={t.telemetry}>
                <button
                  type="button"
                  aria-pressed={!live}
                  onClick={() => {
                    setLive(false);
                    setPlaying(false);
                  }}
                >
                  <RotateCcw size={15} aria-hidden />
                  {t.replay}
                </button>
                <button
                  type="button"
                  aria-pressed={live}
                  onClick={() => {
                    setLive(true);
                    setPlaying(false);
                  }}
                >
                  <Radio size={15} aria-hidden />
                  {t.live}
                </button>
              </div>
            </div>

            {live && report && report.session_id === latest?.session_id && (
              <p
                className="apex-live-notice"
                data-testid="corner-tip"
                role="status"
              >
                {t.lap} {report.lap} ·{" "}
                {tip?.coaching ? (
                  <>
                    T{tip.id} · {tip.coaching.confidence} {copy.confidence} —{" "}
                    {tip.coaching.advice}
                  </>
                ) : reason ? (
                  (reportReasons[reason] ?? reportReasons.coach_error)
                ) : (
                  copy.noLoss
                )}
              </p>
            )}
            {live && (frozen === "paused" || (received && frozen)) && (
              <p className="apex-live-notice" role="status">
                {frozen === "paused"
                  ? t.paused
                  : frozen === "offline"
                    ? t.offlineLastFrame
                    : t.waitingLastFrame}
              </p>
            )}

            {!live && session && (
              <div className="apex-context">
                <label>
                  {t.session}
                  <select
                    value={session.session_id}
                    onChange={(event) =>
                      openSession(Number(event.target.value))
                    }
                  >
                    {sessions.map((item) => (
                      <option key={item.session_id} value={item.session_id}>
                        {track(item.metadata)} · {mode(item.metadata)} #
                        {item.session_id}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  {t.lap}
                  <select
                    disabled={!lap}
                    value={lap?.number ?? ""}
                    onChange={(event) =>
                      openSession(
                        session.session_id,
                        Number(event.target.value),
                      )
                    }
                  >
                    {!lap && <option value="">{t.noReplay}</option>}
                    {available.map((item) => (
                      <option key={item.number} value={item.number}>
                        {t.lap} {item.number} · {clock(item.time_ms)}
                        {item.valid ? "" : ` · ${t.invalid}`}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
            )}

            {!received ? (
              <div className="apex-empty" role="status">
                <Activity size={32} aria-hidden />
                <h2>
                  {live
                    ? t.empty
                    : !token
                      ? t.noSignal
                      : error
                        ? t.failed
                        : loading
                          ? t.loading
                          : session
                            ? t.noReplay
                            : t.noSessions}
                </h2>
                {!token ? (
                  <p>{copy.launch}</p>
                ) : live ? (
                  <p>
                    {connection.status === "offline" ? t.noSignal : t.liveHelp}
                  </p>
                ) : null}
                {live ? (
                  <button
                    type="button"
                    onClick={() => setSettings((value) => !value)}
                  >
                    {copy.settings}
                  </button>
                ) : (
                  error && (
                    <button
                      type="button"
                      onClick={() => setRetry((value) => value + 1)}
                    >
                      {t.retry}
                    </button>
                  )
                )}
              </div>
            ) : (
              <Panels
                samples={activeSamples}
                index={index}
                meta={meta}
                lap={live ? undefined : lap}
                best={best}
                referenceSamples={
                  reference?.path === referencePath &&
                  reference.revision === sampleRevision
                    ? reference.samples
                    : undefined
                }
                live={live}
                elapsed={elapsed ?? Number.NaN}
                seek={(next) => {
                  if (!live && activeSamples[next])
                    seek(
                      (activeSamples[next].session_time_s - replayStart) *
                        1000 *
                        scale,
                    );
                }}
              />
            )}

            {!live && received && (
              <div
                className="apex-timeline"
                role="group"
                aria-label={copy.replayControls}
              >
                <button
                  type="button"
                  className="apex-play"
                  disabled={!replayEnd}
                  aria-label={playing ? t.pause : t.play}
                  onClick={togglePlay}
                >
                  {playing ? (
                    <Pause size={17} fill="currentColor" />
                  ) : (
                    <Play size={17} fill="currentColor" />
                  )}
                </button>
                <button
                  type="button"
                  className="apex-icon apex-restart"
                  aria-label={t.restart}
                  onClick={() => seek(0)}
                >
                  <RotateCcw size={17} />
                </button>
                <output className="apex-time">{clock(timeMs)}</output>
                <input
                  type="range"
                  min={0}
                  max={replayEnd}
                  step="any"
                  value={Math.min(timeMs, replayEnd)}
                  aria-label={t.seek}
                  aria-valuetext={clock(timeMs)}
                  onChange={(event) => seek(Number(event.target.value))}
                />
                <output className="apex-time apex-end">
                  {clock(replayEnd)}
                </output>
                <select
                  aria-label={t.rate}
                  value={rate}
                  onChange={(event) => setRate(Number(event.target.value))}
                >
                  {[0.25, 0.5, 1, 1.5, 2].map((value) => (
                    <option key={value} value={value}>
                      {value}×
                    </option>
                  ))}
                </select>
              </div>
            )}
          </section>
        )}
      </main>
    </div>
  );
}

function recordedDuration(samples: Sample[]) {
  return samples.length > 1
    ? (samples.at(-1)!.session_time_s - samples[0].session_time_s) * 1000
    : 0;
}

createRoot(document.getElementById("root")!).render(<App />);
