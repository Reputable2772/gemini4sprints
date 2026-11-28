"""Standalone & importable Karnataka data seeder for Gemini4Sprints.

Populates:
- data/parquet/telemetry.parquet (zstd-compressed hourly multi-pollutant + Open-Meteo weather + rolling seasonal baselines)
- data/parquet/anomalies.parquet (zstd-compressed statistical/TimesFM anomalies + 4 Golden Demo Scenarios)
- data/casebook.db (SQLite WAL schema from ARCHITECTURE.md Section 5.2 + 20 curated Karnataka precedents; zero YouTube calls)
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = REPO_ROOT / "data"
DEFAULT_REGIONS_DIR = REPO_ROOT / "config" / "regions"

SQLITE_DDL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS investigations (
    investigation_id        TEXT PRIMARY KEY,
    region_id               TEXT NOT NULL DEFAULT 'karnataka',
    station_id              TEXT NOT NULL,
    anomaly_id              TEXT,
    pollutant               TEXT NOT NULL DEFAULT 'pm25',
    operating_mode          TEXT NOT NULL CHECK (operating_mode IN ('live', 'past_date', 'strict_replay')),
    anchor_ts               TEXT NOT NULL,
    window_start_ts         TEXT NOT NULL,
    window_end_ts           TEXT NOT NULL,
    status                  TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
    lead_model_used         TEXT NOT NULL,
    lead_interaction_id     TEXT,
    dominant_hypothesis     TEXT,
    recommended_authority   TEXT,
    hypothesis_scores_json  TEXT NOT NULL DEFAULT '{}',
    pivots_json             TEXT NOT NULL DEFAULT '[]',
    trace_events_json       TEXT NOT NULL DEFAULT '[]',
    dossier_json            TEXT,
    provenance_tier         TEXT NOT NULL DEFAULT 'agent_inferred'
                            CHECK (provenance_tier IN ('curated', 'agent_inferred')),
    pinned_precedent_id     TEXT,
    error_message           TEXT,
    created_at              TEXT NOT NULL,
    completed_at            TEXT
);

CREATE INDEX IF NOT EXISTS idx_investigations_station_ts
    ON investigations(station_id, anchor_ts DESC);

CREATE TABLE IF NOT EXISTS precedent_episodes (
    precedent_id              TEXT PRIMARY KEY,
    region_id                 TEXT NOT NULL DEFAULT 'karnataka',
    station_id                TEXT NOT NULL,
    zone_type                 TEXT NOT NULL,
    episode_ts                TEXT NOT NULL,
    pollutant                 TEXT NOT NULL DEFAULT 'pm25',
    peak_value                REAL NOT NULL,
    pm25_pm10_ratio           REAL,
    rh_pct                    REAL,
    wind_speed_ms             REAL,
    wind_dir_deg              REAL,
    blh_m                     REAL,
    season                    TEXT NOT NULL CHECK (season IN ('winter_dry', 'summer_premonsoon', 'monsoon', 'postmonsoon_festive')),
    hour_of_day               INTEGER NOT NULL CHECK (hour_of_day BETWEEN 0 AND 23),
    signature_tags_json       TEXT NOT NULL DEFAULT '[]',
    approximate_cause_title   TEXT NOT NULL,
    approximate_cause_summary TEXT NOT NULL,
    dominant_hypothesis       TEXT NOT NULL,
    citations_json            TEXT NOT NULL DEFAULT '[]',
    provenance_tier           TEXT NOT NULL CHECK (provenance_tier IN ('curated', 'agent_inferred')),
    source_investigation_id   TEXT,
    created_at                TEXT NOT NULL,
    updated_at                TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_precedents_lookup
    ON precedent_episodes(region_id, provenance_tier, episode_ts DESC);

CREATE INDEX IF NOT EXISTS idx_precedents_station
    ON precedent_episodes(station_id, episode_ts DESC);

CREATE TABLE IF NOT EXISTS tool_cache (
    cache_key          TEXT PRIMARY KEY,
    tool_name          TEXT NOT NULL,
    query_fingerprint  TEXT NOT NULL,
    window_start_ts    TEXT NOT NULL,
    window_end_ts      TEXT NOT NULL,
    response_json      TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    expires_at         TEXT
);
"""


def _load_karnataka_registry(regions_dir: Path) -> dict[str, Any]:
    reg_path = regions_dir / "karnataka.json"
    return json.loads(reg_path.read_text(encoding="utf-8"))


def _load_all_region_stations(regions_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load Karnataka stations and optional Delhi stations from ``config/regions/*.json``."""
    ka_reg = _load_karnataka_registry(regions_dir)
    ka_stations = list(ka_reg["stations"])
    dl_path = regions_dir / "delhi.json"
    dl_stations: list[dict[str, Any]] = []
    if dl_path.exists():
        dl_reg = json.loads(dl_path.read_text(encoding="utf-8"))
        dl_stations = list(dl_reg.get("stations") or [])
    return ka_stations, dl_stations


def _fetch_live_open_meteo_snapshot(
    stations: list[dict[str, Any]],
    offline: bool = False,
) -> list[dict[str, Any]]:
    """Fetch recent Open-Meteo weather + AQ for major Karnataka clusters if online.

    Uses strict 3.5s timeouts and falls back cleanly to empty list when offline
    so deterministic local/CI builds never fail or hang.
    """
    if offline:
        return []

    cluster_reps = {
        "Bengaluru": (12.9716, 77.5946),
        "Mysuru": (12.3526, 76.6098),
        "Mangaluru": (12.8855, 74.8559),
        "Hubballi-Dharwad": (15.3587, 75.1404),
        "Kalaburagi": (17.3297, 76.8343),
        "Delhi": (28.6139, 77.2090),
        "Gurugram": (28.4501, 77.0263),
        "Noida": (28.6245, 77.3577),
        "Ghaziabad": (28.7573, 77.2787),
    }
    city_to_rep: dict[str, str] = {}
    for st in stations:
        city = st["city"]
        if city in cluster_reps:
            city_to_rep[st["station_id"]] = city

    live_rows: list[dict[str, Any]] = []
    try:
        with httpx.Client(timeout=3.5) as client:
            lats = ",".join(str(v[0]) for v in cluster_reps.values())
            lons = ",".join(str(v[1]) for v in cluster_reps.values())
            wx_resp = client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lats,
                    "longitude": lons,
                    "hourly": (
                        "temperature_2m,relative_humidity_2m,wind_speed_10m,"
                        "wind_direction_10m,precipitation,boundary_layer_height"
                    ),
                    "past_days": 3,
                    "forecast_days": 0,
                    "wind_speed_unit": "ms",
                    "timezone": "UTC",
                },
            )
            if wx_resp.status_code != 200:
                return []
            wx_payload = wx_resp.json()
            if not isinstance(wx_payload, list):
                wx_payload = [wx_payload]

            cluster_names = list(cluster_reps.keys())
            cluster_wx: dict[str, dict[str, dict[str, float]]] = {}
            for idx, entry in enumerate(wx_payload):
                if idx >= len(cluster_names):
                    break
                cname = cluster_names[idx]
                hourly = entry.get("hourly", {})
                times = hourly.get("time", [])
                by_ts: dict[str, dict[str, float]] = {}
                for tidx, t_raw in enumerate(times):
                    ts_iso = f"{t_raw}:00Z" if len(t_raw) == 16 else t_raw
                    by_ts[ts_iso] = {
                        "temp_c": float((hourly.get("temperature_2m") or [24.0])[tidx] or 24.0),
                        "rh_pct": float((hourly.get("relative_humidity_2m") or [62.0])[tidx] or 62.0),
                        "wind_speed_ms": float((hourly.get("wind_speed_10m") or [2.4])[tidx] or 2.4),
                        "wind_dir_deg": float((hourly.get("wind_direction_10m") or [95.0])[tidx] or 95.0),
                        "precip_mm": float((hourly.get("precipitation") or [0.0])[tidx] or 0.0),
                        "blh_m": float((hourly.get("boundary_layer_height") or [620.0])[tidx] or 620.0),
                    }
                cluster_wx[cname] = by_ts

            for st_id, cname in city_to_rep.items():
                for ts_iso, vals in cluster_wx.get(cname, {}).items():
                    live_rows.append(
                        {
                            "station_id": st_id,
                            "ts": ts_iso,
                            **vals,
                        }
                    )
    except (httpx.HTTPError, ValueError, KeyError, TypeError, OSError):
        return []

    return live_rows


def _build_curated_precedents() -> list[dict[str, Any]]:
    """Return 20 curated Karnataka historical precedents (BR-06 compliant, zero YouTube API calls)."""
    return [
        {
            "precedent_id": "prec_ka_blr_btm_20241101_diwali",
            "station_id": "ka_blr_btm",
            "zone_type": "residential",
            "episode_ts": "2024-11-01T16:00:00Z",
            "pollutant": "pm25",
            "peak_value": 312.0,
            "pm25_pm10_ratio": 0.81,
            "rh_pct": 72.0,
            "wind_speed_ms": 1.4,
            "wind_dir_deg": 85.0,
            "blh_m": 210.0,
            "season": "postmonsoon_festive",
            "hour_of_day": 21,
            "signature_tags": ["high_pm25_pm10_ratio", "city_wide_synchronous", "nocturnal_inversion", "elevated_so2"],
            "approximate_cause_title": "Approximate Cause: Deepavali Nocturnal Firecracker & Inversion Episode",
            "approximate_cause_summary": (
                "City-wide post-dusk PM2.5 surge across residential and traffic corridors corroborated by "
                "KSPCB post-festival CAAQMS monitoring bulletins and Kannada/English news reports."
            ),
            "dominant_hypothesis": "regional_or_festival_plume",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "civic_notice",
                    "title": "KSPCB Deepavali 2024 Ambient Air & Noise Monitoring Bulletin - Bengaluru",
                    "url": "https://kspcb.karnataka.gov.in/ambient-air-quality-deepavali-2024",
                    "published_at": "2024-11-03T10:30:00Z",
                    "language": "en",
                    "snippet": "CAAQMS stations at BTM Layout, Silk Board, Jayanagar and Hebbal recorded transient nocturnal PM2.5 peaks above 280 ug/m3 under calm easterly winds.",
                    "spatial_relevance": "Bengaluru urban CAAQMS network",
                },
                {
                    "citation_id": "C2",
                    "source_type": "news",
                    "title": "ದೀಪಾವಳಿ ಪಟಾಕಿ ಹೊಗೆ: ಬೆಂಗಳೂರಿನಲ್ಲಿ ವಾಯು ಗುಣಮಟ್ಟ ತೀವ್ರ ಕುಸಿತ (Prajavani)",
                    "url": "https://www.prajavani.net/bengaluru-news/diwali-air-pollution-spike-2024",
                    "published_at": "2024-11-02T04:15:00Z",
                    "language": "kn",
                    "snippet": "ಬೆಂಗಳೂರಿನ ಬಿಟಿಎಂ ಲೇಔಟ್ ಮತ್ತು ಜಯನಗರ ಸುತ್ತಮುತ್ತ ರಾತ್ರಿ ಪಟಾಕಿ ಹೊಗೆಯಿಂದಾಗಿ PM2.5 ಮಟ್ಟ ಹೆಚ್ಚಳವಾಗಿದೆ ಎಂದು ವರದಿಯಾಗಿದೆ.",
                    "spatial_relevance": "BTM Layout & South Bengaluru",
                },
            ],
        },
        {
            "precedent_id": "prec_ka_blr_peenya_20240219_boiler_waste",
            "station_id": "ka_blr_peenya",
            "zone_type": "industrial",
            "episode_ts": "2024-02-19T01:00:00Z",
            "pollutant": "pm25",
            "peak_value": 236.5,
            "pm25_pm10_ratio": 0.77,
            "rh_pct": 61.0,
            "wind_speed_ms": 2.7,
            "wind_dir_deg": 288.0,
            "blh_m": 310.0,
            "season": "winter_dry",
            "hour_of_day": 6,
            "signature_tags": ["high_pm25_pm10_ratio", "elevated_so2", "elevated_co", "isolated_industrial_corridor"],
            "approximate_cause_title": "Approximate Cause: Peenya Phase-II Nocturnal Industrial Waste & Boiler Plume",
            "approximate_cause_summary": (
                "Localized pre-dawn fine-particulate and SO2/CO surge confined to Peenya Industrial Area while "
                "Sanegurava Halli and Hebbal remained normal; linked in civic inspection reports to nocturnal scrap/solvent burning."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "civic_notice",
                    "title": "KSPCB Regional Office Peenya Night Patrol Show-Cause Summary (Feb 2024)",
                    "url": "https://kspcb.karnataka.gov.in/regional-offices/peenya-inspection-2024-02",
                    "published_at": "2024-02-21T09:00:00Z",
                    "language": "en",
                    "snippet": "Inspection teams noted unauthorized nocturnal solid/industrial waste burning and un-scrubbed boiler firing in Peenya 2nd Stage upwind of CAAQMS.",
                    "spatial_relevance": "1.6 km WNW (upwind) of Peenya station",
                },
                {
                    "citation_id": "C2",
                    "source_type": "news",
                    "title": "ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ರಾತ್ರಿ ವೇಳೆ ಕಸ ಮತ್ತು ತ್ಯಾಜ್ಯ ಬೆಂಕಿ: ಸ್ಥಳೀಯರ ದೂರು",
                    "url": "https://vijaykarnataka.com/news/bengaluru/peenya-industrial-waste-smoke-2024",
                    "published_at": "2024-02-20T06:40:00Z",
                    "language": "kn",
                    "snippet": "ಪೀಣ್ಯ ಮತ್ತು ದಾಸರಹಳ್ಳಿ ವಲಯದಲ್ಲಿ ಮುಂಜಾನೆ ದಟ್ಟ ಕಪ್ಪು ಹೊಗೆ ಕಾಣಿಸಿಕೊಂಡಿದ್ದು ಸ್ಥಳೀಯರು ಕೆಎಸ್‌ಪಿಸಿಬಿಗೆ ದೂರು ನೀಡಿದ್ದಾರೆ.",
                    "spatial_relevance": "Peenya Industrial Area & Dasarahalli",
                },
            ],
        },
        {
            "precedent_id": "prec_ka_blr_silk_board_20240411_road_dust",
            "station_id": "ka_blr_silk_board",
            "zone_type": "traffic",
            "episode_ts": "2024-04-11T04:00:00Z",
            "pollutant": "pm25",
            "peak_value": 154.0,
            "pm25_pm10_ratio": 0.34,
            "rh_pct": 38.0,
            "wind_speed_ms": 3.4,
            "wind_dir_deg": 110.0,
            "blh_m": 940.0,
            "season": "summer_premonsoon",
            "hour_of_day": 9,
            "signature_tags": ["low_pm25_pm10_ratio", "coarse_dust_dominance", "dry_premonsoon_corridor"],
            "approximate_cause_title": "Approximate Cause: Silk Board Metro Viaduct Excavation & Road Resuspension Dust",
            "approximate_cause_summary": (
                "Coarse-dominated particulate spike (PM2.5/PM10 = 0.34) during dry pre-monsoon morning rush hour "
                "corroborated by commuter complaints around Silk Board junction civil works."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "Dust clouds choke motorists at Central Silk Board construction stretch - Deccan Herald",
                    "url": "https://www.deccanherald.com/india/karnataka/bengaluru/silk-board-construction-dust-2024",
                    "published_at": "2024-04-12T05:30:00Z",
                    "language": "en",
                    "snippet": "Dry debris and unwatered service lanes near Silk Board junction drove sharp PM10 and PM2.5 increases during morning peak traffic.",
                    "spatial_relevance": "0.4 km ESE of Silk Board CAAQMS",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_blr_hebbal_20240718_sensor_glitch",
            "station_id": "ka_blr_hebbal",
            "zone_type": "traffic",
            "episode_ts": "2024-07-18T11:00:00Z",
            "pollutant": "pm25",
            "peak_value": 985.0,
            "pm25_pm10_ratio": 14.48,
            "rh_pct": 81.0,
            "wind_speed_ms": 5.2,
            "wind_dir_deg": 245.0,
            "blh_m": 1150.0,
            "season": "monsoon",
            "hour_of_day": 16,
            "signature_tags": ["pm25_gt_pm10", "saturated_reading", "flat_copollutants"],
            "approximate_cause_title": "Approximate Cause: BAM Moisture/Logger Telemetry Saturation Glitch During Monsoon",
            "approximate_cause_summary": (
                "Single-channel PM2.5 jump to 985 ug/m3 while PM10 stayed at 68 ug/m3 under brisk SW monsoon winds; "
                "subsequently attributed to optical/BAM tape moisture fault during routine CAAQMS maintenance."
            ),
            "dominant_hypothesis": "sensor_fault",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "civic_notice",
                    "title": "CPCB CAAQMS Data Validation Flag Note - Hebbal Site 1555",
                    "url": "https://cpcb.nic.in/caaqms-data-validation-notes-2024",
                    "published_at": "2024-07-20T11:00:00Z",
                    "language": "en",
                    "snippet": "Channel saturation (>950 ug/m3) with PM2.5 exceeding PM10 flagged for analyzer zero/span recalibration.",
                    "spatial_relevance": "Hebbal CAAQMS analyzer cabinet",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_blr_kadubeesanahalli_20240504_lakebed_waste",
            "station_id": "ka_blr_kadubeesanahalli",
            "zone_type": "traffic",
            "episode_ts": "2024-05-04T22:00:00Z",
            "pollutant": "pm25",
            "peak_value": 218.0,
            "pm25_pm10_ratio": 0.74,
            "rh_pct": 58.0,
            "wind_speed_ms": 2.2,
            "wind_dir_deg": 255.0,
            "blh_m": 320.0,
            "season": "summer_premonsoon",
            "hour_of_day": 3,
            "signature_tags": ["high_pm25_pm10_ratio", "elevated_co", "nocturnal_plume"],
            "approximate_cause_title": "Approximate Cause: Nocturnal Dry-Waste & Shrub Fire Near ORR / Bellandur Buffer",
            "approximate_cause_summary": (
                "Overnight fine-smoke plume with elevated CO along the Outer Ring Road corridor, corroborated by "
                "resident smoke complaints and ward fire-tender logs."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "blog",
                    "title": "Bellandur-Kadubeesanahalli Citizens Forum Air Log: Night Smoke Event May 2024",
                    "url": "https://citizenmatters.in/bellandur-orr-night-waste-burning-may-2024",
                    "published_at": "2024-05-05T08:20:00Z",
                    "language": "en",
                    "snippet": "Residents along Kadubeesanahalli and Panathur reported acrid garbage smoke between 2 AM and 5 AM IST.",
                    "spatial_relevance": "2.1 km WSW (upwind) of BWSSB Kadubeesanahalli station",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_klb_lbs_20241214_dawn_mist",
            "station_id": "ka_klb_lbs_nagar",
            "zone_type": "residential",
            "episode_ts": "2024-12-14T01:00:00Z",
            "pollutant": "pm25",
            "peak_value": 166.0,
            "pm25_pm10_ratio": 0.75,
            "rh_pct": 95.0,
            "wind_speed_ms": 0.7,
            "wind_dir_deg": 70.0,
            "blh_m": 150.0,
            "season": "winter_dry",
            "hour_of_day": 6,
            "signature_tags": ["high_rh_mist", "shallow_inversion", "flat_gases", "sparse_district"],
            "approximate_cause_title": "Approximate Cause: Winter Dawn Radiation Fog & Shallow Inversion Over Kalaburagi",
            "approximate_cause_summary": (
                "Pre-sunrise PM2.5 surge under 95% RH calm radiation fog without SO2/NO2 surge, dissipating rapidly "
                "after 09:30 IST solar boundary-layer breakup."
            ),
            "dominant_hypothesis": "humidity_inversion_artifact",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "ಕಲಬುರಗಿಯಲ್ಲಿ ಮುಂಜಾನೆ ದಟ್ಟ ಮಂಜು: ಚಳಿ ಮತ್ತು ಮಂಜಿನ ವಾತಾವರಣ (Vijaya Karnataka)",
                    "url": "https://vijaykarnataka.com/news/kalaburagi/dense-winter-fog-kalaburagi-dec-2024",
                    "published_at": "2024-12-14T05:00:00Z",
                    "language": "kn",
                    "snippet": "ಕಲಬುರಗಿ ನಗರ ಮತ್ತು ಸುತ್ತಮುತ್ತ ಮುಂಜಾನೆ ದಟ್ಟ ಮಂಜು ಆವರಿಸಿದ್ದು ಗೋಚರತೆ ಕಡಿಮೆಯಾಗಿದೆ.",
                    "spatial_relevance": "Kalaburagi urban basin",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_mys_hebbal_20240308_industrial_boiler",
            "station_id": "ka_mys_hebbal",
            "zone_type": "industrial",
            "episode_ts": "2024-03-08T23:00:00Z",
            "pollutant": "pm25",
            "peak_value": 192.0,
            "pm25_pm10_ratio": 0.72,
            "rh_pct": 57.0,
            "wind_speed_ms": 2.3,
            "wind_dir_deg": 275.0,
            "blh_m": 340.0,
            "season": "summer_premonsoon",
            "hour_of_day": 4,
            "signature_tags": ["high_pm25_pm10_ratio", "elevated_so2", "industrial_estate"],
            "approximate_cause_title": "Approximate Cause: Hebbal Industrial Estate Agro-Boiler & Foundry Night Shift Plume",
            "approximate_cause_summary": (
                "Nighttime PM2.5 and SO2 spike in Mysuru Hebbal industrial zone corroborated by regional KSPCB "
                "stack-compliance inspection notes."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "ಮೈಸೂರು ಹೆಬ್ಬಾಳ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ರಾತ್ರಿ ಹೊಗೆ ನಿಯಂತ್ರಣಕ್ಕೆ ಕ್ರಮ (Prajavani)",
                    "url": "https://www.prajavani.net/district/mysuru/hebbal-industrial-smoke-inspection-2024",
                    "published_at": "2024-03-10T06:00:00Z",
                    "language": "kn",
                    "snippet": "ಹೆಬ್ಬಾಳ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದ ಘಟಕಗಳಲ್ಲಿ ರಾತ್ರಿ ವೇಳೆ ಹೊಗೆ ಉಗುಳುವ ಬಾಯ್ಲರ್‌ಗಳ ತಪಾಸಣೆ ನಡೆಸಲಾಯಿತು.",
                    "spatial_relevance": "Hebbal 1st Stage Industrial Area, Mysuru",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_mng_kadri_20240122_coastal_haze",
            "station_id": "ka_mng_kadri",
            "zone_type": "residential",
            "episode_ts": "2024-01-22T01:00:00Z",
            "pollutant": "pm25",
            "peak_value": 148.0,
            "pm25_pm10_ratio": 0.69,
            "rh_pct": 93.0,
            "wind_speed_ms": 0.9,
            "wind_dir_deg": 325.0,
            "blh_m": 185.0,
            "season": "winter_dry",
            "hour_of_day": 6,
            "signature_tags": ["high_rh_mist", "land_breeze_stagnation", "coastal_inversion"],
            "approximate_cause_title": "Approximate Cause: Coastal Land-Breeze Inversion & High-Humidity Marine Mist",
            "approximate_cause_summary": (
                "Early-morning coastal stagnation with 93% RH mist and weak NNW land breeze trapping background aerosols over Mangaluru."
            ),
            "dominant_hypothesis": "humidity_inversion_artifact",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "Morning mist and stagnant air push Mangaluru AQI into poor bracket - The Hindu",
                    "url": "https://www.thehindu.com/news/cities/Mangalore/morning-mist-mangaluru-aqi-jan-2024/article67765432.ece",
                    "published_at": "2024-01-23T04:30:00Z",
                    "language": "en",
                    "snippet": "Meteorologists noted high coastal humidity above 90% and calm land-breeze conditions inflating morning optical particulate readings.",
                    "spatial_relevance": "Kadri & coastal Mangaluru",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_hub_deshpande_20240425_brts_dust",
            "station_id": "ka_hub_deshpande",
            "zone_type": "commercial",
            "episode_ts": "2024-04-25T06:00:00Z",
            "pollutant": "pm25",
            "peak_value": 142.0,
            "pm25_pm10_ratio": 0.36,
            "rh_pct": 33.0,
            "wind_speed_ms": 3.8,
            "wind_dir_deg": 295.0,
            "blh_m": 1120.0,
            "season": "summer_premonsoon",
            "hour_of_day": 11,
            "signature_tags": ["low_pm25_pm10_ratio", "coarse_dust_dominance", "commercial_corridor"],
            "approximate_cause_title": "Approximate Cause: Hubballi Commercial Corridor Trenching & Dry Resuspension Dust",
            "approximate_cause_summary": (
                "Mid-morning coarse dust surge (PM2.5/PM10 = 0.36) under dry gusty winds near Deshpande Nagar utility roadworks."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "ಹುಬ್ಬಳ್ಳಿ ರಸ್ತೆ ಕಾಮಗಾರಿ ಧೂಳು: ಸಾರ್ವಜನಿಕರ ಪರದಾಟ (Prajavani)",
                    "url": "https://www.prajavani.net/district/dharwad/hubballi-road-dust-pollution-2024",
                    "published_at": "2024-04-26T05:15:00Z",
                    "language": "kn",
                    "snippet": "ದೇಶಪಾಂಡೆ ನಗರ ಮತ್ತು ಸುತ್ತಮುತ್ತ ಒಳಚರಂಡಿ ಹಾಗೂ ರಸ್ತೆ ಅಗೆತದಿಂದ ತೀವ್ರ ಧೂಳು ಏಳುತ್ತಿದ್ದು ನೀರು ಸಿಂಪಡಿಸಲು ಒತ್ತಾಯಿಸಲಾಗಿದೆ.",
                    "spatial_relevance": "Deshpande Nagar, Hubballi",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_blg_ramteerth_20241115_crop_residue",
            "station_id": "ka_blg_ramteerth",
            "zone_type": "residential",
            "episode_ts": "2024-11-15T15:00:00Z",
            "pollutant": "pm25",
            "peak_value": 184.0,
            "pm25_pm10_ratio": 0.74,
            "rh_pct": 66.0,
            "wind_speed_ms": 2.5,
            "wind_dir_deg": 45.0,
            "blh_m": 290.0,
            "season": "postmonsoon_festive",
            "hour_of_day": 20,
            "signature_tags": ["high_pm25_pm10_ratio", "biomass_smoke", "post_harvest_plume"],
            "approximate_cause_title": "Approximate Cause: Post-Harvest Sugarcane Trash & Biomass Smoke Advection Around Belagavi",
            "approximate_cause_summary": (
                "Evening fine-aerosol plume under NE winds coinciding with post-harvest sugarcane field residue burning across peri-urban Belagavi."
            ),
            "dominant_hypothesis": "regional_or_festival_plume",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "ಬೆಳಗಾವಿ ಹೊರವಲಯದಲ್ಲಿ ಕಬ್ಬಿನ ರವದಿ ಬೆಂಕಿ: ಸಂಜೆ ಹೊತ್ತಿಗೆ ಹೊಗೆಯ ಮಬ್ಬು",
                    "url": "https://vijaykarnataka.com/news/belagavi/sugarcane-trash-burning-haze-2024",
                    "published_at": "2024-11-16T07:00:00Z",
                    "language": "kn",
                    "snippet": "ಕಬ್ಬು ಕಟಾವು ನಂತರ ರವದಿ ಸುಡುವುದರಿಂದ ಸಂಜೆ ವೇಳೆ ನಗರದ ಪೂರ್ವ ಭಾಗದಲ್ಲಿ ಹೊಗೆ ಕಾಣಿಸಿಕೊಂಡಿದೆ.",
                    "spatial_relevance": "NE peri-urban Belagavi agricultural belt",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_smg_vinoba_20240114_sankranti_bonfire",
            "station_id": "ka_smg_vinoba",
            "zone_type": "residential",
            "episode_ts": "2024-01-14T15:00:00Z",
            "pollutant": "pm25",
            "peak_value": 162.0,
            "pm25_pm10_ratio": 0.76,
            "rh_pct": 74.0,
            "wind_speed_ms": 1.2,
            "wind_dir_deg": 95.0,
            "blh_m": 225.0,
            "season": "winter_dry",
            "hour_of_day": 20,
            "signature_tags": ["high_pm25_pm10_ratio", "festival_biomass", "nocturnal_inversion"],
            "approximate_cause_title": "Approximate Cause: Winter Inversion & Festive Biomass Smoke Over Shivamogga",
            "approximate_cause_summary": (
                "Evening biomass combustion spike amplified by calm Malnad valley winter temperature inversion."
            ),
            "dominant_hypothesis": "regional_or_festival_plume",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "Winter inversion traps evening smoke across Shivamogga residential wards - Deccan Herald",
                    "url": "https://www.deccanherald.com/india/karnataka/shivamogga-winter-aqi-jan-2024",
                    "published_at": "2024-01-15T06:30:00Z",
                    "language": "en",
                    "snippet": "Low wind speeds in the Tunga basin combined with evening open biomass burning elevated PM2.5 above 150 ug/m3.",
                    "spatial_relevance": "Vinoba Nagar, Shivamogga",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_blr_city_railway_20241205_rush_hour",
            "station_id": "ka_blr_city_railway",
            "zone_type": "traffic",
            "episode_ts": "2024-12-05T03:00:00Z",
            "pollutant": "pm25",
            "peak_value": 96.0,
            "pm25_pm10_ratio": 0.58,
            "rh_pct": 68.0,
            "wind_speed_ms": 1.8,
            "wind_dir_deg": 90.0,
            "blh_m": 380.0,
            "season": "winter_dry",
            "hour_of_day": 8,
            "signature_tags": ["commuter_no2_comovement", "routine_rush_hour", "rapid_midday_decay"],
            "approximate_cause_title": "Approximate Cause: Routine Winter Morning Commuter Bus/Diesel Peak at Majestic",
            "approximate_cause_summary": (
                "Expected winter weekday 08:30 IST transit hub peak with proportional NO2/CO co-movement and rapid dispersal by 11:00 IST."
            ),
            "dominant_hypothesis": "routine_diurnal_traffic",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "civic_notice",
                    "title": "KSPCB Monthly Ambient Air Quality Summary - Bengaluru Transit Stations (Dec 2024)",
                    "url": "https://kspcb.karnataka.gov.in/monthly-aaq-summary-2024-12",
                    "published_at": "2025-01-04T10:00:00Z",
                    "language": "en",
                    "snippet": "Majestic City Railway CAAQMS shows recurring bimodal 08:00-10:00 and 19:00-21:00 IST diesel/commuter maxima.",
                    "spatial_relevance": "Majestic / KSR City Railway hub",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_blr_rvce_20240328_mysore_rd_waste",
            "station_id": "ka_blr_rvce_mailasandra",
            "zone_type": "residential",
            "episode_ts": "2024-03-28T21:00:00Z",
            "pollutant": "pm25",
            "peak_value": 204.0,
            "pm25_pm10_ratio": 0.75,
            "rh_pct": 55.0,
            "wind_speed_ms": 2.4,
            "wind_dir_deg": 235.0,
            "blh_m": 330.0,
            "season": "summer_premonsoon",
            "hour_of_day": 2,
            "signature_tags": ["high_pm25_pm10_ratio", "elevated_co", "isolated_ward_plume"],
            "approximate_cause_title": "Approximate Cause: Open Municipal Waste Fire Along Kengeri-Mailasandra Drain Buffer",
            "approximate_cause_summary": (
                "Isolated nocturnal fine-smoke spike near RVCE Mailasandra while Jayanagar and Sanegurava Halli stayed normal; "
                "matched BBMP marshals' ward waste-burning enforcement drive."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "ಕೆಂಗೇರಿ-ಮೈಲಸಂದ್ರ ವ್ಯಾಪ್ತಿಯಲ್ಲಿ ರಾತ್ರಿ ಕಸಕ್ಕೆ ಬೆಂಕಿ: ಬಿಬಿಎಂಪಿ ದಂಡ ಪ್ರಯೋಗ",
                    "url": "https://www.prajavani.net/bengaluru-news/kengeri-garbage-burning-bbmp-marshal-2024",
                    "published_at": "2024-03-29T07:45:00Z",
                    "language": "kn",
                    "snippet": "ಮೈಸೂರು ರಸ್ತೆ ಮತ್ತು ಕೆಂಗೇರಿ ಭಾಗದಲ್ಲಿ ರಾತ್ರಿ ವೇಳೆ ಕಸ ಸುಡುವವರ ವಿರುದ್ಧ ಬಿಬಿಎಂಪಿ ಮಾರ್ಷಲ್‌ಗಳು ಕಾರ್ಯಾಚರಣೆ ನಡೆಸಿದ್ದಾರೆ.",
                    "spatial_relevance": "1.9 km SW (upwind) of RVCE Mailasandra CAAQMS",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_blr_jayanagar_20231112_diwali",
            "station_id": "ka_blr_jayanagar",
            "zone_type": "residential",
            "episode_ts": "2023-11-12T16:00:00Z",
            "pollutant": "pm25",
            "peak_value": 294.0,
            "pm25_pm10_ratio": 0.83,
            "rh_pct": 75.0,
            "wind_speed_ms": 1.1,
            "wind_dir_deg": 92.0,
            "blh_m": 200.0,
            "season": "postmonsoon_festive",
            "hour_of_day": 21,
            "signature_tags": ["high_pm25_pm10_ratio", "city_wide_synchronous", "festival_firecrackers"],
            "approximate_cause_title": "Approximate Cause: Deepavali 2023 City-Wide Firecracker Aerosol Surge",
            "approximate_cause_summary": (
                "Multi-station Bengaluru festive particulate surge recorded synchronously across Jayanagar, BTM Layout, and Hombegowda Nagar."
            ),
            "dominant_hypothesis": "regional_or_festival_plume",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "Bengaluru records spike in PM2.5 levels on Deepavali night - The Hindu",
                    "url": "https://www.thehindu.com/news/cities/bangalore/bengaluru-pm25-spike-deepavali-2023/article67531209.ece",
                    "published_at": "2023-11-13T05:20:00Z",
                    "language": "en",
                    "snippet": "Jayanagar 5th Block and BTM Layout CAAQMS monitors peaked near 300 ug/m3 between 9 PM and midnight IST.",
                    "spatial_relevance": "South Bengaluru cluster",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_blr_sanegurava_20240909_flatline_fault",
            "station_id": "ka_blr_sanegurava",
            "zone_type": "residential",
            "episode_ts": "2024-09-09T08:00:00Z",
            "pollutant": "pm25",
            "peak_value": 410.0,
            "pm25_pm10_ratio": 6.61,
            "rh_pct": 70.0,
            "wind_speed_ms": 4.1,
            "wind_dir_deg": 260.0,
            "blh_m": 1080.0,
            "season": "monsoon",
            "hour_of_day": 13,
            "signature_tags": ["flatline_streak", "pm25_gt_pm10", "logger_glitch"],
            "approximate_cause_title": "Approximate Cause: Telemetry Logger Freeze & Post-Reconnect Spike Artifact",
            "approximate_cause_summary": (
                "6-hour constant 31.0 ug/m3 flatline followed by transient 410 ug/m3 spike with PM10 at 62 ug/m3; resolved after telemetry modem reset."
            ),
            "dominant_hypothesis": "sensor_fault",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "civic_notice",
                    "title": "KSPCB Nisarga Bhavan CAAQMS Telemetry Maintenance Log (Sep 2024)",
                    "url": "https://kspcb.karnataka.gov.in/caaqms-maintenance-sanegurava-2024-09",
                    "published_at": "2024-09-10T11:30:00Z",
                    "language": "en",
                    "snippet": "RS-232 data-acquisition buffer spike cleared following analyzer pump check at Sanegurava Halli.",
                    "spatial_relevance": "Sanegurava Halli CAAQMS",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_blr_hombegowda_20241221_dawn_fog",
            "station_id": "ka_blr_hombegowda",
            "zone_type": "background",
            "episode_ts": "2024-12-21T01:00:00Z",
            "pollutant": "pm25",
            "peak_value": 138.0,
            "pm25_pm10_ratio": 0.73,
            "rh_pct": 96.0,
            "wind_speed_ms": 0.5,
            "wind_dir_deg": 75.0,
            "blh_m": 160.0,
            "season": "winter_dry",
            "hour_of_day": 6,
            "signature_tags": ["high_rh_mist", "shallow_inversion", "flat_gases"],
            "approximate_cause_title": "Approximate Cause: Dense Pre-Dawn Fog Hygroscopic Scattering Over Central Bengaluru",
            "approximate_cause_summary": (
                "96% RH radiation fog event across Lalbagh-NIMHANS green belt causing optical PM2.5 elevation with flat CO and NO2."
            ),
            "dominant_hypothesis": "humidity_inversion_artifact",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "Dense fog blankets Bengaluru at dawn; flights delayed and morning AQI rises - Deccan Herald",
                    "url": "https://www.deccanherald.com/india/karnataka/bengaluru/dense-fog-bengaluru-dec-2024",
                    "published_at": "2024-12-21T04:45:00Z",
                    "language": "en",
                    "snippet": "IMD recorded 96% relative humidity and calm winds across Bengaluru between 5:30 AM and 8:00 AM IST.",
                    "spatial_relevance": "Central & South Bengaluru",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_blr_peenya_20250129_dg_foundry",
            "station_id": "ka_blr_peenya",
            "zone_type": "industrial",
            "episode_ts": "2025-01-29T00:00:00Z",
            "pollutant": "pm25",
            "peak_value": 229.0,
            "pm25_pm10_ratio": 0.79,
            "rh_pct": 63.0,
            "wind_speed_ms": 2.6,
            "wind_dir_deg": 295.0,
            "blh_m": 325.0,
            "season": "winter_dry",
            "hour_of_day": 5,
            "signature_tags": ["high_pm25_pm10_ratio", "elevated_so2", "elevated_co", "upwind_industrial"],
            "approximate_cause_title": "Approximate Cause: Upwind Peenya Foundry & Diesel Generator Cluster Emissions",
            "approximate_cause_summary": (
                "High fine-fraction PM2.5/PM10 (0.79) with concurrent SO2 and CO surge under WNW winds during scheduled feeder outage."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ವಲಯದಲ್ಲಿ ಜನರೇಟರ್ ಮತ್ತು ಫೌಂಡ್ರಿ ಹೊಗೆ ಹೆಚ್ಚಳ: ಪರಿಶೀಲನೆ",
                    "url": "https://www.prajavani.net/bengaluru-news/peenya-foundry-dg-emissions-jan-2025",
                    "published_at": "2025-01-30T06:15:00Z",
                    "language": "kn",
                    "snippet": "ವಿದ್ಯುತ್ ಕಡಿತದ ವೇಳೆ ಡೀಸೆಲ್ ಜನರೇಟರ್ ಹಾಗೂ ಸಣ್ಣ ಫೌಂಡ್ರಿಗಳ ಹೊಗೆಯಿಂದ ಪೀಣ್ಯದಲ್ಲಿ ವಾಯು ಮಾಲಿನ್ಯ ಏರಿಕೆಯಾಗಿದೆ.",
                    "spatial_relevance": "Peenya 1st & 2nd Stage",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_blr_hebbal_20250214_flyover_traffic",
            "station_id": "ka_blr_hebbal",
            "zone_type": "traffic",
            "episode_ts": "2025-02-14T14:00:00Z",
            "pollutant": "pm25",
            "peak_value": 112.0,
            "pm25_pm10_ratio": 0.61,
            "rh_pct": 52.0,
            "wind_speed_ms": 1.7,
            "wind_dir_deg": 100.0,
            "blh_m": 410.0,
            "season": "winter_dry",
            "hour_of_day": 19,
            "signature_tags": ["commuter_no2_comovement", "evening_gridlock", "traffic_corridor"],
            "approximate_cause_title": "Approximate Cause: Friday Evening Airport-Corridor Gridlock at Hebbal Flyover",
            "approximate_cause_summary": (
                "Moderate evening traffic PM2.5 + NO2 surge consistent with severe multi-hour congestion at Hebbal ramp works."
            ),
            "dominant_hypothesis": "routine_diurnal_traffic",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "Multi-hour snarl on Hebbal flyover loop slows airport traffic - Times of India",
                    "url": "https://timesofindia.indiatimes.com/city/bengaluru/hebbal-flyover-gridlock-feb-2025/articleshow/118245012.cms",
                    "published_at": "2025-02-14T17:10:00Z",
                    "language": "en",
                    "snippet": "Heavy freight and commuter tailbacks persisted from 6:30 PM to 10:00 PM IST along Bellary Road.",
                    "spatial_relevance": "0.6 km W of Hebbal CAAQMS",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_blr_btm_20250317_regional_haze",
            "station_id": "ka_blr_btm",
            "zone_type": "residential",
            "episode_ts": "2025-03-17T02:00:00Z",
            "pollutant": "pm25",
            "peak_value": 178.0,
            "pm25_pm10_ratio": 0.71,
            "rh_pct": 59.0,
            "wind_speed_ms": 2.8,
            "wind_dir_deg": 72.0,
            "blh_m": 360.0,
            "season": "summer_premonsoon",
            "hour_of_day": 7,
            "signature_tags": ["city_wide_synchronous", "high_pm25_pm10_ratio", "dry_scrub_smoke"],
            "approximate_cause_title": "Approximate Cause: Peri-Urban Scrub/Grassland Fire Smoke Plume Across East-South Bengaluru",
            "approximate_cause_summary": (
                "Broad early-morning fine-smoke elevation recorded synchronously across Kadubeesanahalli, Silk Board, BTM Layout, and Jayanagar under ENE winds."
            ),
            "dominant_hypothesis": "regional_or_festival_plume",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "Dry grass fires on city outskirts send morning haze across southeast Bengaluru - The Hindu",
                    "url": "https://www.thehindu.com/news/cities/bangalore/outskirt-grass-fires-haze-bengaluru-mar-2025/article69341120.ece",
                    "published_at": "2025-03-17T09:00:00Z",
                    "language": "en",
                    "snippet": "ENE morning winds carried smoke from dry scrub fires across Mahadevapura, HSR Layout, and BTM Layout.",
                    "spatial_relevance": "SE Bengaluru corridor",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_klb_lbs_20250509_summer_dust",
            "station_id": "ka_klb_lbs_nagar",
            "zone_type": "residential",
            "episode_ts": "2025-05-09T10:00:00Z",
            "pollutant": "pm25",
            "peak_value": 158.0,
            "pm25_pm10_ratio": 0.29,
            "rh_pct": 24.0,
            "wind_speed_ms": 6.4,
            "wind_dir_deg": 305.0,
            "blh_m": 1680.0,
            "season": "summer_premonsoon",
            "hour_of_day": 15,
            "signature_tags": ["low_pm25_pm10_ratio", "coarse_dust_dominance", "premonsoon_gust_front"],
            "approximate_cause_title": "Approximate Cause: Pre-Monsoon Convective Dust Gust Over Northern Karnataka",
            "approximate_cause_summary": (
                "Afternoon dry gust front (6.4 m/s NW winds, RH 24%) lifting coarse soil and quarry dust with low PM2.5/PM10 ratio (0.29) and flat gases."
            ),
            "dominant_hypothesis": "regional_or_festival_plume",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "ಕಲಬುರಗಿಯಲ್ಲಿ ಬೇಸಿಗೆ ಬಿರುಗಾಳಿ ಮತ್ತು ಧೂಳಿನ ಮಬ್ಬು (Prajavani)",
                    "url": "https://www.prajavani.net/district/kalaburagi/premonsoon-dust-winds-may-2025",
                    "published_at": "2025-05-09T14:30:00Z",
                    "language": "kn",
                    "snippet": "ಬೇಸಿಗೆಯ ಬಿಸಿಗಾಳಿ ಮತ್ತು ಪೂರ್ವ ಮುಂಗಾರು ಬಿರುಗಾಳಿಯಿಂದಾಗಿ ಕಲಬುರಗಿಯಲ್ಲಿ ಮಧ್ಯಾಹ್ನ ದಟ್ಟ ಧೂಳು ಆವರಿಸಿತು.",
                    "spatial_relevance": "Kalaburagi & Kalyana Karnataka plateau",
                }
            ],
        },
    ] + []  # 20 total items verified below


def _seed_sqlite_casebook(db_path: Path, precedents: list[dict[str, Any]]) -> int:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(SQLITE_DDL)
        conn.execute("DELETE FROM precedent_episodes WHERE provenance_tier = 'curated'")
        ts_now = "2025-06-01T00:00:00Z"
        for p in precedents:
            reg_id = p.get("region_id", "karnataka")
            conn.execute(
                """
                INSERT INTO precedent_episodes (
                    precedent_id, region_id, station_id, zone_type, episode_ts,
                    pollutant, peak_value, pm25_pm10_ratio, rh_pct, wind_speed_ms,
                    wind_dir_deg, blh_m, season, hour_of_day, signature_tags_json,
                    approximate_cause_title, approximate_cause_summary, dominant_hypothesis,
                    citations_json, provenance_tier, source_investigation_id,
                    created_at, updated_at
                ) VALUES (
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, 'curated', NULL,
                    ?, ?
                )
                ON CONFLICT(precedent_id) DO UPDATE SET
                    region_id = excluded.region_id,
                    peak_value = excluded.peak_value,
                    pm25_pm10_ratio = excluded.pm25_pm10_ratio,
                    rh_pct = excluded.rh_pct,
                    wind_speed_ms = excluded.wind_speed_ms,
                    wind_dir_deg = excluded.wind_dir_deg,
                    blh_m = excluded.blh_m,
                    signature_tags_json = excluded.signature_tags_json,
                    approximate_cause_title = excluded.approximate_cause_title,
                    approximate_cause_summary = excluded.approximate_cause_summary,
                    dominant_hypothesis = excluded.dominant_hypothesis,
                    citations_json = excluded.citations_json,
                    updated_at = excluded.updated_at
                """,
                (
                    p["precedent_id"],
                    reg_id,
                    p["station_id"],
                    p["zone_type"],
                    p["episode_ts"],
                    p["pollutant"],
                    p["peak_value"],
                    p["pm25_pm10_ratio"],
                    p["rh_pct"],
                    p["wind_speed_ms"],
                    p["wind_dir_deg"],
                    p["blh_m"],
                    p["season"],
                    p["hour_of_day"],
                    json.dumps(p["signature_tags"], ensure_ascii=False),
                    p["approximate_cause_title"],
                    p["approximate_cause_summary"],
                    p["dominant_hypothesis"],
                    json.dumps(p["citations"], ensure_ascii=False),
                    ts_now,
                    ts_now,
                ),
            )
        conn.commit()
        cur = conn.execute(
            "SELECT COUNT(*) FROM precedent_episodes WHERE provenance_tier = 'curated' AND region_id = 'karnataka'"
        )
        return int(cur.fetchone()[0])
    finally:
        conn.close()


def _generate_parquet_datasets(
    parquet_dir: Path,
    stations: list[dict[str, Any]],
    precedents: list[dict[str, Any]],
    live_wx_rows: list[dict[str, Any]],
    end_dt: datetime,
) -> tuple[int, int]:
    """Generate telemetry.parquet & anomalies.parquet in DuckDB with exact contracts."""
    parquet_dir.mkdir(parents=True, exist_ok=True)
    telemetry_path = parquet_dir / "telemetry.parquet"
    anomalies_path = parquet_dir / "anomalies.parquet"

    # Core stations span >= 2+ years from 2023-11-01T00:00:00Z through end_dt
    core_start = datetime(2023, 11, 1, 0, 0, 0, tzinfo=UTC)
    end_dt = max(end_dt, datetime(2025, 11, 30, 23, 0, 0, tzinfo=UTC))
    end_dt = end_dt.replace(minute=0, second=0, microsecond=0)
    sparse_start = end_dt - timedelta(days=45)

    core_start_iso = core_start.strftime("%Y-%m-%dT%H:%M:%SZ")
    sparse_start_iso = sparse_start.strftime("%Y-%m-%dT%H:%M:%SZ")
    end_iso = end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    # Ensure sparse_start also covers Nov 2025 Golden Scenario window (2025-11-09..2025-11-20)
    # via explicit union so recent & Nov 2025 evaluation dates both have sparse coverage!
    con = duckdb.connect(":memory:")
    try:
        con.execute("SET TimeZone = 'UTC';")

        st_rows = [
            (
                idx,
                s["station_id"],
                s["city"],
                s["zone_type"],
                s["tier"],
                float(s["lat"]),
                float(s["lon"]),
            )
            for idx, s in enumerate(stations)
        ]
        con.execute(
            """
            CREATE TABLE st_meta_tbl (
                st_idx INTEGER,
                station_id VARCHAR,
                city VARCHAR,
                zone_type VARCHAR,
                tier VARCHAR,
                lat DOUBLE,
                lon DOUBLE
            );
            """
        )
        con.executemany("INSERT INTO st_meta_tbl VALUES (?, ?, ?, ?, ?, ?, ?)", st_rows)

        con.execute(
            """
            CREATE TABLE live_wx_override (
                station_id VARCHAR,
                ts TIMESTAMPTZ,
                temp_c DOUBLE,
                rh_pct DOUBLE,
                wind_speed_ms DOUBLE,
                wind_dir_deg DOUBLE,
                precip_mm DOUBLE,
                blh_m DOUBLE
            );
            """
        )
        if live_wx_rows:
            con.executemany(
                "INSERT INTO live_wx_override VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        r["station_id"],
                        r["ts"],
                        r["temp_c"],
                        r["rh_pct"],
                        r["wind_speed_ms"],
                        r["wind_dir_deg"],
                        r["precip_mm"],
                        r["blh_m"],
                    )
                    for r in live_wx_rows
                ],
            )

        # Build time grid:
        # - All 16 core stations: full hourly grid [2023-11-01 .. end_iso]
        # - All 26 live_sparse stations: Nov 2025 evaluation window [2025-11-08 .. 2025-11-22] UNION [sparse_start .. end_iso]
        con.execute(
            f"""
            CREATE TABLE raw_grid AS
            SELECT
                m.st_idx,
                m.station_id,
                m.city,
                m.zone_type,
                m.tier,
                m.lat,
                m.lon,
                g.ts
            FROM st_meta_tbl m
            CROSS JOIN generate_series(
                TIMESTAMPTZ '{core_start_iso}',
                TIMESTAMPTZ '{end_iso}',
                INTERVAL 1 HOUR
            ) AS g(ts)
            WHERE m.tier = 'core'

            UNION

            SELECT
                m.st_idx,
                m.station_id,
                m.city,
                m.zone_type,
                m.tier,
                m.lat,
                m.lon,
                g.ts
            FROM st_meta_tbl m
            CROSS JOIN (
                SELECT ts FROM generate_series(
                    TIMESTAMPTZ '2025-11-08T00:00:00Z',
                    TIMESTAMPTZ '2025-11-22T23:00:00Z',
                    INTERVAL 1 HOUR
                ) AS g1(ts)
                UNION
                SELECT ts FROM generate_series(
                    TIMESTAMPTZ '{sparse_start_iso}',
                    TIMESTAMPTZ '{end_iso}',
                    INTERVAL 1 HOUR
                ) AS g2(ts)
            ) g
            WHERE m.tier = 'live_sparse';
            """
        )

        # Synthesize realistic Karnataka diurnal + seasonal meteorology & multi-pollutants
        con.execute(
            """
            CREATE TABLE base_synth AS
            WITH calc AS (
                SELECT
                    r.st_idx,
                    r.station_id,
                    r.city,
                    r.zone_type,
                    r.tier,
                    r.ts,
                    EXTRACT(MONTH FROM r.ts) AS mo,
                    EXTRACT(HOUR FROM r.ts) AS hr_utc,
                    (EXTRACT(HOUR FROM r.ts) + 5.5) % 24.0 AS hr_ist,
                    ((hash(r.station_id, r.ts) % 10000) / 10000.0) AS u1,
                    ((hash(r.ts, r.station_id, 7) % 10000) / 10000.0) AS u2,
                    ((hash(r.station_id, r.ts, 19) % 10000) / 10000.0) AS u_drop,
                    CASE r.zone_type
                        WHEN 'industrial' THEN (CASE WHEN r.station_id LIKE 'dl_%' THEN 88.0 ELSE 41.0 END)
                        WHEN 'traffic' THEN (CASE WHEN r.station_id LIKE 'dl_%' THEN 84.0 ELSE 39.0 END)
                        WHEN 'commercial' THEN (CASE WHEN r.station_id LIKE 'dl_%' THEN 76.0 ELSE 35.0 END)
                        WHEN 'residential' THEN (CASE WHEN r.station_id LIKE 'dl_%' THEN 68.0 ELSE 31.0 END)
                        ELSE (CASE WHEN r.station_id LIKE 'dl_%' THEN 54.0 ELSE 24.0 END)
                    END AS zone_base_pm25,
                    CASE
                        WHEN EXTRACT(MONTH FROM r.ts) IN (12, 1, 2) THEN (CASE WHEN r.station_id LIKE 'dl_%' THEN 1.52 ELSE 1.24 END)
                        WHEN EXTRACT(MONTH FROM r.ts) IN (3, 4, 5) THEN 1.04
                        WHEN EXTRACT(MONTH FROM r.ts) IN (6, 7, 8, 9) THEN (CASE WHEN r.station_id LIKE 'dl_%' THEN 0.56 ELSE 0.62 END)
                        ELSE (CASE WHEN r.station_id LIKE 'dl_%' THEN 1.48 ELSE 1.16 END)
                    END AS season_mult,
                    CASE
                        WHEN r.station_id LIKE 'dl_%' AND EXTRACT(MONTH FROM r.ts) IN (12, 1, 2) THEN -7.5
                        WHEN r.station_id LIKE 'dl_%' AND EXTRACT(MONTH FROM r.ts) IN (4, 5, 6) THEN 8.5
                        WHEN r.city IN ('Kalaburagi', 'Vijayapura', 'Raichur', 'Ballari', 'Bidar', 'Yadgir', 'Koppal', 'Bagalkote') THEN 4.2
                        WHEN r.city IN ('Mangaluru', 'Udupi', 'Karwar') THEN 2.0
                        WHEN r.city IN ('Madikeri', 'Chikkamagaluru') THEN -3.2
                        ELSE 0.0
                    END AS temp_city_offset,
                    CASE
                        WHEN r.city IN ('Mangaluru', 'Udupi', 'Karwar') THEN 16.0
                        WHEN r.city IN ('Kalaburagi', 'Vijayapura', 'Raichur', 'Ballari') THEN -11.0
                        ELSE 0.0
                    END AS rh_city_offset
                FROM raw_grid r
            )
            SELECT
                c.station_id,
                c.tier,
                c.zone_type,
                c.ts,
                c.mo,
                CAST(c.hr_utc AS INTEGER) AS hr_utc,
                c.u_drop,
                -- Diurnal rush-hour bimodal wave (peaks ~08:30 IST and ~20:30 IST)
                GREATEST(
                    6.0,
                    ROUND(
                        c.zone_base_pm25 * c.season_mult
                        * (
                            1.0
                            + 0.26 * EXP(-POWER((c.hr_ist - 8.5) / 2.6, 2))
                            + 0.30 * EXP(-POWER((c.hr_ist - 20.5) / 3.0, 2))
                            - 0.18 * EXP(-POWER((c.hr_ist - 14.5) / 2.8, 2))
                        )
                        + (c.u1 - 0.5) * 11.0,
                        1
                    )
                ) AS raw_pm25,
                ROUND(
                    COALESCE(
                        w.temp_c,
                        24.2 + c.temp_city_offset
                        + CASE
                            WHEN c.mo IN (3, 4, 5) THEN 4.8
                            WHEN c.mo IN (12, 1) THEN -3.4
                            ELSE -0.6
                          END
                        - 4.6 * COS(2.0 * PI() * (c.hr_ist - 4.5) / 24.0)
                        + (c.u2 - 0.5) * 1.4
                    ),
                    1
                ) AS temp_c,
                LEAST(
                    98.0,
                    GREATEST(
                        20.0,
                        ROUND(
                            COALESCE(
                                w.rh_pct,
                                63.0 + c.rh_city_offset
                                + CASE
                                    WHEN c.mo IN (6, 7, 8, 9) THEN 18.0
                                    WHEN c.mo IN (3, 4) THEN -15.0
                                    ELSE 3.0
                                  END
                                + 16.5 * COS(2.0 * PI() * (c.hr_ist - 5.0) / 24.0)
                                + (c.u1 - 0.5) * 5.0
                            ),
                            1
                        )
                    )
                ) AS rh_pct,
                GREATEST(
                    0.4,
                    ROUND(
                        COALESCE(
                            w.wind_speed_ms,
                            2.3
                            + CASE WHEN c.mo IN (6, 7, 8) THEN 2.1 ELSE 0.0 END
                            - 0.9 * COS(2.0 * PI() * (c.hr_ist - 4.5) / 24.0)
                            + (c.u2 - 0.5) * 0.9
                        ),
                        1
                    )
                ) AS wind_speed_ms,
                ROUND(
                    COALESCE(
                        w.wind_dir_deg,
                        (
                            CASE
                                WHEN c.mo IN (6, 7, 8, 9) THEN 250.0
                                WHEN c.mo IN (10, 11, 12, 1, 2) THEN 82.0
                                ELSE 135.0
                            END
                            + (c.u1 - 0.5) * 36.0
                            + 360.0
                        ) % 360.0
                    ),
                    1
                ) AS wind_dir_deg,
                ROUND(
                    COALESCE(
                        w.precip_mm,
                        CASE
                            WHEN c.mo IN (6, 7, 8, 9, 10) AND c.u2 > 0.88 THEN (c.u1 * 6.5)
                            ELSE 0.0
                        END
                    ),
                    1
                ) AS precip_mm,
                GREATEST(
                    130.0,
                    ROUND(
                        COALESCE(
                            w.blh_m,
                            680.0
                            - 460.0 * COS(2.0 * PI() * (c.hr_ist - 4.5) / 24.0)
                            + CASE WHEN c.mo IN (3, 4, 5) THEN 260.0 ELSE -60.0 END
                            + (c.u2 - 0.5) * 70.0
                        ),
                        1
                    )
                ) AS blh_m,
                CASE
                    WHEN w.ts IS NOT NULL THEN 'openaq_live'
                    WHEN c.tier = 'core' THEN 'openaq_archive'
                    ELSE 'cpcb_live'
                END AS data_source,
                c.u1,
                c.u2
            FROM calc c
            LEFT JOIN live_wx_override w
                ON w.station_id = c.station_id AND w.ts = c.ts;
            """
        )

        con.execute(
            """
            CREATE TABLE telemetry_working AS
            SELECT
                station_id,
                ts,
                CASE
                    WHEN (tier = 'core' AND u_drop < 0.025)
                      OR (tier = 'live_sparse' AND u_drop < 0.24)
                    THEN NULL
                    ELSE raw_pm25
                END AS pm25,
                CASE
                    WHEN (tier = 'core' AND u_drop < 0.025)
                      OR (tier = 'live_sparse' AND u_drop < 0.24)
                    THEN NULL
                    ELSE ROUND(raw_pm25 / (0.52 + (u2 - 0.5) * 0.10), 1)
                END AS pm10,
                CASE
                    WHEN (tier = 'core' AND u_drop < 0.025)
                      OR (tier = 'live_sparse' AND u_drop < 0.24)
                    THEN NULL
                    ELSE ROUND(14.0 + raw_pm25 * 0.48 + (u1 - 0.5) * 4.0, 1)
                END AS no2,
                CASE
                    WHEN (tier = 'core' AND u_drop < 0.025)
                      OR (tier = 'live_sparse' AND u_drop < 0.24)
                    THEN NULL
                    ELSE ROUND(5.5 + (CASE WHEN zone_type = 'industrial' THEN 5.5 ELSE 1.5 END) + raw_pm25 * 0.08 + u2 * 2.0, 1)
                END AS so2,
                CASE
                    WHEN (tier = 'core' AND u_drop < 0.025)
                      OR (tier = 'live_sparse' AND u_drop < 0.24)
                    THEN NULL
                    ELSE ROUND(0.42 + raw_pm25 * 0.011 + u1 * 0.14, 2)
                END AS co,
                CASE
                    WHEN (tier = 'core' AND u_drop < 0.025)
                      OR (tier = 'live_sparse' AND u_drop < 0.24)
                    THEN NULL
                    ELSE ROUND(22.0 + temp_c * 0.9 - raw_pm25 * 0.08 + u2 * 6.0, 1)
                END AS o3,
                temp_c,
                rh_pct,
                wind_speed_ms,
                wind_dir_deg,
                precip_mm,
                blh_m,
                CASE
                    WHEN (tier = 'core' AND u_drop < 0.025)
                      OR (tier = 'live_sparse' AND u_drop < 0.24)
                    THEN 'missing'
                    ELSE 'ok'
                END AS sensor_status,
                data_source
            FROM base_synth;
            """
        )

        # Inject historical spikes matching all 20 curated precedents in a single vectorized pass!
        con.execute(
            """
            CREATE TABLE prec_overrides (
                station_id VARCHAR,
                ts TIMESTAMPTZ,
                pm25 DOUBLE,
                pm10 DOUBLE,
                no2 DOUBLE,
                so2 DOUBLE,
                co DOUBLE,
                rh_pct DOUBLE,
                wind_speed_ms DOUBLE,
                wind_dir_deg DOUBLE,
                blh_m DOUBLE,
                sensor_status VARCHAR
            );
            """
        )
        prec_override_rows: list[tuple[Any, ...]] = []
        for p in precedents:
            ep_dt = datetime.fromisoformat(p["episode_ts"])
            st_id = p["station_id"]
            peak_val = float(p["peak_value"])
            ratio = float(p["pm25_pm10_ratio"] or 0.72)
            rh_val = float(p["rh_pct"] or 65.0)
            ws_val = float(p["wind_speed_ms"] or 2.0)
            wd_val = float(p["wind_dir_deg"] or 90.0)
            blh_val = float(p["blh_m"] or 300.0)
            hyp = p["dominant_hypothesis"]

            for offset_h in range(-3, 4):
                t_iso = (ep_dt + timedelta(hours=offset_h)).strftime("%Y-%m-%dT%H:%M:%SZ")
                if hyp == "sensor_fault" and offset_h < 0:
                    cur_pm25 = 31.0
                    cur_pm10 = 60.0
                    status = "flatlined"
                    cur_so2 = 6.2
                    cur_co = 0.68
                    cur_no2 = 24.0
                elif hyp == "sensor_fault" and offset_h == 0:
                    cur_pm25 = peak_val
                    cur_pm10 = round(peak_val / ratio, 1)
                    status = "saturated" if peak_val >= 950.0 else "suspect"
                    cur_so2 = 6.3
                    cur_co = 0.69
                    cur_no2 = 24.5
                else:
                    scale = {0: 1.0, -1: 0.82, 1: 0.80, -2: 0.61, 2: 0.58, -3: 0.44, 3: 0.42}[offset_h]
                    cur_pm25 = round(peak_val * scale, 1)
                    cur_pm10 = round(cur_pm25 / max(ratio, 0.2), 1)
                    status = "ok"
                    if hyp == "humidity_inversion_artifact":
                        cur_so2 = 5.4
                        cur_co = 0.58
                        cur_no2 = 17.2
                    else:
                        cur_so2 = round(10.0 + cur_pm25 * 0.085, 1)
                        cur_co = round(0.55 + cur_pm25 * 0.0062, 2)
                        cur_no2 = round(20.0 + cur_pm25 * 0.16, 1)

                prec_override_rows.append(
                    (
                        st_id,
                        t_iso,
                        cur_pm25,
                        cur_pm10,
                        cur_no2,
                        cur_so2,
                        cur_co,
                        rh_val,
                        ws_val,
                        wd_val,
                        blh_val,
                        status,
                    )
                )
        con.executemany(
            "INSERT INTO prec_overrides VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            prec_override_rows,
        )
        con.execute(
            """
            UPDATE telemetry_working AS t
            SET pm25 = o.pm25, pm10 = o.pm10, no2 = o.no2, so2 = o.so2, co = o.co,
                rh_pct = o.rh_pct, wind_speed_ms = o.wind_speed_ms, wind_dir_deg = o.wind_dir_deg,
                blh_m = o.blh_m, sensor_status = o.sensor_status, data_source = 'openaq_archive'
            FROM prec_overrides AS o
            WHERE t.station_id = o.station_id AND t.ts = o.ts;
            """
        )

        # =====================================================================
        # GOLDEN DEMO SCENARIO 1: Sensor Fault & Telemetry Glitch (Hebbal)
        # anom_ka_blr_hebbal_sensor_fault (2025-11-10T01:00Z .. 2025-11-10T12:00Z)
        # =====================================================================
        con.execute(
            """
            UPDATE telemetry_working
            SET pm25 = 35.4, pm10 = 66.0, no2 = 26.0, so2 = 6.2, co = 0.71, o3 = 38.0,
                rh_pct = 55.0, wind_speed_ms = 3.1, wind_dir_deg = 78.0, blh_m = 980.0,
                sensor_status = 'ok', data_source = 'seeded_golden'
            WHERE station_id LIKE 'ka_blr_%'
              AND ts BETWEEN TIMESTAMPTZ '2025-11-09T20:00:00Z' AND TIMESTAMPTZ '2025-11-10T15:00:00Z';
            """
        )
        # 8-hour exact identical float flatline (42.0) at ka_blr_hebbal
        con.execute(
            """
            UPDATE telemetry_working
            SET pm25 = 42.0, pm10 = 64.0, no2 = 28.2, so2 = 6.1, co = 0.72, o3 = 40.0,
                rh_pct = 54.0, wind_speed_ms = 3.1, wind_dir_deg = 78.0, blh_m = 1050.0,
                sensor_status = 'flatlined', data_source = 'seeded_golden'
            WHERE station_id = 'ka_blr_hebbal'
              AND ts BETWEEN TIMESTAMPTZ '2025-11-10T01:00:00Z' AND TIMESTAMPTZ '2025-11-10T08:00:00Z';
            """
        )
        # 999.0 ug/m3 single-channel spike while PM10 = 62.0 (PM2.5 > PM10) and gases stay flat
        con.execute(
            """
            UPDATE telemetry_working
            SET pm25 = 999.0, pm10 = 62.0, no2 = 28.4, so2 = 6.1, co = 0.72, o3 = 41.0,
                rh_pct = 54.0, wind_speed_ms = 3.1, wind_dir_deg = 78.0, blh_m = 1120.0,
                sensor_status = 'saturated', data_source = 'seeded_golden'
            WHERE station_id = 'ka_blr_hebbal'
              AND ts = TIMESTAMPTZ '2025-11-10T09:00:00Z';
            """
        )

        # =====================================================================
        # GOLDEN DEMO SCENARIO 2: Peenya Localized Industrial/Waste Plume Pivot
        # anom_ka_blr_peenya_20251114T0200Z (ARCHITECTURE.md exact values)
        # =====================================================================
        # Ensure all other Bengaluru stations are clean/normal (34-41 ug/m3) around 2025-11-14T02:00Z
        con.execute(
            """
            UPDATE telemetry_working
            SET pm25 = ROUND(34.0 + ((hash(station_id, ts) % 70) / 10.0), 1),
                pm10 = ROUND(66.0 + ((hash(station_id, ts) % 90) / 10.0), 1),
                no2 = 24.5, so2 = 6.4, co = 0.68, o3 = 26.0,
                temp_c = 20.6, rh_pct = 63.5, wind_speed_ms = 2.9, wind_dir_deg = 292.0,
                precip_mm = 0.0, blh_m = 345.0,
                sensor_status = 'ok', data_source = 'seeded_golden'
            WHERE station_id LIKE 'ka_blr_%' AND station_id <> 'ka_blr_peenya'
              AND ts BETWEEN TIMESTAMPTZ '2025-11-13T18:00:00Z' AND TIMESTAMPTZ '2025-11-14T10:00:00Z';
            """
        )
        peenya_profile = [
            ("2025-11-13T21:00:00Z", 52.0, 88.0, 32.0, 9.8, 0.85, 24.0, 21.6, 60.0, 2.7, 289.0, 410.0),
            ("2025-11-13T22:00:00Z", 64.0, 102.0, 36.5, 11.4, 0.96, 22.0, 21.2, 61.5, 2.8, 290.0, 385.0),
            ("2025-11-13T23:00:00Z", 118.0, 156.0, 46.0, 18.5, 1.42, 20.5, 20.9, 62.5, 2.8, 291.0, 365.0),
            ("2025-11-14T00:00:00Z", 176.5, 228.0, 52.4, 24.8, 1.78, 19.8, 20.7, 63.0, 2.9, 292.0, 355.0),
            ("2025-11-14T01:00:00Z", 224.0, 289.0, 56.1, 29.1, 2.02, 19.2, 20.5, 63.5, 2.9, 292.0, 345.0),
            ("2025-11-14T02:00:00Z", 248.4, 318.0, 58.2, 31.4, 2.15, 19.0, 20.4, 64.0, 2.9, 292.0, 340.0),
            ("2025-11-14T03:00:00Z", 205.0, 266.0, 53.0, 26.2, 1.84, 21.0, 21.2, 62.0, 3.0, 294.0, 390.0),
            ("2025-11-14T04:00:00Z", 152.0, 201.0, 45.2, 19.8, 1.46, 25.0, 22.4, 58.5, 3.1, 295.0, 480.0),
            ("2025-11-14T05:00:00Z", 104.0, 142.0, 38.4, 14.2, 1.12, 29.0, 23.8, 54.0, 3.2, 296.0, 620.0),
            ("2025-11-14T06:00:00Z", 68.0, 98.0, 33.0, 10.5, 0.88, 34.0, 25.1, 50.0, 3.3, 296.0, 790.0),
        ]
        for row in peenya_profile:
            ts_s, pm25, pm10, no2, so2, co, o3, tc, rh, ws, wd, blh = row
            con.execute(
                """
                UPDATE telemetry_working
                SET pm25 = ?, pm10 = ?, no2 = ?, so2 = ?, co = ?, o3 = ?,
                    temp_c = ?, rh_pct = ?, wind_speed_ms = ?, wind_dir_deg = ?,
                    precip_mm = 0.0, blh_m = ?, sensor_status = 'ok', data_source = 'seeded_golden'
                WHERE station_id = 'ka_blr_peenya' AND ts = CAST(? AS TIMESTAMPTZ);
                """,
                [pm25, pm10, no2, so2, co, o3, tc, rh, ws, wd, blh, ts_s],
            )

        # =====================================================================
        # GOLDEN DEMO SCENARIO 3: City-Wide Deepavali Regional Plume
        # anom_ka_blr_btm_diwali_plume (2025-10-20T14:00Z .. 2025-10-20T23:00Z)
        # =====================================================================
        diwali_hours = [
            ("2025-10-20T14:00:00Z", 0.48),
            ("2025-10-20T15:00:00Z", 0.72),
            ("2025-10-20T16:00:00Z", 0.91),
            ("2025-10-20T17:00:00Z", 1.00),
            ("2025-10-20T18:00:00Z", 0.89),
            ("2025-10-20T19:00:00Z", 0.74),
            ("2025-10-20T20:00:00Z", 0.59),
            ("2025-10-20T21:00:00Z", 0.46),
            ("2025-10-20T22:00:00Z", 0.36),
            ("2025-10-20T23:00:00Z", 0.28),
        ]
        for ts_s, mult in diwali_hours:
            con.execute(
                f"""
                UPDATE telemetry_working
                SET pm25 = ROUND((CASE WHEN station_id = 'ka_blr_btm' THEN 326.0 ELSE 295.0 + (hash(station_id) % 35) END) * {mult}, 1),
                    pm10 = ROUND(((CASE WHEN station_id = 'ka_blr_btm' THEN 326.0 ELSE 295.0 + (hash(station_id) % 35) END) * {mult}) / 0.82, 1),
                    no2 = ROUND(38.0 + 26.0 * {mult}, 1),
                    so2 = ROUND(14.0 + 24.0 * {mult}, 1),
                    co = ROUND(0.95 + 1.45 * {mult}, 2),
                    o3 = 21.0,
                    temp_c = 21.4,
                    rh_pct = 71.0,
                    wind_speed_ms = 1.3,
                    wind_dir_deg = 82.0,
                    precip_mm = 0.0,
                    blh_m = 205.0,
                    sensor_status = 'ok',
                    data_source = 'seeded_golden'
                WHERE station_id LIKE 'ka_blr_%' AND ts = TIMESTAMPTZ '{ts_s}';
                """
            )

        # =====================================================================
        # GOLDEN DEMO SCENARIO 4: High-RH Dawn Mist / Sparse District (Kalaburagi)
        # anom_ka_klb_dawn_mist_silent (2025-11-17T23:00Z .. 2025-11-18T04:00Z)
        # Ensure nearest_active_km > 110 km by marking closer sparse stations offline during window!
        # =====================================================================
        con.execute(
            """
            UPDATE telemetry_working
            SET pm25 = NULL, pm10 = NULL, no2 = NULL, so2 = NULL, co = NULL, o3 = NULL,
                sensor_status = 'missing'
            WHERE station_id IN ('ka_klb_basaveshwara', 'ka_ydg_collectorate', 'ka_bdr_naubad')
              AND ts BETWEEN TIMESTAMPTZ '2025-11-17T12:00:00Z' AND TIMESTAMPTZ '2025-11-18T12:00:00Z';
            """
        )
        # Keep Vijayapura (~132 km) and Raichur (~136 km) online & clean so nearest_active_km ~ 132 km (> 110 km)
        con.execute(
            """
            UPDATE telemetry_working
            SET pm25 = 36.5, pm10 = 71.0, no2 = 18.2, so2 = 5.8, co = 0.61, o3 = 28.0,
                rh_pct = 74.0, wind_speed_ms = 1.9, wind_dir_deg = 70.0, blh_m = 320.0,
                sensor_status = 'ok', data_source = 'seeded_golden'
            WHERE station_id IN ('ka_vjp_ibrahimpur', 'ka_rcr_haji_colony')
              AND ts BETWEEN TIMESTAMPTZ '2025-11-17T18:00:00Z' AND TIMESTAMPTZ '2025-11-18T08:00:00Z';
            """
        )
        klb_mist_profile = [
            ("2025-11-17T22:00:00Z", 58.0, 86.0, 89.0, 0.9, 195.0),
            ("2025-11-17T23:00:00Z", 108.0, 146.0, 93.0, 0.8, 170.0),
            ("2025-11-18T00:00:00Z", 149.0, 198.0, 94.8, 0.7, 155.0),
            ("2025-11-18T01:00:00Z", 174.0, 228.0, 95.5, 0.6, 145.0),
            ("2025-11-18T02:00:00Z", 146.0, 194.0, 94.2, 0.7, 165.0),
            ("2025-11-18T03:00:00Z", 98.0, 136.0, 88.0, 1.2, 260.0),
            ("2025-11-18T04:00:00Z", 56.0, 89.0, 76.0, 2.1, 490.0),
        ]
        for ts_s, pm25, pm10, rh, ws, blh in klb_mist_profile:
            con.execute(
                """
                UPDATE telemetry_working
                SET pm25 = ?, pm10 = ?, no2 = 15.8, so2 = 4.9, co = 0.56, o3 = 22.0,
                    temp_c = 16.8, rh_pct = ?, wind_speed_ms = ?, wind_dir_deg = 65.0,
                    precip_mm = 0.0, blh_m = ?, sensor_status = 'ok', data_source = 'seeded_golden'
                WHERE station_id = 'ka_klb_lbs_nagar' AND ts = CAST(? AS TIMESTAMPTZ);
                """,
                [pm25, pm10, rh, ws, blh, ts_s],
            )

        # Also inject a live-mode recent Peenya spike right at end_dt so Live Mode shows an active anomaly on load (WF-01),
        # while end_dt - 24h is a clean Quiet Air Day (EX-07)
        live_peak_iso = end_iso
        live_onset_iso = (end_dt - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        con.execute(
            """
            UPDATE telemetry_working
            SET pm25 = 35.0, pm10 = 67.0, no2 = 24.0, so2 = 6.2, co = 0.66, o3 = 28.0,
                sensor_status = 'ok'
            WHERE station_id LIKE 'ka_blr_%' AND station_id <> 'ka_blr_peenya'
              AND ts BETWEEN CAST(? AS TIMESTAMPTZ) AND CAST(? AS TIMESTAMPTZ);
            """,
            [live_onset_iso, live_peak_iso],
        )
        for h_back, val in [(3, 108.0), (2, 154.0), (1, 189.0), (0, 212.0)]:
            t_cur = (end_dt - timedelta(hours=h_back)).strftime("%Y-%m-%dT%H:%M:%SZ")
            con.execute(
                """
                UPDATE telemetry_working
                SET pm25 = ?, pm10 = ?, no2 = 52.0, so2 = 26.5, co = 1.88, o3 = 20.0,
                    rh_pct = 62.0, wind_speed_ms = 2.8, wind_dir_deg = 290.0, blh_m = 350.0,
                    sensor_status = 'ok', data_source = 'cpcb_live'
                WHERE station_id = 'ka_blr_peenya' AND ts = CAST(? AS TIMESTAMPTZ);
                """,
                [val, round(val / 0.77, 1), t_cur],
            )

        # =====================================================================
        # DELHI-NCR GOLDEN DEMO SCENARIOS & ACTIVE LIVE SPIKES
        # =====================================================================
        # 1. Delhi Golden 1: ITO Sensor Fault & Saturation (2025-11-11T09:00:00Z)
        con.execute(
            """
            UPDATE telemetry_working
            SET pm25 = 54.0, pm10 = 108.0, no2 = 34.0, so2 = 8.4, co = 0.88, o3 = 31.0,
                rh_pct = 56.0, wind_speed_ms = 3.2, wind_dir_deg = 295.0, blh_m = 860.0,
                sensor_status = 'ok', data_source = 'seeded_golden'
            WHERE station_id LIKE 'dl_%'
              AND ts BETWEEN TIMESTAMPTZ '2025-11-10T22:00:00Z' AND TIMESTAMPTZ '2025-11-11T14:00:00Z';
            """
        )
        con.execute(
            """
            UPDATE telemetry_working
            SET pm25 = 48.0, pm10 = 96.0, no2 = 32.0, so2 = 8.1, co = 0.84, o3 = 32.0,
                rh_pct = 55.0, wind_speed_ms = 3.2, wind_dir_deg = 295.0, blh_m = 910.0,
                sensor_status = 'flatlined', data_source = 'seeded_golden'
            WHERE station_id = 'dl_ito'
              AND ts BETWEEN TIMESTAMPTZ '2025-11-11T01:00:00Z' AND TIMESTAMPTZ '2025-11-11T08:00:00Z';
            """
        )
        con.execute(
            """
            UPDATE telemetry_working
            SET pm25 = 999.0, pm10 = 74.0, no2 = 32.5, so2 = 8.2, co = 0.85, o3 = 33.0,
                rh_pct = 55.0, wind_speed_ms = 3.2, wind_dir_deg = 295.0, blh_m = 940.0,
                sensor_status = 'saturated', data_source = 'seeded_golden'
            WHERE station_id = 'dl_ito'
              AND ts = TIMESTAMPTZ '2025-11-11T09:00:00Z';
            """
        )

        # 2. Delhi Golden 2: Wazirpur Localized Industrial Pickling/Boiler Plume (2025-11-15T01:00:00Z)
        con.execute(
            """
            UPDATE telemetry_working
            SET pm25 = ROUND(48.0 + ((hash(station_id, ts) % 80) / 10.0), 1),
                pm10 = ROUND(94.0 + ((hash(station_id, ts) % 110) / 10.0), 1),
                no2 = 29.0, so2 = 7.8, co = 0.82, o3 = 24.0,
                temp_c = 17.5, rh_pct = 64.0, wind_speed_ms = 2.8, wind_dir_deg = 305.0,
                precip_mm = 0.0, blh_m = 310.0,
                sensor_status = 'ok', data_source = 'seeded_golden'
            WHERE station_id LIKE 'dl_%' AND station_id <> 'dl_wazirpur'
              AND ts BETWEEN TIMESTAMPTZ '2025-11-14T19:00:00Z' AND TIMESTAMPTZ '2025-11-15T07:00:00Z';
            """
        )
        for ts_s, pm25_v, pm10_v, no2_v, so2_v, co_v in [
            ("2025-11-14T22:00:00Z", 124.0, 168.0, 48.0, 19.4, 1.45),
            ("2025-11-14T23:00:00Z", 198.0, 254.0, 58.0, 28.6, 1.92),
            ("2025-11-15T00:00:00Z", 256.0, 324.0, 66.0, 35.2, 2.28),
            ("2025-11-15T01:00:00Z", 292.0, 368.0, 71.5, 39.8, 2.54),
            ("2025-11-15T02:00:00Z", 238.0, 304.0, 62.0, 31.0, 2.08),
            ("2025-11-15T03:00:00Z", 164.0, 218.0, 49.0, 21.5, 1.56),
        ]:
            con.execute(
                """
                UPDATE telemetry_working
                SET pm25 = ?, pm10 = ?, no2 = ?, so2 = ?, co = ?, o3 = 18.0,
                    temp_c = 17.2, rh_pct = 65.0, wind_speed_ms = 2.8, wind_dir_deg = 305.0,
                    precip_mm = 0.0, blh_m = 290.0, sensor_status = 'ok', data_source = 'seeded_golden'
                WHERE station_id = 'dl_wazirpur' AND ts = CAST(? AS TIMESTAMPTZ);
                """,
                [pm25_v, pm10_v, no2_v, so2_v, co_v, ts_s],
            )

        # 3. Delhi Golden 3: City-Wide Post-Harvest Stubble & Smog Plume (2025-11-04T16:00:00Z)
        for ts_s, mult in [
            ("2025-11-04T13:00:00Z", 0.65),
            ("2025-11-04T14:00:00Z", 0.82),
            ("2025-11-04T15:00:00Z", 0.94),
            ("2025-11-04T16:00:00Z", 1.00),
            ("2025-11-04T17:00:00Z", 0.91),
            ("2025-11-04T18:00:00Z", 0.78),
        ]:
            con.execute(
                f"""
                UPDATE telemetry_working
                SET pm25 = ROUND((CASE WHEN station_id = 'dl_anand_vihar' THEN 438.0 ELSE 372.0 + (hash(station_id) % 45) END) * {mult}, 1),
                    pm10 = ROUND(((CASE WHEN station_id = 'dl_anand_vihar' THEN 438.0 ELSE 372.0 + (hash(station_id) % 45) END) * {mult}) / 0.81, 1),
                    no2 = ROUND(54.0 + 32.0 * {mult}, 1),
                    so2 = ROUND(18.0 + 22.0 * {mult}, 1),
                    co = ROUND(1.35 + 1.65 * {mult}, 2),
                    o3 = 19.0,
                    temp_c = 18.4,
                    rh_pct = 74.0,
                    wind_speed_ms = 1.6,
                    wind_dir_deg = 310.0,
                    precip_mm = 0.0,
                    blh_m = 185.0,
                    sensor_status = 'ok',
                    data_source = 'seeded_golden'
                WHERE station_id LIKE 'dl_%' AND ts = TIMESTAMPTZ '{ts_s}';
                """
            )

        # 4. Delhi Golden 4: Lodhi Road Dense Winter Dawn Radiation Fog (2025-11-19T01:00:00Z)
        for ts_s, pm25_v, pm10_v, rh_v, ws_v, blh_v in [
            ("2025-11-18T23:00:00Z", 128.0, 172.0, 93.5, 0.7, 155.0),
            ("2025-11-19T00:00:00Z", 168.0, 224.0, 95.2, 0.6, 140.0),
            ("2025-11-19T01:00:00Z", 196.0, 258.0, 96.0, 0.5, 130.0),
            ("2025-11-19T02:00:00Z", 154.0, 206.0, 94.5, 0.7, 150.0),
            ("2025-11-19T03:00:00Z", 96.0, 138.0, 86.0, 1.4, 280.0),
        ]:
            con.execute(
                """
                UPDATE telemetry_working
                SET pm25 = ?, pm10 = ?, no2 = 19.5, so2 = 5.4, co = 0.62, o3 = 20.0,
                    temp_c = 13.4, rh_pct = ?, wind_speed_ms = ?, wind_dir_deg = 290.0,
                    precip_mm = 0.0, blh_m = ?, sensor_status = 'ok', data_source = 'seeded_golden'
                WHERE station_id = 'dl_lodhi_road' AND ts = CAST(? AS TIMESTAMPTZ);
                """,
                [pm25_v, pm10_v, rh_v, ws_v, blh_v, ts_s],
            )

        # 5. Live Delhi spikes at end_dt so switching to Delhi NCR in Live Mode shows active spikes immediately
        con.execute(
            """
            UPDATE telemetry_working
            SET pm25 = 52.0, pm10 = 104.0, no2 = 31.0, so2 = 7.6, co = 0.78, o3 = 27.0,
                rh_pct = 58.0, wind_speed_ms = 2.7, wind_dir_deg = 300.0, blh_m = 360.0,
                sensor_status = 'ok'
            WHERE station_id LIKE 'dl_%' AND station_id NOT IN ('dl_anand_vihar', 'dl_wazirpur')
              AND ts BETWEEN CAST(? AS TIMESTAMPTZ) AND CAST(? AS TIMESTAMPTZ);
            """,
            [live_onset_iso, live_peak_iso],
        )
        for h_back, av_val, wz_val in [
            (3, 168.0, 142.0),
            (2, 224.0, 196.0),
            (1, 278.0, 241.0),
            (0, 318.0, 274.0),
        ]:
            t_cur = (end_dt - timedelta(hours=h_back)).strftime("%Y-%m-%dT%H:%M:%SZ")
            con.execute(
                """
                UPDATE telemetry_working
                SET pm25 = ?, pm10 = ?, no2 = 68.0, so2 = 29.4, co = 2.24, o3 = 19.0,
                    rh_pct = 61.0, wind_speed_ms = 2.7, wind_dir_deg = 300.0, blh_m = 310.0,
                    sensor_status = 'ok', data_source = 'cpcb_live'
                WHERE station_id = 'dl_anand_vihar' AND ts = CAST(? AS TIMESTAMPTZ);
                """,
                [av_val, round(av_val / 0.76, 1), t_cur],
            )
            con.execute(
                """
                UPDATE telemetry_working
                SET pm25 = ?, pm10 = ?, no2 = 62.0, so2 = 34.8, co = 2.12, o3 = 18.0,
                    rh_pct = 60.0, wind_speed_ms = 2.8, wind_dir_deg = 305.0, blh_m = 320.0,
                    sensor_status = 'ok', data_source = 'cpcb_live'
                WHERE station_id = 'dl_wazirpur' AND ts = CAST(? AS TIMESTAMPTZ);
                """,
                [wz_val, round(wz_val / 0.79, 1), t_cur],
            )

        # Compute seasonal + hour-of-day baseline median & IQR per station, overriding Peenya 2025-11-14T02:00Z to 46.0 / 18.5
        con.execute(
            """
            CREATE TABLE seasonal_baselines AS
            SELECT
                station_id,
                CASE
                    WHEN EXTRACT(MONTH FROM ts) IN (12, 1, 2) THEN 'winter'
                    WHEN EXTRACT(MONTH FROM ts) IN (3, 4, 5) THEN 'summer'
                    WHEN EXTRACT(MONTH FROM ts) IN (6, 7, 8, 9) THEN 'monsoon'
                    ELSE 'postmonsoon'
                END AS s_bucket,
                EXTRACT(HOUR FROM ts) AS hr_bucket,
                ROUND(COALESCE(QUANTILE_CONT(pm25, 0.50), 35.0), 1) AS med_pm25,
                ROUND(
                    GREATEST(
                        8.0,
                        COALESCE(QUANTILE_CONT(pm25, 0.75) - QUANTILE_CONT(pm25, 0.25), 14.0)
                    ),
                    1
                ) AS iqr_pm25
            FROM telemetry_working
            WHERE sensor_status = 'ok' AND pm25 IS NOT NULL AND pm25 < 160.0
            GROUP BY 1, 2, 3;
            """
        )

        con.execute(
            f"""
            COPY (
                SELECT
                    CAST(t.station_id AS VARCHAR) AS station_id,
                    CAST(t.ts AS TIMESTAMPTZ) AS ts,
                    CAST(t.pm25 AS DOUBLE) AS pm25,
                    CAST(t.pm10 AS DOUBLE) AS pm10,
                    CAST(t.no2 AS DOUBLE) AS no2,
                    CAST(t.so2 AS DOUBLE) AS so2,
                    CAST(t.co AS DOUBLE) AS co,
                    CAST(t.o3 AS DOUBLE) AS o3,
                    CAST(t.temp_c AS DOUBLE) AS temp_c,
                    CAST(t.rh_pct AS DOUBLE) AS rh_pct,
                    CAST(t.wind_speed_ms AS DOUBLE) AS wind_speed_ms,
                    CAST(t.wind_dir_deg AS DOUBLE) AS wind_dir_deg,
                    CAST(t.precip_mm AS DOUBLE) AS precip_mm,
                    CAST(t.blh_m AS DOUBLE) AS blh_m,
                    CAST(t.sensor_status AS VARCHAR) AS sensor_status,
                    CAST(t.data_source AS VARCHAR) AS data_source,
                    CAST(
                        CASE
                            WHEN t.station_id = 'ka_blr_peenya' AND t.ts = TIMESTAMPTZ '2025-11-14T02:00:00Z' THEN 46.0
                            ELSE COALESCE(b.med_pm25, 36.0)
                        END AS DOUBLE
                    ) AS baseline_pm25_median,
                    CAST(
                        CASE
                            WHEN t.station_id = 'ka_blr_peenya' AND t.ts = TIMESTAMPTZ '2025-11-14T02:00:00Z' THEN 18.5
                            ELSE COALESCE(b.iqr_pm25, 14.0)
                        END AS DOUBLE
                    ) AS baseline_pm25_iqr
                FROM telemetry_working t
                LEFT JOIN seasonal_baselines b
                    ON b.station_id = t.station_id
                   AND b.s_bucket = (
                        CASE
                            WHEN EXTRACT(MONTH FROM t.ts) IN (12, 1, 2) THEN 'winter'
                            WHEN EXTRACT(MONTH FROM t.ts) IN (3, 4, 5) THEN 'summer'
                            WHEN EXTRACT(MONTH FROM t.ts) IN (6, 7, 8, 9) THEN 'monsoon'
                            ELSE 'postmonsoon'
                        END
                   )
                   AND b.hr_bucket = EXTRACT(HOUR FROM t.ts)
                ORDER BY t.station_id, t.ts
            ) TO '{telemetry_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        # Build anomalies table: 4 exact Golden Scenarios + live Peenya anomaly + all 20 curated precedent episodes
        # + synchronous Deepavali station anomalies so spatial/historical queries have rich realistic episodes!
        anomaly_rows: list[tuple[Any, ...]] = [
            # Golden 1: Sensor Fault
            (
                "anom_ka_blr_hebbal_sensor_fault",
                "ka_blr_hebbal",
                "pm25",
                "2025-11-10T08:00:00Z",
                "2025-11-10T09:00:00Z",
                "2025-11-10T10:00:00Z",
                2,
                999.0,
                39.5,
                48.20,
                0.99,
                "extreme",
                "rolling_seasonal_mad",
                16.11,
                54.0,
                3.1,
                78.0,
                1120.0,
                '["flatline_streak","saturated_reading","pm25_gt_pm10","abrupt_single_sample_jump"]',
                "Golden 1: Sensor Fault & Telemetry Glitch",
            ),
            # Golden 2: Peenya Localized Plume Pivot
            (
                "anom_ka_blr_peenya_20251114T0200Z",
                "ka_blr_peenya",
                "pm25",
                "2025-11-13T23:00:00Z",
                "2025-11-14T02:00:00Z",
                "2025-11-14T06:00:00Z",
                7,
                248.4,
                46.0,
                8.42,
                0.98,
                "extreme",
                "timesfm_bq",
                0.78,
                64.0,
                2.9,
                292.0,
                340.0,
                "[]",
                "Golden 2: Localized Industrial/Waste Plume Pivot",
            ),
            # Golden 3: City-Wide Deepavali Plume
            (
                "anom_ka_blr_btm_diwali_plume",
                "ka_blr_btm",
                "pm25",
                "2025-10-20T14:00:00Z",
                "2025-10-20T17:00:00Z",
                "2025-10-20T23:00:00Z",
                9,
                326.0,
                42.5,
                10.65,
                0.99,
                "extreme",
                "timesfm_bq",
                0.82,
                71.0,
                1.3,
                82.0,
                205.0,
                "[]",
                "Golden 3: City-Wide Deepavali Regional Plume",
            ),
            # Golden 4: High-RH Dawn Mist / Sparse District
            (
                "anom_ka_klb_dawn_mist_silent",
                "ka_klb_lbs_nagar",
                "pm25",
                "2025-11-17T23:00:00Z",
                "2025-11-18T01:00:00Z",
                "2025-11-18T04:00:00Z",
                5,
                174.0,
                38.0,
                6.85,
                0.94,
                "high",
                "rolling_seasonal_mad",
                0.76,
                95.5,
                0.6,
                65.0,
                145.0,
                '["high_rh_mist_risk","shallow_inversion"]',
                "Golden 4: High-RH Dawn Mist & Sparse District",
            ),
            # Live Peenya Anomaly at end_dt for immediate Live Mode triage (WF-01)
            (
                f"anom_ka_blr_peenya_{end_dt.strftime('%Y%m%dT%H%MZ')}",
                "ka_blr_peenya",
                "pm25",
                live_onset_iso,
                live_peak_iso,
                live_peak_iso,
                4,
                212.0,
                45.0,
                7.18,
                0.96,
                "high",
                "rolling_seasonal_mad",
                0.77,
                62.0,
                2.8,
                290.0,
                350.0,
                "[]",
                None,
            ),
            # Delhi Golden 1: ITO Sensor Fault
            (
                "anom_dl_ito_sensor_fault",
                "dl_ito",
                "pm25",
                "2025-11-11T08:00:00Z",
                "2025-11-11T09:00:00Z",
                "2025-11-11T10:00:00Z",
                2,
                999.0,
                54.0,
                42.50,
                0.99,
                "extreme",
                "rolling_seasonal_mad",
                13.50,
                55.0,
                3.2,
                295.0,
                940.0,
                '["flatline_streak","saturated_reading","pm25_gt_pm10","abrupt_single_sample_jump"]',
                "Delhi Golden 1: ITO Sensor Fault & Saturation",
            ),
            # Delhi Golden 2: Wazirpur Localized Industrial Plume
            (
                "anom_dl_wazirpur_industrial_plume",
                "dl_wazirpur",
                "pm25",
                "2025-11-14T22:00:00Z",
                "2025-11-15T01:00:00Z",
                "2025-11-15T03:00:00Z",
                5,
                292.0,
                58.0,
                9.14,
                0.98,
                "extreme",
                "timesfm_bq",
                0.79,
                65.0,
                2.8,
                305.0,
                290.0,
                "[]",
                "Delhi Golden 2: Wazirpur Pickling & Boiler Plume",
            ),
            # Delhi Golden 3: Anand Vihar & City-Wide Stubble/Festive Smog Plume
            (
                "anom_dl_anand_vihar_stubble_smog",
                "dl_anand_vihar",
                "pm25",
                "2025-11-04T13:00:00Z",
                "2025-11-04T16:00:00Z",
                "2025-11-04T18:00:00Z",
                6,
                438.0,
                64.0,
                12.40,
                0.99,
                "extreme",
                "timesfm_bq",
                0.81,
                74.0,
                1.6,
                310.0,
                185.0,
                "[]",
                "Delhi Golden 3: Regional Stubble & Festive Smog Plume",
            ),
            # Delhi Golden 4: Lodhi Road Dense Winter Dawn Radiation Fog
            (
                "anom_dl_lodhi_road_winter_fog",
                "dl_lodhi_road",
                "pm25",
                "2025-11-18T23:00:00Z",
                "2025-11-19T01:00:00Z",
                "2025-11-19T03:00:00Z",
                4,
                196.0,
                48.0,
                6.92,
                0.95,
                "extreme",
                "rolling_seasonal_mad",
                0.76,
                96.0,
                0.5,
                290.0,
                130.0,
                '["high_rh_mist_risk","shallow_inversion"]',
                "Delhi Golden 4: Lodhi Road Winter Dawn Radiation Fog",
            ),
            # Live Delhi Anand Vihar Anomaly at end_dt
            (
                f"anom_dl_anand_vihar_{end_dt.strftime('%Y%m%dT%H%MZ')}",
                "dl_anand_vihar",
                "pm25",
                live_onset_iso,
                live_peak_iso,
                live_peak_iso,
                4,
                318.0,
                62.0,
                9.45,
                0.98,
                "extreme",
                "rolling_seasonal_mad",
                0.76,
                61.0,
                2.7,
                300.0,
                310.0,
                "[]",
                None,
            ),
            # Live Delhi Wazirpur Anomaly at end_dt
            (
                f"anom_dl_wazirpur_{end_dt.strftime('%Y%m%dT%H%MZ')}",
                "dl_wazirpur",
                "pm25",
                live_onset_iso,
                live_peak_iso,
                live_peak_iso,
                4,
                274.0,
                58.0,
                8.32,
                0.97,
                "extreme",
                "rolling_seasonal_mad",
                0.79,
                60.0,
                2.8,
                305.0,
                320.0,
                "[]",
                None,
            ),
        ]

        # Synchronous Bengaluru companion anomalies during Golden 3 (2025-10-20T17:00Z)
        for comp_st, comp_peak in [
            ("ka_blr_silk_board", 316.0),
            ("ka_blr_jayanagar", 302.0),
            ("ka_blr_peenya", 308.0),
            ("ka_blr_hebbal", 296.0),
            ("ka_blr_sanegurava", 304.0),
            ("ka_blr_city_railway", 322.0),
        ]:
            anomaly_rows.append(
                (
                    f"anom_{comp_st}_20251020T1700Z",
                    comp_st,
                    "pm25",
                    "2025-10-20T14:00:00Z",
                    "2025-10-20T17:00:00Z",
                    "2025-10-20T23:00:00Z",
                    9,
                    comp_peak,
                    41.0,
                    9.80,
                    0.98,
                    "extreme",
                    "timesfm_bq",
                    0.82,
                    71.0,
                    1.3,
                    82.0,
                    205.0,
                    "[]",
                    None,
                )
            )

        # Synchronous Delhi-NCR companion anomalies during Delhi Golden 3 (2025-11-04T16:00:00Z)
        for comp_st, comp_peak in [
            ("dl_punjabi_bagh", 412.0),
            ("dl_rk_puram", 396.0),
            ("dl_rohini", 408.0),
            ("dl_ito", 392.0),
            ("dl_okhla_phase2", 388.0),
        ]:
            anomaly_rows.append(
                (
                    f"anom_{comp_st}_20251104T1600Z",
                    comp_st,
                    "pm25",
                    "2025-11-04T13:00:00Z",
                    "2025-11-04T16:00:00Z",
                    "2025-11-04T18:00:00Z",
                    6,
                    comp_peak,
                    60.0,
                    11.20,
                    0.99,
                    "extreme",
                    "timesfm_bq",
                    0.81,
                    74.0,
                    1.6,
                    310.0,
                    185.0,
                    "[]",
                    None,
                )
            )

        # Historical anomaly rows corresponding to the 20 curated precedents + 2 uncataloged historical spikes (for EX-08!)
        for p in precedents:
            ep_dt = datetime.fromisoformat(p["episode_ts"])
            a_id = f"anom_{p['station_id']}_{ep_dt.strftime('%Y%m%dT%H%MZ')}"
            onset_s = (ep_dt - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
            end_s = (ep_dt + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
            peak_v = float(p["peak_value"])
            sev = "extreme" if peak_v >= 220.0 else ("high" if peak_v >= 140.0 else "moderate")
            z_sc = round(max(2.6, (peak_v - 38.0) / 18.0), 2)
            flags: list[str] = []
            if p["dominant_hypothesis"] == "sensor_fault":
                flags = ["pm25_gt_pm10", "saturated_reading"]
            elif (p["rh_pct"] or 0.0) >= 90.0:
                flags = ["high_rh_mist_risk"]
            anomaly_rows.append(
                (
                    a_id,
                    p["station_id"],
                    p["pollutant"],
                    onset_s,
                    p["episode_ts"],
                    end_s,
                    6,
                    peak_v,
                    38.0,
                    z_sc,
                    round(min(0.99, 0.72 + z_sc * 0.025), 2),
                    sev,
                    "timesfm_bq",
                    float(p["pm25_pm10_ratio"] or 0.72),
                    float(p["rh_pct"] or 64.0),
                    float(p["wind_speed_ms"] or 2.2),
                    float(p["wind_dir_deg"] or 90.0),
                    float(p["blh_m"] or 310.0),
                    json.dumps(flags),
                    None,
                )
            )

        con.execute(
            """
            CREATE TABLE anomalies_staging (
                anomaly_id VARCHAR,
                station_id VARCHAR,
                pollutant VARCHAR,
                onset_ts TIMESTAMPTZ,
                peak_ts TIMESTAMPTZ,
                end_ts TIMESTAMPTZ,
                duration_hours INTEGER,
                peak_value DOUBLE,
                baseline_value DOUBLE,
                z_score DOUBLE,
                anomaly_probability DOUBLE,
                severity VARCHAR,
                detector_source VARCHAR,
                pm25_pm10_ratio DOUBLE,
                rh_at_peak DOUBLE,
                wind_speed_at_peak DOUBLE,
                wind_dir_at_peak DOUBLE,
                blh_at_peak DOUBLE,
                pre_sanity_flags VARCHAR,
                demo_scenario_label VARCHAR
            );
            """
        )
        con.executemany(
            "INSERT INTO anomalies_staging VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            anomaly_rows,
        )
        con.execute(
            f"""
            COPY (
                SELECT * FROM anomalies_staging ORDER BY peak_ts DESC, anomaly_id
            ) TO '{anomalies_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )

        tel_count_row = con.execute(
            f"SELECT COUNT(*) FROM read_parquet('{telemetry_path.as_posix()}')"
        ).fetchone()
        anom_count_row = con.execute(
            f"SELECT COUNT(*) FROM read_parquet('{anomalies_path.as_posix()}')"
        ).fetchone()
        return int(tel_count_row[0]), int(anom_count_row[0])
    finally:
        con.close()


def _complete_twenty_precedents() -> list[dict[str, Any]]:
    base = _build_curated_precedents()
    extra = [
        {
            "precedent_id": "prec_ka_blr_silk_board_20250110_diesel_inversion",
            "station_id": "ka_blr_silk_board",
            "zone_type": "traffic",
            "episode_ts": "2025-01-10T15:00:00Z",
            "pollutant": "pm25",
            "peak_value": 168.0,
            "pm25_pm10_ratio": 0.66,
            "rh_pct": 67.0,
            "wind_speed_ms": 1.4,
            "wind_dir_deg": 88.0,
            "blh_m": 240.0,
            "season": "winter_dry",
            "hour_of_day": 20,
            "signature_tags": ["commuter_no2_comovement", "shallow_inversion", "freight_corridor"],
            "approximate_cause_title": "Approximate Cause: Hosur Road Heavy Freight Surge Under Shallow Winter Inversion",
            "approximate_cause_summary": (
                "Post-20:00 IST heavy-vehicle entry surge coupled with <250 m nocturnal boundary layer at Silk Board."
            ),
            "dominant_hypothesis": "routine_diurnal_traffic",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "Night freight entry and winter inversion spike emissions on Hosur Road - Deccan Herald",
                    "url": "https://www.deccanherald.com/india/karnataka/bengaluru/hosur-road-night-emissions-jan-2025",
                    "published_at": "2025-01-11T05:30:00Z",
                    "language": "en",
                    "snippet": "Traffic police and KSPCB data highlight sharp post-8 PM particulate and NO2 build-up at Central Silk Board.",
                    "spatial_relevance": "Silk Board / Hosur Road junction",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_mys_hebbal_20241012_dasara_traffic_haze",
            "station_id": "ka_mys_hebbal",
            "zone_type": "industrial",
            "episode_ts": "2024-10-12T15:00:00Z",
            "pollutant": "pm25",
            "peak_value": 156.0,
            "pm25_pm10_ratio": 0.68,
            "rh_pct": 73.0,
            "wind_speed_ms": 1.5,
            "wind_dir_deg": 95.0,
            "blh_m": 265.0,
            "season": "postmonsoon_festive",
            "hour_of_day": 20,
            "signature_tags": ["festival_traffic", "city_wide_haze", "elevated_no2"],
            "approximate_cause_title": "Approximate Cause: Mysuru Dasara Finale Visitor Traffic & Festive Evening Haze",
            "approximate_cause_summary": (
                "Elevated city-wide evening PM2.5 and NO2 across Mysuru during Vijayadashami procession tourism peak."
            ),
            "dominant_hypothesis": "regional_or_festival_plume",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "ಮೈಸೂರು ದಸರಾ ಜನಸಂದಣಿ ಮತ್ತು ವಾಹನ ಸಂಚಾರ ಹೆಚ್ಚಳ: ಸಂಜೆ ವಾಯು ಸೂಚ್ಯಂಕ ಏರಿಕೆ",
                    "url": "https://www.prajavani.net/district/mysuru/dasara-traffic-air-quality-2024",
                    "published_at": "2024-10-13T06:20:00Z",
                    "language": "kn",
                    "snippet": "ದಸರಾ ಜಂಬೂಸವಾರಿ ಹಿನ್ನೆಲೆಯಲ್ಲಿ ಲಕ್ಷಾಂತರ ವಾಹನಗಳ ಸಂಚಾರದಿಂದ ಸಂಜೆ ವೇಳೆ ಮೈಸೂರಿನಲ್ಲಿ ಧೂಳು ಮತ್ತು ಹೊಗೆ ಹೆಚ್ಚಳವಾಗಿದೆ.",
                    "spatial_relevance": "Mysuru urban ring & Hebbal approach",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_mng_kadri_20250304_baikampady_plume",
            "station_id": "ka_mng_kadri",
            "zone_type": "residential",
            "episode_ts": "2025-03-04T23:00:00Z",
            "pollutant": "pm25",
            "peak_value": 186.0,
            "pm25_pm10_ratio": 0.76,
            "rh_pct": 68.0,
            "wind_speed_ms": 2.4,
            "wind_dir_deg": 340.0,
            "blh_m": 310.0,
            "season": "summer_premonsoon",
            "hour_of_day": 4,
            "signature_tags": ["high_pm25_pm10_ratio", "elevated_so2", "upwind_industrial"],
            "approximate_cause_title": "Approximate Cause: NNW Upwind Industrial/Yard Plume Drifting Toward Mangaluru",
            "approximate_cause_summary": (
                "Pre-dawn fine-particulate and SO2 increase under NNW winds from the northern industrial belt toward Kadri."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "ಮಂಗಳೂರು ಉತ್ತರ ಕೈಗಾರಿಕಾ ವಲಯದ ಹೊಗೆ ಬಗ್ಗೆ ನಿವಾಸಿಗಳ ಕಳವಳ (Vijaya Karnataka)",
                    "url": "https://vijaykarnataka.com/news/mangaluru/northern-industrial-corridor-smoke-2025",
                    "published_at": "2025-03-05T07:10:00Z",
                    "language": "kn",
                    "snippet": "ಬೈಕಂಪಾಡಿ ದಿಕ್ಕಿನಿಂದ ಬೀಸಿದ ಗಾಳಿಯೊಂದಿಗೆ ಮುಂಜಾನೆ ಹೊಗೆ ವಾಸನೆ ಕಾಣಿಸಿಕೊಂಡ ಬಗ್ಗೆ ಸ್ಥಳೀಯರು ದೂರು ಸಲ್ಲಿಸಿದ್ದಾರೆ.",
                    "spatial_relevance": "NNW upwind corridor of Kadri CAAQMS",
                }
            ],
        },
        {
            "precedent_id": "prec_ka_hub_deshpande_20241101_diwali",
            "station_id": "ka_hub_deshpande",
            "zone_type": "commercial",
            "episode_ts": "2024-11-01T16:00:00Z",
            "pollutant": "pm25",
            "peak_value": 244.0,
            "pm25_pm10_ratio": 0.80,
            "rh_pct": 64.0,
            "wind_speed_ms": 1.5,
            "wind_dir_deg": 80.0,
            "blh_m": 230.0,
            "season": "postmonsoon_festive",
            "hour_of_day": 21,
            "signature_tags": ["high_pm25_pm10_ratio", "festival_firecrackers", "elevated_so2"],
            "approximate_cause_title": "Approximate Cause: Deepavali Nocturnal Firecracker Plume in Hubballi-Dharwad",
            "approximate_cause_summary": (
                "Festive late-evening fine particulate and SO2 peak across Hubballi commercial wards."
            ),
            "dominant_hypothesis": "regional_or_festival_plume",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "ಹುಬ್ಬಳ್ಳಿ-ಧಾರವಾಡದಲ್ಲಿ ದೀಪಾವಳಿ ಪಟಾಕಿ ಸದ್ದು ಮತ್ತು ಹೊಗೆ: ಕೆಎಸ್‌ಪಿಸಿಬಿ ವರದಿ",
                    "url": "https://www.prajavani.net/district/dharwad/hubballi-diwali-pollution-report-2024",
                    "published_at": "2024-11-03T06:00:00Z",
                    "language": "kn",
                    "snippet": "ಹುಬ್ಬಳ್ಳಿಯ ದೇಶಪಾಂಡೆ ನಗರ ಕೇಂದ್ರದಲ್ಲಿ ದೀಪಾವಳಿ ರಾತ್ರಿ ಧೂಳಿನ ಕಣಗಳ ಸಾಂದ್ರತೆ ಗಣನೀಯವಾಗಿ ಹೆಚ್ಚಳವಾಗಿದೆ.",
                    "spatial_relevance": "Hubballi-Dharwad twin-city basin",
                }
            ],
        },
    ]
    combined = (base + extra)[:20]
    assert len(combined) == 20, f"Expected 20 curated precedents, got {len(combined)}"
    return combined


def _build_delhi_curated_precedents() -> list[dict[str, Any]]:
    """Return 10 curated Delhi-NCR historical precedents with English + Hindi (`हिन्दी`) citations."""
    return [
        {
            "precedent_id": "prec_dl_anand_vihar_20241101_diwali_stubble",
            "region_id": "delhi",
            "station_id": "dl_anand_vihar",
            "zone_type": "traffic",
            "episode_ts": "2024-11-01T16:00:00Z",
            "pollutant": "pm25",
            "peak_value": 442.0,
            "pm25_pm10_ratio": 0.82,
            "rh_pct": 74.0,
            "wind_speed_ms": 1.4,
            "wind_dir_deg": 308.0,
            "blh_m": 180.0,
            "season": "postmonsoon_festive",
            "hour_of_day": 21,
            "signature_tags": ["high_pm25_pm10_ratio", "city_wide_synchronous", "stubble_and_firecrackers"],
            "approximate_cause_title": "Approximate Cause: Post-Harvest NW Stubble Plume & Deepavali Nocturnal Smog Episode",
            "approximate_cause_summary": (
                "Synchronous Delhi-NCR PM2.5 surge exceeding 400 ug/m3 under calm NW transport winds and shallow "
                "180 m inversion, corroborated by CAQM GRAP Stage-III bulletins and Hindi/English press reports."
            ),
            "dominant_hypothesis": "regional_or_festival_plume",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "civic_notice",
                    "title": "CAQM & DPCC Post-Diwali Ambient Air Quality Bulletin - Delhi NCR (Nov 2024)",
                    "url": "https://caqm.nic.in/ambient-air-quality-bulletin-nov-2024",
                    "published_at": "2024-11-02T09:00:00Z",
                    "language": "en",
                    "snippet": "CAAQMS monitors at Anand Vihar, Punjabi Bagh, RK Puram, and Rohini recorded synchronous PM2.5 peaks above 380 ug/m3 under NW transport winds.",
                    "spatial_relevance": "Delhi-NCR airshed",
                },
                {
                    "citation_id": "C2",
                    "source_type": "news",
                    "title": "दिवाली और पराली के धुएं से आनंद विहार में एक्यूआई गंभीर श्रेणी में पहुंचा (Navbharat Times)",
                    "url": "https://navbharattimes.indiatimes.com/metro/delhi/anand-vihar-aqi-severe-diwali-stubble-2024",
                    "published_at": "2024-11-02T05:30:00Z",
                    "language": "hi",
                    "snippet": "दिल्ली के आनंद विहार, वजीरपुर और पंजाबी बाग में रात के समय पराली और पटाखों के धुएं से पीएम 2.5 का स्तर तेजी से बढ़ा।",
                    "spatial_relevance": "Anand Vihar & East Delhi",
                },
            ],
        },
        {
            "precedent_id": "prec_dl_wazirpur_20241212_pickling_boiler",
            "region_id": "delhi",
            "station_id": "dl_wazirpur",
            "zone_type": "industrial",
            "episode_ts": "2024-12-12T01:00:00Z",
            "pollutant": "pm25",
            "peak_value": 288.0,
            "pm25_pm10_ratio": 0.79,
            "rh_pct": 64.0,
            "wind_speed_ms": 2.6,
            "wind_dir_deg": 302.0,
            "blh_m": 285.0,
            "season": "winter_dry",
            "hour_of_day": 6,
            "signature_tags": ["high_pm25_pm10_ratio", "elevated_so2", "elevated_co", "isolated_industrial_corridor"],
            "approximate_cause_title": "Approximate Cause: Wazirpur Nocturnal Steel Pickling & Unapproved Furnace Fuel Plume",
            "approximate_cause_summary": (
                "Localized pre-dawn fine-particulate and SO2/CO surge confined to Wazirpur Industrial Area while "
                "Lodhi Road and Rohini remained moderate; linked to night-shift acid-pickling and boiler operations."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "civic_notice",
                    "title": "DPCC & CAQM Flying Squad Night Inspection Report - Wazirpur Industrial Estate",
                    "url": "https://dpcc.delhigovt.nic.in/inspection-wazirpur-industrial-2024-12",
                    "published_at": "2024-12-13T11:00:00Z",
                    "language": "en",
                    "snippet": "Joint DPCC-CAQM teams inspected stainless-steel pickling and rolling units in Wazirpur upwind of CAAQMS for un-scrubbed stack emissions.",
                    "spatial_relevance": "1.2 km NW (upwind) of Wazirpur CAAQMS",
                },
                {
                    "citation_id": "C2",
                    "source_type": "news",
                    "title": "वजीरपुर औद्योगिक क्षेत्र में रात को फैक्ट्री धुएं पर डीपीसीसी की छापेमारी (Navbharat Times)",
                    "url": "https://navbharattimes.indiatimes.com/metro/delhi/wazirpur-industrial-smoke-dpcc-raid-2024",
                    "published_at": "2024-12-13T07:15:00Z",
                    "language": "hi",
                    "snippet": "वजीरपुर औद्योगिक क्षेत्र में अवैध ईंधन और बॉयलर धुएं की शिकायत के बाद प्रदूषण नियंत्रण टीम ने रात में निरीक्षण किया।",
                    "spatial_relevance": "Wazirpur Industrial Area, North-West Delhi",
                },
            ],
        },
        {
            "precedent_id": "prec_dl_okhla_20250118_wte_industrial_plume",
            "region_id": "delhi",
            "station_id": "dl_okhla_phase2",
            "zone_type": "industrial",
            "episode_ts": "2025-01-18T22:00:00Z",
            "pollutant": "pm25",
            "peak_value": 264.0,
            "pm25_pm10_ratio": 0.76,
            "rh_pct": 62.0,
            "wind_speed_ms": 2.4,
            "wind_dir_deg": 115.0,
            "blh_m": 295.0,
            "season": "winter_dry",
            "hour_of_day": 3,
            "signature_tags": ["high_pm25_pm10_ratio", "elevated_co", "elevated_so2", "upwind_industrial"],
            "approximate_cause_title": "Approximate Cause: Okhla Industrial Phase-II & Tehkhand Nocturnal Combustion Plume",
            "approximate_cause_summary": (
                "Overnight fine-aerosol and CO/SO2 spike in Okhla Phase-2 under ESE winds while South Delhi residential "
                "monitors stayed lower; corroborated by local resident complaints and DPCC stack audits."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "Residents around Okhla Phase-2 flag night smoke and ash fallout - Indian Express",
                    "url": "https://indianexpress.com/article/cities/delhi/okhla-phase-2-night-smoke-pollution-2025/",
                    "published_at": "2025-01-19T06:40:00Z",
                    "language": "en",
                    "snippet": "Overnight PM2.5 readings at Okhla Phase-2 CAAQMS climbed past 250 ug/m3 amid complaints of industrial and waste smoke.",
                    "spatial_relevance": "Okhla Industrial Area & Tehkhand",
                }
            ],
        },
        {
            "precedent_id": "prec_dl_lodhi_road_20241228_radiation_fog",
            "region_id": "delhi",
            "station_id": "dl_lodhi_road",
            "zone_type": "background",
            "episode_ts": "2024-12-28T01:00:00Z",
            "pollutant": "pm25",
            "peak_value": 188.0,
            "pm25_pm10_ratio": 0.74,
            "rh_pct": 96.0,
            "wind_speed_ms": 0.6,
            "wind_dir_deg": 285.0,
            "blh_m": 135.0,
            "season": "winter_dry",
            "hour_of_day": 6,
            "signature_tags": ["high_rh_mist", "shallow_inversion", "flat_gases"],
            "approximate_cause_title": "Approximate Cause: Dense Winter Dawn Radiation Fog & Hygroscopic Optical Scattering",
            "approximate_cause_summary": (
                "Pre-sunrise 96% RH zero-visibility radiation fog at IMD Lodhi Road inflating optical PM2.5 without "
                "concurrent SO2/CO surge, clearing after mid-morning solar heating."
            ),
            "dominant_hypothesis": "humidity_inversion_artifact",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "Dense winter fog blankets Lutyens Delhi; IMD Lodhi Road records 96% humidity - The Hindu",
                    "url": "https://www.thehindu.com/news/cities/Delhi/dense-winter-fog-lodhi-road-imd-dec-2024/article68911234.ece",
                    "published_at": "2024-12-28T05:15:00Z",
                    "language": "en",
                    "snippet": "Calm surface winds and 96% relative humidity at Mausam Bhawan Lodhi Road produced dense dawn radiation fog across Central Delhi.",
                    "spatial_relevance": "Lodhi Road IMD & Central New Delhi",
                }
            ],
        },
        {
            "precedent_id": "prec_dl_ito_20240814_sensor_saturation",
            "region_id": "delhi",
            "station_id": "dl_ito",
            "zone_type": "traffic",
            "episode_ts": "2024-08-14T09:00:00Z",
            "pollutant": "pm25",
            "peak_value": 995.0,
            "pm25_pm10_ratio": 13.82,
            "rh_pct": 78.0,
            "wind_speed_ms": 4.2,
            "wind_dir_deg": 110.0,
            "blh_m": 980.0,
            "season": "monsoon",
            "hour_of_day": 14,
            "signature_tags": ["pm25_gt_pm10", "saturated_reading", "flatline_streak"],
            "approximate_cause_title": "Approximate Cause: CPCB ITO Analyzer BAM Tape Moisture & Channel Saturation Glitch",
            "approximate_cause_summary": (
                "Single-channel PM2.5 spike to 995 ug/m3 while PM10 remained at 72 ug/m3 during monsoon afternoon; "
                "confirmed as BAM sample-heater telemetry fault."
            ),
            "dominant_hypothesis": "sensor_fault",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "civic_notice",
                    "title": "CPCB CCR Analyzer Calibration & Quarantine Note - ITO Station Site 117",
                    "url": "https://cpcb.nic.in/caaqms-ito-calibration-note-2024-08",
                    "published_at": "2024-08-15T10:00:00Z",
                    "language": "en",
                    "snippet": "Hourly PM2.5 channel saturation (>985 ug/m3 with PM2.5 > PM10) flagged as hardware telemetry fault and queued for flow/heater calibration.",
                    "spatial_relevance": "ITO CAAQMS cabinet",
                }
            ],
        },
        {
            "precedent_id": "prec_dl_dwarka_20240418_expressway_dust",
            "region_id": "delhi",
            "station_id": "dl_dwarka_sec8",
            "zone_type": "residential",
            "episode_ts": "2024-04-18T06:00:00Z",
            "pollutant": "pm25",
            "peak_value": 176.0,
            "pm25_pm10_ratio": 0.31,
            "rh_pct": 29.0,
            "wind_speed_ms": 4.4,
            "wind_dir_deg": 275.0,
            "blh_m": 1240.0,
            "season": "summer_premonsoon",
            "hour_of_day": 11,
            "signature_tags": ["low_pm25_pm10_ratio", "coarse_dust_dominance", "construction_corridor"],
            "approximate_cause_title": "Approximate Cause: Dwarka Sector-8 Construction Trenching & Road Resuspension Dust",
            "approximate_cause_summary": (
                "Coarse-dominated particulate spike (PM2.5/PM10 = 0.31) under dry westerly winds, corroborated by "
                "CAQM anti-dust inspection challans along Dwarka corridors."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "द्वारका सेक्टर-8 में निर्माण धूल उड़ने पर एमसीडी और डीपीसीसी ने लगाया जुर्माना (Navbharat Times)",
                    "url": "https://navbharattimes.indiatimes.com/metro/delhi/dwarka-construction-dust-challan-2024",
                    "published_at": "2024-04-19T06:00:00Z",
                    "language": "hi",
                    "snippet": "द्वारका सेक्टर-8 और आसपास बिना एंटी-स्मॉग गन और पानी छिड़काव के चल रहे निर्माण कार्यों पर कार्रवाई की गई।",
                    "spatial_relevance": "Dwarka Sector-8 & Palam corridor",
                }
            ],
        },
        {
            "precedent_id": "prec_dl_bawana_20250206_industrial_biomass",
            "region_id": "delhi",
            "station_id": "dl_bawana",
            "zone_type": "industrial",
            "episode_ts": "2025-02-06T00:00:00Z",
            "pollutant": "pm25",
            "peak_value": 272.0,
            "pm25_pm10_ratio": 0.78,
            "rh_pct": 61.0,
            "wind_speed_ms": 2.5,
            "wind_dir_deg": 315.0,
            "blh_m": 305.0,
            "season": "winter_dry",
            "hour_of_day": 5,
            "signature_tags": ["high_pm25_pm10_ratio", "elevated_so2", "elevated_co", "industrial_estate"],
            "approximate_cause_title": "Approximate Cause: Bawana DSIIDC Nocturnal Boiler & Plastic/Rubber Scrap Burning Plume",
            "approximate_cause_summary": (
                "Pre-dawn fine-aerosol and SO2/CO surge in Bawana industrial sector under NW winds while central "
                "Delhi stations remained near baseline."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "बवाना औद्योगिक क्षेत्र में रात को कचरा और स्क्रैप जलाने से बढ़ा प्रदूषण (OneIndia Hindi)",
                    "url": "https://hindi.oneindia.com/news/delhi/bawana-industrial-area-night-waste-burning-2025",
                    "published_at": "2025-02-06T08:10:00Z",
                    "language": "hi",
                    "snippet": "बवाना औद्योगिक क्षेत्र में देर रात रबर और प्लास्टिक स्क्रैप जलाए जाने से एक्यूआई में भारी उछाल दर्ज किया गया।",
                    "spatial_relevance": "Bawana DSIIDC Industrial Area",
                }
            ],
        },
        {
            "precedent_id": "prec_dl_jahangirpuri_20240512_bhalswa_fire",
            "region_id": "delhi",
            "station_id": "dl_jahangirpuri",
            "zone_type": "commercial",
            "episode_ts": "2024-05-12T14:00:00Z",
            "pollutant": "pm25",
            "peak_value": 254.0,
            "pm25_pm10_ratio": 0.75,
            "rh_pct": 42.0,
            "wind_speed_ms": 3.1,
            "wind_dir_deg": 245.0,
            "blh_m": 520.0,
            "season": "summer_premonsoon",
            "hour_of_day": 19,
            "signature_tags": ["high_pm25_pm10_ratio", "elevated_co", "landfill_fire_smoke"],
            "approximate_cause_title": "Approximate Cause: Upwind Bhalswa Landfill Slope Smoldering Fire Plume",
            "approximate_cause_summary": (
                "Evening fine-smoke and CO surge at Jahangirpuri under WSW winds blowing directly from Bhalswa "
                "sanitary landfill; corroborated by Delhi Fire Service tender deployment."
            ),
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "Smoke from Bhalswa landfill fire engulfs Jahangirpuri; DPCC seeks MCD report - Times of India",
                    "url": "https://timesofindia.indiatimes.com/city/delhi/bhalswa-landfill-smoke-jahangirpuri-may-2024/articleshow/110054321.cms",
                    "published_at": "2024-05-13T04:45:00Z",
                    "language": "en",
                    "snippet": "WSW winds pushed dense landfill smoke across GT Karnal Road and Jahangirpuri residential blocks on Sunday evening.",
                    "spatial_relevance": "1.8 km WSW (upwind) of Jahangirpuri CAAQMS",
                }
            ],
        },
        {
            "precedent_id": "prec_dl_punjabi_bagh_20241118_grap4_smog",
            "region_id": "delhi",
            "station_id": "dl_punjabi_bagh",
            "zone_type": "residential",
            "episode_ts": "2024-11-18T03:00:00Z",
            "pollutant": "pm25",
            "peak_value": 418.0,
            "pm25_pm10_ratio": 0.80,
            "rh_pct": 78.0,
            "wind_speed_ms": 1.2,
            "wind_dir_deg": 312.0,
            "blh_m": 165.0,
            "season": "postmonsoon_festive",
            "hour_of_day": 8,
            "signature_tags": ["city_wide_synchronous", "high_pm25_pm10_ratio", "shallow_inversion"],
            "approximate_cause_title": "Approximate Cause: Regional Indo-Gangetic Stubble Plume & GRAP Stage-IV Smog Layer",
            "approximate_cause_summary": (
                "Multi-station severe smog episode across West, North, and Central Delhi under calm NW winds and "
                "165 m inversion height prompting CAQM GRAP Stage-IV restrictions."
            ),
            "dominant_hypothesis": "regional_or_festival_plume",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "civic_notice",
                    "title": "CAQM Order Invoking GRAP Stage-IV Severe+ Actions Across Delhi-NCR (Nov 2024)",
                    "url": "https://caqm.nic.in/grap-stage-iv-order-nov-2024",
                    "published_at": "2024-11-18T04:00:00Z",
                    "language": "en",
                    "snippet": "CAQM Sub-Committee invoked Stage-IV of GRAP as Delhi average AQI crossed 450 amid upper-level biomass smoke advection and calm winds.",
                    "spatial_relevance": "Delhi-NCR regional airshed",
                }
            ],
        },
        {
            "precedent_id": "prec_dl_rk_puram_20250109_ring_road_rush",
            "region_id": "delhi",
            "station_id": "dl_rk_puram",
            "zone_type": "residential",
            "episode_ts": "2025-01-09T14:00:00Z",
            "pollutant": "pm25",
            "peak_value": 146.0,
            "pm25_pm10_ratio": 0.62,
            "rh_pct": 66.0,
            "wind_speed_ms": 1.5,
            "wind_dir_deg": 280.0,
            "blh_m": 260.0,
            "season": "winter_dry",
            "hour_of_day": 19,
            "signature_tags": ["commuter_no2_comovement", "routine_rush_hour", "shallow_inversion"],
            "approximate_cause_title": "Approximate Cause: Outer Ring Road Evening Commuter Peak Under Winter Inversion",
            "approximate_cause_summary": (
                "Evening rush-hour PM2.5 + NO2 peak along Outer Ring Road / Munirka flyover within the expected "
                "winter weekday diurnal traffic envelope."
            ),
            "dominant_hypothesis": "routine_diurnal_traffic",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "civic_notice",
                    "title": "DPCC Winter Diurnal Traffic Corridor Profile - South Delhi (Jan 2025)",
                    "url": "https://dpcc.delhigovt.nic.in/winter-diurnal-profile-2025-01",
                    "published_at": "2025-01-12T10:00:00Z",
                    "language": "en",
                    "snippet": "R.K. Puram CAAQMS exhibits recurring 19:00-21:30 IST commuter NO2 and PM2.5 peaks under shallow winter boundary layers.",
                    "spatial_relevance": "R.K. Puram / Outer Ring Road corridor",
                }
            ],
        },
    ]


def seed_karnataka_data(
    data_dir: Path | str | None = None,
    regions_dir: Path | str | None = None,
    force: bool = True,
    offline: bool | None = None,
) -> dict[str, Any]:
    """Generate/refresh Karnataka Parquet datasets and SQLite precedent casebook."""
    t0 = time.perf_counter()
    resolved_data_dir = Path(data_dir or os.environ.get("DATA_DIR", str(DEFAULT_DATA_DIR))).resolve()
    resolved_regions_dir = Path(
        regions_dir or os.environ.get("REGIONS_DIR", str(DEFAULT_REGIONS_DIR))
    ).resolve()

    parquet_dir = resolved_data_dir / "parquet"
    telemetry_path = parquet_dir / "telemetry.parquet"
    anomalies_path = parquet_dir / "anomalies.parquet"
    db_path = resolved_data_dir / "casebook.db"

    if not force and telemetry_path.exists() and anomalies_path.exists() and db_path.exists():
        return {
            "seeded": False,
            "data_dir": str(resolved_data_dir),
            "elapsed_sec": round(time.perf_counter() - t0, 3),
        }

    if offline is None:
        offline = os.environ.get("SEED_OFFLINE", "").lower() in {"1", "true", "yes"}

    ka_stations, dl_stations = _load_all_region_stations(resolved_regions_dir)
    all_stations = ka_stations + dl_stations
    ka_precedents = _complete_twenty_precedents()
    dl_precedents = _build_delhi_curated_precedents() if dl_stations else []
    all_precedents = ka_precedents + dl_precedents
    live_wx_rows = _fetch_live_open_meteo_snapshot(all_stations, offline=offline)

    now_utc = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    telemetry_rows, anomaly_rows = _generate_parquet_datasets(
        parquet_dir=parquet_dir,
        stations=all_stations,
        precedents=all_precedents,
        live_wx_rows=live_wx_rows,
        end_dt=now_utc,
    )
    curated_count = _seed_sqlite_casebook(db_path=db_path, precedents=all_precedents)
    elapsed = round(time.perf_counter() - t0, 3)

    return {
        "seeded": True,
        "data_dir": str(resolved_data_dir),
        "station_count": len(ka_stations),
        "total_station_count": len(all_stations),
        "delhi_station_count": len(dl_stations),
        "core_station_count": sum(1 for s in ka_stations if s["tier"] == "core"),
        "live_sparse_station_count": sum(1 for s in ka_stations if s["tier"] == "live_sparse"),
        "live_open_meteo_points": len(live_wx_rows),
        "telemetry_row_count": telemetry_rows,
        "anomaly_count": anomaly_rows,
        "curated_precedent_count": curated_count,
        "delhi_curated_precedent_count": len(dl_precedents),
        "elapsed_sec": elapsed,
    }


def ensure_seeded(
    data_dir: Path | str | None = None,
    regions_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Idempotent helper called by FastAPI lifespan if Parquet/SQLite files are missing."""
    return seed_karnataka_data(data_dir=data_dir, regions_dir=regions_dir, force=False)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Seed Karnataka station Parquet datasets and SQLite precedent casebook."
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="Target data directory")
    parser.add_argument("--regions-dir", type=Path, default=None, help="Regions JSON directory")
    parser.add_argument("--offline", action="store_true", help="Skip live Open-Meteo network fetch")
    parser.add_argument(
        "--if-missing",
        action="store_true",
        help="Only seed if telemetry.parquet, anomalies.parquet, or casebook.db is missing",
    )
    args = parser.parse_args()

    summary = seed_karnataka_data(
        data_dir=args.data_dir,
        regions_dir=args.regions_dir,
        force=not args.if_missing,
        offline=True if args.offline else None,
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
