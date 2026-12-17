export type Sample = Partial<Record<string, number>> & {
  session_time_s: number;
  overall_frame: number;
  lap: number;
};
type AttemptEnergy = {
  fuel_start_kg: number | null;
  fuel_end_kg: number | null;
  ers_start_j: number | null;
  ers_end_j: number | null;
  ers_change_j: number | null;
  ers_deployed_j: number | null;
  ers_harvested_mguk_j: number | null;
  ers_harvested_mguh_j: number | null;
  ers_modes: number[];
  counters_complete: boolean;
};
type AttemptContext = {
  goal?: string;
  goal_source?: string;
  role?: string;
  role_source?: string;
  energy?: AttemptEnergy;
  conditions_start?: Partial<Record<string, number>>;
  conditions_end?: Partial<Record<string, number>>;
};
export type Lap = {
  sporting_valid?: boolean | null;
  telemetry_complete?: boolean;
  raw_reasons?: string[];
  segments?: (AttemptContext & {
    start: number;
    count: number;
    gap: boolean;
  })[];

  number: number;
  valid: boolean;
  time_ms: number | null;
  sample_count: number;
  reasons: string[];
  metadata: AttemptContext &
    Partial<Record<`sector${number}_ms`, number>> & {
      compound?: number;
      visual_compound?: number;
      tyre_age_laps?: number;
      flashback?: boolean;
    };
};
export type Session = {
  session_id: number;
  stats?: {
    completed: number;
    valid: number;
    best_ms: number | null;
    mean_ms: number | null;
  };
  uid: string;
  profile: string;
  hz: number;
  metadata: {
    goal?: string;
    goal_source?: string;
    imported?: boolean;
    reason?: string;
    model?: string;
    device?: string;
    platform?: string;
    track_id?: number;
    track_length_m?: number;
    sector2_start_m?: number;
    sector3_start_m?: number;
    session_type?: number;
    air_temp_c?: number;
    track_temp_c?: number;
  };
  laps: Lap[];
};
export type Connection = {
  status:
    | "waiting"
    | "live"
    | "paused"
    | "ended"
    | "error"
    | "format"
    | "offline"
    | "connecting";
  udp_port?: number;
  ip?: string;
  session_id?: number;
  generation?: string;
};
export type Live = {
  type: "live";
  sample: Sample;
  session_id: number;
  track_id: number;
  received_ms: number;
  frozen?: boolean;
  lap_time_ms?: number;
  valid?: boolean;
};
export type Event =
  | Live
  | { type: "rewind"; session_id: number; generation?: string }
  | ({ type: "hello" | "status" } & Connection)
  | {
      type: "report";
      session_id: number;
      lap: number;
      reason: string | null;
      corners: ComparisonCorner[];
    }
  | { type: "lap_closed"; session_id: number; lap: number };

export type ComparisonPoint = {
  break_before?: boolean;
  distance_m: number;
  delta_ms: number;
  a: Record<string, number>;
  b: Record<string, number>;
};
export type CornerCoaching = {
  code: string | null;
  advice: string | null;
  reason: string | null;
  facts: Record<string, number>;
  secondary: string[];
  confidence: string;
};
export type ComparisonCorner = {
  id: number;
  start_m: number;
  apex_m: number;
  end_m: number;
  elapsed_delta_s: number | null;
  speed_delta_s: number | null;
  apex_speed_a_kmh: number | null;
  apex_speed_b_kmh: number | null;
  coaching?: CornerCoaching;
};
export type Comparison = {
  reference: { session_id: number; number: number } | null;
  strategy: "fastest" | "median" | "manual";
  eligible: boolean;
  estimated: boolean;
  reasons: string[];
  points: ComparisonPoint[];
  corners: ComparisonCorner[];
};

export type AnnotationCode =
  | "late_brake"
  | "early_brake"
  | "early_throttle"
  | "late_throttle"
  | "low_apex_speed"
  | "excess_steer"
  | "wrong_gear"
  | "unstable"
  | "no_significant_loss"
  | "uncertain";

export type CornerLabel = {
  corner_id: number;
  code: AnnotationCode;
  note: string;
};

export type AnnotationSheet = {
  version: 1;
  dataset: string;
  session_id: number;
  lap: number;
  track_id: number;
  goal: "push" | "qualifying";
  reference: NonNullable<Comparison["reference"]>;
  points: ComparisonPoint[];
  corners: Omit<ComparisonCorner, "coaching">[];
  labels: CornerLabel[];
};
