"""Unit tests for Slice A2: Autonomous Gemini 4 + Decision 1 Investigator Loop & Pivots.

Verifies:
- ``AC-01``: Sensor-fault early detection via ``BR-02`` Measurement-First Gate, explicit
  ``direction_pivot`` to ``sensor_fault``, suppression of external blame, and routing to
  ``instrumentation_maintenance``.
- ``AC-02``: Contrasting multi-station regional plume vs. localized Peenya upwind spike with
  clean urban neighbors (< 15 km) using the identical agent engine without prompt changes.
- ``AC-06`` / ``EX-02`` / ``EX-03`` / ``EX-05``: Epistemic humility on a silent, sparse-district
  (> 50 km) high-humidity anomaly with non-empty ``unresolved_questions`` and zero fabricated culprits.
- Gemini 4 & Decision 1 SDK wiring: ``gemini-4-neon`` -> ``gemini-4-hydrogen`` quota fallback,
  ``stream=True`` ``thought_summary`` -> ``thinking_delta`` SSE streaming, ``previous_interaction_id``
  stateful tool continuation re-specifying ``tools``/``system_instruction``/``generation_config``
  (zero ``temperature``/``top_p``/``top_k``/``thinking_budget``), ``v1beta`` ``gemini-decision-1``
  ``choice`` + ``noul`` calibration, and ``agent_inferred`` -> ``curated`` casebook pinning (``AC-03``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb
import pytest

from app.agents.gemini_client import GeminiClientBundle
from app.agents.investigator import run_autonomous_investigation
from app.config import Settings
from app.db.duckdb_repo import DuckDBRepo
from app.db.registry import RegionRegistry
from app.db.sqlite_repo import SQLiteRepo
from app.schemas import (
    AuthorityDefinition,
    CreateInvestigationRequest,
    MapCenter,
    RegionConfig,
    SSEEventEnvelope,
    StationMetadata,
)

FORBIDDEN_GEN_KEYS = {"temperature", "top_p", "top_k", "thinking_budget"}


def _build_test_registry() -> RegionRegistry:
    authorities = {
        "instrumentation_maintenance": AuthorityDefinition(
            authority_id="instrumentation_maintenance",
            title="Station Instrumentation & Monitoring Network Maintenance Team",
            jurisdiction="Sensor calibration & telemetry logger maintenance",
        ),
        "municipal_ward_enforcement": AuthorityDefinition(
            authority_id="municipal_ward_enforcement",
            title="Municipal Solid-Waste & Ward Environmental Enforcement (BBMP / ULB)",
            jurisdiction="Open waste burning & ward dust control",
        ),
        "kspcb_industrial_inspectorate": AuthorityDefinition(
            authority_id="kspcb_industrial_inspectorate",
            title="KSPCB Regional Office & Industrial Environmental Inspectorate",
            jurisdiction="Industrial boilers, stacks & chemical plumes",
        ),
        "public_health_advisory": AuthorityDefinition(
            authority_id="public_health_advisory",
            title="KSPCB Central Lab & State Public Health / Air-Quality Advisory Cell",
            jurisdiction="City-wide smog & festival advisories",
        ),
    }
    stations = [
        StationMetadata(
            station_id="ka_blr_peenya",
            name="Peenya",
            city="Bengaluru",
            district="Bengaluru Urban",
            lat=13.0270,
            lon=77.4940,
            zone_type="industrial",
            tier="core",
            authority="KSPCB Regional Office - Peenya & BBMP Dasarahalli Zone",
            local_search_aliases={"en": ["Peenya", "Bengaluru"], "kn": ["ಪೀಣ್ಯ", "ಬೆಂಗಳೂರು"]},
        ),
        StationMetadata(
            station_id="ka_blr_sanegurava",
            name="Sanegurava Halli",
            city="Bengaluru",
            district="Bengaluru Urban",
            lat=12.9910,
            lon=77.5450,
            zone_type="residential",
            tier="core",
            authority="KSPCB Bengaluru",
            local_search_aliases={"en": ["Sanegurava Halli"], "kn": ["ಸಾಣೆಗುರವನಹಳ್ಳಿ"]},
        ),
        StationMetadata(
            station_id="ka_blr_hebbal",
            name="Hebbal",
            city="Bengaluru",
            district="Bengaluru Urban",
            lat=13.0358,
            lon=77.5970,
            zone_type="traffic",
            tier="core",
            authority="KSPCB Bengaluru",
            local_search_aliases={"en": ["Hebbal"], "kn": ["ಹೆಬ್ಬಾಳ"]},
        ),
        StationMetadata(
            station_id="ka_blr_btm",
            name="BTM Layout",
            city="Bengaluru",
            district="Bengaluru Urban",
            lat=12.9135,
            lon=77.5933,
            zone_type="residential",
            tier="core",
            authority="KSPCB Bengaluru",
            local_search_aliases={"en": ["BTM Layout"], "kn": ["ಬಿಟಿಎಂ ಲೇಔಟ್"]},
        ),
        StationMetadata(
            station_id="ka_klb_lbs_nagar",
            name="Lal Bahadur Shastri Nagar",
            city="Kalaburagi",
            district="Kalaburagi",
            lat=17.3297,
            lon=76.8343,
            zone_type="residential",
            tier="core",
            authority="KSPCB Regional Office - Kalaburagi",
            local_search_aliases={"en": ["Kalaburagi"], "kn": ["ಕಲಬುರಗಿ"]},
        ),
    ]
    return RegionRegistry.from_region_config(
        RegionConfig(
            region_id="karnataka",
            display_name="Karnataka Air-Quality Monitoring Network (KSPCB / CPCB)",
            default_center=MapCenter(lat=14.5204, lon=75.7224, zoom=7),
            urban_cluster_radius_km=15.0,
            sparse_neighbor_threshold_km=50.0,
            authorities=authorities,
            stations=stations,
        )
    )


def _seed_scenarios_parquet(tmp_path: Path) -> DuckDBRepo:
    telemetry_pq = tmp_path / "telemetry.parquet"
    anomalies_pq = tmp_path / "anomalies.parquet"

    rows: list[tuple[Any, ...]] = []

    # 1. Scenario AC-01: Hebbal sensor fault on 2025-11-10T08:00:00Z
    # 6 hours flatlined 42.0 -> 999.0 ug/m3 with PM10=62.0 (PM2.5 > PM10), flat gases, clean neighbors
    for h in range(2, 8):
        rows.append(
            (
                "ka_blr_hebbal",
                f"2025-11-10T0{h}:00:00Z",
                42.0,
                78.0,
                24.0,
                6.0,
                0.8,
                22.0,
                23.0,
                58.0,
                2.2,
                270.0,
                0.0,
                450.0,
                "flatlined",
                "seeded_golden",
                42.0,
                14.0,
            )
        )
    rows.append(
        (
            "ka_blr_hebbal",
            "2025-11-10T08:00:00Z",
            999.0,
            62.0,
            24.1,
            6.0,
            0.8,
            22.0,
            24.0,
            55.0,
            2.4,
            270.0,
            0.0,
            520.0,
            "saturated",
            "seeded_golden",
            42.0,
            14.0,
        )
    )
    for nb_id in ("ka_blr_peenya", "ka_blr_sanegurava", "ka_blr_btm"):
        rows.append(
            (
                nb_id,
                "2025-11-10T08:00:00Z",
                35.0,
                68.0,
                20.0,
                5.0,
                0.7,
                25.0,
                24.0,
                55.0,
                2.4,
                270.0,
                0.0,
                520.0,
                "ok",
                "seeded_golden",
                38.0,
                14.0,
            )
        )

    # 2. Scenario AC-02B: Peenya localized spike on 2025-11-14T02:00:00Z with clean urban neighbors
    for idx, h_str in enumerate(
        ("2025-11-13T22:00:00Z", "2025-11-13T23:00:00Z", "2025-11-14T00:00:00Z", "2025-11-14T01:00:00Z")
    ):
        rows.append(
            (
                "ka_blr_peenya",
                h_str,
                48.0 + idx * 12.0,
                88.0 + idx * 14.0,
                25.0,
                8.0,
                0.85,
                18.0,
                21.0,
                62.0,
                2.8,
                292.0,
                0.0,
                360.0,
                "ok",
                "seeded_golden",
                46.0,
                18.0,
            )
        )
    rows.append(
        (
            "ka_blr_peenya",
            "2025-11-14T02:00:00Z",
            248.4,
            318.0,
            58.2,
            31.4,
            2.15,
            19.0,
            20.4,
            64.0,
            2.9,
            292.0,
            0.0,
            340.0,
            "ok",
            "seeded_golden",
            46.0,
            18.5,
        )
    )
    for nb_id, pm_v in (("ka_blr_sanegurava", 36.0), ("ka_blr_hebbal", 39.0), ("ka_blr_btm", 41.0)):
        rows.append(
            (
                nb_id,
                "2025-11-14T02:00:00Z",
                pm_v,
                72.0,
                22.0,
                6.0,
                0.75,
                21.0,
                20.5,
                63.0,
                2.8,
                292.0,
                0.0,
                350.0,
                "ok",
                "seeded_golden",
                40.0,
                15.0,
            )
        )

    # 3. Scenario AC-02A: Multi-station synchronous Bengaluru plume on 2025-11-01T16:00:00Z
    for st_id, pm_v in (
        ("ka_blr_btm", 295.0),
        ("ka_blr_peenya", 260.0),
        ("ka_blr_sanegurava", 275.0),
        ("ka_blr_hebbal", 252.0),
    ):
        rows.append(
            (
                st_id,
                "2025-11-01T15:00:00Z",
                190.0,
                245.0,
                42.0,
                16.0,
                1.6,
                15.0,
                21.0,
                74.0,
                1.8,
                85.0,
                0.0,
                220.0,
                "ok",
                "seeded_golden",
                44.0,
                16.0,
            )
        )
        rows.append(
            (
                st_id,
                "2025-11-01T16:00:00Z",
                pm_v,
                pm_v / 0.8,
                50.0,
                21.0,
                1.95,
                14.0,
                20.5,
                76.0,
                1.6,
                85.0,
                0.0,
                205.0,
                "ok",
                "seeded_golden",
                44.0,
                16.0,
            )
        )

    # 4. Scenario AC-06 / EX-02 / EX-03: Isolated Kalaburagi high-RH dawn mist (> 400 km from Bengaluru)
    for h_str, pm_v in (
        ("2025-12-05T00:00:00Z", 52.0),
        ("2025-12-05T01:00:00Z", 142.0),
    ):
        rows.append(
            (
                "ka_klb_lbs_nagar",
                h_str,
                pm_v,
                230.0 if pm_v > 100 else 95.0,
                16.0,
                4.5,
                0.55,
                18.0,
                15.2,
                95.0,
                0.6,
                45.0,
                0.0,
                140.0,
                "ok",
                "seeded_golden",
                44.0,
                14.0,
            )
        )
    # Active Bengaluru station > 450 km away so nearest_active_km > 50 km
    rows.append(
        (
            "ka_blr_peenya",
            "2025-12-05T01:00:00Z",
            38.0,
            70.0,
            20.0,
            5.0,
            0.7,
            20.0,
            18.0,
            68.0,
            1.8,
            90.0,
            0.0,
            320.0,
            "ok",
            "seeded_golden",
            44.0,
            15.0,
        )
    )

    conn = duckdb.connect(":memory:")
    conn.execute("SET TimeZone = 'UTC';")
    conn.execute(
        """
        CREATE TABLE t_src (
            station_id VARCHAR, ts TIMESTAMPTZ, pm25 DOUBLE, pm10 DOUBLE,
            no2 DOUBLE, so2 DOUBLE, co DOUBLE, o3 DOUBLE,
            temp_c DOUBLE, rh_pct DOUBLE, wind_speed_ms DOUBLE, wind_dir_deg DOUBLE,
            precip_mm DOUBLE, blh_m DOUBLE, sensor_status VARCHAR, data_source VARCHAR,
            baseline_pm25_median DOUBLE, baseline_pm25_iqr DOUBLE
        );
        """
    )
    conn.executemany(
        "INSERT INTO t_src VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.execute(f"COPY t_src TO '{telemetry_pq}' (FORMAT PARQUET);")
    conn.execute(
        f"""
        COPY (
            SELECT
                'anom_ka_blr_peenya_20251114T0200Z' AS anomaly_id,
                'ka_blr_peenya' AS station_id,
                'pm25' AS pollutant,
                TIMESTAMPTZ '2025-11-13 23:00:00+00' AS onset_ts,
                TIMESTAMPTZ '2025-11-14 02:00:00+00' AS peak_ts,
                TIMESTAMPTZ '2025-11-14 04:00:00+00' AS end_ts,
                5 AS duration_hours,
                248.4 AS peak_value,
                46.0 AS baseline_value,
                8.42 AS z_score,
                0.98 AS anomaly_probability,
                'extreme' AS severity,
                'timesfm_bq' AS detector_source,
                0.78 AS pm25_pm10_ratio,
                64.0 AS rh_at_peak,
                2.9 AS wind_speed_at_peak,
                292.0 AS wind_dir_at_peak,
                340.0 AS blh_at_peak,
                '[]' AS pre_sanity_flags
        ) TO '{anomalies_pq}' (FORMAT PARQUET);
        """
    )
    conn.close()
    return DuckDBRepo(telemetry_pq, anomalies_pq)


async def _empty_corroborator(**kwargs: Any) -> dict[str, Any]:
    return {
        "citations": [],
        "channel_steps": [
            {
                "step_id": "step_ext",
                "phase": "corroboration_web",
                "tool_name": "web_news_search",
                "status": "completed",
                "title": "EN + KN News & Blogs",
                "summary": "0 verified items matched window.",
                "language_scope": ["en", "kn"],
                "citations_found": 0,
                "temporal_dropped_count": 0,
                "metrics": {},
            }
        ],
        "temporal_dropped_count": 0,
        "warnings": [],
        "summaries": {},
    }


# ---------------------------------------------------------------------------
# 1. AC-01: Sensor Fault Early Detection, Pivot & Non-Blame
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac01_sensor_fault_early_pivot_and_instrumentation_routing(tmp_path: Path) -> None:
    duck_repo = _seed_scenarios_parquet(tmp_path)
    sqlite_repo = SQLiteRepo(":memory:")
    reg = _build_test_registry()
    offline_settings = Settings(GEMINI_API_KEY="")

    emitted: list[SSEEventEnvelope] = []
    corrob_called = {"flag": False}

    async def spy_corroborator(**kwargs: Any) -> dict[str, Any]:
        corrob_called["flag"] = True
        return await _empty_corroborator(**kwargs)

    dossier = await run_autonomous_investigation(
        investigation_id="inv_ac01_fault",
        req=CreateInvestigationRequest(
            station_id="ka_blr_hebbal",
            pollutant="pm25",
            operating_mode="past_date",
            anchor_ts="2025-11-10T08:00:00Z",
        ),
        registry=reg,
        duckdb_repo=duck_repo,
        sqlite_repo=sqlite_repo,
        emit_event=emitted.append,
        settings=offline_settings,
        external_corroborator=spy_corroborator,
    )

    # Measurement step ran FIRST before any spatial/external steps
    research_steps = [e.payload for e in emitted if e.event_type == "research_step"]
    assert research_steps[0]["phase"] == "measurement"
    assert research_steps[0]["tool_name"] == "inspect_measurement_integrity"

    # External corroborator was suppressed by BR-02 Measurement-First Gate!
    assert corrob_called["flag"] is False

    # Explicit pivot toward sensor_fault emitted and persisted
    pivot_events = [e.payload for e in emitted if e.event_type == "direction_pivot"]
    assert len(pivot_events) >= 1
    assert pivot_events[0]["to_hypothesis"] == "sensor_fault"

    # Final dossier routes to instrumentation_maintenance without blaming external sources
    assert dossier.dominant_hypothesis == "sensor_fault"
    assert dossier.authority_recommendation.authority_id == "instrumentation_maintenance"
    assert "Suppressed" in dossier.headline_conclusion or "Instrumentation" in dossier.headline_conclusion
    assert any("calibration" in q.lower() or "inlet" in q.lower() for q in dossier.unresolved_questions)

    duck_repo.close()


# ---------------------------------------------------------------------------
# 2. AC-02: Contrasting Multi-Station Regional Plume vs Localized Upwind Pivot
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac02_contrasting_regional_plume_vs_localized_spatial_pivot(tmp_path: Path) -> None:
    duck_repo = _seed_scenarios_parquet(tmp_path)
    sqlite_repo = SQLiteRepo(":memory:")
    reg = _build_test_registry()
    offline_settings = Settings(GEMINI_API_KEY="")

    # Case A: Synchronous multi-station Bengaluru spike -> regional_or_festival_plume
    dossier_regional = await run_autonomous_investigation(
        investigation_id="inv_ac02_regional",
        req=CreateInvestigationRequest(
            station_id="ka_blr_btm",
            pollutant="pm25",
            operating_mode="past_date",
            anchor_ts="2025-11-01T16:00:00Z",
        ),
        registry=reg,
        duckdb_repo=duck_repo,
        sqlite_repo=sqlite_repo,
        settings=offline_settings,
        external_corroborator=_empty_corroborator,
    )
    assert dossier_regional.dominant_hypothesis == "regional_or_festival_plume"
    assert dossier_regional.authority_recommendation.authority_id == "public_health_advisory"
    assert not any(p.to_hypothesis == "localized_upwind_source" for p in dossier_regional.direction_pivots)

    # Case B: Exact same agent engine on localized Peenya spike with clean urban neighbors (< 15 km)
    emitted_local: list[SSEEventEnvelope] = []
    dossier_local = await run_autonomous_investigation(
        investigation_id="inv_ac02_local",
        req=CreateInvestigationRequest(
            station_id="ka_blr_peenya",
            anomaly_id="anom_ka_blr_peenya_20251114T0200Z",
            pollutant="pm25",
            operating_mode="strict_replay",
            anchor_ts="2025-11-14T02:00:00Z",
        ),
        registry=reg,
        duckdb_repo=duck_repo,
        sqlite_repo=sqlite_repo,
        emit_event=emitted_local.append,
        settings=offline_settings,
        external_corroborator=_empty_corroborator,
    )

    assert dossier_local.dominant_hypothesis == "localized_upwind_source"
    assert dossier_local.authority_recommendation.authority_id == "kspcb_industrial_inspectorate"
    assert any(
        p.from_hypothesis == "regional_or_festival_plume"
        and p.to_hypothesis == "localized_upwind_source"
        and p.trigger_source == "analyze_spatial_neighbors_and_wind"
        for p in dossier_local.direction_pivots
    )
    assert any(e.event_type == "direction_pivot" for e in emitted_local)

    duck_repo.close()


# ---------------------------------------------------------------------------
# 3. AC-06 + EX-02 + EX-03: Silent Sparse-District High-RH Epistemic Humility
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac06_silent_sparse_district_epistemic_humility(tmp_path: Path) -> None:
    duck_repo = _seed_scenarios_parquet(tmp_path)
    sqlite_repo = SQLiteRepo(":memory:")
    reg = _build_test_registry()
    offline_settings = Settings(GEMINI_API_KEY="")

    dossier = await run_autonomous_investigation(
        investigation_id="inv_ac06_klb",
        req=CreateInvestigationRequest(
            station_id="ka_klb_lbs_nagar",
            pollutant="pm25",
            operating_mode="past_date",
            anchor_ts="2025-12-05T01:00:00Z",
        ),
        registry=reg,
        duckdb_repo=duck_repo,
        sqlite_repo=sqlite_repo,
        settings=offline_settings,
        external_corroborator=_empty_corroborator,
    )

    # EX-02: Kalaburagi nearest active station > 50 km -> sparse district guard active
    assert dossier.spatial_summary["is_sparse_district"] is True
    assert dossier.spatial_summary["regional_plume_disconfirmed"] is False

    # EX-03 & AC-06: High-RH (95%) mist identified, low/ambiguous certainty, zero fabricated external citations
    assert dossier.dominant_hypothesis == "humidity_inversion_artifact"
    assert dossier.certainty_level == "low_ambiguous"
    ext_cits = [
        c for c in dossier.citations if c.source_type not in ("telemetry", "weather", "precedent")
    ]
    assert ext_cits == []
    assert len(dossier.unresolved_questions) >= 2
    joined_q = " ".join(dossier.unresolved_questions).lower()
    assert "blind spot" in joined_q or "50 km" in joined_q
    assert "zero verified" in joined_q or "silent" in joined_q

    duck_repo.close()


# ---------------------------------------------------------------------------
# 4. Live Gemini 4 Neon->Hydrogen Fallback + Decision 1 SDK Wiring + Pinning
# ---------------------------------------------------------------------------


class _FakeQuotaError(Exception):
    def __init__(self, message: str = "429 RESOURCE_EXHAUSTED: Paid tier required for gemini-4-neon") -> None:
        super().__init__(message)
        self.code = 429


@pytest.mark.asyncio
async def test_live_gemini4_neon_fallback_streaming_decision1_and_casebook_pin(
    tmp_path: Path,
) -> None:
    duck_repo = _seed_scenarios_parquet(tmp_path)
    sqlite_repo = SQLiteRepo(":memory:")
    reg = _build_test_registry()
    live_settings = Settings(GEMINI_API_KEY="fake-live-key")

    interaction_calls: list[dict[str, Any]] = []
    decision_calls: list[dict[str, Any]] = []

    class FakeV1Interactions:
        def __init__(self) -> None:
            self._turn = 0

        def create(self, **kwargs: Any) -> Any:
            interaction_calls.append(kwargs)
            # Simulate HTTP 429 on gemini-4-neon so automatic fallback to gemini-4-hydrogen triggers!
            if kwargs.get("model") == "gemini-4-neon":
                raise _FakeQuotaError()

            self._turn += 1
            if not kwargs.get("stream", False):
                # Final structured JSON synthesis turn
                synth_json = json.dumps(
                    {
                        "headline_conclusion": "Approximate Cause: Localized Nocturnal Industrial Boiler Plume in Peenya",
                        "executive_summary_markdown": "Corroborated localized Peenya industrial spike [C1], [C2], [C3].",
                        "certainty_level": "high",
                        "hypothesis_notes": [
                            {
                                "hypothesis_id": "localized_upwind_source",
                                "supporting_evidence": ["Clean upwind urban stations [C2] and Kannada report [C3]."],
                                "contradicting_evidence": [],
                                "citation_ids": ["C1", "C2", "C3", "HALLUCINATED_C99"],
                            }
                        ],
                        "unresolved_questions": ["Verify Peenya Phase-II stack OCEMS logs at 02:00 UTC."],
                        "authority_rationale": "Peenya industrial corridor falls under KSPCB Regional Office.",
                        "recommended_actions": ["Inspect WNW upwind industrial units."],
                    }
                )
                return {"id": "v1_int_final_004", "output_text": synth_json}

            if self._turn == 1:
                return [
                    {"event_type": "interaction.created", "interaction": {"id": "v1_int_turn_001", "status": "in_progress"}},
                    {
                        "event_type": "step.delta",
                        "index": 0,
                        "delta": {
                            "type": "thought_summary",
                            "content": {"type": "text", "text": "Checking Peenya telemetry gate first..."},
                        },
                    },
                    {
                        "event_type": "step.start",
                        "index": 1,
                        "step": {"type": "function_call", "id": "fc_1", "name": "inspect_measurement_integrity", "arguments": {}},
                    },
                    {
                        "event_type": "step.delta",
                        "index": 1,
                        "delta": {"type": "arguments_delta", "arguments": '{"window_hours_before": 6}'},
                    },
                    {"event_type": "interaction.completed", "interaction": {"id": "v1_int_turn_001", "status": "requires_action"}},
                ]

            if self._turn == 2:
                return [
                    {"event_type": "interaction.created", "interaction": {"id": "v1_int_turn_002", "status": "in_progress"}},
                    {
                        "event_type": "step.start",
                        "index": 0,
                        "step": {
                            "type": "function_call",
                            "id": "fc_2",
                            "name": "analyze_spatial_neighbors_and_wind",
                            "arguments": {"radius_km": 25.0},
                        },
                    },
                    {
                        "event_type": "step.start",
                        "index": 1,
                        "step": {
                            "type": "function_call",
                            "id": "fc_3",
                            "name": "corroborate_external_sources",
                            "arguments": {
                                "focus_queries_en": ["Peenya industrial smoke"],
                                "focus_queries_kn": ["ಪೀಣ್ಯ ಹೊಗೆ"],
                                "source_focus": "localized_industrial_or_ward",
                            },
                        },
                    },
                    {"event_type": "interaction.completed", "interaction": {"id": "v1_int_turn_002", "status": "requires_action"}},
                ]

            return [
                {"event_type": "interaction.created", "interaction": {"id": "v1_int_turn_003", "status": "in_progress"}},
                {"event_type": "interaction.completed", "interaction": {"id": "v1_int_turn_003", "status": "completed"}},
            ]

    class FakeV1Client:
        def __init__(self) -> None:
            self.interactions = FakeV1Interactions()

    class FakeV1BetaDecisions:
        def create(self, **kwargs: Any) -> Any:
            decision_calls.append(kwargs)
            inp = kwargs["input"]
            if "Spatial & Wind Expansion" not in inp:
                # post_measurement: regional leads initially
                probs = {
                    "sensor_fault": 0.04,
                    "humidity_inversion_artifact": 0.10,
                    "localized_upwind_source": 0.36,
                    "regional_or_festival_plume": 0.45,
                    "routine_diurnal_traffic": 0.05,
                }
                choice = "regional_or_festival_plume"
                auth = "public_health_advisory"
            else:
                # post_spatial & final: clean urban neighbors flip choice to localized_upwind_source
                probs = {
                    "sensor_fault": 0.03,
                    "humidity_inversion_artifact": 0.07,
                    "localized_upwind_source": 0.81,
                    "regional_or_festival_plume": 0.05,
                    "routine_diurnal_traffic": 0.04,
                }
                choice = "localized_upwind_source"
                auth = "kspcb_industrial_inspectorate"
            return {
                "answers": {
                    "dominant_hypothesis": {"type": "choice", "choice": choice, "confidence": max(probs.values()), "probabilities": probs},
                    "recommended_authority": {"type": "choice", "choice": auth, "confidence": 0.91, "probabilities": {auth: 0.91}},
                    "support_sensor_fault": {"type": "noul", "noul": 0.04, "confidence": 0.96},
                    "support_humidity_inversion": {"type": "noul", "noul": 0.18, "confidence": 0.82},
                    "support_localized_source": {"type": "noul", "noul": 0.92, "confidence": 0.92},
                    "support_regional_plume": {"type": "noul", "noul": 0.08, "confidence": 0.92},
                    "support_routine_traffic": {"type": "noul", "noul": 0.09, "confidence": 0.91},
                }
            }

    class FakeV1BetaClient:
        def __init__(self) -> None:
            self.decisions = FakeV1BetaDecisions()

    async def fake_kn_corroborator(**kwargs: Any) -> dict[str, Any]:
        return {
            "citations": [
                {
                    "citation_id": "C_KN",
                    "source_type": "news",
                    "title": "ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ರಾತ್ರಿ ದಟ್ಟ ಹೊಗೆ",
                    "url": "https://prajavani.example.com/peenya-smoke-0130z",
                    "published_at": "2025-11-14T01:30:00Z",
                    "language": "kn",
                    "snippet": "Kannada report corroborating nocturnal industrial smoke in Peenya.",
                    "spatial_relevance": "1.2 km WNW upwind of Peenya",
                }
            ],
            "channel_steps": [
                {
                    "step_id": "step_kn",
                    "phase": "corroboration_web",
                    "tool_name": "web_news_search",
                    "status": "completed",
                    "title": "EN + KN News Websites & Blogs",
                    "summary": "1 verified Kannada report matched.",
                    "language_scope": ["en", "kn"],
                    "citations_found": 1,
                    "temporal_dropped_count": 1,
                    "metrics": {},
                }
            ],
            "temporal_dropped_count": 1,
            "warnings": [],
            "summaries": {"web": "Kannada report matched."},
        }

    emitted: list[SSEEventEnvelope] = []
    bundle = GeminiClientBundle(
        v1_client=FakeV1Client(),
        v1beta_client=FakeV1BetaClient(),
        lead_model="gemini-4-neon",
        fallback_model="gemini-4-hydrogen",
        subagent_model="gemini-4-hydrogen",
        decision_model="gemini-decision-1",
    )

    dossier = await run_autonomous_investigation(
        investigation_id="inv_live_sdk_01",
        req=CreateInvestigationRequest(
            station_id="ka_blr_peenya",
            anomaly_id="anom_ka_blr_peenya_20251114T0200Z",
            pollutant="pm25",
            operating_mode="strict_replay",
            anchor_ts="2025-11-14T02:00:00Z",
        ),
        registry=reg,
        duckdb_repo=duck_repo,
        sqlite_repo=sqlite_repo,
        emit_event=emitted.append,
        settings=live_settings,
        gemini_clients=bundle,
        external_corroborator=fake_kn_corroborator,
    )

    # 1. Verify Neon -> Hydrogen fallback & zero forbidden sampling params across ALL calls
    assert interaction_calls[0]["model"] == "gemini-4-neon"
    assert interaction_calls[1]["model"] == "gemini-4-hydrogen"
    for call in interaction_calls:
        assert FORBIDDEN_GEN_KEYS.isdisjoint(set(call.get("generation_config", {}).keys()))

    # 2. Verify previous_interaction_id continuation re-specified system_instruction, generation_config & tools
    turn2_call = next(c for c in interaction_calls if c.get("previous_interaction_id") == "v1_int_turn_001")
    assert "tools" in turn2_call and len(turn2_call["tools"]) == 5
    assert turn2_call.get("system_instruction")
    assert turn2_call["input"][0]["type"] == "function_result"
    assert turn2_call["input"][0]["call_id"] == "fc_1"

    # 3. Verify gemini-decision-1 was called on v1beta at post_measurement, post_spatial, and final
    assert len(decision_calls) == 3
    assert all(dc["model"] == "gemini-decision-1" for dc in decision_calls)

    # 4. Verify SSE stream emitted all expected event types including thinking_delta & direction_pivot
    event_types = [e.event_type for e in emitted]
    for expected_ev in (
        "run_started",
        "thinking_delta",
        "research_step",
        "hypothesis_scores",
        "direction_pivot",
        "dossier_ready",
    ):
        assert expected_ev in event_types

    # 5. Verify NFR-AUDIT-01 stripped unverified HALLUCINATED_C99 citation ID while keeping Kannada C3
    lead_eval = next(h for h in dossier.hypotheses if h.hypothesis_id == "localized_upwind_source")
    assert "HALLUCINATED_C99" not in lead_eval.citation_ids
    assert "C3" in lead_eval.citation_ids
    assert any(c.language == "kn" and "ಪೀಣ್ಯ" in c.title for c in dossier.citations)

    # 6. Verify FR-AGNT-05 lead_interaction_id & AC-03 agent_inferred -> curated pinning in SQLite
    saved_inv = sqlite_repo.get_investigation("inv_live_sdk_01")
    assert saved_inv is not None
    assert saved_inv["status"] == "completed"
    assert saved_inv["lead_model_used"] == "gemini-4-hydrogen"
    assert saved_inv["lead_interaction_id"] == "v1_int_final_004"
    assert saved_inv["provenance_tier"] == "agent_inferred"

    prec_before = sqlite_repo.get_precedent("prec_inv_live_sdk_01")
    assert prec_before is not None
    assert prec_before["provenance_tier"] == "agent_inferred"

    pin_res = sqlite_repo.pin_investigation("inv_live_sdk_01", curator_note="Confirmed KSPCB log")
    assert pin_res.provenance_tier == "curated"
    prec_after = sqlite_repo.get_precedent("prec_inv_live_sdk_01")
    assert prec_after is not None and prec_after["provenance_tier"] == "curated"

    duck_repo.close()
