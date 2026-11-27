/**
 * Canonical TypeScript interfaces mirroring backend/app/schemas.py
 * and VayuDrishti REST + SSE contracts.
 */

export type OperatingMode = 'live' | 'past_date' | 'strict_replay';
export type StationTier = 'core' | 'live_sparse';
export type ZoneType = 'industrial' | 'traffic' | 'residential' | 'background' | 'commercial';
export type PollutantId = 'pm25' | 'pm10' | 'no2' | 'so2' | 'co' | 'o3';
export type SeverityLevel = 'normal' | 'moderate' | 'high' | 'extreme';
export type AnomalySeverity = 'moderate' | 'high' | 'extreme';
export type SensorStatus = 'ok' | 'missing' | 'flatlined' | 'saturated' | 'suspect';
export type ProvenanceTier = 'curated' | 'agent_inferred';
export type SeasonId = 'winter_dry' | 'summer_premonsoon' | 'monsoon' | 'postmonsoon_festive';

export type VayuViewStage = 'map' | 'investigation' | 'brief';
export type ThemeMode = 'light' | 'dark';

export type HypothesisId =
  | 'sensor_fault'
  | 'humidity_inversion_artifact'
  | 'localized_upwind_source'
  | 'regional_or_festival_plume'
  | 'routine_diurnal_traffic';

export type AuthorityId =
  | 'instrumentation_maintenance'
  | 'municipal_ward_enforcement'
  | 'kspcb_industrial_inspectorate'
  | 'public_health_advisory';

export type CitationSourceType =
  | 'telemetry'
  | 'weather'
  | 'precedent'
  | 'news'
  | 'blog'
  | 'youtube_video'
  | 'rss'
  | 'civic_notice'
  | 'grounded_search';

export type HypothesisStatus = 'leading' | 'plausible' | 'downgraded' | 'ruled_out';
export type CertaintyLevel = 'high' | 'moderate' | 'low_ambiguous';
export type SectorAlignment = 'upwind' | 'downwind' | 'crosswind' | 'calm_indeterminate';
export type SpikeRelationship = 'synchronous_spike' | 'lagged_spike' | 'clean_normal' | 'no_data';
export type InvestigationStatus = 'running' | 'completed' | 'failed';

export type ResearchPhase =
  | 'measurement'
  | 'spatial'
  | 'precedent'
  | 'corroboration_web'
  | 'corroboration_notice_rss'
  | 'corroboration_youtube'
  | 'synthesis';

export type ResearchStepStatus = 'started' | 'completed' | 'warning';

export const HYPOTHESIS_ORDER: HypothesisId[] = [
  'localized_upwind_source',
  'regional_or_festival_plume',
  'humidity_inversion_artifact',
  'routine_diurnal_traffic',
  'sensor_fault',
];

export const HYPOTHESIS_META: Record<
  HypothesisId,
  { label: string; shortLabel: string; signature: string }
> = {
  localized_upwind_source: {
    label: 'Local Factory, Waste Burning, or Dust Upwind',
    shortLabel: 'Local Source Upwind',
    signature:
      'Nearby monitors stay normal while smoke or dust blows in from a local upwind corridor.',
  },
  regional_or_festival_plume: {
    label: 'City-Wide Smoke & Regional Plume',
    shortLabel: 'City-Wide Smoke',
    signature:
      'Multiple neighboring monitors across the city rise together under broad smoke or festival emissions.',
  },
  humidity_inversion_artifact: {
    label: 'Morning Fog, Mist, or Trapped Air',
    shortLabel: 'Morning Fog / Trapped Air',
    signature:
      'High humidity mist or a shallow overnight inversion layer without fresh fuel-burning gas spikes.',
  },
  routine_diurnal_traffic: {
    label: 'Routine Rush-Hour Traffic',
    shortLabel: 'Rush-Hour Traffic',
    signature:
      'Matches typical morning and evening commuter traffic levels for this road corridor and season.',
  },
  sensor_fault: {
    label: 'Broken or Drifting Sensor',
    shortLabel: 'Broken Sensor',
    signature:
      'Stuck flatline readings, impossible PM2.5 > PM10 physics, saturation cap, or isolated hardware glitch.',
  },
};

export const AUTHORITY_META: Record<
  AuthorityId,
  { title: string; shortTitle: string; jurisdiction: string }
> = {
  instrumentation_maintenance: {
    title: 'Station Instrumentation & Monitoring Network Maintenance Team (KSPCB / CPCB CAAQMS Cell)',
    shortTitle: 'Instrumentation & Maintenance',
    jurisdiction:
      'Sensor calibration, optical chamber drying, telemetry logger & inlet maintenance',
  },
  municipal_ward_enforcement: {
    title: 'Municipal Solid-Waste & Ward Environmental Enforcement (BBMP / Local ULB)',
    shortTitle: 'Municipal Ward Enforcement (BBMP/ULB)',
    jurisdiction:
      'Open waste/biomass burning, road dust suppression, construction debris & ward-level nuisances',
  },
  kspcb_industrial_inspectorate: {
    title: 'KSPCB Regional Office & Industrial Environmental Inspectorate',
    shortTitle: 'KSPCB Industrial Inspectorate',
    jurisdiction:
      'Industrial estate boilers, stack emissions, DG sets, hazardous/chemical plumes & consent compliance',
  },
  public_health_advisory: {
    title: 'KSPCB Central Lab & State Public Health / Air-Quality Advisory Cell',
    shortTitle: 'Public Health & AQI Advisory',
    jurisdiction:
      'City-wide smog/inversion advisories, festival emission advisories & vulnerable-group alerts',
  },
};

// ============================================================================
// Shared Domain & VayuDrishti Dossier Schemas
// ============================================================================

export interface CitationItem {
  citation_id: string;
  source_type: CitationSourceType;
  title: string;
  url: string;
  published_at: string;
  language: 'en' | 'kn' | 'other';
  snippet: string;
  spatial_relevance?: string | null;
}

export interface HypothesisEvaluation {
  hypothesis_id: HypothesisId;
  label: string;
  probability: number;
  independent_support: number;
  status: HypothesisStatus;
  supporting_evidence: string[];
  contradicting_evidence: string[];
  citation_ids: string[];
}

export interface DirectionPivotPayload {
  pivot_id: string;
  seq_ts: string;
  checkpoint: string;
  from_hypothesis: HypothesisId;
  to_hypothesis: HypothesisId;
  trigger_source: string;
  rationale: string;
}

export interface AuthorityRecommendation {
  authority_id: AuthorityId;
  authority_title: string;
  confidence: number;
  rationale: string;
  recommended_actions: string[];
}

export interface NeighborComparisonItem {
  station_id: string;
  name: string;
  city: string;
  lat: number;
  lon: number;
  tier: StationTier;
  distance_km: number;
  bearing_deg: number;
  sector_alignment: SectorAlignment;
  pm25_at_anchor: number | null;
  baseline_pm25: number | null;
  z_score_at_anchor: number | null;
  spike_relationship: SpikeRelationship;
}

export interface SpatialSummary {
  wind_speed_ms?: number | null;
  wind_dir_deg?: number | null;
  blh_m?: number | null;
  rh_pct?: number | null;
  temp_c?: number | null;
  precip_mm?: number | null;
  nearest_active_km?: number | null;
  is_sparse_district?: boolean;
  neighbors?: NeighborComparisonItem[];
  [key: string]: unknown;
}

export interface MeasurementSummary {
  sensor_status?: SensorStatus | string;
  pm25_pm10_ratio?: number | null;
  flatline_hours?: number;
  flags?: string[];
  co_pollutant_deltas?: Record<string, number | null>;
  z_score?: number | null;
  rh_pct?: number | null;
  blh_m?: number | null;
  peak_pm25?: number | null;
  pm25_at_anchor?: number | null;
  pm10_at_anchor?: number | null;
  [key: string]: unknown;
}

export interface PrecedentEpisodeItem {
  precedent_id: string;
  region_id: string;
  station_id: string;
  station_name?: string;
  city?: string;
  zone_type: ZoneType | string;
  episode_ts: string;
  pollutant: PollutantId;
  peak_value: number;
  pm25_pm10_ratio: number | null;
  rh_pct: number | null;
  wind_speed_ms: number | null;
  wind_dir_deg: number | null;
  blh_m: number | null;
  season: SeasonId | string;
  hour_of_day: number;
  signature_tags: string[];
  approximate_cause_title: string;
  approximate_cause_summary: string;
  dominant_hypothesis: HypothesisId;
  citations: CitationItem[];
  provenance_tier: ProvenanceTier;
  source_investigation_id: string | null;
  updated_at: string;
}

export interface HypothesisCheckpointSnapshot {
  step_index: number;
  checkpoint_id: string;
  short_label: string;
  probabilities: Record<HypothesisId, number>;
  deltas_pct: Record<HypothesisId, number>;
  pivot_triggered: boolean;
}

export interface StructuredThoughtStep {
  step_number: number;
  question: string;
  checked_summary: string;
  probability_update: string;
  citation_ids: string[];
  phase: ResearchPhase;
}

export interface BaselineCurvePoint {
  ts: string;
  label_ist: string;
  actual_pm25: number | null;
  baseline_pm25: number | null;
}

export interface InvestigationDossier {
  headline_conclusion: string;
  executive_summary_markdown: string;
  certainty_level: CertaintyLevel;
  dominant_hypothesis: HypothesisId;
  hypotheses: HypothesisEvaluation[];
  direction_pivots: DirectionPivotPayload[];
  spatial_summary: SpatialSummary;
  measurement_summary: MeasurementSummary;
  matched_precedents: Array<Partial<PrecedentEpisodeItem> & Record<string, unknown>>;
  citations: CitationItem[];
  unresolved_questions: string[];
  tool_warnings: string[];
  authority_recommendation: AuthorityRecommendation;
  checkpoint_history?: HypothesisCheckpointSnapshot[];
  thought_steps?: StructuredThoughtStep[];
  baseline_curve?: BaselineCurvePoint[];
}

// ============================================================================
// REST Endpoint Schemas
// ============================================================================

export interface PublicConfigResponse {
  region_id: string;
  google_maps_api_key: string;
}

export interface HealthResponse {
  status: string;
  region_id: string;
  station_count: number;
  core_station_count: number;
  telemetry_row_count: number;
  anomaly_count: number;
  curated_precedent_count: number;
  gemini_configured: boolean;
  maps_configured: boolean;
}

export interface MapDefaultCenter {
  lat: number;
  lon: number;
  zoom: number;
}

export interface StationListItem {
  station_id: string;
  name: string;
  city: string;
  district: string;
  lat: number;
  lon: number;
  zone_type: ZoneType;
  tier: StationTier;
  authority: string;
  monitored_pollutants: PollutantId[];
  latest_ts: string | null;
  latest_pm25: number | null;
  latest_pm10: number | null;
  latest_wind_speed_ms: number | null;
  latest_wind_dir_deg: number | null;
  latest_rh_pct: number | null;
  sensor_status: SensorStatus | string;
  severity: SeverityLevel;
  active_anomaly_id: string | null;
}

export interface StationListResponse {
  region_id: string;
  display_name: string;
  default_center: MapDefaultCenter;
  languages: string[];
  as_of_ts: string | null;
  stations: StationListItem[];
}

export interface StationInspectorResponse {
  station_id: string;
  name: string;
  city: string;
  district: string;
  zone_type: ZoneType;
  tier: StationTier;
  authority: string;
  latest_ts: string | null;
  pm25: number | null;
  pm10: number | null;
  no2: number | null;
  so2: number | null;
  co: number | null;
  o3: number | null;
  wind_speed_ms: number | null;
  wind_dir_deg: number | null;
  wind_cardinal: string | null;
  wind_display: string;
  rh_pct: number | null;
  blh_m: number | null;
  sensor_status: SensorStatus | string;
  severity: SeverityLevel;
  active_anomaly_id: string | null;
  is_no_recent_data: boolean;
  precedents: PrecedentEpisodeItem[];
}

export interface DayRibbonHourSlot {
  hour_ist: number;
  label_ist: string;
  anchor_ts: string;
  pm25: number | null;
  baseline_pm25: number | null;
  severity: SeverityLevel;
  has_spike: boolean;
  is_locked_future: boolean;
}

export interface StationDayRibbonResponse {
  station_id: string;
  date: string;
  min_date: string | null;
  max_date: string | null;
  hours: DayRibbonHourSlot[];
  notable_anomalies: AnomalyItem[];
}

export interface HistorySpanSummary {
  min_ts: string | null;
  max_ts: string | null;
  total_hours_available: number;
  completeness_pct: number;
  annual_p50_pm25: number | null;
  annual_p95_pm25: number | null;
  same_season_prior_year_median_pm25: number | null;
}

export interface TimeseriesPoint {
  ts: string;
  pm25: number | null;
  pm10: number | null;
  no2: number | null;
  so2: number | null;
  co: number | null;
  o3: number | null;
  temp_c: number | null;
  rh_pct: number | null;
  wind_speed_ms: number | null;
  wind_dir_deg: number | null;
  precip_mm: number | null;
  blh_m: number | null;
  sensor_status: SensorStatus | string;
  baseline_pm25_median: number | null;
  baseline_pm25_iqr: number | null;
}

export interface AnomalyItem {
  anomaly_id: string;
  station_id: string;
  station_name?: string;
  city?: string;
  pollutant: PollutantId;
  onset_ts: string;
  peak_ts: string;
  end_ts: string;
  duration_hours: number;
  peak_value: number;
  baseline_value: number;
  z_score: number;
  anomaly_probability: number;
  severity: AnomalySeverity;
  detector_source: string;
  pm25_pm10_ratio: number | null;
  rh_at_peak: number | null;
  wind_speed_at_peak: number | null;
  wind_dir_at_peak: number | null;
  blh_at_peak: number | null;
  pre_sanity_flags: string[];
  demo_scenario_label?: string | null;
}

export interface StationTimeseriesResponse {
  station_id: string;
  tier: StationTier;
  start_ts: string;
  end_ts: string;
  history_span_summary: HistorySpanSummary;
  points: TimeseriesPoint[];
  flagged_anomalies: AnomalyItem[];
}

export interface AnomalyListResponse {
  anomalies: AnomalyItem[];
}

export interface PrecedentListResponse {
  precedents: PrecedentEpisodeItem[];
}

export interface CreateInvestigationRequest {
  region_id?: string;
  station_id: string;
  anomaly_id?: string | null;
  pollutant?: PollutantId;
  operating_mode: OperatingMode;
  anchor_ts?: string | null;
  window_start_ts?: string | null;
  window_end_ts?: string | null;
}

export interface CreateInvestigationResponse {
  investigation_id: string;
  status: InvestigationStatus;
  operating_mode: OperatingMode;
  station_id: string;
  anchor_ts: string;
  window_start_ts: string;
  window_end_ts: string;
  stream_url: string;
}

export interface PinInvestigationRequest {
  approximate_cause_title?: string | null;
  curator_note?: string | null;
}

export interface PinInvestigationResponse {
  investigation_id: string;
  precedent_id: string;
  provenance_tier: ProvenanceTier;
  updated_at: string;
}

export interface HandoffNoteRequest {
  handoff_note: string;
}

export interface HandoffNoteResponse {
  investigation_id: string;
  handoff_note: string;
  dispatched_at: string;
}

// ============================================================================
// SSE Event Payloads & Envelopes
// ============================================================================

export type SSEEventType =
  | 'run_started'
  | 'thinking_delta'
  | 'research_step'
  | 'hypothesis_scores'
  | 'direction_pivot'
  | 'dossier_ready'
  | 'run_error';

export const ALL_SSE_EVENT_TYPES: SSEEventType[] = [
  'run_started',
  'thinking_delta',
  'research_step',
  'hypothesis_scores',
  'direction_pivot',
  'dossier_ready',
  'run_error',
];

export interface RunStartedPayload {
  station_id: string;
  station_name: string;
  city: string;
  pollutant: PollutantId;
  operating_mode: OperatingMode;
  anchor_ts: string;
  window_start_ts: string;
  window_end_ts: string;
  lead_model: string;
}

export interface ThinkingDeltaPayload {
  turn_index: number;
  delta_text: string;
  is_complete: boolean;
}

export interface ResearchStepPayload {
  step_id: string;
  phase: ResearchPhase;
  tool_name: string;
  status: ResearchStepStatus;
  title: string;
  summary: string;
  language_scope: string[];
  citations_found: number;
  temporal_dropped_count: number;
  metrics: Record<string, unknown>;
}

export interface HypothesisScoresPayload {
  checkpoint: string;
  dominant_hypothesis: HypothesisId;
  dominant_confidence: number;
  recommended_authority: AuthorityId;
  probabilities: Record<HypothesisId, number>;
  independent_support: Record<HypothesisId, number>;
}

export interface DossierReadyPayload {
  investigation_id: string;
  provenance_tier: ProvenanceTier;
  pinned_precedent_id: string | null;
  lead_interaction_id: string | null;
  dossier: InvestigationDossier;
}

export interface RunErrorPayload {
  code: string;
  message: string;
  recoverable: boolean;
}

interface BaseSSEEnvelope<TType extends SSEEventType, TPayload> {
  seq: number;
  event_type: TType;
  investigation_id: string;
  ts: string;
  payload: TPayload;
}

export type SSEEventEnvelope =
  | BaseSSEEnvelope<'run_started', RunStartedPayload>
  | BaseSSEEnvelope<'thinking_delta', ThinkingDeltaPayload>
  | BaseSSEEnvelope<'research_step', ResearchStepPayload>
  | BaseSSEEnvelope<'hypothesis_scores', HypothesisScoresPayload>
  | BaseSSEEnvelope<'direction_pivot', DirectionPivotPayload>
  | BaseSSEEnvelope<'dossier_ready', DossierReadyPayload>
  | BaseSSEEnvelope<'run_error', RunErrorPayload>;

export interface InvestigationDetailResponse {
  investigation_id: string;
  region_id: string;
  station_id: string;
  anomaly_id: string | null;
  pollutant: PollutantId;
  operating_mode: OperatingMode;
  anchor_ts: string;
  window_start_ts: string;
  window_end_ts: string;
  status: InvestigationStatus;
  lead_model_used: string;
  lead_interaction_id: string | null;
  provenance_tier: ProvenanceTier;
  pinned_precedent_id: string | null;
  hypothesis_scores: Partial<HypothesisScoresPayload>;
  pivots: DirectionPivotPayload[];
  trace_events: SSEEventEnvelope[];
  dossier: InvestigationDossier | null;
  error_message: string | null;
  created_at: string;
  completed_at: string | null;
  handoff_note?: string | null;
  handoff_dispatched_at?: string | null;
}

export interface GoldenScenarioPreset {
  id: string;
  shortTitle: string;
  subtitle: string;
  badge: string;
  station_id: string;
  anomaly_id: string | null;
  anchor_ts: string;
  operating_mode: OperatingMode;
  accent: 'amber' | 'cyan' | 'violet' | 'emerald' | 'slate';
}
