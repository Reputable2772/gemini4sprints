"""Contract tests for all 10 FastAPI REST + SSE endpoints, strict_replay clamping, pinning, and export.

Verifies `AC-03`, `AC-04`, `AC-05`, `AC-07`, `FR-RPT-05`, and Section 8.2 / 9 contracts.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.config import Settings
from app.db import DuckDBRepo, RegionRegistry, SQLiteRepo
from app.main import create_app
from app.schemas import (
    AuthorityDefinition,
    AuthorityRecommendation,
    CitationItem,
    CreateInvestigationRequest,
    DirectionPivotPayload,
    DossierReadyPayload,
    HypothesisEvaluation,
    HypothesisScoresPayload,
    InvestigationDossier,
    MapCenter,
    RegionConfig,
    ResearchStepPayload,
    RunStartedPayload,
    SSEEventEnvelope,
    StationMetadata,
    ThinkingDeltaPayload,
    format_utc_ts,
    now_utc_iso,
)


def _seed_test_environment(tmp_path: Path) -> tuple[Settings, RegionRegistry, DuckDBRepo, SQLiteRepo]:
    data_dir = tmp_path / "data"
    parquet_dir = data_dir / "parquet"
    parquet_dir.mkdir(parents=True, exist_ok=True)
    tel_path = parquet_dir / "telemetry.parquet"
    anom_path = parquet_dir / "anomalies.parquet"
    db_path = data_dir / "casebook.db"

    cfg = Settings(
        GEMINI_API_KEY="test_dummy_key_not_logged",
        GOOGLE_MAPS_API_KEY="",
        VITE_GOOGLE_MAPS_API_KEY="",
        DATA_DIR=data_dir,
        REGIONS_DIR=tmp_path / "regions",
    )

    region = RegionConfig(
        region_id="karnataka",
        display_name="Karnataka Air-Quality Monitoring Network (KSPCB / CPCB)",
        default_center=MapCenter(lat=14.5204, lon=75.7224, zoom=7),
        languages=["en", "kn"],
        language_names={"en": "English", "kn": "Kannada"},
        authorities={
            "kspcb_industrial_inspectorate": AuthorityDefinition(
                authority_id="kspcb_industrial_inspectorate",
                title="KSPCB Regional Office & Industrial Environmental Inspectorate",
                jurisdiction="Industrial estate boilers and stack compliance",
            ),
            "instrumentation_maintenance": AuthorityDefinition(
                authority_id="instrumentation_maintenance",
                title="Station Instrumentation & Monitoring Network Maintenance Team",
                jurisdiction="Sensor calibration and maintenance",
            ),
        },
        stations=[
            StationMetadata(
                station_id="ka_blr_peenya",
                name="Peenya",
                city="Bengaluru",
                district="Bengaluru Urban",
                lat=13.0270,
                lon=77.4940,
                zone_type="industrial",
                tier="core",
                authority="KSPCB Regional Office - Peenya",
            ),
            StationMetadata(
                station_id="ka_klb_lbs_nagar",
                name="Lal Bahadur Shastri Nagar",
                city="Kalaburagi",
                district="Kalaburagi",
                lat=17.3297,
                lon=76.8343,
                zone_type="residential",
                tier="live_sparse",
                authority="KSPCB Regional Office - Kalaburagi",
            ),
        ],
    )
    registry = RegionRegistry.from_region_config(region)

    # Telemetry spans T-2h .. T+12h around T = 2025-11-14T02:00:00Z
    anchor = datetime(2025, 11, 14, 2, 0, tzinfo=UTC)
    ts_list = [
        anchor - timedelta(hours=2),
        anchor - timedelta(hours=1),
        anchor,
        anchor + timedelta(hours=6),  # > T future point (PM2.5=340.0)
        anchor + timedelta(hours=12),  # > T future point (PM2.5=380.0)
    ]
    pm25_vals = [52.0, 185.0, 248.4, 340.0, 380.0]

    t_table = pa.table(
        {
            "station_id": ["ka_blr_peenya"] * 5,
            "ts": ts_list,
            "pm25": pm25_vals,
            "pm10": [80.0, 240.0, 318.0, 410.0, 450.0],
            "no2": [30.0, 52.0, 58.2, 62.0, 64.0],
            "so2": [9.0, 26.0, 31.4, 35.0, 38.0],
            "co": [0.8, 1.9, 2.15, 2.4, 2.6],
            "o3": [18.0, 19.0, 19.0, 24.0, 26.0],
            "temp_c": [21.0, 20.6, 20.4, 25.0, 27.0],
            "rh_pct": [62.0, 63.0, 64.0, 52.0, 48.0],
            "wind_speed_ms": [2.7, 2.8, 2.9, 3.2, 3.4],
            "wind_dir_deg": [290.0, 291.0, 292.0, 295.0, 296.0],
            "precip_mm": [0.0] * 5,
            "blh_m": [360.0, 350.0, 340.0, 720.0, 850.0],
            "sensor_status": ["ok"] * 5,
            "data_source": ["seeded_golden"] * 5,
            "baseline_pm25_median": [46.0] * 5,
            "baseline_pm25_iqr": [18.5] * 5,
        }
    )
    pq.write_table(t_table, tel_path)

    # Anomalies: one ongoing across T (peak at T+12h in full dataset!) and one starting strictly > T
    a_table = pa.table(
        {
            "anomaly_id": [
                "anom_ka_blr_peenya_20251114T0200Z",
                "anom_ka_blr_peenya_future_after_T",
            ],
            "station_id": ["ka_blr_peenya", "ka_blr_peenya"],
            "pollutant": ["pm25", "pm25"],
            "onset_ts": [anchor - timedelta(hours=1), anchor + timedelta(hours=5)],
            "peak_ts": [anchor + timedelta(hours=12), anchor + timedelta(hours=12)],
            "end_ts": [anchor + timedelta(hours=12), anchor + timedelta(hours=14)],
            "duration_hours": [14, 10],
            "peak_value": [380.0, 380.0],
            "baseline_value": [46.0, 46.0],
            "z_score": [8.42, 9.10],
            "anomaly_probability": [0.98, 0.99],
            "severity": ["extreme", "extreme"],
            "detector_source": ["timesfm_bq", "rolling_seasonal_mad"],
            "pm25_pm10_ratio": [0.84, 0.84],
            "rh_at_peak": [48.0, 48.0],
            "wind_speed_at_peak": [3.4, 3.4],
            "wind_dir_at_peak": [296.0, 296.0],
            "blh_at_peak": [850.0, 850.0],
            "pre_sanity_flags": ["[]", "[]"],
        }
    )
    pq.write_table(a_table, anom_path)

    duck = DuckDBRepo(telemetry_parquet_path=tel_path, anomalies_parquet_path=anom_path)
    sql = SQLiteRepo(db_path=db_path)

    # Seed 1 past curated precedent (<= T) and 1 future precedent (> T at T+12h)
    sql.upsert_precedent(
        {
            "precedent_id": "prec_past_curated_2024",
            "region_id": "karnataka",
            "station_id": "ka_blr_peenya",
            "zone_type": "industrial",
            "episode_ts": "2024-11-14T02:00:00Z",
            "pollutant": "pm25",
            "peak_value": 235.0,
            "pm25_pm10_ratio": 0.77,
            "rh_pct": 65.0,
            "wind_speed_ms": 2.6,
            "wind_dir_deg": 288.0,
            "blh_m": 320.0,
            "season": "postmonsoon_festive",
            "hour_of_day": 2,
            "signature_tags": ["high_pm25_pm10_ratio", "elevated_so2"],
            "approximate_cause_title": "Approximate Cause: Peenya Nocturnal Industrial Boiler Episode",
            "approximate_cause_summary": "Corroborated via KSPCB inspection notice.",
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "CP1",
                    "source_type": "telemetry",
                    "title": "Peenya CAAQMS Snapshot (At Episode T)",
                    "url": "#telemetry-peenya-20241114T0200Z",
                    "published_at": "2024-11-14T02:00:00Z",
                    "language": "en",
                    "snippet": "PM2.5=235.0 ug/m3 at 02:00Z.",
                },
                {
                    "citation_id": "CP2",
                    "source_type": "civic_notice",
                    "title": "Post-Episode KSPCB Inspection Follow-Up (Next Day)",
                    "url": "https://example.org/kspcb-followup-20241115",
                    "published_at": "2024-11-15T08:00:00Z",
                    "language": "en",
                    "snippet": "Next-day inspection report published after 2024-11-14T02:00:00Z.",
                },
            ],
            "provenance_tier": "curated",
            "updated_at": "2025-01-01T00:00:00Z",
        }
    )
    sql.upsert_precedent(
        {
            "precedent_id": "prec_future_after_T",
            "region_id": "karnataka",
            "station_id": "ka_blr_peenya",
            "zone_type": "industrial",
            "episode_ts": format_utc_ts(anchor + timedelta(hours=12)),
            "pollutant": "pm25",
            "peak_value": 380.0,
            "season": "postmonsoon_festive",
            "hour_of_day": 14,
            "signature_tags": [],
            "approximate_cause_title": "Approximate Cause: Future Episode After T",
            "approximate_cause_summary": "Must never appear in strict_replay at T.",
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [],
            "provenance_tier": "curated",
            "updated_at": "2025-11-15T00:00:00Z",
        }
    )

    return cfg, registry, duck, sql


async def _mock_streaming_investigator(
    *,
    investigation_id: str,
    req: CreateInvestigationRequest,
    registry: RegionRegistry,
    sqlite_repo: SQLiteRepo,
    emit_event: Callable[[SSEEventEnvelope], Awaitable[None] | None],
) -> InvestigationDossier:
    """Deterministic runner emitting all canonical SSE events + Kannada/English citations."""
    station = registry.require_station(req.station_id, region_id=req.region_id)
    assert req.anchor_ts is not None
    assert req.window_start_ts is not None
    assert req.window_end_ts is not None

    events_to_emit = [
        (
            "run_started",
            RunStartedPayload(
                station_id=station.station_id,
                station_name=station.name,
                city=station.city,
                pollutant=req.pollutant,
                operating_mode=req.operating_mode,
                anchor_ts=req.anchor_ts,
                window_start_ts=req.window_start_ts,
                window_end_ts=req.window_end_ts,
                lead_model="gemini-4-neon",
            ).model_dump(mode="json"),
        ),
        (
            "thinking_delta",
            ThinkingDeltaPayload(
                turn_index=1,
                delta_text="Checking Peenya Stage-1 measurement physics first...",
                is_complete=True,
            ).model_dump(mode="json"),
        ),
        (
            "research_step",
            ResearchStepPayload(
                step_id="step_1",
                phase="spatial",
                tool_name="analyze_spatial_neighbors_and_wind",
                status="completed",
                title="Spatial & Upwind Check",
                summary="Nearby stations < 10 km are clean under WNW wind.",
                language_scope=["en", "kn"],
                citations_found=2,
                temporal_dropped_count=1,
                metrics={"nearest_active_km": 5.4, "is_sparse_district": False},
            ).model_dump(mode="json"),
        ),
        (
            "hypothesis_scores",
            HypothesisScoresPayload(
                checkpoint="post_spatial",
                dominant_hypothesis="localized_upwind_source",
                dominant_confidence=0.91,
                recommended_authority="kspcb_industrial_inspectorate",
                probabilities={
                    "sensor_fault": 0.03,
                    "humidity_inversion_artifact": 0.07,
                    "localized_upwind_source": 0.80,
                    "regional_or_festival_plume": 0.06,
                    "routine_diurnal_traffic": 0.04,
                },
                independent_support={
                    "sensor_fault": 0.04,
                    "humidity_inversion_artifact": 0.18,
                    "localized_upwind_source": 0.92,
                    "regional_or_festival_plume": 0.07,
                    "routine_diurnal_traffic": 0.09,
                },
            ).model_dump(mode="json"),
        ),
    ]

    pivot = DirectionPivotPayload(
        pivot_id="piv_1",
        seq_ts=now_utc_iso(),
        checkpoint="post_spatial",
        from_hypothesis="regional_or_festival_plume",
        to_hypothesis="localized_upwind_source",
        trigger_source="analyze_spatial_neighbors_and_wind",
        rationale="Clean upwind Bengaluru stations rule out city-wide haze.",
    )
    sqlite_repo.record_pivot(investigation_id, pivot)
    events_to_emit.append(("direction_pivot", pivot.model_dump(mode="json")))

    citations = [
        CitationItem(
            citation_id="C1",
            source_type="telemetry",
            title="Peenya CAAQMS Hourly Telemetry (2025-11-14T02:00:00Z)",
            url="#telemetry-ka_blr_peenya-20251114T0200Z",
            published_at=req.anchor_ts,
            language="en",
            snippet="PM2.5=248.4 ug/m3, PM10=318.0 ug/m3, SO2=31.4 ug/m3.",
        ),
        CitationItem(
            citation_id="C2",
            source_type="news",
            title="ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ರಾತ್ರಿ ದಟ್ಟ ಹೊಗೆ ವರದಿ",
            url="https://example.org/kannada/peenya-smoke-report",
            published_at="2025-11-14T01:30:00Z",
            language="kn",
            snippet="Nighttime industrial smoke reported upwind of Peenya Phase-2.",
            spatial_relevance="1.6 km WNW (upwind) of Peenya station",
        ),
    ]

    dossier = InvestigationDossier(
        headline_conclusion="Approximate Corroborated Cause: Localized Upwind Industrial Emission in Peenya",
        executive_summary_markdown=(
            "Sensor physics are valid (`PM2.5/PM10 = 0.78` with `SO2` & `CO` surge) [C1], "
            "and Kannada local reporting corroborates nocturnal smoke upwind in Peenya [C2]."
        ),
        certainty_level="high",
        dominant_hypothesis="localized_upwind_source",
        hypotheses=[
            HypothesisEvaluation(
                hypothesis_id="localized_upwind_source",
                label="Localized Upwind Emission Event",
                probability=0.80,
                independent_support=0.92,
                status="leading",
                supporting_evidence=["High PM2.5/PM10 + SO2/CO surge [C1]", "Kannada report [C2]"],
                contradicting_evidence=[],
                citation_ids=["C1", "C2"],
            ),
            HypothesisEvaluation(
                hypothesis_id="regional_or_festival_plume",
                label="City-Wide / Regional or Festival Plume",
                probability=0.06,
                independent_support=0.07,
                status="ruled_out",
                supporting_evidence=[],
                contradicting_evidence=["Clean nearby Bengaluru stations"],
                citation_ids=["C1"],
            ),
        ],
        direction_pivots=[pivot],
        spatial_summary={
            "wind_speed_ms": 2.9,
            "wind_dir_deg": 292.0,
            "blh_m": 340.0,
            "rh_pct": 64.0,
            "nearest_active_km": 5.4,
            "is_sparse_district": False,
            "neighbors": [],
        },
        measurement_summary={
            "sensor_status": "ok",
            "pm25_pm10_ratio": 0.78,
            "flatline_hours": 1,
            "flags": [],
        },
        matched_precedents=[],
        citations=citations,
        unresolved_questions=["Confirm stack scrubber log at Peenya Phase-2 industrial cluster."],
        tool_warnings=[],
        authority_recommendation=AuthorityRecommendation(
            authority_id="kspcb_industrial_inspectorate",
            authority_title="KSPCB Regional Office - Peenya",
            confidence=0.91,
            rationale="Industrial zone + elevated SO2/CO + WNW upwind alignment.",
            recommended_actions=["Inspect upwind boiler/furnace units in Peenya Phase-2."],
        ),
    )

    prec_id = f"prec_{investigation_id}"
    sqlite_repo.upsert_precedent(
        {
            "precedent_id": prec_id,
            "region_id": req.region_id,
            "station_id": station.station_id,
            "zone_type": station.zone_type,
            "episode_ts": req.anchor_ts,
            "pollutant": req.pollutant,
            "peak_value": 248.4,
            "pm25_pm10_ratio": 0.78,
            "rh_pct": 64.0,
            "wind_speed_ms": 2.9,
            "wind_dir_deg": 292.0,
            "blh_m": 340.0,
            "season": "postmonsoon_festive",
            "hour_of_day": 2,
            "signature_tags": ["fine_combustion", "elevated_so2"],
            "approximate_cause_title": dossier.headline_conclusion,
            "approximate_cause_summary": dossier.executive_summary_markdown,
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [c.model_dump(mode="json") for c in citations],
            "provenance_tier": "agent_inferred",
            "source_investigation_id": investigation_id,
            "created_at": now_utc_iso(),
            "updated_at": now_utc_iso(),
        }
    )
    sqlite_repo.complete_investigation(
        investigation_id,
        dossier,
        lead_model_used="gemini-4-neon",
        lead_interaction_id="v1_int_mock_991",
        pinned_precedent_id=prec_id,
        hypothesis_scores=events_to_emit[3][1],
    )

    events_to_emit.append(
        (
            "dossier_ready",
            DossierReadyPayload(
                investigation_id=investigation_id,
                provenance_tier="agent_inferred",
                pinned_precedent_id=prec_id,
                lead_interaction_id="v1_int_mock_991",
                dossier=dossier,
            ).model_dump(mode="json"),
        )
    )

    for idx, (ev_type, payload) in enumerate(events_to_emit, start=1):
        res = emit_event(
            SSEEventEnvelope(
                seq=idx,
                event_type=ev_type,  # type: ignore[arg-type]
                investigation_id=investigation_id,
                ts=now_utc_iso(),
                payload=payload,
            )
        )
        if res is not None:
            await res

    return dossier


@pytest.mark.asyncio
async def test_health_stations_timeseries_anomalies_and_strict_replay_clamping(
    tmp_path: Path,
) -> None:
    """Verifies endpoints 1..5 and AC-05 strict_replay <= T cutoff across telemetry, anomalies, precedents."""
    cfg, reg, duck, sql = _seed_test_environment(tmp_path)
    app = create_app(
        settings=cfg,
        registry=reg,
        duckdb_repo=duck,
        sqlite_repo=sql,
        investigation_runner=_mock_streaming_investigator,
        auto_seed=False,
    )

    cutoff_iso = "2025-11-14T02:00:00Z"
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. GET /api/health
        r_health = await client.get("/api/health")
        assert r_health.status_code == 200
        h = r_health.json()
        assert h["status"] == "ok"
        assert h["station_count"] == 2
        assert h["core_station_count"] == 1
        assert h["telemetry_row_count"] == 5
        assert h["anomaly_count"] == 2
        assert h["curated_precedent_count"] == 2
        assert h["gemini_configured"] is True
        assert h["maps_configured"] is False

        # 2. GET /api/stations in live vs strict_replay at T
        r_st_live = await client.get("/api/stations")
        assert r_st_live.status_code == 200
        peenya_live = next(
            s for s in r_st_live.json()["stations"] if s["station_id"] == "ka_blr_peenya"
        )
        assert peenya_live["latest_pm25"] == 380.0

        r_st_replay = await client.get(
            "/api/stations",
            params={"mode": "strict_replay", "as_of_ts": cutoff_iso},
        )
        assert r_st_replay.status_code == 200
        peenya_replay = next(
            s for s in r_st_replay.json()["stations"] if s["station_id"] == "ka_blr_peenya"
        )
        assert peenya_replay["latest_ts"] == cutoff_iso
        assert peenya_replay["latest_pm25"] == 248.4

        # 3. GET /api/stations/{id}/timeseries clamps end_ts <= as_of_ts in strict_replay (AC-05)
        r_ts = await client.get(
            "/api/stations/ka_blr_peenya/timeseries",
            params={
                "start_ts": "2025-11-13T23:00:00Z",
                "end_ts": "2025-11-14T20:00:00Z",  # Future end_ts requested by client
                "mode": "strict_replay",
                "as_of_ts": cutoff_iso,
            },
        )
        assert r_ts.status_code == 200
        ts_body = r_ts.json()
        assert ts_body["end_ts"] == cutoff_iso
        assert all(pt["ts"] <= cutoff_iso for pt in ts_body["points"])
        assert ts_body["points"][-1]["pm25"] == 248.4

        # Unknown station => 404
        assert (await client.get("/api/stations/unknown_station/timeseries")).status_code == 404

        # 4. GET /api/anomalies blocks onset_ts > T & clamps peak_ts/peak_value <= T in strict_replay
        r_anom = await client.get(
            "/api/anomalies",
            params={"mode": "strict_replay", "as_of_ts": cutoff_iso},
        )
        assert r_anom.status_code == 200
        anoms = r_anom.json()["anomalies"]
        assert len(anoms) == 1
        assert anoms[0]["anomaly_id"] == "anom_ka_blr_peenya_20251114T0200Z"
        assert anoms[0]["peak_ts"] == cutoff_iso
        assert anoms[0]["end_ts"] == cutoff_iso
        assert anoms[0]["peak_value"] == 248.4  # Recomputed <= T, NOT 380.0 from T+12h!
        assert anoms[0]["demo_scenario_label"] is not None

        # 5. GET /api/precedents blocks episode_ts > T AND strips > T embedded citations in strict_replay (AC-05)
        r_prec = await client.get(
            "/api/precedents",
            params={"mode": "strict_replay", "as_of_ts": cutoff_iso},
        )
        assert r_prec.status_code == 200
        precs = r_prec.json()["precedents"]
        assert [p["precedent_id"] for p in precs] == ["prec_past_curated_2024"]
        assert [c["citation_id"] for c in precs[0]["citations"]] == ["CP1", "CP2"]

        # Replay pinned right at 2024-11-14T02:00:00Z must strip the next-day CP2 citation (> T)!
        r_prec_2024_replay = await client.get(
            "/api/precedents",
            params={"mode": "strict_replay", "as_of_ts": "2024-11-14T02:00:00Z"},
        )
        assert r_prec_2024_replay.status_code == 200
        precs_2024 = r_prec_2024_replay.json()["precedents"]
        assert [p["precedent_id"] for p in precs_2024] == ["prec_past_curated_2024"]
        assert [c["citation_id"] for c in precs_2024[0]["citations"]] == ["CP1"]
        assert all(
            c["published_at"] <= "2024-11-14T02:00:00Z"
            for c in precs_2024[0]["citations"]
        )


@pytest.mark.asyncio
async def test_investigation_lifecycle_sse_replay_pinning_and_markdown_export(
    tmp_path: Path,
) -> None:
    """Verifies endpoints 6..10: strict_replay window override, SSE replay, pin promotion, and .md export."""
    cfg, reg, duck, sql = _seed_test_environment(tmp_path)
    app = create_app(
        settings=cfg,
        registry=reg,
        duckdb_repo=duck,
        sqlite_repo=sql,
        investigation_runner=_mock_streaming_investigator,
        auto_seed=False,
    )

    cutoff_iso = "2025-11-14T02:00:00Z"
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 6. POST /api/investigations in strict_replay forcibly overwrites window_end_ts = anchor_ts!
        r_create = await client.post(
            "/api/investigations",
            json={
                "region_id": "karnataka",
                "station_id": "ka_blr_peenya",
                "anomaly_id": "anom_ka_blr_peenya_20251114T0200Z",
                "pollutant": "pm25",
                "operating_mode": "strict_replay",
                "anchor_ts": cutoff_iso,
                "window_start_ts": "2025-11-12T00:00:00Z",
                "window_end_ts": "2025-11-21T00:00:00Z",  # Client tries to pass T + 7d in strict_replay!
            },
        )
        assert r_create.status_code == 202
        created = r_create.json()
        inv_id = created["investigation_id"]
        assert created["window_end_ts"] == cutoff_iso
        assert created["stream_url"] == f"/api/investigations/{inv_id}/stream"

        # 8. GET /api/investigations/{id}/stream replays all ordered SSE frames cleanly
        sse_events: list[tuple[str, str, dict[str, object]]] = []
        async with client.stream("GET", created["stream_url"]) as stream_resp:
            assert stream_resp.status_code == 200
            assert "text/event-stream" in stream_resp.headers["content-type"]
            assert stream_resp.headers.get("x-accel-buffering") == "no"

            cur_event = ""
            cur_id = ""
            async for raw_line in stream_resp.aiter_lines():
                line = raw_line.strip()
                if line.startswith("event:"):
                    cur_event = line.split(":", 1)[1].strip()
                elif line.startswith("id:"):
                    cur_id = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    data_obj = json.loads(line.split(":", 1)[1].strip())
                    sse_events.append((cur_event, cur_id, data_obj))

        event_types = [ev[0] for ev in sse_events]
        assert event_types == [
            "run_started",
            "thinking_delta",
            "research_step",
            "hypothesis_scores",
            "direction_pivot",
            "dossier_ready",
        ]
        assert [ev[1] for ev in sse_events] == ["1", "2", "3", "4", "5", "6"]

        # 7. GET /api/investigations/{id} returns full detail with agent_inferred tier & interaction_id
        r_detail = await client.get(f"/api/investigations/{inv_id}")
        assert r_detail.status_code == 200
        detail = r_detail.json()
        assert detail["status"] == "completed"
        assert detail["lead_interaction_id"] == "v1_int_mock_991"
        assert detail["provenance_tier"] == "agent_inferred"
        assert len(detail["pivots"]) == 1
        assert len(detail["trace_events"]) == 6
        assert detail["dossier"]["dominant_hypothesis"] == "localized_upwind_source"

        # 9. POST /api/investigations/{id}/pin promotes agent_inferred -> curated (AC-03, AC-07)
        r_pin = await client.post(
            f"/api/investigations/{inv_id}/pin",
            json={"curator_note": "Verified against KSPCB regional inspection log"},
        )
        assert r_pin.status_code == 200
        pin_body = r_pin.json()
        assert pin_body["provenance_tier"] == "curated"
        assert pin_body["precedent_id"] == f"prec_{inv_id}"

        r_detail_after_pin = await client.get(f"/api/investigations/{inv_id}")
        assert r_detail_after_pin.json()["provenance_tier"] == "curated"

        r_curated_precs = await client.get(
            "/api/precedents", params={"provenance_tier": "curated"}
        )
        curated_ids = {p["precedent_id"] for p in r_curated_precs.json()["precedents"]}
        assert f"prec_{inv_id}" in curated_ids

        # 10. GET /api/investigations/{id}/export.md downloads Kannada + English cited Markdown (FR-RPT-05)
        r_md = await client.get(f"/api/investigations/{inv_id}/export.md")
        assert r_md.status_code == 200
        assert "text/markdown" in r_md.headers["content-type"]
        assert (
            f'filename="karnataka_aq_dossier_{inv_id}.md"'
            in r_md.headers["content-disposition"]
        )
        md_text = r_md.text
        assert "# Karnataka Air-Quality Anomaly Investigation Dossier" in md_text
        assert "ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ರಾತ್ರಿ ದಟ್ಟ ಹೊಗೆ ವರದಿ" in md_text
        assert "https://example.org/kannada/peenya-smoke-report" in md_text
        assert "piv_1" in md_text
        assert "Confirm stack scrubber log" in md_text
        assert "KSPCB Regional Office - Peenya" in md_text


@pytest.mark.asyncio
async def test_runner_error_redacts_secrets_and_emits_run_error_sse(
    tmp_path: Path,
) -> None:
    """Verifies NFR-SEC-01 secret redaction and clean SSE termination on runtime error."""
    cfg, reg, duck, sql = _seed_test_environment(tmp_path)

    async def _failing_runner(**_kwargs: object) -> None:
        raise RuntimeError(f"Upstream failure with key={cfg.GEMINI_API_KEY}")

    app = create_app(
        settings=cfg,
        registry=reg,
        duckdb_repo=duck,
        sqlite_repo=sql,
        investigation_runner=_failing_runner,
        auto_seed=False,
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        r_create = await client.post(
            "/api/investigations",
            json={
                "station_id": "ka_blr_peenya",
                "operating_mode": "past_date",
                "anchor_ts": "2025-11-14T02:00:00Z",
            },
        )
        assert r_create.status_code == 202
        created = r_create.json()
        # Default past_date window: [T - 48h, T + 7d]
        assert created["window_start_ts"] == "2025-11-12T02:00:00Z"
        assert created["window_end_ts"] == "2025-11-21T02:00:00Z"

        sse_payloads = []
        async with client.stream("GET", created["stream_url"]) as stream_resp:
            async for raw_line in stream_resp.aiter_lines():
                line = raw_line.strip()
                if line.startswith("data:"):
                    sse_payloads.append(json.loads(line.split(":", 1)[1].strip()))

        assert len(sse_payloads) == 1
        assert sse_payloads[0]["event_type"] == "run_error"
        err_msg = sse_payloads[0]["payload"]["message"]
        assert cfg.GEMINI_API_KEY not in err_msg
        assert "[REDACTED]" in err_msg

        detail = (await client.get(f"/api/investigations/{created['investigation_id']}")).json()
        assert detail["status"] == "failed"
        assert cfg.GEMINI_API_KEY not in (detail["error_message"] or "")


@pytest.mark.asyncio
async def test_public_config_serves_maps_key_without_leaking_backend_secrets(
    tmp_path: Path,
) -> None:
    """Verifies GET /api/public-config exposes ONLY region_id + google_maps_api_key and zero backend secrets."""
    base_cfg, reg, duck, sql = _seed_test_environment(tmp_path)

    secret_gemini = "AIzaSySecretGeminiBackendOnlyKey999"
    secret_youtube = "AIzaSySecretYoutubeBackendOnlyKey888"
    secret_cse = "AIzaSySecretCustomSearchBackendKey777"
    secret_openaq = "openaq_private_server_token_666"
    secret_datagov = "datagov_private_server_token_555"
    public_maps_key = "AIzaSyPublicReferrerLockedMapsKey111"
    legacy_vite_maps_key = "AIzaSyLegacyViteFallbackMapsKey222"

    # 1. Canonical GOOGLE_MAPS_API_KEY takes precedence and never leaks server-side keys
    cfg_canonical = base_cfg.model_copy(
        update={
            "GEMINI_API_KEY": secret_gemini,
            "YOUTUBE_API_KEY": secret_youtube,
            "GOOGLE_CSE_API_KEY": secret_cse,
            "GOOGLE_CSE_CX": "cx_private_id",
            "OPENAQ_API_KEY": secret_openaq,
            "DATA_GOV_IN_API_KEY": secret_datagov,
            "GOOGLE_MAPS_API_KEY": public_maps_key,
            "VITE_GOOGLE_MAPS_API_KEY": legacy_vite_maps_key,
        }
    )
    app_canonical = create_app(
        settings=cfg_canonical,
        registry=reg,
        duckdb_repo=duck,
        sqlite_repo=sql,
        investigation_runner=_mock_streaming_investigator,
        auto_seed=False,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_canonical),
        base_url="http://testserver",
    ) as client:
        r_pub = await client.get("/api/public-config")
        assert r_pub.status_code == 200
        pub_body = r_pub.json()
        assert set(pub_body.keys()) == {"region_id", "google_maps_api_key"}
        assert pub_body["region_id"] == "karnataka"
        assert pub_body["google_maps_api_key"] == public_maps_key

        raw_text = r_pub.text
        for forbidden_secret in (
            secret_gemini,
            secret_youtube,
            secret_cse,
            secret_openaq,
            secret_datagov,
            legacy_vite_maps_key,
        ):
            assert forbidden_secret not in raw_text

        r_health = await client.get("/api/health")
        assert r_health.status_code == 200
        assert r_health.json()["maps_configured"] is True

    # 2. Legacy VITE_GOOGLE_MAPS_API_KEY fallback works when GOOGLE_MAPS_API_KEY is empty
    cfg_legacy = cfg_canonical.model_copy(update={"GOOGLE_MAPS_API_KEY": "   "})
    app_legacy = create_app(
        settings=cfg_legacy,
        registry=reg,
        duckdb_repo=duck,
        sqlite_repo=sql,
        investigation_runner=_mock_streaming_investigator,
        auto_seed=False,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_legacy),
        base_url="http://testserver",
    ) as client:
        r_pub_legacy = await client.get("/api/public-config")
        assert r_pub_legacy.status_code == 200
        assert r_pub_legacy.json() == {
            "region_id": "karnataka",
            "google_maps_api_key": legacy_vite_maps_key,
        }
        assert (await client.get("/api/health")).json()["maps_configured"] is True


@pytest.mark.asyncio
async def test_station_inspector_live_replay_staleness_and_not_found(
    tmp_path: Path,
) -> None:
    """Verifies GET /api/stations/{id}/inspector readings, wind display, >6h staleness, and strict_replay precedent gating."""
    cfg, reg, duck, sql = _seed_test_environment(tmp_path)
    app = create_app(
        settings=cfg,
        registry=reg,
        duckdb_repo=duck,
        sqlite_repo=sql,
        investigation_runner=_mock_streaming_investigator,
        auto_seed=False,
    )

    cutoff_iso = "2025-11-14T02:00:00Z"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        # 1. Peenya inspector at strict_replay T = 2025-11-14T02:00:00Z
        r_insp = await client.get(
            "/api/stations/ka_blr_peenya/inspector",
            params={"mode": "strict_replay", "as_of_ts": cutoff_iso},
        )
        assert r_insp.status_code == 200
        insp = r_insp.json()
        assert insp["station_id"] == "ka_blr_peenya"
        assert insp["name"] == "Peenya"
        assert insp["authority"] == "KSPCB Regional Office - Peenya"
        assert insp["latest_ts"] == cutoff_iso
        assert insp["pm25"] == 248.4
        assert insp["pm10"] == 318.0
        assert insp["no2"] == 58.2
        assert insp["so2"] == 31.4
        assert insp["co"] == 2.15
        assert insp["wind_speed_ms"] == 2.9
        assert insp["wind_dir_deg"] == 292.0
        assert insp["wind_cardinal"] == "WNW"
        assert insp["wind_display"] == "2.9 m/s from WNW"
        assert insp["rh_pct"] == 64.0
        assert insp["blh_m"] == 340.0
        assert insp["severity"] == "extreme"
        assert insp["active_anomaly_id"] == "anom_ka_blr_peenya_20251114T0200Z"
        assert insp["is_no_recent_data"] is False
        assert [p["precedent_id"] for p in insp["precedents"]] == ["prec_past_curated_2024"]

        # 2. >6h stale reading from effective_ts flags is_no_recent_data=True
        r_stale = await client.get(
            "/api/stations/ka_blr_peenya/inspector",
            params={"mode": "past_date", "as_of_ts": "2025-11-14T22:00:00Z"},
        )
        assert r_stale.status_code == 200
        stale_body = r_stale.json()
        assert stale_body["latest_ts"] == "2025-11-14T14:00:00Z"
        assert stale_body["is_no_recent_data"] is True

        # 3. Station with zero telemetry rows -> is_no_recent_data=True & clean "No Data" wind_display
        r_sparse = await client.get("/api/stations/ka_klb_lbs_nagar/inspector")
        assert r_sparse.status_code == 200
        sparse_body = r_sparse.json()
        assert sparse_body["latest_ts"] is None
        assert sparse_body["sensor_status"] == "missing"
        assert sparse_body["wind_display"] == "No Data"
        assert sparse_body["is_no_recent_data"] is True

        # 4. Unknown station -> 404 (no fake fallback station!)
        assert (await client.get("/api/stations/nonexistent_station/inspector")).status_code == 404


@pytest.mark.asyncio
async def test_station_day_ribbon_ist_slots_and_strict_replay_future_clamping(
    tmp_path: Path,
) -> None:
    """Verifies GET /api/stations/{id}/day-ribbon 24h IST slots, future-hour clamping in strict_replay, and notable_anomalies."""
    cfg, reg, duck, sql = _seed_test_environment(tmp_path)
    app = create_app(
        settings=cfg,
        registry=reg,
        duckdb_repo=duck,
        sqlite_repo=sql,
        investigation_runner=_mock_streaming_investigator,
        auto_seed=False,
    )

    cutoff_iso = "2025-11-14T02:00:00Z"  # 07:30 IST -> hour_ist == 7 on 2025-11-14
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        # 1. past_date mode exposes all 24 hours including T+6h (13:00 IST) and T+12h (19:00 IST)
        r_past = await client.get(
            "/api/stations/ka_blr_peenya/day-ribbon",
            params={"date": "2025-11-14", "mode": "past_date"},
        )
        assert r_past.status_code == 200
        past_rib = r_past.json()
        assert past_rib["station_id"] == "ka_blr_peenya"
        assert past_rib["date"] == "2025-11-14"
        assert past_rib["min_date"] == "2025-11-14"
        assert past_rib["max_date"] == "2025-11-14"
        assert len(past_rib["hours"]) == 24
        assert [s["hour_ist"] for s in past_rib["hours"]] == list(range(24))
        assert past_rib["hours"][0]["label_ist"] == "00:00"
        assert past_rib["hours"][23]["label_ist"] == "23:00"

        slot_7_past = past_rib["hours"][7]
        assert slot_7_past["anchor_ts"] == cutoff_iso
        assert slot_7_past["pm25"] == 248.4
        assert slot_7_past["has_spike"] is True
        assert slot_7_past["is_locked_future"] is False

        slot_13_past = past_rib["hours"][13]
        assert slot_13_past["anchor_ts"] == "2025-11-14T08:00:00Z"
        assert slot_13_past["pm25"] == 340.0
        assert slot_13_past["has_spike"] is True
        assert slot_13_past["is_locked_future"] is False

        assert len(past_rib["notable_anomalies"]) == 2

        # 2. strict_replay at T=02:00:00Z locks hours 8..23 and clamps their pm25 to None!
        r_replay = await client.get(
            "/api/stations/ka_blr_peenya/day-ribbon",
            params={"date": "2025-11-14", "mode": "strict_replay", "as_of_ts": cutoff_iso},
        )
        assert r_replay.status_code == 200
        rep_rib = r_replay.json()
        assert len(rep_rib["hours"]) == 24
        assert rep_rib["hours"][7]["pm25"] == 248.4
        assert rep_rib["hours"][7]["is_locked_future"] is False

        for future_slot in rep_rib["hours"][8:]:
            assert future_slot["anchor_ts"] > cutoff_iso
            assert future_slot["is_locked_future"] is True
            assert future_slot["pm25"] is None
            assert future_slot["has_spike"] is False

        assert [a["anomaly_id"] for a in rep_rib["notable_anomalies"]] == [
            "anom_ka_blr_peenya_20251114T0200Z"
        ]
        assert rep_rib["notable_anomalies"][0]["peak_value"] == 248.4

        # 3. Unknown station -> 404; bad date -> 422
        assert (await client.get("/api/stations/unknown/day-ribbon")).status_code == 404
        assert (
            await client.get(
                "/api/stations/ka_blr_peenya/day-ribbon",
                params={"date": "not-a-date"},
            )
        ).status_code == 422


@pytest.mark.asyncio
async def test_investigation_handoff_note_persistence_and_legacy_sqlite_migration(
    tmp_path: Path,
) -> None:
    """Verifies POST /api/investigations/{id}/handoff local persistence (BR-08) and idempotent SQLite ALTER TABLE."""
    import sqlite3

    # Verify idempotent ALTER TABLE migration on an older investigations table lacking handoff columns
    legacy_db = tmp_path / "legacy_casebook.db"
    raw_conn = sqlite3.connect(str(legacy_db))
    raw_conn.execute(
        """
        CREATE TABLE investigations (
            investigation_id TEXT PRIMARY KEY,
            region_id TEXT NOT NULL DEFAULT 'karnataka',
            station_id TEXT NOT NULL,
            anomaly_id TEXT,
            pollutant TEXT NOT NULL DEFAULT 'pm25',
            operating_mode TEXT NOT NULL,
            anchor_ts TEXT NOT NULL,
            window_start_ts TEXT NOT NULL,
            window_end_ts TEXT NOT NULL,
            status TEXT NOT NULL,
            lead_model_used TEXT NOT NULL,
            lead_interaction_id TEXT,
            dominant_hypothesis TEXT,
            recommended_authority TEXT,
            hypothesis_scores_json TEXT NOT NULL DEFAULT '{}',
            pivots_json TEXT NOT NULL DEFAULT '[]',
            trace_events_json TEXT NOT NULL DEFAULT '[]',
            dossier_json TEXT,
            provenance_tier TEXT NOT NULL DEFAULT 'agent_inferred',
            pinned_precedent_id TEXT,
            error_message TEXT,
            created_at TEXT NOT NULL,
            completed_at TEXT
        );
        """
    )
    raw_conn.commit()
    raw_conn.close()

    upgraded_repo = SQLiteRepo(db_path=legacy_db)
    upgraded_repo.init_schema()  # Idempotent second call must also succeed cleanly

    cfg, reg, duck, sql = _seed_test_environment(tmp_path)
    app = create_app(
        settings=cfg,
        registry=reg,
        duckdb_repo=duck,
        sqlite_repo=sql,
        investigation_runner=_mock_streaming_investigator,
        auto_seed=False,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        r_create = await client.post(
            "/api/investigations",
            json={
                "station_id": "ka_blr_peenya",
                "operating_mode": "strict_replay",
                "anchor_ts": "2025-11-14T02:00:00Z",
            },
        )
        assert r_create.status_code == 202
        inv_id = r_create.json()["investigation_id"]

        note_text = (
            "Peenya PM2.5 reached 248.4 ug/m3 at 07:30 IST [C1] with Kannada local smoke report [C2]. "
            "Requesting KSPCB Regional Office Phase-2 boiler inspection."
        )
        r_handoff = await client.post(
            f"/api/investigations/{inv_id}/handoff",
            json={"handoff_note": f"  {note_text}  "},
        )
        assert r_handoff.status_code == 200
        handoff_body = r_handoff.json()
        assert handoff_body["investigation_id"] == inv_id
        assert handoff_body["handoff_note"] == note_text
        assert handoff_body["dispatched_at"].endswith("Z")

        r_detail = await client.get(f"/api/investigations/{inv_id}")
        assert r_detail.status_code == 200
        detail_body = r_detail.json()
        assert detail_body["handoff_note"] == note_text
        assert detail_body["handoff_dispatched_at"] == handoff_body["dispatched_at"]

        # Validation & 404 checks
        assert (
            await client.post(
                f"/api/investigations/{inv_id}/handoff",
                json={"handoff_note": "   "},
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/investigations/inv_nonexistent/handoff",
                json={"handoff_note": "Valid note"},
            )
        ).status_code == 404


@pytest.mark.asyncio
async def test_completed_investigation_checkpoint_history_thought_steps_and_baseline_curve(
    tmp_path: Path,
) -> None:
    """Verifies V2 dossier fields (checkpoint_history, thought_steps, baseline_curve) + legacy row compatibility."""
    cfg, reg, duck, sql = _seed_test_environment(tmp_path)

    # Add a clean nearby Bengaluru urban station (< 15 km) so post_spatial triggers a real direction pivot
    peenya_st = reg.require_station("ka_blr_peenya")
    hebbal_st = StationMetadata(
        station_id="ka_blr_hebbal",
        name="Hebbal",
        city="Bengaluru",
        district="Bengaluru Urban",
        lat=13.0358,
        lon=77.5970,
        zone_type="traffic",
        tier="core",
        authority="KSPCB Regional Office - Bengaluru North",
    )
    klb_st = reg.require_station("ka_klb_lbs_nagar")
    base_region = reg.get_region("karnataka")
    enriched_reg = RegionRegistry.from_region_config(
        base_region.model_copy(update={"stations": [peenya_st, hebbal_st, klb_st]})
    )

    anchor = datetime(2025, 11, 14, 2, 0, tzinfo=UTC)
    tel_path = tmp_path / "data" / "parquet" / "telemetry.parquet"
    t_table = pa.table(
        {
            "station_id": ["ka_blr_peenya"] * 5 + ["ka_blr_hebbal"] * 3,
            "ts": [
                anchor - timedelta(hours=2),
                anchor - timedelta(hours=1),
                anchor,
                anchor + timedelta(hours=6),
                anchor + timedelta(hours=12),
                anchor - timedelta(hours=2),
                anchor - timedelta(hours=1),
                anchor,
            ],
            "pm25": [52.0, 185.0, 248.4, 340.0, 380.0, 34.0, 36.0, 38.0],
            "pm10": [80.0, 240.0, 318.0, 410.0, 450.0, 62.0, 65.0, 68.0],
            "no2": [30.0, 52.0, 58.2, 62.0, 64.0, 22.0, 24.0, 25.0],
            "so2": [9.0, 26.0, 31.4, 35.0, 38.0, 6.0, 6.5, 7.0],
            "co": [0.8, 1.9, 2.15, 2.4, 2.6, 0.6, 0.65, 0.7],
            "o3": [18.0, 19.0, 19.0, 24.0, 26.0, 20.0, 21.0, 21.0],
            "temp_c": [21.0, 20.6, 20.4, 25.0, 27.0, 21.2, 20.8, 20.5],
            "rh_pct": [62.0, 63.0, 64.0, 52.0, 48.0, 63.0, 64.0, 65.0],
            "wind_speed_ms": [2.7, 2.8, 2.9, 3.2, 3.4, 2.6, 2.7, 2.8],
            "wind_dir_deg": [290.0, 291.0, 292.0, 295.0, 296.0, 290.0, 290.0, 291.0],
            "precip_mm": [0.0] * 8,
            "blh_m": [360.0, 350.0, 340.0, 720.0, 850.0, 360.0, 350.0, 345.0],
            "sensor_status": ["ok"] * 8,
            "data_source": ["seeded_golden"] * 8,
            "baseline_pm25_median": [46.0] * 5 + [36.0] * 3,
            "baseline_pm25_iqr": [18.5] * 5 + [14.0] * 3,
        }
    )
    pq.write_table(t_table, tel_path)
    duck.refresh_views()

    # Run real autonomous investigator (keyless offline mode) with fast offline corroborator stub
    from app.agents.investigator import run_autonomous_investigation

    async def _fast_offline_corroborator(**_kwargs: object) -> dict[str, object]:
        return {
            "citations": [
                {
                    "source_type": "news",
                    "title": "ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ವಲಯದಲ್ಲಿ ರಾತ್ರಿ ಹೊಗೆ ವರದಿ",
                    "url": "https://example.org/kannada/peenya-boiler-report",
                    "published_at": "2025-11-14T01:30:00Z",
                    "language": "kn",
                    "snippet": "Kannada report of nocturnal boiler plume in Peenya industrial corridor.",
                    "spatial_relevance": "1.4 km WNW upwind of Peenya",
                }
            ],
            "channel_steps": [],
            "temporal_dropped_count": 0,
            "summaries": {},
            "warnings": [],
        }

    async def _real_investigator_fast_corrob(
        *,
        investigation_id: str,
        req: CreateInvestigationRequest,
        registry: RegionRegistry,
        duckdb_repo: DuckDBRepo,
        sqlite_repo: SQLiteRepo,
        emit_event: Callable[[SSEEventEnvelope], Awaitable[None] | None],
        settings: Settings,
    ) -> InvestigationDossier:
        return await run_autonomous_investigation(
            investigation_id=investigation_id,
            req=req,
            registry=registry,
            duckdb_repo=duckdb_repo,
            sqlite_repo=sqlite_repo,
            emit_event=emit_event,
            settings=settings,
            external_corroborator=_fast_offline_corroborator,
        )

    offline_cfg = cfg.model_copy(update={"GEMINI_API_KEY": ""})
    app = create_app(
        settings=offline_cfg,
        registry=enriched_reg,
        duckdb_repo=duck,
        sqlite_repo=sql,
        investigation_runner=_real_investigator_fast_corrob,
        auto_seed=False,
    )

    cutoff_iso = "2025-11-14T02:00:00Z"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        r_create = await client.post(
            "/api/investigations",
            json={
                "region_id": "karnataka",
                "station_id": "ka_blr_peenya",
                "anomaly_id": "anom_ka_blr_peenya_20251114T0200Z",
                "pollutant": "pm25",
                "operating_mode": "strict_replay",
                "anchor_ts": cutoff_iso,
            },
        )
        assert r_create.status_code == 202
        created = r_create.json()
        inv_id = created["investigation_id"]

        # Drain SSE stream until dossier_ready
        async with client.stream("GET", created["stream_url"]) as stream_resp:
            assert stream_resp.status_code == 200
            async for _ in stream_resp.aiter_lines():
                pass

        r_detail = await client.get(f"/api/investigations/{inv_id}")
        assert r_detail.status_code == 200
        detail = r_detail.json()
        assert detail["status"] == "completed"
        dossier = detail["dossier"]
        assert dossier is not None

        # 1. checkpoint_history: exact 3 ordered steps with integer deltas_pct & pivot_triggered
        cp_hist = dossier["checkpoint_history"]
        assert len(cp_hist) == 3
        assert [c["step_index"] for c in cp_hist] == [1, 2, 3]
        assert [c["short_label"] for c in cp_hist] == [
            "1. Initial",
            "2. Wind Check",
            "3. Final",
        ]
        assert all(v == 0 for v in cp_hist[0]["deltas_pct"].values())
        assert cp_hist[0]["pivot_triggered"] is False
        assert cp_hist[1]["pivot_triggered"] is True
        assert cp_hist[2]["pivot_triggered"] is True
        assert cp_hist[1]["deltas_pct"]["localized_upwind_source"] > 0
        assert cp_hist[1]["deltas_pct"]["regional_or_festival_plume"] < 0

        # 2. thought_steps: ordered plain-spoken cards grounded in real citations
        t_steps = dossier["thought_steps"]
        assert len(t_steps) >= 3
        assert [s["step_number"] for s in t_steps] == list(range(1, len(t_steps) + 1))
        valid_cits = {c["citation_id"] for c in dossier["citations"]}
        for step in t_steps:
            assert step["question"]
            assert step["checked_summary"]
            assert step["probability_update"]
            assert set(step["citation_ids"]).issubset(valid_cits)

        # 3. baseline_curve: trajectory <= anchor_ts with IST labels & real baseline_pm25 (no > T leak!)
        b_curve = dossier["baseline_curve"]
        assert len(b_curve) == 3
        assert [pt["ts"] for pt in b_curve] == [
            "2025-11-14T00:00:00Z",
            "2025-11-14T01:00:00Z",
            "2025-11-14T02:00:00Z",
        ]
        assert [pt["label_ist"] for pt in b_curve] == ["05:30", "06:30", "07:30"]
        assert [pt["actual_pm25"] for pt in b_curve] == [52.0, 185.0, 248.4]
        assert [pt["baseline_pm25"] for pt in b_curve] == [46.0, 46.0, 46.0]

        # 4. Backwards compatibility: legacy persisted dossier_json lacking V2 keys deserializes cleanly
        legacy_inv = sql.create_investigation(
            investigation_id="inv_legacy_pre_v2",
            station_id="ka_blr_peenya",
            operating_mode="past_date",
            anchor_ts=cutoff_iso,
            window_start_ts="2025-11-12T02:00:00Z",
            window_end_ts="2025-11-15T02:00:00Z",
            lead_model_used="gemini-4-neon",
        )
        legacy_dossier_no_v2 = {
            k: v
            for k, v in dossier.items()
            if k not in {"checkpoint_history", "thought_steps", "baseline_curve"}
        }
        sql.complete_investigation(legacy_inv["investigation_id"], legacy_dossier_no_v2)
        r_legacy = await client.get("/api/investigations/inv_legacy_pre_v2")
        assert r_legacy.status_code == 200
        leg_dos = r_legacy.json()["dossier"]
        assert leg_dos["checkpoint_history"] == []
        assert leg_dos["thought_steps"] == []
        assert leg_dos["baseline_curve"] == []


@pytest.mark.asyncio
async def test_delhi_region_stations_inspector_precedents_and_investigation(
    tmp_path: Path,
) -> None:
    """Verify multi-region Delhi-NCR (`region_id='delhi'`) config, stations, inspector, Hindi precedents, and cross-region resolution."""
    cfg, _, duck, sql = _seed_test_environment(tmp_path)
    real_regions_dir = Path(__file__).resolve().parents[2] / "config" / "regions"
    multi_reg = RegionRegistry(regions_dir=real_regions_dir)
    assert "delhi" in multi_reg.list_regions()
    assert "karnataka" in multi_reg.list_regions()

    delhi_cfg = multi_reg.get_region("delhi")
    assert delhi_cfg.region_id == "delhi"
    assert len(delhi_cfg.stations) == 20
    assert "hi" in delhi_cfg.languages

    # Seed telemetry for dl_anand_vihar and dl_wazirpur in tmp_path
    anchor = datetime(2025, 11, 15, 1, 0, tzinfo=UTC)
    tel_path = tmp_path / "data" / "parquet" / "telemetry.parquet"
    t_table = pa.table(
        {
            "station_id": ["dl_wazirpur", "dl_wazirpur", "dl_anand_vihar", "dl_lodhi_road"],
            "ts": [anchor - timedelta(hours=1), anchor, anchor, anchor],
            "pm25": [198.0, 292.0, 54.0, 48.0],
            "pm10": [254.0, 368.0, 108.0, 96.0],
            "no2": [58.0, 71.5, 32.0, 26.0],
            "so2": [28.6, 39.8, 8.2, 6.8],
            "co": [1.92, 2.54, 0.85, 0.72],
            "o3": [18.0, 18.0, 24.0, 28.0],
            "temp_c": [17.4, 17.2, 17.6, 17.8],
            "rh_pct": [64.0, 65.0, 62.0, 61.0],
            "wind_speed_ms": [2.7, 2.8, 2.8, 2.6],
            "wind_dir_deg": [302.0, 305.0, 305.0, 300.0],
            "precip_mm": [0.0] * 4,
            "blh_m": [300.0, 290.0, 310.0, 320.0],
            "sensor_status": ["ok"] * 4,
            "data_source": ["seeded_golden"] * 4,
            "baseline_pm25_median": [58.0, 58.0, 62.0, 48.0],
            "baseline_pm25_iqr": [20.0, 20.0, 22.0, 16.0],
        }
    )
    pq.write_table(t_table, tel_path)
    duck.refresh_views()

    sql.upsert_precedent(
        {
            "precedent_id": "prec_dl_wazirpur_test",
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
            "signature_tags": ["isolated_industrial_corridor"],
            "approximate_cause_title": "Approximate Cause: Wazirpur Pickling & Boiler Plume",
            "approximate_cause_summary": "Localized night-shift industrial plume in Wazirpur.",
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C1",
                    "source_type": "news",
                    "title": "वजीरपुर औद्योगिक क्षेत्र में रात को फैक्ट्री धुएं पर कार्रवाई",
                    "url": "https://navbharattimes.indiatimes.com/metro/delhi/wazirpur-smoke",
                    "published_at": "2024-12-13T07:15:00Z",
                    "language": "hi",
                    "snippet": "वजीरपुर औद्योगिक क्षेत्र में बॉयलर धुएं की शिकायत के बाद निरीक्षण।",
                    "spatial_relevance": "Wazirpur Industrial Area",
                }
            ],
            "provenance_tier": "curated",
            "source_investigation_id": None,
        }
    )

    app = create_app(
        settings=cfg.model_copy(update={"GEMINI_API_KEY": ""}),
        registry=multi_reg,
        duckdb_repo=duck,
        sqlite_repo=sql,
        auto_seed=False,
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        r_regions = await client.get("/api/regions")
        assert r_regions.status_code == 200
        region_ids = [r["region_id"] for r in r_regions.json()["regions"]]
        assert "karnataka" in region_ids
        assert "delhi" in region_ids

        r_stations = await client.get("/api/stations", params={"region_id": "delhi"})
        assert r_stations.status_code == 200
        st_body = r_stations.json()
        assert st_body["region_id"] == "delhi"
        assert len(st_body["stations"]) == 20

        # Auto-resolves dl_wazirpur even if region_id query param is omitted
        r_insp = await client.get(
            "/api/stations/dl_wazirpur/inspector",
            params={"mode": "past_date", "as_of_ts": "2025-11-15T01:00:00Z"},
        )
        assert r_insp.status_code == 200
        insp_body = r_insp.json()
        assert insp_body["station_id"] == "dl_wazirpur"
        assert insp_body["city"] == "Delhi"
        assert insp_body["pm25"] == 292.0
        assert len(insp_body["precedents"]) == 1
        assert insp_body["precedents"][0]["citations"][0]["language"] == "hi"





