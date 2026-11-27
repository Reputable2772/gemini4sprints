"""Agent tool package and Lead Investigator function declarations (ARCHITECTURE.md Section 6.5)."""

from __future__ import annotations

from typing import Any

from app.tools.precedent_tools import search_precedent_casebook
from app.tools.spatial_weather_tools import analyze_spatial_neighbors_and_wind
from app.tools.telemetry_tools import inspect_measurement_integrity
from app.tools.temporal_gate import (
    ParsedTimestamp,
    TemporalFence,
    ToolWarning,
    compute_tool_cache_key,
    ensure_utc,
    extract_html_published_at,
    format_utc_iso,
    now_utc,
    parse_publication_timestamp,
)
from app.tools.web_news_tools import search_multilingual_web_news
from app.tools.youtube_tools import (
    discover_and_analyze_youtube,
    extract_youtube_video_id,
    parse_iso8601_duration_seconds,
)


def build_lead_investigator_tools() -> list[dict[str, Any]]:
    """Return the 5 canonical Gemini Interactions API function tool declarations (Section 6.5)."""
    hypothesis_enum = [
        "sensor_fault",
        "humidity_inversion_artifact",
        "localized_upwind_source",
        "regional_or_festival_plume",
        "routine_diurnal_traffic",
    ]
    return [
        {
            "type": "function",
            "name": "inspect_measurement_integrity",
            "description": (
                "Mandatory Stage-1 measurement gate (BR-02): inspects target station telemetry "
                "for dropouts, flatlined streaks, channel saturation, PM2.5 > PM10 physical "
                "impossibility, PM2.5/PM10 aerosol class ratio, co-located gas (NO2/SO2/CO) "
                "co-movement, RH >= 90% mist artifacts, and diurnal/seasonal baseline z-score."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "window_hours_before": {
                        "type": "integer",
                        "description": "Hours before anchor_ts to inspect (default 12).",
                    },
                    "window_hours_after": {
                        "type": "integer",
                        "description": "Hours after anchor_ts (forced to 0 in strict_replay).",
                    },
                },
            },
        },
        {
            "type": "function",
            "name": "analyze_spatial_neighbors_and_wind",
            "description": (
                "Stage-2 spatial & meteorological expansion (FR-SPAT-01..03, BR-03, EX-02): "
                "computes Haversine distances, bearings, upwind/downwind sector alignment "
                "against wind_dir_deg, urban neighbor disconfirmation (< 15 km), and sparse "
                "district guard (> 50 km)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "radius_km": {
                        "type": "number",
                        "description": "Search radius in kilometers around target station (default 50.0).",
                    },
                },
            },
        },
        {
            "type": "function",
            "name": "search_precedent_casebook",
            "description": (
                "Stage-3 historical precedent lookup (FR-HIST-01..03): retrieves curated and "
                "agent-inferred Karnataka precedent episodes matching station/zone/pollutant/season "
                "signature, capping live research on uncataloged historical spikes to max 2."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "top_k": {
                        "type": "integer",
                        "description": "Maximum precedent matches to return (default 5).",
                    },
                    "research_uncataloged_matches": {
                        "type": "boolean",
                        "description": "Whether to run bounded past-date lookup on up to 2 uncataloged matches.",
                    },
                },
            },
        },
        {
            "type": "function",
            "name": "corroborate_external_sources",
            "description": (
                "Stage-4 parallel English + Kannada open-source corroboration across news websites, "
                "blogs, civic/KSPCB/BBMP notices, live RSS (live mode only), and quota-safe YouTube "
                "broadcast video inspection, strictly bounded by the active TemporalFence."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "focus_queries_en": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Targeted English search queries based on spatial/pollutant clues.",
                    },
                    "focus_queries_kn": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Targeted Kannada script search queries for regional media/video.",
                    },
                    "source_focus": {
                        "type": "string",
                        "enum": [
                            "all",
                            "localized_industrial_or_ward",
                            "regional_or_festival",
                        ],
                        "description": "Scope of external corroboration based on current leading hypotheses.",
                    },
                },
                "required": ["focus_queries_en", "focus_queries_kn", "source_focus"],
            },
        },
        {
            "type": "function",
            "name": "record_direction_pivot",
            "description": (
                "Explicitly log an investigative Change Direction (pivot) event (FR-AGNT-03) "
                "when telemetry or spatial evidence disconfirms a prior hypothesis."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "from_hypothesis": {
                        "type": "string",
                        "enum": hypothesis_enum,
                        "description": "Hypothesis being downgraded or ruled out.",
                    },
                    "to_hypothesis": {
                        "type": "string",
                        "enum": hypothesis_enum,
                        "description": "New leading hypothesis to investigate.",
                    },
                    "trigger_source": {
                        "type": "string",
                        "description": "Tool or evidence source that triggered the pivot.",
                    },
                    "rationale": {
                        "type": "string",
                        "description": "Clear explanation of why the prior path was downgraded.",
                    },
                },
                "required": [
                    "from_hypothesis",
                    "to_hypothesis",
                    "trigger_source",
                    "rationale",
                ],
            },
        },
    ]


__all__ = [
    "ParsedTimestamp",
    "TemporalFence",
    "ToolWarning",
    "analyze_spatial_neighbors_and_wind",
    "build_lead_investigator_tools",
    "compute_tool_cache_key",
    "discover_and_analyze_youtube",
    "ensure_utc",
    "extract_html_published_at",
    "extract_youtube_video_id",
    "format_utc_iso",
    "inspect_measurement_integrity",
    "now_utc",
    "parse_iso8601_duration_seconds",
    "parse_publication_timestamp",
    "search_multilingual_web_news",
    "search_precedent_casebook",
]
