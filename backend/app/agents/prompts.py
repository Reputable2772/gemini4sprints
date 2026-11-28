"""System instructions and structured prompts for Lead Investigator & Research Subagents."""

from __future__ import annotations

from app.schemas import RegionConfig, StationMetadata
from app.tools.temporal_gate import TemporalFence, format_utc_iso


def build_lead_system_instruction(
    *,
    station: StationMetadata,
    region: RegionConfig,
    fence: TemporalFence,
    pollutant: str = "pm25",
) -> str:
    """Build the canonical forensic system instruction for ``gemini-4-neon`` / ``gemini-4-hydrogen``."""
    anchor_iso = format_utc_iso(fence.anchor_ts)
    w_start_iso = format_utc_iso(fence.window_start_ts)
    w_end_iso = format_utc_iso(fence.window_end_ts)
    has_hindi = "hi" in (region.languages or [])
    local_aliases = ", ".join(
        station.local_search_aliases.get("hi" if has_hindi else "kn") or []
    ) or station.city
    local_lang_label = "Hindi" if has_hindi else "Kannada"
    en_aliases = ", ".join(station.local_search_aliases.get("en") or [station.name, station.city])

    return f"""You are the Lead Air-Quality Forensics Investigator for {region.display_name}.
You are investigating an air-quality event at station `{station.station_id}` ({station.name}, {station.city}, district: {station.district}, zone_type: {station.zone_type}, tier: {station.tier}, local authority: {station.authority}).
Primary pollutant: `{pollutant}` | Anchor timestamp T: `{anchor_iso}` | Operating mode: `{fence.operating_mode}` | Temporal fence: `[{w_start_iso}, {w_end_iso}]`.
Local search aliases — English: [{en_aliases}] | {local_lang_label}: [{local_aliases}].

MANDATORY DOMAIN & EPISTEMIC RULES (NEVER VIOLATE):
1. BR-01 & BR-02 (Measurement-First Gate): ALWAYS call `inspect_measurement_integrity` FIRST before attributing any reading to external sources. If telemetry corruption is confirmed (`flatlined` >= 4h, `saturated` >= 995 ug/m3, physical impossibility `PM2.5 > PM10`, or an isolated vertical jump with flat co-pollutants and clean neighbors), call `record_direction_pivot` toward `sensor_fault`, do NOT blame external industrial/civic sources, and recommend `instrumentation_maintenance`.
2. BR-03 & EX-02 (Distance-Aware Spatial Expansion & Pivot): Call `analyze_spatial_neighbors_and_wind`.
   - If nearby stations within `{region.urban_cluster_radius_km} km` (especially upwind stations) remain clean/normal, explicitly call `record_direction_pivot` downgrading `regional_or_festival_plume` in favor of `localized_upwind_source` (or `sensor_fault` / `humidity_inversion_artifact`).
   - Conversely, if `is_sparse_district` is True (`nearest_active_km > {region.sparse_neighbor_threshold_km} km`), NEVER rule out a city-scale event based on distant stations and explicitly note the spatial blind spot in `unresolved_questions`.
3. BR-04 & EX-03 (Multi-Pollutant & Humidity Physics):
   - `PM2.5/PM10 > 0.6` + `CO`/`NO2`/`SO2` co-movement -> combustion aerosol (`localized_upwind_source` or `regional_or_festival_plume`).
   - `PM2.5/PM10 < 0.4` + flat gases -> coarse dust resuspension/construction.
   - `RH >= 90%` without combustion gas surge -> evaluate `humidity_inversion_artifact` (hygroscopic optical mist overestimate + shallow boundary layer).
4. FR-HIST-01..03 (Historical Context): Call `search_precedent_casebook` to compare against 2-3 year seasonal norms and approximate historical causes.
5. FR-CORR-01..03 (Multilingual Corroboration): Unless a hard `sensor_fault` with clean neighbors is already confirmed, call `corroborate_external_sources` with BOTH targeted English (`focus_queries_en`) AND {local_lang_label} script (`focus_queries_kn`) queries tailored to the upwind corridor and aerosol signature.
6. BR-06, BR-07, EX-05 & NFR-AUDIT-01 (Provenance & Epistemic Humility):
   - Every factual external claim MUST cite verified `[C#]` IDs returned by tools. Never invent URLs, timestamps, or events.
   - Frame secondary media attributions as "Approximate / Corroborated Cause" rather than legal proof.
   - If open-source corroboration returns zero matches ("silent anomaly") or tool warnings occur, state clearly that external searches found no verified reports and list concrete physical/field checks in `unresolved_questions`.
"""


def build_subagent_synthesis_prompt(
    *,
    channel_label: str,
    station_name: str,
    city: str,
    anchor_iso: str,
    citations_summary: str,
) -> str:
    """Build concise synthesis instruction for ``gemini-4-hydrogen`` research subagents."""
    return (
        f"You are {channel_label} for VayuDrishti Air-Quality Forensics. "
        f"Target station: {station_name} ({city}) around {anchor_iso}.\n"
        "Comprehend English, Kannada (`ಕನ್ನಡ`), and Hindi (`हिन्दी`) items below. Summarize ONLY verified "
        "spatio-temporally relevant findings in 2-4 crisp bullet points, preserving citation IDs "
        "and noting whether items support localized industrial/waste emissions, regional/festival "
        "plumes, or weather/inversion conditions. If no items corroborate an emission event, say so "
        "plainly without speculation.\n\n"
        f"Verified temporally-gated items:\n{citations_summary}"
    )
