export type RecurrenceKind =
  "traction_loss" | "oversteer" | "wheelspin" | "understeer" | "off_track";

export type RecurrenceHit = { lap: number; distance_m: number };

export type RecurrenceSeverity = {
  start_m: number;
  end_m: number;
  baseline_kmh: number;
  typical_kmh: number;
  controls: number;
  score: number;
};

export type RecurrencePattern = {
  kind: RecurrenceKind;
  corner_id: number | null;
  hits: RecurrenceHit[];
  severity: RecurrenceSeverity | null;
  priority: number | null;
};

export type CornerPass = {
  lap: number;
  status: "valid" | "invalid" | "gap" | "invalid_gap";
  incomplete?: boolean;
  carry_from?: number | null;
  invalidation: "none" | "before" | "during" | "after" | "at_start" | "unknown";
  events: string[];
};

export type CornerCoverage = {
  corner_id: number;
  passes: CornerPass[];
  skipped_laps: number[];
};

export type RecurrencesResponse = {
  valid_laps: number;
  excluded_laps: number;
  analyzed_laps: number;
  patterns: RecurrencePattern[];
  carried_laps?: number[];
  coverage?: CornerCoverage[];
};
