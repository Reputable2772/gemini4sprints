"""Canonical Pydantic domain, REST, and SSE contracts (Sections 4, 8, and 9 of ARCHITECTURE.md)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Literal

from dateutil import parser as date_parser
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Shared Domain Literal Types & Constants (Section 8.1)
# ---------------------------------------------------------------------------

OperatingMode = Literal["live", "past_date", "strict_replay"]
StationTier = Literal["core", "live_sparse"]
ZoneType = Literal["industrial", "traffic", "residential", "background", "commercial"]
PollutantId = Literal["pm25", "pm10", "no2", "so2", "co", "o3"]
SeverityLevel = Literal["normal", "moderate", "high", "extreme"]
AnomalySeverity = Literal["moderate", "high", "extreme"]
SensorStatus = Literal["ok", "missing", "flatlined", "saturated", "suspect"]
ProvenanceTier = Literal["curated", "agent_inferred"]
SeasonId = Literal["winter_dry", "summer_premonsoon", "monsoon", "postmonsoon_festive"]
InvestigationStatus = Literal["running", "completed", "failed"]

HypothesisId = Literal[
    "sensor_fault",
    "humidity_inversion_artifact",
    "localized_upwind_source",
    "regional_or_festival_plume",
    "routine_diurnal_traffic",
]

AuthorityId = Literal[
    "instrumentation_maintenance",
    "municipal_ward_enforcement",
    "kspcb_industrial_inspectorate",
    "public_health_advisory",
]

CitationSourceType = Literal[
    "telemetry",
    "weather",
    "precedent",
    "news",
    "blog",
    "youtube_video",
    "rss",
    "civic_notice",
    "grounded_search",
]

SSEEventType = Literal[
    "run_started",
    "thinking_delta",
    "research_step",
    "hypothesis_scores",
    "direction_pivot",
    "dossier_ready",
    "run_error",
]

ResearchPhase = Literal[
    "measurement",
    "spatial",
    "precedent",
    "corroboration_web",
    "corroboration_notice_rss",
    "corroboration_youtube",
    "synthesis",
]

ResearchStepStatus = Literal["started", "completed", "warning"]

ALL_HYPOTHESIS_IDS: tuple[HypothesisId, ...] = (
    "sensor_fault",
    "humidity_inversion_artifact",
    "localized_upwind_source",
    "regional_or_festival_plume",
    "routine_diurnal_traffic",
)

ALL_AUTHORITY_IDS: tuple[AuthorityId, ...] = (
    "instrumentation_maintenance",
    "municipal_ward_enforcement",
    "kspcb_industrial_inspectorate",
    "public_health_advisory",
)

HYPOTHESIS_LABELS: dict[HypothesisId, str] = {
    "sensor_fault": "Measurement / Sensor Fault",
    "humidity_inversion_artifact": "Humidity Artifact / Stagnant Inversion",
    "localized_upwind_source": "Localized Upwind Emission Event",
    "regional_or_festival_plume": "City-Wide / Regional or Festival Plume",
    "routine_diurnal_traffic": "Routine Diurnal / Seasonal Traffic Pattern",
}


# ---------------------------------------------------------------------------
# UTC Timestamp & Season Helpers
# ---------------------------------------------------------------------------


def parse_utc_ts(value: str | datetime) -> datetime:
    """Parse an ISO-8601 string or datetime into a timezone-aware UTC datetime."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    parsed = date_parser.isoparse(value.strip())
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def format_utc_ts(value: str | datetime) -> str:
    """Format a datetime or ISO string as canonical UTC ISO-8601 ending in 'Z'."""
    dt = parse_utc_ts(value)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def now_utc() -> datetime:
    """Return current timezone-aware UTC datetime."""
    return datetime.now(UTC)


def now_utc_iso() -> str:
    """Return current UTC timestamp formatted as 'YYYY-MM-DDTHH:MM:SSZ'."""
    return format_utc_ts(now_utc())


def infer_karnataka_season(ts: str | datetime) -> SeasonId:
    """Map UTC timestamp month to Karnataka seasonal taxonomy."""
    month = parse_utc_ts(ts).month
    if month in (12, 1, 2):
        return "winter_dry"
    if month in (3, 4, 5):
        return "summer_premonsoon"
    if month in (6, 7, 8, 9):
        return "monsoon"
    return "postmonsoon_festive"


IST_TZ = timezone(timedelta(hours=5, minutes=30))

_COMPASS_16: tuple[str, ...] = (
    "N",
    "NNE",
    "NE",
    "ENE",
    "E",
    "ESE",
    "SE",
    "SSE",
    "S",
    "SSW",
    "SW",
    "WSW",
    "W",
    "WNW",
    "NW",
    "NNW",
)


def compass_cardinal(deg: float | None) -> str | None:
    """Convert meteorological wind-FROM degrees `[0, 360)` to 16-point compass cardinal."""
    if deg is None:
        return None
    idx = int(((float(deg) + 11.25) % 360.0) // 22.5)
    return _COMPASS_16[idx]


def format_wind_display(
    wind_speed_ms: float | None,
    wind_dir_deg: float | None,
    *,
    calm_threshold_ms: float = 1.0,
) -> tuple[str | None, str]:
    """Return `(wind_cardinal, wind_display)` formatted for Sensor Inspector UI."""
    if wind_speed_ms is None:
        return None, "No Data"
    speed = float(wind_speed_ms)
    if speed < calm_threshold_ms or wind_dir_deg is None:
        return "Calm", f"{speed:.1f} m/s Calm"
    card = compass_cardinal(wind_dir_deg)
    return card, f"{speed:.1f} m/s from {card}"


# ---------------------------------------------------------------------------
# Region & Station Registry Schemas (Section 4)
# ---------------------------------------------------------------------------


class MapCenter(BaseModel):
    lat: float
    lon: float
    zoom: int = 7


class AuthorityDefinition(BaseModel):
    authority_id: AuthorityId
    title: str
    jurisdiction: str


class RegionalFeedItem(BaseModel):
    feed_id: str
    name: str
    lang: str
    kind: str
    url: str


class StationMetadata(BaseModel):
    station_id: str
    cpcb_station_code: str | None = None
    openaq_location_id: int | None = None
    name: str
    city: str
    district: str
    lat: float
    lon: float
    zone_type: ZoneType
    tier: StationTier
    authority: str
    monitored_pollutants: list[PollutantId] = Field(
        default_factory=lambda: ["pm25", "pm10", "no2", "so2", "co", "o3"]
    )
    languages: list[str] = Field(default_factory=lambda: ["en", "kn"])
    local_search_aliases: dict[str, list[str]] = Field(default_factory=dict)


class RegionConfig(BaseModel):
    region_id: str
    display_name: str
    default_center: MapCenter
    urban_cluster_radius_km: float = 15.0
    sparse_neighbor_threshold_km: float = 50.0
    languages: list[str] = Field(default_factory=lambda: ["en", "kn"])
    language_names: dict[str, str] = Field(default_factory=dict)
    authorities: dict[str, AuthorityDefinition] = Field(default_factory=dict)
    regional_rss_feeds: list[RegionalFeedItem] = Field(default_factory=list)
    stations: list[StationMetadata] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Core Evidence, Pivot, Neighbor, and Dossier Schemas (Section 8.1)
# ---------------------------------------------------------------------------


class CitationItem(BaseModel):
    citation_id: str
    source_type: CitationSourceType
    title: str
    url: str
    published_at: str
    language: Literal["en", "kn", "hi", "other"] = "en"
    snippet: str
    spatial_relevance: str | None = None


class HypothesisEvaluation(BaseModel):
    hypothesis_id: HypothesisId
    label: str
    probability: float
    independent_support: float
    status: Literal["leading", "plausible", "downgraded", "ruled_out"]
    supporting_evidence: list[str] = Field(default_factory=list)
    contradicting_evidence: list[str] = Field(default_factory=list)
    citation_ids: list[str] = Field(default_factory=list)


class DirectionPivotPayload(BaseModel):
    pivot_id: str
    seq_ts: str
    checkpoint: str
    from_hypothesis: HypothesisId
    to_hypothesis: HypothesisId
    trigger_source: str
    rationale: str


class AuthorityRecommendation(BaseModel):
    authority_id: AuthorityId
    authority_title: str
    confidence: float
    rationale: str
    recommended_actions: list[str] = Field(default_factory=list)


class NeighborComparisonItem(BaseModel):
    station_id: str
    name: str
    city: str
    lat: float
    lon: float
    tier: StationTier
    distance_km: float
    bearing_deg: float
    sector_alignment: Literal["upwind", "downwind", "crosswind", "calm_indeterminate"]
    pm25_at_anchor: float | None = None
    baseline_pm25: float | None = None
    z_score_at_anchor: float | None = None
    spike_relationship: Literal["synchronous_spike", "lagged_spike", "clean_normal", "no_data"]


class ToolWarning(BaseModel):
    source: str
    code: str = "tool_warning"
    message: str
    recoverable: bool = True


class HypothesisCheckpointSnapshot(BaseModel):
    step_index: Literal[1, 2, 3]
    checkpoint_id: str
    short_label: str
    probabilities: dict[HypothesisId, float]
    deltas_pct: dict[HypothesisId, int]
    pivot_triggered: bool = False


class StructuredThoughtStep(BaseModel):
    step_number: int
    question: str
    checked_summary: str
    probability_update: str
    citation_ids: list[str] = Field(default_factory=list)
    phase: ResearchPhase


class BaselineCurvePoint(BaseModel):
    ts: str
    label_ist: str
    actual_pm25: float | None = None
    baseline_pm25: float | None = None


class InvestigationDossier(BaseModel):
    headline_conclusion: str
    executive_summary_markdown: str
    certainty_level: Literal["high", "moderate", "low_ambiguous"]
    dominant_hypothesis: HypothesisId
    hypotheses: list[HypothesisEvaluation]
    direction_pivots: list[DirectionPivotPayload] = Field(default_factory=list)
    spatial_summary: dict[str, Any] = Field(default_factory=dict)
    measurement_summary: dict[str, Any] = Field(default_factory=dict)
    matched_precedents: list[dict[str, Any]] = Field(default_factory=list)
    citations: list[CitationItem] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    tool_warnings: list[str] = Field(default_factory=list)
    authority_recommendation: AuthorityRecommendation
    checkpoint_history: list[HypothesisCheckpointSnapshot] = Field(default_factory=list)
    thought_steps: list[StructuredThoughtStep] = Field(default_factory=list)
    baseline_curve: list[BaselineCurvePoint] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# SSE Event Payloads & Envelope (Section 9)
# ---------------------------------------------------------------------------


class RunStartedPayload(BaseModel):
    station_id: str
    station_name: str
    city: str
    pollutant: PollutantId
    operating_mode: OperatingMode
    anchor_ts: str
    window_start_ts: str
    window_end_ts: str
    lead_model: str


class ThinkingDeltaPayload(BaseModel):
    turn_index: int
    delta_text: str
    is_complete: bool = False


class ResearchStepPayload(BaseModel):
    step_id: str
    phase: ResearchPhase
    tool_name: str
    status: ResearchStepStatus
    title: str
    summary: str
    language_scope: list[str] = Field(default_factory=lambda: ["en", "kn"])
    citations_found: int = 0
    temporal_dropped_count: int = 0
    metrics: dict[str, Any] = Field(default_factory=dict)


class HypothesisScoresPayload(BaseModel):
    checkpoint: str
    dominant_hypothesis: HypothesisId
    dominant_confidence: float
    recommended_authority: AuthorityId
    probabilities: dict[HypothesisId, float]
    independent_support: dict[HypothesisId, float]


class DossierReadyPayload(BaseModel):
    investigation_id: str
    provenance_tier: ProvenanceTier
    pinned_precedent_id: str | None = None
    lead_interaction_id: str | None = None
    dossier: InvestigationDossier


class RunErrorPayload(BaseModel):
    code: str
    message: str
    recoverable: bool = False


class SSEEventEnvelope(BaseModel):
    seq: int
    event_type: SSEEventType
    investigation_id: str
    ts: str
    payload: dict[str, Any]


# ---------------------------------------------------------------------------
# REST Endpoint Request & Response Schemas (Section 8.2)
# ---------------------------------------------------------------------------


class PublicConfigResponse(BaseModel):
    region_id: str
    google_maps_api_key: str = ""


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"] = "ok"
    region_id: str
    station_count: int
    core_station_count: int
    telemetry_row_count: int
    anomaly_count: int
    curated_precedent_count: int
    gemini_configured: bool
    maps_configured: bool


class StationSummaryItem(BaseModel):
    station_id: str
    name: str
    city: str
    district: str
    lat: float
    lon: float
    zone_type: ZoneType
    tier: StationTier
    authority: str
    monitored_pollutants: list[PollutantId]
    latest_ts: str | None = None
    latest_pm25: float | None = None
    latest_pm10: float | None = None
    latest_wind_speed_ms: float | None = None
    latest_wind_dir_deg: float | None = None
    latest_rh_pct: float | None = None
    sensor_status: str = "missing"
    severity: SeverityLevel = "normal"
    active_anomaly_id: str | None = None


class StationListResponse(BaseModel):
    region_id: str
    display_name: str
    default_center: MapCenter
    languages: list[str]
    as_of_ts: str | None = None
    stations: list[StationSummaryItem]


class HistorySpanSummary(BaseModel):
    min_ts: str | None = None
    max_ts: str | None = None
    total_hours_available: int = 0
    completeness_pct: float = 0.0
    annual_p50_pm25: float | None = None
    annual_p95_pm25: float | None = None
    same_season_prior_year_median_pm25: float | None = None


class TelemetryPoint(BaseModel):
    ts: str
    pm25: float | None = None
    pm10: float | None = None
    no2: float | None = None
    so2: float | None = None
    co: float | None = None
    o3: float | None = None
    temp_c: float | None = None
    rh_pct: float | None = None
    wind_speed_ms: float | None = None
    wind_dir_deg: float | None = None
    precip_mm: float | None = None
    blh_m: float | None = None
    sensor_status: str = "ok"
    baseline_pm25_median: float | None = None
    baseline_pm25_iqr: float | None = None


class AnomalyItem(BaseModel):
    anomaly_id: str
    station_id: str
    station_name: str = ""
    city: str = ""
    pollutant: PollutantId
    onset_ts: str
    peak_ts: str
    end_ts: str
    duration_hours: int
    peak_value: float
    baseline_value: float
    z_score: float
    anomaly_probability: float
    severity: AnomalySeverity
    detector_source: str
    pm25_pm10_ratio: float | None = None
    rh_at_peak: float | None = None
    wind_speed_at_peak: float | None = None
    wind_dir_at_peak: float | None = None
    blh_at_peak: float | None = None
    pre_sanity_flags: list[str] = Field(default_factory=list)
    demo_scenario_label: str | None = None


class StationTimeseriesResponse(BaseModel):
    station_id: str
    tier: StationTier
    start_ts: str
    end_ts: str
    history_span_summary: HistorySpanSummary
    points: list[TelemetryPoint]
    flagged_anomalies: list[AnomalyItem] = Field(default_factory=list)


class AnomalyListResponse(BaseModel):
    anomalies: list[AnomalyItem]


class PrecedentEpisodeItem(BaseModel):
    precedent_id: str
    region_id: str = "karnataka"
    station_id: str
    station_name: str = ""
    city: str = ""
    zone_type: str
    episode_ts: str
    pollutant: PollutantId = "pm25"
    peak_value: float
    pm25_pm10_ratio: float | None = None
    rh_pct: float | None = None
    wind_speed_ms: float | None = None
    wind_dir_deg: float | None = None
    blh_m: float | None = None
    season: SeasonId
    hour_of_day: int
    signature_tags: list[str] = Field(default_factory=list)
    approximate_cause_title: str
    approximate_cause_summary: str
    dominant_hypothesis: HypothesisId
    citations: list[CitationItem] = Field(default_factory=list)
    provenance_tier: ProvenanceTier
    source_investigation_id: str | None = None
    updated_at: str


class PrecedentListResponse(BaseModel):
    precedents: list[PrecedentEpisodeItem]


class CreateInvestigationRequest(BaseModel):
    region_id: str = "karnataka"
    station_id: str
    anomaly_id: str | None = None
    pollutant: PollutantId = "pm25"
    operating_mode: OperatingMode = "live"
    anchor_ts: str | None = None
    window_start_ts: str | None = None
    window_end_ts: str | None = None


class CreateInvestigationResponse(BaseModel):
    investigation_id: str
    status: InvestigationStatus = "running"
    operating_mode: OperatingMode
    station_id: str
    anchor_ts: str
    window_start_ts: str
    window_end_ts: str
    stream_url: str


class InvestigationDetailResponse(BaseModel):
    investigation_id: str
    region_id: str
    station_id: str
    anomaly_id: str | None = None
    pollutant: PollutantId
    operating_mode: OperatingMode
    anchor_ts: str
    window_start_ts: str
    window_end_ts: str
    status: InvestigationStatus
    lead_model_used: str
    lead_interaction_id: str | None = None
    provenance_tier: ProvenanceTier
    pinned_precedent_id: str | None = None
    hypothesis_scores: dict[str, Any] = Field(default_factory=dict)
    pivots: list[DirectionPivotPayload] = Field(default_factory=list)
    trace_events: list[SSEEventEnvelope] = Field(default_factory=list)
    dossier: InvestigationDossier | None = None
    error_message: str | None = None
    handoff_note: str | None = None
    handoff_dispatched_at: str | None = None
    created_at: str
    completed_at: str | None = None


class StationInspectorResponse(BaseModel):
    station_id: str
    name: str
    city: str
    district: str
    lat: float
    lon: float
    zone_type: ZoneType
    tier: StationTier
    authority: str
    operating_mode: OperatingMode = "live"
    effective_ts: str
    latest_ts: str | None = None
    pm25: float | None = None
    pm10: float | None = None
    no2: float | None = None
    so2: float | None = None
    co: float | None = None
    o3: float | None = None
    temp_c: float | None = None
    wind_speed_ms: float | None = None
    wind_dir_deg: float | None = None
    wind_cardinal: str | None = None
    wind_display: str = "No Data"
    rh_pct: float | None = None
    blh_m: float | None = None
    baseline_pm25: float | None = None
    pm25_pm10_ratio: float | None = None
    sensor_status: str = "missing"
    severity: SeverityLevel = "normal"
    active_anomaly_id: str | None = None
    is_no_recent_data: bool = True
    precedents: list[PrecedentEpisodeItem] = Field(default_factory=list)


class DayRibbonHourSlot(BaseModel):
    hour_ist: int
    label_ist: str
    anchor_ts: str
    pm25: float | None = None
    baseline_pm25: float | None = None
    severity: SeverityLevel = "normal"
    has_spike: bool = False
    is_locked_future: bool = False


class StationDayRibbonResponse(BaseModel):
    station_id: str
    date: str
    min_date: str | None = None
    max_date: str | None = None
    hours: list[DayRibbonHourSlot]
    notable_anomalies: list[AnomalyItem] = Field(default_factory=list)


class HandoffNoteRequest(BaseModel):
    handoff_note: str


class HandoffNoteResponse(BaseModel):
    investigation_id: str
    handoff_note: str
    dispatched_at: str


class PinInvestigationRequest(BaseModel):
    approximate_cause_title: str | None = None
    curator_note: str | None = None


class PinInvestigationResponse(BaseModel):
    investigation_id: str
    precedent_id: str
    provenance_tier: Literal["curated"] = "curated"
    updated_at: str
