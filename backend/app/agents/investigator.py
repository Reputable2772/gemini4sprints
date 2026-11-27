"""Autonomous streaming Lead Investigator loop & SSE event emitter (`investigator.py`).

Implements ARCHITECTURE.md Sections 6, 8, and 9:
- Uses ``gemini-4-neon`` (with automatic fallback to ``gemini-4-hydrogen``) via GA ``v1``
  ``client.interactions.create(..., stream=True)`` and ``previous_interaction_id`` statefulness
  (re-specifying interaction-scoped ``tools``, ``system_instruction``, and ``generation_config``).
- Enforces ``BR-02`` Measurement-First Gate before external attribution.
- Calibrates 5 competing hypotheses and 4 reviewing authorities via ``gemini-decision-1``
  (``v1beta`` ``client.decisions.create``) at ``post_measurement``, ``post_spatial``, and ``final``.
- Streams ``run_started``, ``thinking_delta``, ``research_step``, ``hypothesis_scores``,
  ``direction_pivot``, and ``dossier_ready`` / ``run_error`` SSE events.
- Persists ``lead_interaction_id`` + ``agent_inferred`` precedent in SQLite ``casebook.db``.
- Gracefully executes a transparent rule-grounded offline investigation with explicit
  ``tool_warnings`` when ``GEMINI_API_KEY`` is unset so local/CI evaluations always succeed.
"""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agents.decision_scorer import (
    detect_score_pivot,
    score_hypotheses_and_authority,
)
from app.agents.gemini_client import (
    GeminiClientBundle,
    build_gemini_clients,
    create_lead_interaction_turn,
    stream_lead_interaction_events,
)
from app.agents.prompts import build_lead_system_instruction
from app.agents.subagents import run_parallel_corroboration_subagents
from app.config import Settings, get_settings
from app.db.duckdb_repo import DuckDBRepo
from app.db.registry import RegionRegistry
from app.db.sqlite_repo import SQLiteRepo
from app.schemas import (
    ALL_HYPOTHESIS_IDS,
    HYPOTHESIS_LABELS,
    IST_TZ,
    AuthorityId,
    AuthorityRecommendation,
    BaselineCurvePoint,
    CitationItem,
    CreateInvestigationRequest,
    DirectionPivotPayload,
    DossierReadyPayload,
    HypothesisCheckpointSnapshot,
    HypothesisEvaluation,
    HypothesisId,
    HypothesisScoresPayload,
    InvestigationDossier,
    RegionConfig,
    ResearchStepPayload,
    RunErrorPayload,
    RunStartedPayload,
    SSEEventEnvelope,
    SSEEventType,
    StationMetadata,
    StructuredThoughtStep,
    ThinkingDeltaPayload,
    format_utc_ts,
    infer_karnataka_season,
    now_utc,
    now_utc_iso,
    parse_utc_ts,
)
from app.tools import (
    TemporalFence,
    analyze_spatial_neighbors_and_wind,
    build_lead_investigator_tools,
    format_utc_iso,
    inspect_measurement_integrity,
    search_precedent_casebook,
)

logger = logging.getLogger(__name__)


class _LLMHypothesisItem(BaseModel):
    hypothesis_id: HypothesisId
    supporting_evidence: list[str] = Field(default_factory=list)
    contradicting_evidence: list[str] = Field(default_factory=list)
    citation_ids: list[str] = Field(default_factory=list)


class _LLMDossierSynthesis(BaseModel):
    """Strict JSON schema for final Gemini 4 synthesis (free of bare untyped dict fields)."""

    headline_conclusion: str
    executive_summary_markdown: str
    certainty_level: Literal["high", "moderate", "low_ambiguous"]
    hypothesis_notes: list[_LLMHypothesisItem] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    authority_rationale: str
    recommended_actions: list[str] = Field(default_factory=list)


def _sanitize_error_message(exc: BaseException, api_key: str) -> str:
    msg = f"{type(exc).__name__}: {exc}"
    if api_key and len(api_key) >= 4:
        msg = msg.replace(api_key, "[REDACTED]")
    return msg[:400]


def _extract_thought_delta_text(delta: Any) -> str:
    content = getattr(delta, "content", None)
    if content is None and isinstance(delta, dict):
        content = delta.get("content")
    if content is not None:
        text = getattr(content, "text", None)
        if text is None and isinstance(content, dict):
            text = content.get("text")
        if isinstance(text, str):
            return text
    direct_text = getattr(delta, "text", None)
    if direct_text is None and isinstance(delta, dict):
        direct_text = delta.get("text")
    return direct_text if isinstance(direct_text, str) else ""


def _build_default_hypothesis_evaluations(
    *,
    final_scores: HypothesisScoresPayload,
    pivots: list[DirectionPivotPayload],
    measurement_summary: dict[str, Any],
    spatial_summary: dict[str, Any],
    matched_precedents: list[dict[str, Any]],
    citations: list[CitationItem],
    llm_notes: dict[HypothesisId, _LLMHypothesisItem] | None = None,
) -> list[HypothesisEvaluation]:
    """Assemble all 5 ``HypothesisEvaluation`` items ranked by ``probability DESC``."""
    valid_cit_ids = {c.citation_id for c in citations}
    meas_cit_id = "C1" if "C1" in valid_cit_ids else (citations[0].citation_id if citations else None)
    spat_cit_id = "C2" if "C2" in valid_cit_ids else meas_cit_id
    ext_cit_ids = [
        c.citation_id
        for c in citations
        if c.source_type not in ("telemetry", "weather", "precedent")
    ]
    prec_cit_ids = [c.citation_id for c in citations if c.source_type == "precedent"]
    pivoted_from = {p.from_hypothesis for p in pivots}

    ranked_ids = sorted(
        ALL_HYPOTHESIS_IDS,
        key=lambda h: final_scores.probabilities.get(h, 0.0),
        reverse=True,
    )

    evaluations: list[HypothesisEvaluation] = []
    for idx, h_id in enumerate(ranked_ids):
        prob = round(float(final_scores.probabilities.get(h_id, 0.0)), 4)
        indep = round(float(final_scores.independent_support.get(h_id, 0.05)), 4)

        if idx == 0 or h_id == final_scores.dominant_hypothesis:
            status: Literal["leading", "plausible", "downgraded", "ruled_out"] = "leading"
        elif h_id in pivoted_from:
            status = "downgraded"
        elif prob >= 0.15 or indep >= 0.35:
            status = "plausible"
        elif prob >= 0.05:
            status = "downgraded"
        else:
            status = "ruled_out"

        note = (llm_notes or {}).get(h_id)
        if note and (note.supporting_evidence or note.contradicting_evidence):
            sup = list(note.supporting_evidence)
            con = list(note.contradicting_evidence)
            c_ids = [cid for cid in note.citation_ids if cid in valid_cit_ids]
        else:
            sup, con, c_ids = _deterministic_hypothesis_evidence(
                h_id=h_id,
                measurement_summary=measurement_summary,
                spatial_summary=spatial_summary,
                matched_precedents=matched_precedents,
                meas_cit_id=meas_cit_id,
                spat_cit_id=spat_cit_id,
                prec_cit_ids=prec_cit_ids,
                ext_cit_ids=ext_cit_ids,
            )

        evaluations.append(
            HypothesisEvaluation(
                hypothesis_id=h_id,
                label=HYPOTHESIS_LABELS[h_id],
                probability=prob,
                independent_support=indep,
                status=status,
                supporting_evidence=sup,
                contradicting_evidence=con,
                citation_ids=c_ids,
            )
        )
    return evaluations


def _deterministic_hypothesis_evidence(
    *,
    h_id: HypothesisId,
    measurement_summary: dict[str, Any],
    spatial_summary: dict[str, Any],
    matched_precedents: list[dict[str, Any]],
    meas_cit_id: str | None,
    spat_cit_id: str | None,
    prec_cit_ids: list[str],
    ext_cit_ids: list[str],
) -> tuple[list[str], list[str], list[str]]:
    sup: list[str] = []
    con: list[str] = []
    c_ids: list[str] = []

    def _add_cit(cid: str | None) -> None:
        if cid and cid not in c_ids:
            c_ids.append(cid)

    hard_fault = bool(measurement_summary.get("hard_sensor_fault"))
    ratio = measurement_summary.get("pm25_pm10_ratio")
    rh = measurement_summary.get("rh_pct")
    blh = measurement_summary.get("blh_m")
    gas_surge = bool(measurement_summary.get("combustion_gas_surge"))
    z_score = measurement_summary.get("diurnal_z_score")
    reg_dis = bool(spatial_summary.get("regional_plume_disconfirmed"))
    multi_st = bool(spatial_summary.get("multi_station_corroborated"))
    is_sparse = bool(spatial_summary.get("is_sparse_district"))

    if h_id == "sensor_fault":
        if hard_fault:
            sup.append(
                f"Telemetry gate flagged sensor fault ({', '.join(measurement_summary.get('flags') or [])}; "
                f"status={measurement_summary.get('sensor_status')}, flatline={measurement_summary.get('flatline_hours')}h)."
            )
            _add_cit(meas_cit_id)
        else:
            con.append(
                f"Channel status `{measurement_summary.get('sensor_status')}` passed physical plausibility "
                f"(PM2.5/PM10={ratio}, flatline={measurement_summary.get('flatline_hours')}h)."
            )
            _add_cit(meas_cit_id)

    elif h_id == "humidity_inversion_artifact":
        if measurement_summary.get("hygroscopic_mist_flag"):
            sup.append(f"Relative humidity reached {rh}% (>= 90% hygroscopic optical scattering threshold).")
            _add_cit(meas_cit_id)
        else:
            con.append(f"Relative humidity ({rh}%) is below the >= 90% mist optical artifact regime.")
            _add_cit(meas_cit_id)
        if measurement_summary.get("shallow_inversion_flag"):
            sup.append(f"Shallow boundary-layer height ({blh} m < 250 m) traps near-surface aerosols.")
            _add_cit(spat_cit_id)
        if gas_surge:
            con.append("Co-located combustion gases surged alongside PM2.5, pointing beyond pure mist.")

    elif h_id == "localized_upwind_source":
        if not hard_fault and reg_dis:
            sup.append(
                f"Nearby/upwind urban stations remained clean under {spatial_summary.get('wind_cardinal')} wind "
                f"({spatial_summary.get('wind_speed_ms')} m/s), isolating the plume locally."
            )
            _add_cit(spat_cit_id)
        if not hard_fault and gas_surge:
            sup.append(f"Combustion gas co-movement with PM2.5/PM10={ratio} supports active local emission.")
            _add_cit(meas_cit_id)
        if ext_cit_ids and not multi_st:
            sup.append(f"Corroborated by {len(ext_cit_ids)} temporally-gated external item(s).")
            for ec in ext_cit_ids[:2]:
                _add_cit(ec)
        if hard_fault:
            con.append("Telemetry corruption flags supersede ambient emission attribution (BR-02).")
            _add_cit(meas_cit_id)
        elif multi_st:
            con.append("Multiple neighboring stations spiked synchronously, indicating a broader plume.")
            _add_cit(spat_cit_id)
        elif not ext_cit_ids:
            con.append("No verified open-source media or regulatory notice named a specific point emitter.")

    elif h_id == "regional_or_festival_plume":
        if multi_st:
            sup.append("Synchronous/lagged particulate increases observed across multiple Karnataka stations.")
            _add_cit(spat_cit_id)
            for ec in ext_cit_ids[:2]:
                _add_cit(ec)
        elif reg_dis:
            con.append(
                f"Clean neighboring/upwind stations ({spatial_summary.get('urban_clean_count', 0)} clean within "
                "urban cluster) disconfirm a city-wide plume (BR-03)."
            )
            _add_cit(spat_cit_id)
        elif is_sparse:
            sup.append(
                f"Nearest active station is {spatial_summary.get('nearest_active_km')} km away (> 50 km); "
                "city-scale plume cannot be ruled out from distant stations (EX-02)."
            )
            _add_cit(spat_cit_id)
        if prec_cit_ids and any(
            p.get("dominant_hypothesis") == "regional_or_festival_plume" for p in matched_precedents
        ):
            sup.append("Matches historical seasonal/festival precedent signature in casebook.")
            _add_cit(prec_cit_ids[0])

    elif h_id == "routine_diurnal_traffic":
        if measurement_summary.get("is_routine_diurnal"):
            sup.append(f"Reading sits within normal diurnal envelope (z_score={z_score} < 2.2).")
            _add_cit(meas_cit_id)
        else:
            con.append(f"Magnitude exceeds routine rush-hour/seasonal baseline (z_score={z_score}).")
            _add_cit(meas_cit_id)

    return sup, con, c_ids


_PLAIN_HYPOTHESIS_NAMES: dict[HypothesisId, str] = {
    "localized_upwind_source": "Local Factory, Waste Burning, or Dust Upwind",
    "regional_or_festival_plume": "City-Wide Smoke & Regional Plume",
    "humidity_inversion_artifact": "Morning Fog, Mist, or Trapped Air",
    "routine_diurnal_traffic": "Routine Rush-Hour Traffic",
    "sensor_fault": "Broken or Drifting Sensor",
}

_CHECKPOINT_DEFS: tuple[tuple[Literal[1, 2, 3], str, str], ...] = (
    (1, "post_measurement", "1. Initial"),
    (2, "post_spatial", "2. Wind Check"),
    (3, "final", "3. Final"),
)


def _build_checkpoint_history(
    recorded_checkpoints: dict[str, tuple[HypothesisScoresPayload, bool]],
    final_scores: HypothesisScoresPayload,
    pivots: list[DirectionPivotPayload],
) -> list[HypothesisCheckpointSnapshot]:
    """Assemble ordered 3-step `HypothesisCheckpointSnapshot` list with integer percentage-point deltas."""
    snapshots: list[HypothesisCheckpointSnapshot] = []
    prev_probs: dict[HypothesisId, float] | None = None
    any_pivot = bool(pivots)

    for step_idx, cp_id, short_label in _CHECKPOINT_DEFS:
        entry = recorded_checkpoints.get(cp_id)
        if entry is not None:
            scores_obj, pivot_active = entry
        else:
            scores_obj = final_scores
            pivot_active = any_pivot if step_idx == 3 else False

        probs: dict[HypothesisId, float] = {
            h: round(float(scores_obj.probabilities.get(h, 0.0)), 4)
            for h in ALL_HYPOTHESIS_IDS
        }
        if prev_probs is None:
            deltas_pct = {h: 0 for h in ALL_HYPOTHESIS_IDS}
        else:
            deltas_pct = {
                h: round(probs[h] * 100) - round(prev_probs[h] * 100)
                for h in ALL_HYPOTHESIS_IDS
            }

        snapshots.append(
            HypothesisCheckpointSnapshot(
                step_index=step_idx,
                checkpoint_id=cp_id,
                short_label=short_label,
                probabilities=probs,
                deltas_pct=deltas_pct,
                pivot_triggered=bool(pivot_active),
            )
        )
        prev_probs = probs

    return snapshots


def _format_prob_shift(
    prev_probs: dict[HypothesisId, float],
    curr_probs: dict[HypothesisId, float],
) -> str:
    """Format concise plain-spoken probability shift string between two checkpoints."""
    ranked_moves = sorted(
        ALL_HYPOTHESIS_IDS,
        key=lambda h: abs(round(curr_probs[h] * 100) - round(prev_probs[h] * 100)),
        reverse=True,
    )
    parts: list[str] = []
    for h in ranked_moves[:2]:
        p_old = round(prev_probs[h] * 100)
        p_new = round(curr_probs[h] * 100)
        if p_old != p_new:
            parts.append(f"{_PLAIN_HYPOTHESIS_NAMES[h]} {p_old}% → {p_new}%")
    if parts:
        return " · ".join(parts)
    dom = max(ALL_HYPOTHESIS_IDS, key=lambda h: curr_probs[h])
    return f"{_PLAIN_HYPOTHESIS_NAMES[dom]} steady at {round(curr_probs[dom] * 100)}%"


def _build_structured_thought_steps(
    *,
    station: StationMetadata,
    fence: TemporalFence,
    measurement_summary: dict[str, Any],
    spatial_summary: dict[str, Any],
    matched_precedents: list[dict[str, Any]],
    citations: list[CitationItem],
    checkpoint_history: list[HypothesisCheckpointSnapshot],
    certainty_level: str,
) -> list[StructuredThoughtStep]:
    """Synthesize plain-spoken `Question -> Checked -> Update` cards from verified tool outputs."""
    valid_cit_ids = {c.citation_id for c in citations}
    meas_cits = [c.citation_id for c in citations if c.source_type == "telemetry"]
    spat_cits = [c.citation_id for c in citations if c.source_type == "weather"]
    prec_cits = [c.citation_id for c in citations if c.source_type == "precedent"]
    ext_cits = [
        c.citation_id
        for c in citations
        if c.source_type not in ("telemetry", "weather", "precedent")
    ]

    cp1 = checkpoint_history[0] if len(checkpoint_history) >= 1 else None
    cp2 = checkpoint_history[1] if len(checkpoint_history) >= 2 else cp1
    cp3 = checkpoint_history[2] if len(checkpoint_history) >= 3 else cp2

    anchor_ist = fence.anchor_ts.astimezone(IST_TZ).strftime("%H:%M IST")
    steps: list[StructuredThoughtStep] = []

    # Step 1: Measurement & Sensor Sanity Gate
    hard_fault = bool(measurement_summary.get("hard_sensor_fault"))
    pm25_val = measurement_summary.get("pm25_at_anchor")
    pm10_val = measurement_summary.get("pm10_at_anchor")
    ratio = measurement_summary.get("pm25_pm10_ratio")
    rh_val = measurement_summary.get("rh_pct")
    blh_val = measurement_summary.get("blh_m")
    flatline_h = measurement_summary.get("flatline_hours", 0)
    status_str = measurement_summary.get("sensor_status", "ok")
    gas_surge = bool(measurement_summary.get("combustion_gas_surge"))

    if hard_fault:
        flags_txt = ", ".join(str(f) for f in (measurement_summary.get("flags") or []))
        meas_checked = (
            f"Checked {station.name} telemetry around {anchor_ist}: sensor status='{status_str}', "
            f"flatline streak={flatline_h}h, PM2.5={pm25_val} µg/m³ vs PM10={pm10_val} µg/m³ ({flags_txt})."
        )
    else:
        ratio_txt = f"{round(float(ratio) * 100)}%" if ratio is not None else "N/A"
        gas_txt = (
            "co-located combustion gases (NO₂/SO₂/CO) surged alongside PM2.5"
            if gas_surge
            else "co-located combustion gases stayed near baseline"
        )
        meas_checked = (
            f"Checked {station.name} telemetry at {anchor_ist}: PM2.5={pm25_val} µg/m³, "
            f"PM10={pm10_val} µg/m³ (fine share {ratio_txt}), RH={rh_val}%, BLH={blh_val} m; "
            f"channel status '{status_str}' ({flatline_h}h flatline) and {gas_txt}."
        )

    if cp1 is not None:
        cp1_dom = max(ALL_HYPOTHESIS_IDS, key=lambda h: cp1.probabilities[h])
        sf_pct = round(cp1.probabilities["sensor_fault"] * 100)
        dom_pct = round(cp1.probabilities[cp1_dom] * 100)
        meas_update = (
            f"Broken or Drifting Sensor jumped to {sf_pct}% (Stage-1 fault gate triggered)"
            if cp1_dom == "sensor_fault"
            else f"Broken Sensor {sf_pct}% · {_PLAIN_HYPOTHESIS_NAMES[cp1_dom]} initial lead at {dom_pct}%"
        )
    else:
        meas_update = "Initial sensor physics screening complete"

    steps.append(
        StructuredThoughtStep(
            step_number=1,
            question="Is the sensor faulty, stuck, or showing a humidity mist artifact?",
            checked_summary=meas_checked,
            probability_update=meas_update,
            citation_ids=[cid for cid in meas_cits[:2] if cid in valid_cit_ids],
            phase="measurement",
        )
    )

    # Step 2: Spatial Neighbor & Wind Vector Check
    neighbors = spatial_summary.get("neighbors") or []
    wind_spd = spatial_summary.get("wind_speed_ms")
    wind_card = spatial_summary.get("wind_cardinal") or "Calm"
    nearest_km = spatial_summary.get("nearest_active_km")
    is_sparse = bool(spatial_summary.get("is_sparse_district"))

    if is_sparse:
        spat_checked = (
            f"Checked regional network under {wind_spd} m/s {wind_card} wind: nearest active station "
            f"is {nearest_km if nearest_km is not None else '>50'} km away (> 50 km sparse threshold), "
            f"leaving city-wide vs. local plume scale open in {station.city}."
        )
    elif neighbors:
        sample_nb = ", ".join(
            f"{n.get('name')} ({n.get('distance_km')} km, PM2.5={n.get('pm25_at_anchor')} µg/m³)"
            for n in neighbors[:3]
            if isinstance(n, dict)
        )
        if spatial_summary.get("multi_station_corroborated"):
            spat_checked = (
                f"Checked neighboring monitors under {wind_spd} m/s {wind_card} wind: "
                f"{sample_nb} spiked in the same window, confirming multi-station spread."
            )
        elif spatial_summary.get("regional_plume_disconfirmed"):
            spat_checked = (
                f"Checked neighboring monitors under {wind_spd} m/s {wind_card} wind: "
                f"{sample_nb} stayed normal, ruling out city-wide smog and isolating the plume near {station.name}."
            )
        else:
            spat_checked = (
                f"Compared {len(neighbors)} monitors within 50 km under {wind_spd} m/s {wind_card} wind ({sample_nb})."
            )
    else:
        spat_checked = str(
            spatial_summary.get("summary")
            or f"Checked spatial wind alignment ({wind_spd} m/s {wind_card}) around {station.name}."
        )

    spat_update = (
        _format_prob_shift(cp1.probabilities, cp2.probabilities)
        if (cp1 is not None and cp2 is not None)
        else "Spatial and wind sector calibration updated"
    )
    steps.append(
        StructuredThoughtStep(
            step_number=2,
            question="Is this isolated near one monitor or happening across the city?",
            checked_summary=spat_checked,
            probability_update=spat_update,
            citation_ids=[cid for cid in (spat_cits[:2] or meas_cits[:1]) if cid in valid_cit_ids],
            phase="spatial",
        )
    )

    # Step 3: Precedent Casebook Check
    if matched_precedents:
        top_p = matched_precedents[0]
        prec_checked = (
            f"Matched {len(matched_precedents)} historical episode(s) in Karnataka casebook; "
            f"closest match: '{top_p.get('approximate_cause_title')}' ({top_p.get('provenance_tier')}, "
            f"peak {top_p.get('peak_value')} µg/m³)."
        )
        top_p_hyp = top_p.get("dominant_hypothesis")
        prec_label = (
            _PLAIN_HYPOTHESIS_NAMES[top_p_hyp]
            if top_p_hyp in _PLAIN_HYPOTHESIS_NAMES
            else str(top_p_hyp or "prior signature")
        )
        prec_update = f"Historical signature aligns with {prec_label}"
    else:
        prec_checked = (
            f"Queried Karnataka casebook for prior {station.zone_type}-zone episodes with matching "
            "season, hour, and PM2.5/PM10 ratio; 0 cataloged precedents exceeded threshold."
        )
        prec_update = "No prior precedent override; relying on live physics & corroboration"

    steps.append(
        StructuredThoughtStep(
            step_number=3,
            question="Have we seen this exact pollution signature here in the past?",
            checked_summary=prec_checked,
            probability_update=prec_update,
            citation_ids=[cid for cid in prec_cits[:2] if cid in valid_cit_ids],
            phase="precedent",
        )
    )

    # Step 4: Multilingual Open-Source Corroboration & Final Lock
    ext_items = [
        c for c in citations if c.source_type not in ("telemetry", "weather", "precedent")
    ]
    if hard_fault and not ext_items:
        corrob_checked = (
            "External factory/ward blame suppressed because Stage-1 telemetry sanity checks "
            "confirmed an on-site sensor anomaly with clean neighboring stations."
        )
    elif ext_items:
        langs = sorted({("Kannada" if c.language == "kn" else "English") for c in ext_items})
        titles_preview = "; ".join(c.title[:70] for c in ext_items[:2])
        corrob_checked = (
            f"Found {len(ext_items)} temporally verified {' & '.join(langs)} source(s) within "
            f"[{format_utc_iso(fence.window_start_ts)}, {format_utc_iso(fence.window_end_ts)}]: {titles_preview}."
        )
    else:
        corrob_checked = (
            f"Searched English and Kannada news, civic notices, and local video feeds within "
            f"[{format_utc_iso(fence.window_start_ts)}, {format_utc_iso(fence.window_end_ts)}]; "
            "0 verified external incident reports matched ('silent anomaly')."
        )

    if cp3 is not None:
        cp3_dom = max(ALL_HYPOTHESIS_IDS, key=lambda h: cp3.probabilities[h])
        cp3_pct = round(cp3.probabilities[cp3_dom] * 100)
        shift_str = (
            f"{_format_prob_shift(cp2.probabilities, cp3.probabilities)} · "
            if (cp2 is not None and cp2.probabilities != cp3.probabilities)
            else ""
        )
        corrob_update = (
            f"{shift_str}Final conclusion locked: {_PLAIN_HYPOTHESIS_NAMES[cp3_dom]} "
            f"({cp3_pct}%, {certainty_level.replace('_', ' ')} certainty)"
        )
    else:
        corrob_update = "Final hypothesis probabilities locked"

    steps.append(
        StructuredThoughtStep(
            step_number=4,
            question="Do local English or Kannada reports confirm an upwind incident?",
            checked_summary=corrob_checked,
            probability_update=corrob_update,
            citation_ids=[
                cid for cid in (ext_cits[:3] or meas_cits[:1]) if cid in valid_cit_ids
            ],
            phase="corroboration_web" if ext_items or not hard_fault else "synthesis",
        )
    )

    return steps


def _build_baseline_curve(
    *,
    duckdb_repo: DuckDBRepo,
    station_id: str,
    anchor_ts: Any,
    fallback_baseline: float | None = None,
) -> list[BaselineCurvePoint]:
    """Fetch 24h trajectory `[anchor_ts - 23h, anchor_ts]` from DuckDB (`<= anchor_ts`)."""
    anchor_dt = parse_utc_ts(anchor_ts)
    rows = duckdb_repo.get_window_around_anchor(
        station_id=station_id,
        anchor_ts=anchor_dt,
        hours_before=23,
        hours_after=0,
        max_ts=anchor_dt,
    )
    anchor_iso = format_utc_ts(anchor_dt)
    curve: list[BaselineCurvePoint] = []
    for r in rows:
        ts_str = str(r.get("ts") or "")
        if not ts_str or ts_str > anchor_iso:
            continue
        dt_ist = parse_utc_ts(ts_str).astimezone(IST_TZ)
        base_med = r.get("baseline_pm25_median")
        if base_med is None:
            base_med = fallback_baseline
        curve.append(
            BaselineCurvePoint(
                ts=ts_str,
                label_ist=dt_ist.strftime("%H:%M"),
                actual_pm25=r.get("pm25"),
                baseline_pm25=base_med,
            )
        )
    return curve


def _assemble_verified_dossier(
    *,
    station: StationMetadata,
    region: RegionConfig,
    fence: TemporalFence,
    final_scores: HypothesisScoresPayload,
    authority_confidence: float,
    pivots: list[DirectionPivotPayload],
    measurement_summary: dict[str, Any],
    spatial_summary: dict[str, Any],
    matched_precedents: list[dict[str, Any]],
    citations: list[CitationItem],
    tool_warnings: list[str],
    recorded_checkpoints: dict[str, tuple[HypothesisScoresPayload, bool]] | None = None,
    baseline_curve: list[BaselineCurvePoint] | None = None,
    llm_synthesis: _LLMDossierSynthesis | None = None,
) -> InvestigationDossier:
    """Build a schema-complete, provenance-verified ``InvestigationDossier``."""
    dominant = final_scores.dominant_hypothesis
    authority_id: AuthorityId = final_scores.recommended_authority
    auth_def = region.authorities.get(authority_id)
    if authority_id == "kspcb_industrial_inspectorate" and "kspcb" in station.authority.lower():
        auth_title = station.authority
    elif auth_def is not None:
        auth_title = f"{auth_def.title} — {station.city}"
    else:
        auth_title = station.authority

    ext_citations = [
        c for c in citations if c.source_type not in ("telemetry", "weather", "precedent")
    ]
    is_sparse = bool(spatial_summary.get("is_sparse_district"))
    hard_fault = bool(measurement_summary.get("hard_sensor_fault"))

    llm_notes_map: dict[HypothesisId, _LLMHypothesisItem] = {}
    if llm_synthesis is not None:
        for item in llm_synthesis.hypothesis_notes:
            llm_notes_map[item.hypothesis_id] = item

    hypotheses = _build_default_hypothesis_evaluations(
        final_scores=final_scores,
        pivots=pivots,
        measurement_summary=measurement_summary,
        spatial_summary=spatial_summary,
        matched_precedents=matched_precedents,
        citations=citations,
        llm_notes=llm_notes_map or None,
    )

    # Mandatory Unresolved Questions (FR-RPT-03, EX-02, EX-04, EX-05, AC-01, AC-06)
    unresolved: list[str] = []
    if llm_synthesis and llm_synthesis.unresolved_questions:
        unresolved.extend(q.strip() for q in llm_synthesis.unresolved_questions if q.strip())

    if dominant == "sensor_fault" or hard_fault:
        fault_q = (
            f"Physical analyzer & inlet inspection required at {station.name} CAAQMS to verify "
            "optical chamber zero/span calibration, sample pump flow, and logger flatline recovery."
        )
        if not any("calibration" in q.lower() or "inlet" in q.lower() for q in unresolved):
            unresolved.append(fault_q)

    if is_sparse:
        sparse_q = (
            f"Spatial monitoring blind spot (EX-02): nearest active station to {station.name} is "
            f"{spatial_summary.get('nearest_active_km') or '>50'} km away (> 50 km threshold), preventing "
            "inter-station triangulation of neighborhood vs. city-wide plume extent."
        )
        if not any("blind spot" in q.lower() or "50 km" in q.lower() or "sparse" in q.lower() for q in unresolved):
            unresolved.append(sparse_q)

    if not ext_citations and dominant != "sensor_fault":
        silent_q = (
            f"Open-source English and Kannada news, blogs, regulatory notices, and YouTube checks "
            f"within [{format_utc_iso(fence.window_start_ts)}, {format_utc_iso(fence.window_end_ts)}] "
            "returned zero verified external reports ('silent anomaly'); targeted on-ground upwind "
            f"corridor inspection ({spatial_summary.get('wind_cardinal', 'upwind')} sector) is required "
            "to confirm any unpermittedemitter."
        )
        if not any("silent" in q.lower() or "zero verified" in q.lower() or "upwind" in q.lower() for q in unresolved):
            unresolved.append(silent_q)

    if tool_warnings:
        warn_q = (
            f"{len(tool_warnings)} external lookup warning(s) occurred during execution "
            f"({tool_warnings[0][:120]}); re-verifying unavailable feeds/APIs may add corroboration."
        )
        if not any("warning" in q.lower() or "unavailable" in q.lower() for q in unresolved):
            unresolved.append(warn_q)

    if not unresolved:
        unresolved.append(
            f"Field verification by {auth_title} is needed to confirm source compliance on the ground "
            "because ambient telemetry and open-source reporting establish approximate, not legal, attribution."
        )

    # Determine certainty level honestly (BR-07, AC-06)
    if dominant == "sensor_fault" and hard_fault:
        certainty: Literal["high", "moderate", "low_ambiguous"] = "high"
    elif ext_citations and final_scores.dominant_confidence >= 0.72 and not is_sparse:
        certainty = "high" if llm_synthesis is None else llm_synthesis.certainty_level
    elif not ext_citations and (is_sparse or dominant in ("localized_upwind_source", "humidity_inversion_artifact")):
        certainty = "low_ambiguous" if is_sparse else "moderate"
    else:
        certainty = llm_synthesis.certainty_level if llm_synthesis else "moderate"

    # Headline & Executive Summary (enforcing BR-02 sensor fault non-blame & BR-06 approximate framing)
    if llm_synthesis and llm_synthesis.headline_conclusion and dominant != "sensor_fault":
        headline = llm_synthesis.headline_conclusion
        exec_md = llm_synthesis.executive_summary_markdown
    elif dominant == "sensor_fault":
        headline = (
            f"Probable Instrumentation / Telemetry Artifact at {station.name} ({station.city}) — "
            "External Pollution Attribution Suppressed"
        )
        exec_md = (
            f"### Forensic Summary\n"
            f"- **Stage-1 Measurement Gate (`BR-02`):** Telemetry at **{station.name}** (`{measurement_summary.get('anchor_ts')}`) "
            f"exhibited hard sensor anomalies (`status={measurement_summary.get('sensor_status')}`, "
            f"`flatline_hours={measurement_summary.get('flatline_hours')}`, "
            f"`PM2.5={measurement_summary.get('pm25_at_anchor')}` vs `PM10={measurement_summary.get('pm10_at_anchor')}`) [C1].\n"
            f"- **Spatial Cross-Check:** Nearby monitoring stations did not corroborate an ambient city-wide spike [C2].\n"
            f"- **Conclusion:** Investigation pivoted immediately to **Measurement / Sensor Fault** without "
            f"blaming external industrial or municipal sources, routing follow-up to **{auth_title}**."
        )
    else:
        cit_refs = ", ".join(f"[{c.citation_id}]" for c in ext_citations[:3])
        corrob_clause = (
            f"corroborated by verified multilingual open-source evidence {cit_refs}"
            if ext_citations
            else "with zero verified external media/notice reports in the active temporal window (uncorroborated ambient anomaly)"
        )
        headline = (
            f"Approximate Cause: {HYPOTHESIS_LABELS[dominant]} near {station.name} ({station.city})"
        )
        pivot_line = ""
        if pivots:
            p0 = pivots[0]
            pivot_line = (
                f"- **Investigative Pivot (`{p0.from_hypothesis}` -> `{p0.to_hypothesis}`):** "
                f"{p0.rationale}\n"
            )
        exec_md = (
            f"### Forensic Summary\n"
            f"- **Telemetry & Aerosol Physics:** **{station.name}** recorded `PM2.5 = {measurement_summary.get('pm25_at_anchor')} ug/m3` "
            f"(`PM2.5/PM10 = {measurement_summary.get('pm25_pm10_ratio')}`, `RH = {measurement_summary.get('rh_pct')}%`, "
            f"`z = {measurement_summary.get('diurnal_z_score')}`) [C1].\n"
            f"- **Spatial & Meteorological Context:** {spatial_summary.get('summary')} [C2].\n"
            f"{pivot_line}"
            f"- **Assessment (`{certainty}` certainty):** Evidence best supports **{HYPOTHESIS_LABELS[dominant]}** "
            f"(calibrated probability `{final_scores.probabilities[dominant]:.2f}`), {corrob_clause}."
        )

    default_actions_by_auth: dict[AuthorityId, list[str]] = {
        "instrumentation_maintenance": [
            f"Inspect {station.name} CAAQMS BAM/optical chamber, dryer/heater, and zero/span calibration logs.",
            "Quarantine suspect hourly readings in QA review before public AQI escalation.",
        ],
        "kspcb_industrial_inspectorate": [
            f"Conduct targeted inspection of upwind industrial estate stacks/boilers/DG sets in the {spatial_summary.get('wind_cardinal', 'upwind')} sector of {station.name}.",
            "Cross-check continuous stack emission monitoring (OCEMS) logs around the anomaly timestamp.",
        ],
        "municipal_ward_enforcement": [
            f"Dispatch ward environmental marshals to check open solid-waste/biomass burning or construction dust upwind of {station.name}.",
            "Review local municipal grievance portal complaints logged within the anomaly window.",
        ],
        "public_health_advisory": [
            f"Issue KSPCB / public-health air-quality advisory for {station.city} sensitive groups if stagnation persists.",
            "Continue monitoring multi-station diurnal dissipation as boundary-layer mixing recovers.",
        ],
    }

    auth_rec = AuthorityRecommendation(
        authority_id=authority_id,
        authority_title=auth_title,
        confidence=round(authority_confidence, 4),
        rationale=(
            llm_synthesis.authority_rationale
            if (llm_synthesis and llm_synthesis.authority_rationale and dominant != "sensor_fault")
            else f"Aligned with leading hypothesis `{dominant}` ({HYPOTHESIS_LABELS[dominant]}) under BR-08."
        ),
        recommended_actions=(
            llm_synthesis.recommended_actions
            if (llm_synthesis and llm_synthesis.recommended_actions and dominant != "sensor_fault")
            else default_actions_by_auth[authority_id]
        ),
    )

    cp_history = _build_checkpoint_history(
        recorded_checkpoints=recorded_checkpoints or {},
        final_scores=final_scores,
        pivots=pivots,
    )
    thought_steps = _build_structured_thought_steps(
        station=station,
        fence=fence,
        measurement_summary=measurement_summary,
        spatial_summary=spatial_summary,
        matched_precedents=matched_precedents,
        citations=citations,
        checkpoint_history=cp_history,
        certainty_level=certainty,
    )

    return InvestigationDossier(
        headline_conclusion=headline,
        executive_summary_markdown=exec_md,
        certainty_level=certainty,
        dominant_hypothesis=dominant,
        hypotheses=hypotheses,
        direction_pivots=pivots,
        spatial_summary=spatial_summary,
        measurement_summary=measurement_summary,
        matched_precedents=matched_precedents,
        citations=citations,
        unresolved_questions=unresolved,
        tool_warnings=tool_warnings,
        authority_recommendation=auth_rec,
        checkpoint_history=cp_history,
        thought_steps=thought_steps,
        baseline_curve=list(baseline_curve or []),
    )


async def run_autonomous_investigation(
    *,
    investigation_id: str,
    req: CreateInvestigationRequest,
    registry: RegionRegistry,
    duckdb_repo: DuckDBRepo,
    sqlite_repo: SQLiteRepo,
    emit_event: Callable[[SSEEventEnvelope], Awaitable[None] | None] | None = None,
    settings: Settings | None = None,
    gemini_clients: GeminiClientBundle | None = None,
    external_corroborator: Callable[..., Awaitable[dict[str, Any]]] | None = None,
) -> InvestigationDossier:
    """Execute a complete autonomous air-quality anomaly investigation and stream SSE events."""
    cfg = settings or get_settings()
    region = registry.get_region(req.region_id)
    station = registry.require_station(req.station_id, region_id=req.region_id)

    # Resolve anchor_ts and anomaly metadata respecting strict_replay clamping
    raw_anchor = req.anchor_ts
    anomaly_record: dict[str, Any] | None = None
    if req.anomaly_id:
        max_lookup_ts = parse_utc_ts(raw_anchor) if (req.operating_mode == "strict_replay" and raw_anchor) else None
        anomaly_record = duckdb_repo.get_anomaly(req.anomaly_id, max_ts=max_lookup_ts)
        if raw_anchor is None and anomaly_record is not None:
            raw_anchor = anomaly_record["peak_ts"]
    if raw_anchor is None:
        latest_dt = duckdb_repo.get_latest_timestamp(station_id=station.station_id)
        raw_anchor = format_utc_ts(latest_dt) if latest_dt is not None else format_utc_ts(now_utc())

    fence = TemporalFence.build(
        operating_mode=req.operating_mode,
        anchor_ts=raw_anchor,
        window_start_ts=req.window_start_ts,
        window_end_ts=req.window_end_ts,
    )
    anchor_iso = format_utc_iso(fence.anchor_ts)
    w_start_iso = format_utc_iso(fence.window_start_ts)
    w_end_iso = format_utc_iso(fence.window_end_ts)

    clients = gemini_clients if gemini_clients is not None else build_gemini_clients(cfg)
    active_lead_model = clients.lead_model if clients is not None else cfg.GEMINI_LEAD_MODEL

    existing_inv = sqlite_repo.get_investigation(investigation_id)
    if existing_inv is None:
        existing_inv = sqlite_repo.create_investigation(
            investigation_id=investigation_id,
            region_id=req.region_id,
            station_id=station.station_id,
            anomaly_id=req.anomaly_id,
            pollutant=req.pollutant,
            operating_mode=fence.operating_mode,
            anchor_ts=anchor_iso,
            window_start_ts=w_start_iso,
            window_end_ts=w_end_iso,
            lead_model_used=active_lead_model,
        )

    seq_counter = len(existing_inv.get("trace_events") or [])

    async def _emit(event_type: SSEEventType, payload: BaseModel | dict[str, Any]) -> SSEEventEnvelope:
        nonlocal seq_counter
        seq_counter += 1
        payload_dict = (
            payload.model_dump(mode="json") if isinstance(payload, BaseModel) else dict(payload)
        )
        env = SSEEventEnvelope(
            seq=seq_counter,
            event_type=event_type,
            investigation_id=investigation_id,
            ts=now_utc_iso(),
            payload=payload_dict,
        )
        if emit_event is not None:
            cb_res = emit_event(env)
            if inspect.isawaitable(cb_res):
                await cb_res

        # Deduplicated persistence to SQLite trace_events_json
        current_inv = sqlite_repo.get_investigation(investigation_id)
        existing_seqs = {
            int(ev.get("seq", -1))
            for ev in ((current_inv or {}).get("trace_events") or [])
            if isinstance(ev, dict)
        }
        if env.seq not in existing_seqs:
            sqlite_repo.append_trace_event(investigation_id, env)
        return env

    # Shared mutable investigation state
    measurement_summary: dict[str, Any] = {}
    spatial_summary: dict[str, Any] = {}
    matched_precedents: list[dict[str, Any]] = []
    citations_list: list[CitationItem] = []
    seen_citation_urls: set[str] = set()
    pivots_list: list[DirectionPivotPayload] = []
    tool_warnings: list[str] = []
    latest_scores: HypothesisScoresPayload | None = None
    latest_auth_conf: float = 0.85
    recorded_checkpoints: dict[str, tuple[HypothesisScoresPayload, bool]] = {}
    step_counter = 0
    lead_interaction_id: str | None = None

    def _register_citations(raw_cits: list[dict[str, Any]]) -> int:
        added = 0
        for rc in raw_cits:
            url = str(rc.get("url") or "").strip()
            if not url or url in seen_citation_urls:
                continue
            # Hard temporal check on every external citation before entering state
            if rc.get("source_type") not in ("telemetry", "weather"):
                ok, norm_iso, _ = fence.evaluate_timestamp(
                    rc.get("published_at"),
                    fetched_live_at=fence.window_end_ts if fence.operating_mode == "live" else None,
                )
                if not ok or norm_iso is None:
                    continue
                rc = {**rc, "published_at": norm_iso}
            seen_citation_urls.add(url)
            cid = f"C{len(citations_list) + 1}"
            citations_list.append(
                CitationItem(
                    citation_id=cid,
                    source_type=rc["source_type"],
                    title=rc["title"],
                    url=url,
                    published_at=rc["published_at"],
                    language=rc.get("language", "en"),
                    snippet=rc["snippet"],
                    spatial_relevance=rc.get("spatial_relevance"),
                )
            )
            added += 1
        return added

    async def _record_and_emit_pivot(pivot: DirectionPivotPayload) -> None:
        # Avoid duplicate identical from->to pivots at the same checkpoint
        if any(
            p.from_hypothesis == pivot.from_hypothesis
            and p.to_hypothesis == pivot.to_hypothesis
            and p.checkpoint == pivot.checkpoint
            for p in pivots_list
        ):
            return
        pivots_list.append(pivot)
        sqlite_repo.record_pivot(investigation_id, pivot)
        await _emit("direction_pivot", pivot)

    async def _score_checkpoint(checkpoint: str, trigger_source: str) -> HypothesisScoresPayload:
        nonlocal latest_scores, latest_auth_conf
        ext_cits = [
            c.model_dump(mode="json")
            for c in citations_list
            if c.source_type not in ("telemetry", "weather", "precedent")
        ]
        prev = latest_scores
        new_scores, auth_conf, warn = await score_hypotheses_and_authority(
            checkpoint=checkpoint,
            station=station,
            measurement_summary=measurement_summary or None,
            spatial_summary=spatial_summary or None,
            matched_precedents=matched_precedents or None,
            external_citations=ext_cits or None,
            v1beta_client=clients.v1beta_client if clients is not None else None,
            decision_model=clients.decision_model if clients is not None else cfg.GEMINI_DECISION_MODEL,
        )
        if warn:
            tool_warnings.append(warn)
        latest_scores = new_scores
        latest_auth_conf = auth_conf
        sqlite_repo.update_hypothesis_scores(investigation_id, new_scores)
        await _emit("hypothesis_scores", new_scores)

        auto_pivot = detect_score_pivot(
            prev_scores=prev,
            new_scores=new_scores,
            checkpoint=checkpoint,
            trigger_source=trigger_source,
            pivot_seq=len(pivots_list) + 1,
            measurement_summary=measurement_summary or None,
            spatial_summary=spatial_summary or None,
        )
        if auto_pivot is not None:
            await _record_and_emit_pivot(auto_pivot)
        recorded_checkpoints[checkpoint] = (new_scores, bool(pivots_list))
        return new_scores

    async def _execute_tool(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        nonlocal measurement_summary, spatial_summary, matched_precedents, step_counter

        # BR-02 programmatic guardrail: measurement gate MUST run before external corroboration!
        if tool_name == "corroborate_external_sources" and not measurement_summary:
            await _execute_tool("inspect_measurement_integrity", {})

        if tool_name == "inspect_measurement_integrity":
            step_counter += 1
            res = inspect_measurement_integrity(
                duckdb_repo=duckdb_repo,
                station=station,
                fence=fence,
                pollutant=req.pollutant,
                window_hours_before=int(args.get("window_hours_before", 12)),
                window_hours_after=int(args.get("window_hours_after", 4)),
                anomaly_record=anomaly_record,
            )
            measurement_summary = {k: v for k, v in res.items() if k != "citations"}
            c_added = _register_citations(res.get("citations") or [])
            await _emit(
                "research_step",
                ResearchStepPayload(
                    step_id=f"step_{step_counter}",
                    phase="measurement",
                    tool_name="inspect_measurement_integrity",
                    status="completed",
                    title=f"Stage-1 Telemetry & Sensor Sanity Gate ({station.name})",
                    summary=res["summary"],
                    language_scope=["en"],
                    citations_found=c_added,
                    temporal_dropped_count=0,
                    metrics={
                        "sensor_status": res["sensor_status"],
                        "pm25_pm10_ratio": res["pm25_pm10_ratio"],
                        "flatline_hours": res["flatline_hours"],
                        "rh_pct": res["rh_pct"],
                    },
                ),
            )
            await _score_checkpoint("post_measurement", "inspect_measurement_integrity")
            return measurement_summary

        if tool_name == "analyze_spatial_neighbors_and_wind":
            step_counter += 1
            res = analyze_spatial_neighbors_and_wind(
                duckdb_repo=duckdb_repo,
                registry=registry,
                station_id=station.station_id,
                fence=fence,
                region_id=req.region_id,
                radius_km=float(args.get("radius_km", 50.0)),
            )
            spatial_summary = {k: v for k, v in res.items() if k != "citations"}
            c_added = _register_citations(res.get("citations") or [])
            await _emit(
                "research_step",
                ResearchStepPayload(
                    step_id=f"step_{step_counter}",
                    phase="spatial",
                    tool_name="analyze_spatial_neighbors_and_wind",
                    status="completed",
                    title=f"Spatial & Upwind Station Check ({station.city} / Karnataka)",
                    summary=res["summary"],
                    language_scope=["en", "kn"],
                    citations_found=c_added,
                    temporal_dropped_count=0,
                    metrics={
                        "nearest_active_km": res["nearest_active_km"],
                        "is_sparse_district": res["is_sparse_district"],
                        "wind_speed_ms": res["wind_speed_ms"],
                        "wind_dir_deg": res["wind_dir_deg"],
                    },
                ),
            )
            await _score_checkpoint("post_spatial", "analyze_spatial_neighbors_and_wind")
            return spatial_summary

        if tool_name == "search_precedent_casebook":
            step_counter += 1
            res = await search_precedent_casebook(
                sqlite_repo=sqlite_repo,
                duckdb_repo=duckdb_repo,
                registry=registry,
                station=station,
                fence=fence,
                region_id=req.region_id,
                pm25_pm10_ratio=measurement_summary.get("pm25_pm10_ratio"),
                rh_pct=measurement_summary.get("rh_pct"),
                wind_dir_deg=spatial_summary.get("wind_dir_deg") or measurement_summary.get("wind_dir_deg"),
                top_k=int(args.get("top_k", 5)),
                research_uncataloged_matches=bool(args.get("research_uncataloged_matches", False)),
                exclude_investigation_id=investigation_id,
            )
            matched_precedents = list(res.get("matched_precedents") or [])
            tool_warnings.extend(res.get("warnings") or [])
            c_added = _register_citations(res.get("citations") or [])
            await _emit(
                "research_step",
                ResearchStepPayload(
                    step_id=f"step_{step_counter}",
                    phase="precedent",
                    tool_name="search_precedent_casebook",
                    status="completed",
                    title="Historical Precedent Casebook Lookup",
                    summary=res["summary"],
                    language_scope=["en", "kn"],
                    citations_found=c_added,
                    temporal_dropped_count=int(res.get("temporal_dropped_count", 0)),
                    metrics={
                        "curated_count": res["curated_count"],
                        "uncataloged_researched_count": res["uncataloged_researched_count"],
                    },
                ),
            )
            return {
                "matched_precedents": matched_precedents,
                "summary": res["summary"],
            }

        if tool_name == "corroborate_external_sources":
            # BR-02 & AC-01: Suppress external blame when hard sensor fault is confirmed with clean urban neighbors
            if measurement_summary.get("hard_sensor_fault") and (
                int(spatial_summary.get("urban_spiking_count") or 0) < 2
            ):
                step_counter += 1
                msg = (
                    "Skipped external industrial/media blame per BR-02 Measurement-First Gate: "
                    "hard telemetry fault confirmed with clean neighboring stations."
                )
                await _emit(
                    "research_step",
                    ResearchStepPayload(
                        step_id=f"step_{step_counter}",
                        phase="corroboration_web",
                        tool_name="corroborate_external_sources",
                        status="completed",
                        title="External Attribution Suppressed (BR-02 Sensor Gate)",
                        summary=msg,
                        language_scope=["en", "kn"],
                        citations_found=0,
                        temporal_dropped_count=0,
                    ),
                )
                return {"suppressed_by_measurement_gate": True, "summary": msg, "citations": []}

            corrob_fn = external_corroborator or run_parallel_corroboration_subagents
            res = await corrob_fn(
                fence=fence,
                station=station,
                regional_rss_feeds=region.regional_rss_feeds,
                sqlite_repo=sqlite_repo,
                focus_queries_en=list(args.get("focus_queries_en") or []),
                focus_queries_kn=list(args.get("focus_queries_kn") or []),
                source_focus=str(args.get("source_focus") or "all"),
                v1_client=clients.v1_client if clients is not None else None,
                subagent_model=clients.subagent_model if clients is not None else cfg.GEMINI_SUBAGENT_MODEL,
                starting_citation_index=len(citations_list) + 1,
                starting_step_index=step_counter + 1,
            )
            tool_warnings.extend(res.get("warnings") or [])
            _register_citations(res.get("citations") or [])
            for ch_step in res.get("channel_steps") or []:
                step_counter += 1
                ch_copy = dict(ch_step)
                ch_copy["step_id"] = f"step_{step_counter}"
                await _emit("research_step", ch_copy)
            return {
                "verified_citations": [
                    c.model_dump(mode="json")
                    for c in citations_list
                    if c.source_type not in ("telemetry", "weather", "precedent")
                ],
                "temporal_dropped_count": res.get("temporal_dropped_count", 0),
                "summaries": res.get("summaries", {}),
                "warnings": res.get("warnings", []),
            }

        if tool_name == "record_direction_pivot":
            from_h = args.get("from_hypothesis", "regional_or_festival_plume")
            to_h = args.get("to_hypothesis", "localized_upwind_source")
            if from_h in ALL_HYPOTHESIS_IDS and to_h in ALL_HYPOTHESIS_IDS and from_h != to_h:
                piv = DirectionPivotPayload(
                    pivot_id=f"piv_{len(pivots_list) + 1}",
                    seq_ts=now_utc_iso(),
                    checkpoint="agent_tool",
                    from_hypothesis=from_h,
                    to_hypothesis=to_h,
                    trigger_source=str(args.get("trigger_source") or "lead_investigator"),
                    rationale=str(args.get("rationale") or "Evidence disconfirmed prior hypothesis."),
                )
                await _record_and_emit_pivot(piv)
                return {"recorded": True, "pivot_id": piv.pivot_id}
            return {"recorded": False}

        return {"error": f"Unknown tool `{tool_name}`"}

    try:
        await _emit(
            "run_started",
            RunStartedPayload(
                station_id=station.station_id,
                station_name=station.name,
                city=station.city,
                pollutant=req.pollutant,
                operating_mode=fence.operating_mode,
                anchor_ts=anchor_iso,
                window_start_ts=w_start_iso,
                window_end_ts=w_end_iso,
                lead_model=active_lead_model,
            ),
        )

        llm_synthesis: _LLMDossierSynthesis | None = None

        if clients is not None:
            # ------------------------------------------------------------------
            # LIVE GEMINI 4 INTERACTIONS API STREAMING MULTI-TURN AGENT LOOP
            # ------------------------------------------------------------------
            sys_instruction = build_lead_system_instruction(
                station=station,
                region=region,
                fence=fence,
                pollutant=req.pollutant,
            )
            lead_tools = build_lead_investigator_tools()
            gen_config = {
                "thinking_level": "high",
                "thinking_summaries": "auto",
                "max_output_tokens": 32768,
            }

            next_input: Any = (
                f"Investigate the `{req.pollutant}` anomaly at station `{station.station_id}` "
                f"({station.name}, {station.city}) anchored at `{anchor_iso}` in `{fence.operating_mode}` mode "
                f"(temporal window `[{w_start_iso}, {w_end_iso}]`). Start with Stage-1 `inspect_measurement_integrity`."
            )

            for turn_idx in range(1, 7):
                event_stream, used_model = await stream_lead_interaction_events(
                    clients=clients,
                    preferred_model=active_lead_model,
                    input_payload=next_input,
                    system_instruction=sys_instruction,
                    tools=lead_tools,
                    generation_config=gen_config,
                    previous_interaction_id=lead_interaction_id,
                )
                if used_model != active_lead_model:
                    tool_warnings.append(
                        f"[gemini_client] Automatically switched Lead Investigator from `{active_lead_model}` to `{used_model}`."
                    )
                    active_lead_model = used_model
                    sqlite_repo.update_investigation_model(
                        investigation_id, active_lead_model, lead_interaction_id
                    )

                step_calls: dict[int, dict[str, Any]] = {}
                completed_steps: list[Any] = []
                emitted_thought_in_turn = False

                async for ev in event_stream:
                    ev_type = getattr(ev, "event_type", None) or (
                        ev.get("event_type") if isinstance(ev, dict) else None
                    )
                    if ev_type in ("interaction.created", "interaction.completed"):
                        inter_obj = getattr(ev, "interaction", None) or (
                            ev.get("interaction") if isinstance(ev, dict) else None
                        )
                        inter_id = getattr(inter_obj, "id", None) or (
                            inter_obj.get("id") if isinstance(inter_obj, dict) else None
                        )
                        if inter_id:
                            lead_interaction_id = str(inter_id)
                            sqlite_repo.update_investigation_model(
                                investigation_id, active_lead_model, lead_interaction_id
                            )
                        steps_attr = getattr(inter_obj, "steps", None) or (
                            inter_obj.get("steps") if isinstance(inter_obj, dict) else None
                        )
                        if steps_attr:
                            completed_steps = list(steps_attr)

                    elif ev_type == "step.start":
                        s_idx = int(
                            getattr(ev, "index", 0)
                            if not isinstance(ev, dict)
                            else ev.get("index", 0)
                        )
                        step_obj = getattr(ev, "step", None) or (
                            ev.get("step") if isinstance(ev, dict) else None
                        )
                        s_type = getattr(step_obj, "type", None) or (
                            step_obj.get("type") if isinstance(step_obj, dict) else None
                        )
                        if s_type == "function_call":
                            fc_id = getattr(step_obj, "id", None) or (
                                step_obj.get("id") if isinstance(step_obj, dict) else f"call_{turn_idx}_{s_idx}"
                            )
                            fc_name = getattr(step_obj, "name", None) or (
                                step_obj.get("name") if isinstance(step_obj, dict) else ""
                            )
                            fc_args = getattr(step_obj, "arguments", None) or (
                                step_obj.get("arguments") if isinstance(step_obj, dict) else {}
                            )
                            step_calls[s_idx] = {
                                "id": str(fc_id),
                                "name": str(fc_name),
                                "args_dict": dict(fc_args) if isinstance(fc_args, dict) else {},
                                "args_buf": "",
                            }

                    elif ev_type == "step.delta":
                        s_idx = int(
                            getattr(ev, "index", 0)
                            if not isinstance(ev, dict)
                            else ev.get("index", 0)
                        )
                        delta_obj = getattr(ev, "delta", None) or (
                            ev.get("delta") if isinstance(ev, dict) else None
                        )
                        d_type = getattr(delta_obj, "type", None) or (
                            delta_obj.get("type") if isinstance(delta_obj, dict) else None
                        )
                        if d_type == "thought_summary":
                            d_txt = _extract_thought_delta_text(delta_obj)
                            if d_txt:
                                emitted_thought_in_turn = True
                                await _emit(
                                    "thinking_delta",
                                    ThinkingDeltaPayload(
                                        turn_index=turn_idx,
                                        delta_text=d_txt,
                                        is_complete=False,
                                    ),
                                )
                        elif d_type == "arguments_delta" and s_idx in step_calls:
                            arg_chunk = getattr(delta_obj, "arguments", None) or (
                                delta_obj.get("arguments") if isinstance(delta_obj, dict) else ""
                            )
                            if arg_chunk:
                                step_calls[s_idx]["args_buf"] += str(arg_chunk)

                if emitted_thought_in_turn:
                    await _emit(
                        "thinking_delta",
                        ThinkingDeltaPayload(turn_index=turn_idx, delta_text="", is_complete=True),
                    )

                # Finalize streamed function calls (or fallback to completed_steps if provided)
                pending_calls: list[dict[str, Any]] = []
                for _, fc_entry in sorted(step_calls.items()):
                    args_dict = dict(fc_entry["args_dict"])
                    if fc_entry["args_buf"].strip():
                        try:
                            parsed_buf = json.loads(fc_entry["args_buf"])
                            if isinstance(parsed_buf, dict):
                                args_dict.update(parsed_buf)
                        except json.JSONDecodeError as exc:
                            logger.debug("Partial arguments_delta parse skipped: %s", exc)
                    if fc_entry["name"]:
                        pending_calls.append(
                            {"id": fc_entry["id"], "name": fc_entry["name"], "arguments": args_dict}
                        )

                if not pending_calls and completed_steps:
                    for c_step in completed_steps:
                        c_type = getattr(c_step, "type", None) or (
                            c_step.get("type") if isinstance(c_step, dict) else None
                        )
                        if c_type == "function_call":
                            pending_calls.append(
                                {
                                    "id": str(
                                        getattr(c_step, "id", None)
                                        or (c_step.get("id") if isinstance(c_step, dict) else "call_1")
                                    ),
                                    "name": str(
                                        getattr(c_step, "name", None)
                                        or (c_step.get("name") if isinstance(c_step, dict) else "")
                                    ),
                                    "arguments": dict(
                                        getattr(c_step, "arguments", None)
                                        or (c_step.get("arguments") if isinstance(c_step, dict) else {})
                                    ),
                                }
                            )

                if not pending_calls:
                    break

                function_results: list[dict[str, Any]] = []
                for fc in pending_calls:
                    tool_out = await _execute_tool(fc["name"], fc["arguments"])
                    function_results.append(
                        {
                            "type": "function_result",
                            "call_id": fc["id"],
                            "name": fc["name"],
                            "result": json.dumps(tool_out, ensure_ascii=False),
                        }
                    )
                next_input = function_results

            # Enforce BR-01: ensure mandatory measurement & spatial checks ran
            if not measurement_summary:
                await _execute_tool("inspect_measurement_integrity", {})
            if not spatial_summary:
                await _execute_tool("analyze_spatial_neighbors_and_wind", {})

            final_scores = await _score_checkpoint("final", "final_synthesis")

            # Structured InvestigationDossier synthesis turn
            cit_catalog = "\n".join(
                f"- [{c.citation_id}] ({c.source_type}, {c.language}, {c.published_at}) {c.title}: {c.snippet}"
                for c in citations_list
            )
            synth_prompt = (
                f"Produce the final cited forensic dossier synthesis JSON for `{station.name}` (`{anchor_iso}`). "
                f"Calibrated dominant_hypothesis=`{final_scores.dominant_hypothesis}`, "
                f"recommended_authority=`{final_scores.recommended_authority}`. "
                "Use ONLY verified citation IDs from:\n"
                f"{cit_catalog}"
            )
            try:
                synth_inter, used_model = await create_lead_interaction_turn(
                    clients=clients,
                    preferred_model=active_lead_model,
                    input_payload=synth_prompt,
                    system_instruction=sys_instruction,
                    generation_config={
                        "thinking_level": "medium",
                        "max_output_tokens": 32768,
                    },
                    previous_interaction_id=lead_interaction_id,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": _LLMDossierSynthesis.model_json_schema(),
                    },
                    stream=False,
                )
                active_lead_model = used_model
                synth_id = getattr(synth_inter, "id", None) or (
                    synth_inter.get("id") if isinstance(synth_inter, dict) else None
                )
                if synth_id:
                    lead_interaction_id = str(synth_id)
                raw_json = getattr(synth_inter, "output_text", None) or (
                    synth_inter.get("output_text") if isinstance(synth_inter, dict) else None
                )
                if raw_json:
                    llm_synthesis = _LLMDossierSynthesis.model_validate_json(raw_json)
            except Exception as exc:  # noqa: BLE001
                tool_warnings.append(
                    f"[investigator:synthesis] Structured JSON synthesis fallback used: {type(exc).__name__}"
                )

        else:
            # ------------------------------------------------------------------
            # TRANSPARENT RULE-GROUNDED OFFLINE FORENSIC LOOP (Keyless CI / Local)
            # ------------------------------------------------------------------
            tool_warnings.append(
                "GEMINI_API_KEY not configured; executed deterministic rule-grounded forensic loop "
                "and calibrated physics fallback."
            )
            await _emit(
                "thinking_delta",
                ThinkingDeltaPayload(
                    turn_index=1,
                    delta_text=(
                        f"Inspecting `{station.name}` telemetry around `{anchor_iso}` first (BR-02 Measurement-First Gate) "
                        "to screen for flatlining, channel saturation, or PM2.5 > PM10 optical artifacts before external attribution..."
                    ),
                    is_complete=True,
                ),
            )
            await _execute_tool("inspect_measurement_integrity", {})

            await _emit(
                "thinking_delta",
                ThinkingDeltaPayload(
                    turn_index=2,
                    delta_text=(
                        f"Expanding spatially across `{station.city}` / Karnataka neighbors and wind vectors "
                        "to test city-wide plume vs. localized upwind source or sparse-district coverage..."
                    ),
                    is_complete=True,
                ),
            )
            await _execute_tool("analyze_spatial_neighbors_and_wind", {})

            await _execute_tool(
                "search_precedent_casebook",
                {"top_k": 5, "research_uncataloged_matches": False},
            )

            if not (
                measurement_summary.get("hard_sensor_fault")
                and int(spatial_summary.get("urban_spiking_count") or 0) < 2
            ):
                source_focus = (
                    "regional_or_festival"
                    if spatial_summary.get("multi_station_corroborated")
                    else "localized_industrial_or_ward"
                )
                await _emit(
                    "thinking_delta",
                    ThinkingDeltaPayload(
                        turn_index=3,
                        delta_text=(
                            f"Running temporally fenced (`{fence.operating_mode}`) English + Kannada open-source "
                            f"corroboration with focus `{source_focus}`..."
                        ),
                        is_complete=True,
                    ),
                )
                await _execute_tool(
                    "corroborate_external_sources",
                    {
                        "focus_queries_en": [],
                        "focus_queries_kn": [],
                        "source_focus": source_focus,
                    },
                )

            final_scores = await _score_checkpoint("final", "final_synthesis")

        baseline_curve = _build_baseline_curve(
            duckdb_repo=duckdb_repo,
            station_id=station.station_id,
            anchor_ts=fence.anchor_ts,
            fallback_baseline=(
                measurement_summary.get("baseline_pm25_median")
                or (anomaly_record.get("baseline_value") if anomaly_record else None)
            ),
        )

        dossier = _assemble_verified_dossier(
            station=station,
            region=region,
            fence=fence,
            final_scores=final_scores,
            authority_confidence=latest_auth_conf,
            pivots=pivots_list,
            measurement_summary=measurement_summary,
            spatial_summary=spatial_summary,
            matched_precedents=matched_precedents,
            citations=citations_list,
            tool_warnings=tool_warnings,
            recorded_checkpoints=recorded_checkpoints,
            baseline_curve=baseline_curve,
            llm_synthesis=llm_synthesis,
        )

        # Persist agent_inferred precedent in SQLite casebook (FR-HIST-04, AC-03)
        prec_id = f"prec_{investigation_id}"
        approx_title = dossier.headline_conclusion
        if not approx_title.lower().startswith("approximate"):
            approx_title = f"Approximate Cause: {approx_title}"
        sqlite_repo.upsert_precedent(
            {
                "precedent_id": prec_id,
                "region_id": req.region_id,
                "station_id": station.station_id,
                "zone_type": station.zone_type,
                "episode_ts": anchor_iso,
                "pollutant": req.pollutant,
                "peak_value": float(
                    measurement_summary.get("peak_value")
                    or measurement_summary.get("pm25_at_anchor")
                    or 0.0
                ),
                "pm25_pm10_ratio": measurement_summary.get("pm25_pm10_ratio"),
                "rh_pct": spatial_summary.get("rh_pct") or measurement_summary.get("rh_pct"),
                "wind_speed_ms": spatial_summary.get("wind_speed_ms"),
                "wind_dir_deg": spatial_summary.get("wind_dir_deg"),
                "blh_m": spatial_summary.get("blh_m") or measurement_summary.get("blh_m"),
                "season": infer_karnataka_season(anchor_iso),
                "hour_of_day": parse_utc_ts(anchor_iso).hour,
                "signature_tags": list(measurement_summary.get("flags") or []),
                "approximate_cause_title": approx_title,
                "approximate_cause_summary": dossier.executive_summary_markdown[:600],
                "dominant_hypothesis": dossier.dominant_hypothesis,
                "citations": [c.model_dump(mode="json") for c in dossier.citations],
                "provenance_tier": "agent_inferred",
                "source_investigation_id": investigation_id,
            }
        )

        sqlite_repo.complete_investigation(
            investigation_id,
            dossier,
            lead_model_used=active_lead_model,
            lead_interaction_id=lead_interaction_id,
            pinned_precedent_id=prec_id,
            hypothesis_scores=final_scores.model_dump(mode="json"),
        )

        await _emit(
            "dossier_ready",
            DossierReadyPayload(
                investigation_id=investigation_id,
                provenance_tier="agent_inferred",
                pinned_precedent_id=prec_id,
                lead_interaction_id=lead_interaction_id,
                dossier=dossier,
            ),
        )
        return dossier

    except Exception as exc:
        safe_msg = _sanitize_error_message(exc, cfg.GEMINI_API_KEY)
        sqlite_repo.fail_investigation(investigation_id, safe_msg)
        await _emit(
            "run_error",
            RunErrorPayload(
                code="investigation_runtime_error",
                message=safe_msg,
                recoverable=False,
            ),
        )
        raise
