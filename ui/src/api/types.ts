// The ATC API's shapes (atc_api/*.py). Hand-written for the sample; generate them from /openapi.json once the API
// settles (see "Typed clients" in the @rhoe/data README).
import type { FeatureCollection, LineString, Point, Polygon } from "geojson";

/** A SUMA Data module package whose network the page works on (`?package=`). */
export interface PackageInfo {
  id: string;
  title: string;
  city: string;
  /** the stages it holds: "network", "zone", "demand" … */
  stages: string[];
  network_sha256: string;
}

export interface NetworkInfo {
  id: string;
  name: string;
  /** [west, south, east, north] */
  bbox: [number, number, number, number];
  edges: number;
  traffic_lights: number;
  cycle_seconds: number;
  /** the reference Region A (and the demand profiles) exist: LuST only */
  reference_region: boolean;
  /** null: the LuST reference network */
  package: PackageInfo | null;
  /** the demand built for the package in SUMA (its own, or a package built from it); null: none yet, or LuST */
  demand: PackageDemand | null;
}

/** The routed demand SUMA's Simulate panel built for a package: what training and perimeter-control runs simulate. */
export interface PackageDemand {
  package_id: string;
  title: string;
  vehicles: number | null;
  begin_s: number;
  end_s: number;
  standard: string | null;
  scale: number | null;
  built_at: string | null;
}

/** A suggested Region A (POST /perimeter/suggest): trainable, busy in the package's demand, bounded by lights ATC controls. */
export interface PerimeterSuggestion {
  size: "small" | "medium" | "large";
  polygon: Polygon;
  region_edge_count: number;
  region_length_km: number;
  /** lights ATC controls on its boundary, of `lights_on_boundary` */
  lights: number;
  lights_on_boundary: number;
  crossings: Analysis["crossings"];
  /** share of the boundary crossings at lights ATC controls */
  controlled_share: number;
  action_bounds: [number, number] | null;
  /** traffic per lane in it against the whole network's (null: no demand yet) */
  demand_density: number | null;
}

export interface Suggestions {
  items: PerimeterSuggestion[];
  total: number;
  /** what the suggestions are based on: the package's demand, or the network alone (no demand yet) */
  basis: "demand" | "network";
  demand: PackageDemand | null;
}

/** A package of the SUMA Data module, for the top bar's picker. */
export interface PackageListItem {
  id: string;
  _id: string;
  title: string;
  city: string | null;
  stages: string[];
  built_at: string | null;
  parent: string | null;
  has_demand: boolean;
}

export type EdgeCollection = FeatureCollection<LineString, { id: string; lanes: number; speed: number; type: string }>;
export type LightCollection = FeatureCollection<Point, { id: string; phases: number; links: number }>;

export type PhaseRole = "ba" | "ab" | "fixed";
export type DetectedRole = "ba" | "ab" | "mixed" | "none";
export type LightStatus = "ok" | "warning" | "error" | "excluded";

export interface LightOverride {
  include?: boolean | null;
  /** phase index -> role, for green phases */
  roles?: Record<string, PhaseRole>;
}
export type Overrides = Record<string, LightOverride>;

export interface PhaseReport {
  index: number;
  state: string;
  duration: number;
  green: boolean;
  detected: DetectedRole | null;
  role: PhaseRole;
  overridden: boolean;
}

export interface LightReport {
  id: string;
  /** [lon, lat] */
  location: [number, number];
  crossings_in: number;
  crossings_out: number;
  included: boolean;
  status: LightStatus;
  messages: string[];
  phases: PhaseReport[];
  green_budget: number;
  bounds: [number, number] | null;
  /** a gate: a new traffic light at an unsignalised entry to Region A (GateCandidate), not one the network has */
  gate?: boolean;
}

/**
 * A boundary junction without a traffic light where traffic enters Region A: where a gate (a new metering light) could
 * go. Only priority junctions are suitable. The baseline and the disruption run with the chosen gates too (idle: the
 * junction's right of way today), so the comparison stays fair.
 */
export interface GateCandidate {
  junction: string;
  /** [lon, lat] */
  location: [number, number];
  /** B→A movements entering Region A there */
  inbound_crossings: number;
  /** vehicles of the package's demand entering there (null: no demand) */
  inbound_demand: number | null;
  /** the Region B roads entering there */
  roads: string[];
  suitable: boolean;
  /** why it is not suitable (null when it is) */
  reason: string | null;
}

export interface PerimeterSpec {
  version: number;
  network: string;
  region_a_edges: string[];
  signals: Array<{ id: string; ba_phases: number[]; ab_phases: number[]; gate?: boolean }>;
  gates?: string[];
}

export interface Analysis {
  region_a_edges: string[];
  region_edge_count: number;
  region_length_km: number;
  lights: LightReport[];
  crossings: { controlled: number; other_lights: number; unsignalised: number };
  action_bounds: [number, number] | null;
  min_green: number;
  valid: boolean;
  errors: string[];
  perimeter: PerimeterSpec | null;
  /** where gates could go, most demand first */
  gate_candidates: GateCandidate[];
  /** the chosen gates that are suitable (each also a light in `lights`, with gate: true) */
  gates: string[];
}

/** Exactly one region source. */
export type RegionSource = { preset: "reference" } | { polygon: Polygon } | { region_a_edges: string[] };

export interface AnalyzeRequest {
  /** a Data module package id; left out for LuST */
  package?: string;
  preset?: "reference";
  polygon?: Polygon;
  region_a_edges?: string[];
  overrides: Overrides;
  min_green: number;
  /** junction ids of gates to add (GateCandidate); left out: none */
  gates?: string[];
}

export interface DemandProfile {
  id: string;
  _id: string;
  name: string;
  description: string;
  trips_08_09: number;
}

export interface TrainingSettings {
  episodes: number;
  generators: number;
  min_green: number;
  noise: number;
  seed: number;
  sumo_seed: number;
  exploration_seed: number;
  begin: number;
  duration: number;
  train_sample_size: number;
  critic_epochs: number;
  critic_batch_size: number;
  critic_validation_fraction: number;
  critic_patience: number;
  actor_steps: number;
  target_update_period: number;
}

export interface JobCreate {
  name: string;
  region_a_edges: string[];
  overrides: Overrides;
  demand_profile: string;
  training: TrainingSettings;
}

/** What the perimeter page saves: the analysis request (region, lights) and the training settings. */
export interface ConfigCreate extends AnalyzeRequest {
  name: string;
  /** "package": the package's own demand; for LuST a demand profile id */
  demand: string;
  training: TrainingSettings;
}

/** A saved perimeter configuration (atc_api/configs.py): what the SUMA Run panel will run with. */
export interface SavedConfig {
  id: string;
  _id: string;
  name: string;
  package_id: string | null;
  network: { id: string; name: string; sha256: string | null };
  region: RegionSource;
  overrides: Overrides;
  min_green: number;
  /** gates added at unsignalised entries (absent in configurations saved before gates) */
  gates?: string[];
  demand: string;
  training: TrainingSettings;
  perimeter: PerimeterSpec;
  summary: {
    signals: number;
    region_edge_count: number;
    region_length_km: number;
    action_bounds: [number, number] | null;
    crossings: Analysis["crossings"];
  };
  created_at: string;
  updated_at: string;
}

export type JobStatus = "queued" | "running" | "completed" | "failed" | "cancelled";

export interface TrainingRound {
  episode: number;
  mean_reward: number | null;
  mean_tts: number | null;
  mean_completed: number | null;
  mean_completion_rate: number | null;
  critic_loss: number | null;
  actor_loss: number | null;
  elapsed_seconds: number | null;
}

export interface TrainingJob {
  id: string;
  _id: string;
  kind: "training";
  /** A trained agent (agent.pt) exists: written after the first round. */
  has_agent: boolean;
  name: string;
  status: JobStatus;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
  error: string | null;
  return_code: number | null;
  /** The demand profile's display name. */
  demand_profile: string;
  spec: JobCreate;
  perimeter: {
    region_edge_count: number;
    region_length_km: number;
    signals: string[];
    action_bounds: [number, number];
    crossings: Analysis["crossings"];
  };
  progress: {
    rounds_done: number;
    rounds_total: number;
    fraction: number;
    eta_seconds: number | null;
    current: { episode: number; simulations_done: number; simulations: number } | null;
  };
  /** Only on GET /training-jobs/:id */
  rounds?: TrainingRound[];
}

export interface ListPage<T> {
  items: T[];
  total: number;
}

/** POST /training-jobs/:id/comparisons. Unset fields follow the training job (D4.5, section 5.1 defaults). */
export interface ComparisonCreate {
  name?: string;
  demand_profile?: string;
  /** Constant B→A budgets in seconds; omitted = low, midpoint and high of the action range. */
  fixed_budgets?: number[];
  include_agent: boolean;
  sumo_seeds: number[];
  workers: number;
}

/** One controller's mean over the seeds, and its change against the best fixed-time budget (lowest TTS). */
export interface ComparisonRow {
  /** "fixed-32.5" or "agent" */
  controller: string;
  runs: number;
  completed: number;
  /** Total time spent, vehicle-seconds */
  tts: number;
  best_fixed: string | null;
  /** Fractions: 0.0064 = +0.64% */
  completed_change: number | null;
  tts_change: number | null;
}

export interface ComparisonCycle {
  /** Simulation clock at the start of the cycle, seconds after midnight */
  time: number;
  ba_seconds: number;
  completed: number;
  tts: number;
  accumulation_a: number;
  accumulation_b: number;
}

export interface ComparisonResults {
  summary: ComparisonRow[];
  /** Per controller: one row per control cycle, mean over the seeds */
  cycles: Record<string, ComparisonCycle[]>;
  runs: Array<{ controller: string; sumo_seed: number; completed: number; tts: number; elapsed_seconds: number }>;
}

export interface Comparison {
  id: string;
  _id: string;
  kind: "comparison";
  name: string;
  status: JobStatus;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
  error: string | null;
  return_code: number | null;
  demand_profile: string;
  spec: {
    demand_profile: string;
    fixed_budgets: number[];
    include_agent: boolean;
    sumo_seeds: number[];
    workers: number;
    training_job_id: string;
    training_job_name: string;
    /** Training rounds finished when the agent was copied */
    agent_rounds: number | null;
    begin: number;
    duration: number;
    min_green: number;
    controllers: string[];
  };
  perimeter: TrainingJob["perimeter"];
  progress: { runs_done: number; runs_total: number; fraction: number; eta_seconds: number | null };
  /** The list has the summary only; GET /comparisons/:id has everything. */
  results: ComparisonResults | ComparisonRow[];
}
