import { useMemo } from "react";
import type {
  ComparisonCorner,
  ComparisonPoint,
  Sample,
} from "../../../packages/contracts/dashboard";
import { circuit } from "./data";
import { en } from "./en";
import "./corner-map.css";
const sides = ["a", "b"] as const;
function geometry(rows: ComparisonPoint[]) {
  const sampleAt = (i: number, side: "a" | "b"): Sample => ({
    ...rows[i][side],
    lap: side === "a" ? 1 : 2,
    distance_m: rows[i].distance_m,
    session_time_s: rows[i][side].elapsed_ms / 1000,
    overall_frame: i,
  });
  const map = circuit(
    rows.flatMap((_, i) => [sampleAt(i, "a"), sampleAt(i, "b")]),
  );
  if (!map) return;
  return sides.map((side) => {
    let prev: Sample | undefined,
      d = "";
    const cuts: boolean[] = [];
    const xy = rows.map((row, i) => {
      const s = sampleAt(i, side);
      if (s.x_m == null || s.z_m == null) {
        prev = undefined;
        return;
      }
      const point = map.project({ ...s, x_m: s.x_m, z_m: s.z_m });
      const cut =
        !prev ||
        row.break_before ||
        s.distance_m! - prev.distance_m! !== 1 ||
        Math.hypot(s.x_m - prev.x_m!, s.z_m - prev.z_m!) > 15;
      cuts[i] = cut;
      d += (cut ? "M" : "L") + point.map((n) => n.toFixed(2)).join(" ");
      prev = s;
      return point;
    });
    return { xy, d, cuts };
  });
}

type Bounds = Pick<ComparisonCorner, "id" | "start_m" | "end_m" | "apex_m">;
export function CornerMap({
  rows,
  corners,
  distance,
  onSelect,
  disabled = false,
  selectedCornerId,
}: {
  rows: ComparisonPoint[];
  corners: Bounds[];
  distance: number;
  onSelect: (corner: Bounds, index: number) => void;
  disabled?: boolean;
  selectedCornerId?: number;
}) {
  const map = useMemo(() => geometry(rows), [rows]);
  const markers = useMemo(() => {
    if (!map) return [];
    const indices = new Map(rows.map((r, i) => [r.distance_m, i]));
    const occupied: number[][] = [];
    // Space labels away from both racing lines and connect them to exact apex positions.
    const candidates = Array.from({ length: 18 * 10 }, (_, j) => [
      -15 + (j % 18) * 32,
      -24 + Math.floor(j / 18) * 32,
    ]).map((label) => ({
      label,
      clear: map.every((side) =>
        side.xy.every(
          (point) =>
            !point ||
            (point[0] - label[0]) ** 2 + (point[1] - label[1]) ** 2 >= 20 ** 2,
        ),
      ),
    }));
    return corners.flatMap((corner) => {
      const index = indices.get(Math.round(corner.apex_m));
      if (index == null) return [];
      const source = map[0].xy[index] ? "a" : "b";
      const point = map[source === "a" ? 0 : 1].xy[index];
      if (!point) return [];
      const [x, y] = point;
      const available = candidates.filter(({ label }) =>
        occupied.every(
          (other) => Math.hypot(label[0] - other[0], label[1] - other[1]) >= 30,
        ),
      );
      available.sort(
        (a, b) =>
          Number(b.clear) - Number(a.clear) ||
          Math.hypot(a.label[0] - x, a.label[1] - y) -
            Math.hypot(b.label[0] - x, b.label[1] - y),
      );
      const label = available[0]?.label;
      if (!label) return [];
      occupied.push(label);
      return [{ corner, point, index, label, source }];
    });
  }, [map, rows, corners]);
  const paths = useMemo(() => {
    const highlight = (bounds: { start_m: number; end_m: number }) => {
      if (!map) return "";
      let path = "";
      let previous: number | undefined;
      map[0].xy.forEach((point, index) => {
        if (
          !point ||
          rows[index].distance_m < bounds.start_m ||
          rows[index].distance_m > bounds.end_m
        ) {
          previous = undefined;
          return;
        }
        path +=
          (previous == null || map[0].cuts[index] ? "M" : "L") +
          point.map((n) => n.toFixed(2)).join(" ");
        previous = index;
      });
      return path;
    };
    const result = new Map<
      number,
      {
        selected: string;
        linked?: { path: string; first: Bounds; last: Bounds };
      }
    >();
    let first = 0;
    while (first < corners.length) {
      let last = first;
      while (
        last + 1 < corners.length &&
        corners[last + 1].start_m === corners[last].end_m
      )
        last++;
      const linked =
        first === last
          ? undefined
          : {
              path: highlight({
                start_m: corners[first].start_m,
                end_m: corners[last].end_m,
              }),
              first: corners[first],
              last: corners[last],
            };
      for (let i = first; i <= last; i++)
        result.set(corners[i].id, { selected: highlight(corners[i]), linked });
      first = last + 1;
    }
    return result;
  }, [map, rows, corners]);
  const current = corners.find((corner) =>
    selectedCornerId == null
      ? distance >= corner.start_m && distance < corner.end_m
      : corner.id === selectedCornerId,
  );
  const selected = current && paths.get(current.id);
  const linked = selected?.linked;
  if (!map) return <p>{en.cornerMap.unavailable}</p>;
  const cursor = rows.findIndex((row) => row.distance_m === distance);
  return (
    <div className="corner-map">
      <svg viewBox="-34 -43 590 326" aria-label={en.cornerMap.title}>
        {map.map(({ xy, d }, j) => (
          <g key={j} className={"line" + j}>
            <path d={d} />
            {xy[cursor] && (
              <circle cx={xy[cursor]![0]} cy={xy[cursor]![1]} r={j ? 4 : 8} />
            )}
          </g>
        ))}
        {linked && <path className="corner-map-linked" d={linked.path} />}
        {current && (
          <path className="corner-map-selected" d={selected?.selected} />
        )}
        {markers.map((marker) => (
          <g
            key={marker.corner.id}
            className="corner-map-leader"
            aria-hidden="true"
          >
            <line
              x1={marker.point[0]}
              y1={marker.point[1]}
              x2={marker.label[0]}
              y2={marker.label[1]}
            />
            <circle
              className={"corner-map-anchor source-" + marker.source}
              cx={marker.point[0]}
              cy={marker.point[1]}
              r={2}
            />
          </g>
        ))}
        {markers.map((marker) => (
          <g
            key={marker.corner.id}
            className="corner-map-marker"
            role="button"
            aria-label={en.corners.turn + " " + marker.corner.id}
            aria-description={
              marker.source === "b"
                ? en.cornerMap.referenceApex
                : en.cornerMap.targetApex
            }
            aria-current={
              current?.id === marker.corner.id ? "location" : undefined
            }
            aria-disabled={disabled}
            tabIndex={disabled ? -1 : 0}
            onClick={() => !disabled && onSelect(marker.corner, marker.index)}
            onKeyDown={(event) => {
              if (!disabled && (event.key === "Enter" || event.key === " ")) {
                event.preventDefault();
                onSelect(marker.corner, marker.index);
              }
            }}
          >
            <circle cx={marker.label[0]} cy={marker.label[1]} r={13} />
            <text x={marker.label[0]} y={marker.label[1]}>
              {marker.corner.id}
            </text>
          </g>
        ))}
      </svg>
      {current && (
        <small className="corner-map-caption">
          {en.corners.turn} {current.id} · {current.start_m}–{current.end_m} m
          {linked && (
            <>
              {" "}
              · {en.cornerMap.linked} T{linked.first.id}–T{linked.last.id} ·{" "}
              {linked.first.start_m}–{linked.last.end_m} m
            </>
          )}
        </small>
      )}
    </div>
  );
}
