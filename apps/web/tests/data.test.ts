import { test } from "node:test";
import assert from "node:assert/strict";
import {
  singleAttempt,
  allowTrace,
  clock,
  nearest,
  circuit,
  history,
  firstLap,
  ranked,
  replayLaps,
} from "../src/data";
import type { Lap, Live, Session } from "../../../packages/contracts/dashboard";
const frame = (n: number, id = 1): Live => ({
  type: "live",
  session_id: id,
  received_ms: n,
  track_id: 11,
  sample: { session_time_s: n, lap: 1, overall_frame: n },
});
test("live window handles rewinds and session boundaries", () => {
  const a = [frame(1), frame(3)];
  assert.deepEqual(history(a, frame(2)), [frame(2)]);
  assert.deepEqual(history(a, frame(4, 2)), [frame(4, 2)]);
  assert.deepEqual(history(a, frame(32)), [frame(3), frame(32)]);
});
test("nearest frame clamps and clock carries to next minute", () => {
  const a = [1, 3, 7].map((n) => frame(n).sample);
  assert.deepEqual(
    [0, 2.9, 8].map((t) => nearest(a, "session_time_s", t)),
    [0, 1, 2],
  );
  assert.equal(clock(59999.99), "1:00.000");
  assert.equal(clock(null), "—");
  assert.equal(circuit(a), undefined);
});
test("fastest usable lap ignores invalid or empty rows", () => {
  const s = {
    session_id: 1,
    uid: "1",
    profile: "a",
    metadata: {},
    hz: 20,
    laps: [1, 2, 4, 3].map((n) => ({
      number: n,
      valid: n !== 1,
      sample_count: n === 2 ? 0 : 2,
      time_ms: n,
      reasons: [],
      metadata: {},
    })),
  } satisfies Session;
  assert.equal(firstLap(s)?.number, 3);
});

test("replay includes timed invalid and corrected attempts and excludes preparation and incomplete records", () => {
  const lap = (number: number, overrides: Partial<Lap> = {}): Lap => ({
    number,
    valid: false,
    time_ms: 85_000,
    sample_count: 1700,
    reasons: [],
    metadata: {},
    ...overrides,
  });
  const nonReplayable = [
    lap(1, { time_ms: null }),
    lap(2, { time_ms: 0 }),
    lap(3, { time_ms: -1, valid: true }),
    lap(4, { sample_count: 0 }),
    lap(14, { sample_count: 1 }),
    lap(15, { telemetry_complete: false, reasons: ["gap"] }),
    ...["pit", "incomplete", "ambiguous_boundary"].map((reason, i) =>
      lap(5 + i, { reasons: [reason] }),
    ),
    ...["in_lap", "out_lap", "pit"].map((role, i) =>
      lap(8 + i, { metadata: { role } }),
    ),
  ];
  const invalid = lap(11, { time_ms: 80_000, reasons: ["invalid"] });
  const slower = lap(12, { valid: true, time_ms: 87_000 });
  const corrected = lap(13, { valid: true, raw_reasons: ["pit", "gap"] });
  const session: Session = {
    session_id: 1,
    uid: "1",
    profile: "a",
    metadata: {},
    hz: 20,
    laps: [...nonReplayable, invalid, slower, corrected],
  };
  assert.deepEqual(replayLaps(session), [invalid, slower, corrected]);
  assert.deepEqual(ranked(session), [corrected, slower]);
  assert.equal(firstLap(session), corrected);
  assert.equal(
    firstLap({ ...session, laps: [...nonReplayable, invalid] }),
    invalid,
  );
  assert.equal(firstLap({ ...session, laps: nonReplayable }), undefined);
  assert.deepEqual(replayLaps(), []);
});

test("no automatic delta for pit, missing or different tyres and incompatible goals", () => {
  const best = {
    number: 1,
    valid: true,
    time_ms: 83000,
    sample_count: 1650,
    reasons: [],
    metadata: { compound: 16, goal: "push" },
  };
  const lap = { ...best, number: 2 };
  assert.ok(allowTrace(best, lap, undefined));
  assert.ok(
    !allowTrace(
      best,
      { ...lap, metadata: { compound: 17, goal: "push" } },
      undefined,
    ),
  );
  assert.ok(
    !allowTrace(
      best,
      { ...lap, metadata: { compound: 16, goal: "race_pace" } },
      undefined,
    ),
  );
  assert.ok(!allowTrace(best, { ...lap, metadata: {} }, undefined));
  const current = frame(5);
  current.sample.lap = 2;
  current.sample.compound = 16;
  assert.ok(!allowTrace(best, undefined, { ...current, valid: false }));
});

test("map starts a new path after a pit crossing or position jump", () => {
  const points = circuit(
    [5790, 5797, 2, 8, 14].map((distance_m, i) => ({
      ...frame(i).sample,
      distance_m,
      x_m: i === 4 ? 500 : i * 6,
      z_m: 0,
    })),
  )?.points;
  assert.deepEqual(
    points?.map((p) => p.cut),
    [true, false, true, false, true],
  );
});

test("tyre endpoints must belong to a single attempt", () => {
  const lap: Lap = {
    number: 2,
    metadata: {},
    valid: true,
    time_ms: 82843,
    sample_count: 1657,
    reasons: [],
    segments: [
      { start: 0, count: 100, gap: false },
      { start: 100, count: 1657, gap: false },
    ],
  };
  assert.ok(singleAttempt(lap));
  assert.ok(!singleAttempt({ ...lap, sample_count: 1757 }));
  assert.ok(!singleAttempt({ ...lap, reasons: ["ambiguous_boundary"] }));
  assert.ok(!singleAttempt({ ...lap, time_ms: null }));
});
