import { useEffect, useRef, useState } from "react";
import type {
  AnnotationCode,
  AnnotationSheet,
  CornerLabel,
  ComparisonPoint,
} from "../../../packages/contracts/dashboard";
import { track } from "./data";
import "./annotations.css";
import { CornerMap } from "./CornerMap";
import { en as strings } from "./en";

const en = {
  title: "Label corners",
  loading: "Loading telemetry…",
  retry: "Retry",
  unavailable: "Annotation unavailable. Check the reference and connection.",
  close: "Close",
  discard: "Discard unsaved changes?",
  save: "Save & next",
  clear: "Clear label",
  previous: "Previous",
  next: "Next",
  export: "Export saved labels",
  note: "Note (optional)",
  select: "Choose one label",
  noCorners: "No corners available.",
  missing: "Unavailable",
  failed: "Could not save label. Try again.",
  progress: "labelled",
  corner: "Corner",
  saved: "Saved",
  apex: "Apex",
  distance: "Distance · m",
  noLabel: "Unlabelled",
  unsaved: "Unsaved changes",
  saving: "Saving…",
  conflict:
    "The comparison dataset changed. Reload the comparison before saving.",
  reload: "Reload comparison",
  target: "Target",
  reference: "Reference",
  referenceSelect: "Reference B",
  auto: "Auto previous",
  fixedUnavailable: "Selected fixed reference unavailable",
  localDelta: "Corner elapsed A−B · s",
  deltaHint: "Positive delta means the target is behind.",
};
const classes: Record<AnnotationCode, string> = {
  late_brake: "Late braking",
  early_brake: "Early braking",
  early_throttle: "Early throttle",
  late_throttle: "Late throttle",
  low_apex_speed: "Low apex speed",
  excess_steer: "Excess steering",
  wrong_gear: "Gear choice",
  unstable: "Instability",
  no_significant_loss: "No significant loss",
  uncertain: "Uncertain",
};
const metrics = [
  ["speed_kmh", "Speed · km/h", 1],
  ["brake", "Brake · %", 100],
  ["throttle", "Throttle · %", 100],
  ["gear", "Gear", 1],
  ["steer", "Steering · %", 100],
  ["delta_ms", "Cumulative delta A−B · s", 0.001],
] as const;
function measure(
  p: ComparisonPoint,
  key: string,
  side: "a" | "b",
  factor: number,
) {
  const value =
    key === "delta_ms" ? (side === "a" ? p.delta_ms : undefined) : p[side][key];
  return value == null || !Number.isFinite(value) ? undefined : value * factor;
}
function Graph({
  rows,
  start,
  end,
  apex,
  cursor,
  inspect,
  metric,
}: {
  rows: ComparisonPoint[];
  start: number;
  end: number;
  apex: number;
  cursor: number;
  inspect: (v: number) => void;
  metric: (typeof metrics)[number];
}) {
  const [key, title, factor] = metric;
  const x = (distance: number) =>
    (600 * (distance - start)) / (end - start || 1);
  const series = (["a", "b"] as const).map((side) =>
    rows.map((p) => measure(p, key, side, factor)),
  );
  const values = series.flat().filter((v): v is number => v !== undefined);
  const low = Math.min(0, ...values),
    high = Math.max(0, ...values);
  const paths = series.map((line) =>
    line
      .map((value, i) =>
        value === undefined
          ? ""
          : `${i > 0 && !rows[i].break_before && line[i - 1] !== undefined && rows[i].distance_m - rows[i - 1].distance_m <= 1 ? "L" : "M"}${x(rows[i].distance_m)} ${65 - (60 * (value - low)) / (high - low || 1)}`,
      )
      .join(" "),
  );
  const current = rows.find((p) => p.distance_m === cursor);
  const readout = (side: "a" | "b") => {
    const value = current && measure(current, key, side, factor);
    return value === undefined
      ? "—"
      : value.toFixed(key === "delta_ms" ? 3 : key === "gear" ? 0 : 1);
  };
  return (
    <div className="annotation-graph">
      <div>
        <b>{title}</b>
        <span className="ann-a">
          {key === "delta_ms" ? "A−B" : "A"} {readout("a")}
        </span>
        {key !== "delta_ms" && <span className="ann-b">B {readout("b")}</span>}
        <small>
          {values.length
            ? `${low.toFixed(1)} – ${high.toFixed(1)}`
            : en.missing}
        </small>
      </div>
      <svg
        viewBox="0 0 600 70"
        preserveAspectRatio="none"
        role="img"
        aria-label={title}
        onPointerDown={(ev) => {
          const r = ev.currentTarget.getBoundingClientRect();
          inspect(
            Math.round(
              start + ((ev.clientX - r.left) / r.width) * (end - start),
            ),
          );
        }}
      >
        <line x1={x(apex)} x2={x(apex)} y1="0" y2="70" className="ann-apex" />
        <line
          x1={x(cursor)}
          x2={x(cursor)}
          y1="0"
          y2="70"
          className="ann-cursor"
        />
        {paths.map((d, i) => (
          <path
            key={i}
            d={d}
            className={i ? "ann-b" : "ann-a"}
            fill="none"
            vectorEffect="non-scaling-stroke"
          />
        ))}
      </svg>
    </div>
  );
}
export function Annotations({
  url,
  token,
  close,
  reference,
  candidates,
  selectReference,
}: {
  url: string;
  token: string;
  close: () => void;
  reference: string;
  candidates: { value: string; label: string }[];
  selectReference: (reference: string) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [sheet, setSheet] = useState<AnnotationSheet>();
  const [labels, setLabels] = useState<CornerLabel[]>([]);
  const [index, setIndex] = useState(0);
  const [code, setCode] = useState<AnnotationCode | null>(null);
  const [note, setNote] = useState("");
  const [cursor, setCursor] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [retry, setRetry] = useState(0);
  const headers = {
    Authorization: `Bearer ${token}`,
    "Content-Type": "application/json",
  };
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  const requestUrl = url + reference;
  useEffect(() => {
    const request = new AbortController();
    setError("");
    fetch(requestUrl, {
      headers: { Authorization: `Bearer ${token}` },
      signal: request.signal,
    })
      .then(async (r) => {
        if (r.status === 409) throw Error(await r.text());
        if (!r.ok) throw Error();
        return r.json() as Promise<AnnotationSheet>;
      })
      .then((data) => {
        if (request.signal.aborted) return;
        setSheet(data);
        setLabels(data.labels);
        const first = data.corners[0];
        const label = data.labels.find((l) => l.corner_id === first?.id);
        setIndex(0);
        setCode(label?.code ?? null);
        setNote(label?.note ?? "");
        setCursor(first?.apex_m ?? 0);
      })
      .catch((reason: unknown) => {
        if (!request.signal.aborted)
          setError(
            reason instanceof Error &&
              reason.message &&
              reason.message !== "Failed to fetch"
              ? reason.message
              : en.unavailable,
          );
      });
    return () => request.abort();
  }, [requestUrl, token, retry]);
  const corner = sheet?.corners[index];
  const saved = labels.find((l) => l.corner_id === corner?.id);
  const dirty = code !== (saved?.code ?? null) || note !== (saved?.note ?? "");
  function approve() {
    return !busy && (!dirty || window.confirm(en.discard));
  }
  function go(i: number, current = labels) {
    const c = sheet?.corners[i];
    if (!c) return;
    const label = current.find((l) => l.corner_id === c.id);
    setIndex(i);
    setCode(label?.code ?? null);
    setNote(label?.note ?? "");
    setCursor(c.apex_m);
    setError("");
  }
  async function save(nextCode: AnnotationCode | null, advance: boolean) {
    if (!sheet || !corner || busy) return;
    setBusy(true);
    setError("");
    try {
      const r = await fetch(requestUrl, {
        method: "PUT",
        headers,
        body: JSON.stringify({
          dataset: sheet.dataset,
          corner_id: corner.id,
          code: nextCode,
          note: nextCode === null ? "" : note,
        }),
      });
      if (r.status === 409) {
        setError(en.conflict);
        return;
      }
      if (!r.ok) throw Error();
      const data: { labels: CornerLabel[] } = await r.json();
      setLabels(data.labels);
      go(
        advance ? Math.min(index + 1, sheet.corners.length - 1) : index,
        data.labels,
      );
    } catch {
      setError(en.failed);
    } finally {
      setBusy(false);
    }
  }
  function clearComparison() {
    setSheet(undefined);
    setLabels([]);
    setNote("");
    setCode(null);
    setError("");
  }
  function reloadComparison() {
    if (!approve()) return;
    clearComparison();
    setRetry((v) => v + 1);
  }
  function exportLabels() {
    if (!sheet) return;
    const { version, dataset, session_id, lap, track_id, goal, reference } =
      sheet;
    const data = {
      version,
      dataset,
      session_id,
      lap,
      track_id,
      goal,
      reference,
      labels: labels.map((label) => {
        const bounds = sheet.corners.find((c) => c.id === label.corner_id);
        return {
          ...label,
          start_m: bounds?.start_m,
          apex_m: bounds?.apex_m,
          end_m: bounds?.end_m,
        };
      }),
    };
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
    );
    const a = document.createElement("a");
    a.href = url;
    a.download = `annotations-${session_id}-${lap}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return (
    <dialog
      ref={dialog}
      className="annotations"
      aria-labelledby="annotation-title"
      onCancel={(ev) => {
        ev.preventDefault();
        if (approve()) close();
      }}
    >
      <header>
        <h2 id="annotation-title">{en.title}</h2>
        <button
          disabled={busy}
          onClick={() => {
            if (approve()) close();
          }}
        >
          {en.close}
        </button>
      </header>
      <label className="annotation-reference">
        {en.referenceSelect}
        <select
          disabled={busy}
          value={reference}
          onChange={(ev) => {
            if (!approve()) return;
            clearComparison();
            selectReference(ev.target.value);
          }}
        >
          <option value="">{en.auto}</option>
          {reference &&
            !candidates.some((candidate) => candidate.value === reference) && (
              <option value={reference}>
                {en.fixedUnavailable} ({reference.slice(1)})
              </option>
            )}
          {candidates.map((candidate) => (
            <option key={candidate.value} value={candidate.value}>
              {candidate.label}
            </option>
          ))}
        </select>
      </label>
      {!sheet ? (
        <p role="status">
          {error || en.loading}{" "}
          {error && (
            <button onClick={() => setRetry((v) => v + 1)}>{en.retry}</button>
          )}
        </p>
      ) : !corner ? (
        <p>{en.noCorners}</p>
      ) : (
        <>
          <div className="annotation-meta">
            <strong>{track({ track_id: sheet.track_id })}</strong>
            <span className="ann-a">
              A · {en.target} · #{sheet.session_id} · Lap {sheet.lap}
            </span>
            <span className="ann-b">
              B · {en.reference} · #{sheet.reference.session_id} · Lap{" "}
              {sheet.reference.number}
            </span>
            <b>
              {labels.length} / {sheet.corners.length} {en.progress}
            </b>
            <button
              disabled={busy || dirty || !labels.length}
              onClick={exportLabels}
            >
              {en.export}
            </button>
          </div>
          <nav className="annotation-turns" aria-label="Corners">
            {sheet.corners.map((c, i) => (
              <button
                key={c.id}
                aria-pressed={i === index}
                disabled={busy}
                onClick={() => {
                  if (approve()) go(i);
                }}
              >
                {en.corner} {c.id}
                {labels.some((l) => l.corner_id === c.id) ? " ✓" : ""}
              </button>
            ))}
          </nav>
          <details className="annotation-map">
            <summary>{strings.cornerMap.title}</summary>
            <CornerMap
              rows={sheet.points}
              corners={sheet.corners}
              distance={cursor}
              selectedCornerId={corner.id}
              disabled={busy}
              onSelect={(selected) => {
                if (approve())
                  go(sheet.corners.findIndex((c) => c.id === selected.id));
              }}
            />
          </details>
          <div className="annotation-content">
            <section>
              <h3>
                {en.corner} {corner.id} · {corner.start_m}–{corner.end_m} m
              </h3>
              <div>
                {en.apex} {corner.apex_m} m · {en.distance} {cursor}
              </div>
              <div>
                {en.localDelta}{" "}
                {corner.elapsed_delta_s == null
                  ? "—"
                  : `${corner.elapsed_delta_s >= 0 ? "+" : ""}${corner.elapsed_delta_s.toFixed(3)}`}
                . {en.deltaHint}
              </div>
              {metrics.map((metric) => (
                <Graph
                  key={metric[0]}
                  metric={metric}
                  rows={sheet.points.filter(
                    (p) =>
                      p.distance_m >= corner.start_m &&
                      p.distance_m <= corner.end_m,
                  )}
                  start={corner.start_m}
                  end={corner.end_m}
                  apex={corner.apex_m}
                  cursor={cursor}
                  inspect={setCursor}
                />
              ))}
              <input
                aria-label={en.distance}
                type="range"
                min={corner.start_m}
                max={corner.end_m}
                step={1}
                value={cursor}
                onChange={(ev) => setCursor(Number(ev.target.value))}
              />
            </section>
            <section>
              <fieldset disabled={busy}>
                <legend>{en.select}</legend>
                {Object.entries(classes).map(([v, label]) => (
                  <label key={v}>
                    <input
                      type="radio"
                      name="annotation-code"
                      value={v}
                      checked={code === v}
                      onChange={() => setCode(v as AnnotationCode)}
                    />
                    {label}
                  </label>
                ))}
              </fieldset>
              <label>
                {en.note}
                <textarea
                  disabled={busy}
                  maxLength={500}
                  value={note}
                  onChange={(ev) => setNote(ev.target.value)}
                />
              </label>
              <small role="status">
                {note.length}/500 ·{" "}
                {busy
                  ? en.saving
                  : dirty
                    ? en.unsaved
                    : saved
                      ? en.saved
                      : en.noLabel}
              </small>
              <div className="annotation-actions">
                <button
                  className="annotation-primary"
                  disabled={busy || !code}
                  onClick={() => save(code, true)}
                >
                  {en.save}
                </button>
                <button
                  disabled={busy || !saved}
                  onClick={() => save(null, false)}
                >
                  {en.clear}
                </button>
                <button
                  disabled={busy || index === 0}
                  onClick={() => {
                    if (approve()) go(index - 1);
                  }}
                >
                  {en.previous}
                </button>
                <button
                  disabled={busy || index === sheet.corners.length - 1}
                  onClick={() => {
                    if (approve()) go(index + 1);
                  }}
                >
                  {en.next}
                </button>
              </div>
              <p role="alert">{error}</p>
              {error === en.conflict && (
                <button onClick={reloadComparison}>{en.reload}</button>
              )}
            </section>
          </div>
        </>
      )}
    </dialog>
  );
}
