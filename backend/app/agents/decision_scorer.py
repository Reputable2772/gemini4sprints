"""Calibrated 5-hypothesis & 4-authority scoring via ``gemini-decision-1`` + pivot detection.

Implements ARCHITECTURE.md Section 6.3:
- Evaluates all 7 closed-ended questions (2 ``choice`` + 5 ``noul``) in a single 0-output-token
  ``v1beta_client.decisions.create(model="gemini-decision-1", ...)`` pass.
- Provides a deterministic physics-grounded fallback scorer when ``GEMINI_API_KEY`` is unset
  in offline CI tests or when ``decisions.create`` encounters a transient error.
- Detects investigative direction pivots (``FR-AGNT-03``, ``BR-02``, ``BR-03``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.schemas import (
    ALL_AUTHORITY_IDS,
    ALL_HYPOTHESIS_IDS,
    HYPOTHESIS_LABELS,
    AuthorityId,
    DirectionPivotPayload,
    HypothesisId,
    HypothesisScoresPayload,
    StationMetadata,
    now_utc_iso,
)

logger = logging.getLogger(__name__)

DECISION_QUESTIONS: dict[str, dict[str, Any]] = {
    "dominant_hypothesis": {
        "type": "choice",
        "instructions": (
            "Given all verified telemetry, spatial, meteorological, precedent, and external "
            "evidence so far, which single root-cause hypothesis best explains this air-quality reading?"
        ),
        "criteria": {
            "sensor_fault": (
                "Telemetry corruption, flatlining, PM2.5 > PM10 physical impossibility, saturation, "
                "or isolated single-channel jump with flat co-pollutants."
            ),
            "humidity_inversion_artifact": (
                "High relative humidity (>=90%) hygroscopic optical scattering artifact and/or "
                "shallow boundary-layer stagnation without new emission surge."
            ),
            "localized_upwind_source": (
                "Valid localized emission (industrial stack/boiler, waste/garbage fire, construction "
                "dust) where nearby/upwind urban stations remain normal."
            ),
            "regional_or_festival_plume": (
                "City-wide or regional pollution episode affecting multiple stations or corroborated "
                "festival/regional smoke plume."
            ),
            "routine_diurnal_traffic": (
                "Normal or mildly elevated rush-hour/seasonal traffic pattern consistent with "
                "station diurnal baseline."
            ),
        },
    },
    "recommended_authority": {
        "type": "choice",
        "instructions": (
            "Which reviewing authority should handle follow-up action based on the supported "
            "hypothesis and station context?"
        ),
        "criteria": {
            "instrumentation_maintenance": (
                "Sensor calibration, optical inlet drying, or telemetry logger inspection."
            ),
            "municipal_ward_enforcement": (
                "BBMP or local municipal ward enforcement for open waste burning, construction dust, "
                "or local civic nuisance."
            ),
            "kspcb_industrial_inspectorate": (
                "KSPCB regional environmental inspectorate for industrial emissions, boilers, DG sets, "
                "or hazardous plumes."
            ),
            "public_health_advisory": (
                "KSPCB & public health air-quality advisory cell for city-wide/festival plumes, "
                "meteorological stagnation, or routine monitoring."
            ),
        },
    },
    "support_sensor_fault": {
        "type": "noul",
        "instructions": "Does the evidence independently support an instrumentation or sensor telemetry fault?",
    },
    "support_humidity_inversion": {
        "type": "noul",
        "instructions": (
            "Does the evidence independently support a high-humidity optical artifact or "
            "boundary-layer inversion mechanism?"
        ),
    },
    "support_localized_source": {
        "type": "noul",
        "instructions": "Does the evidence independently support a localized upwind emission source near this station?",
    },
    "support_regional_plume": {
        "type": "noul",
        "instructions": "Does the evidence independently support a city-wide, festival, or regional pollution plume?",
    },
    "support_routine_traffic": {
        "type": "noul",
        "instructions": "Is this spike largely explainable by routine diurnal rush-hour traffic?",
    },
}

_NOUL_KEY_MAP: dict[HypothesisId, str] = {
    "sensor_fault": "support_sensor_fault",
    "humidity_inversion_artifact": "support_humidity_inversion",
    "localized_upwind_source": "support_localized_source",
    "regional_or_festival_plume": "support_regional_plume",
    "routine_diurnal_traffic": "support_routine_traffic",
}


def build_evidence_summary_text(
    *,
    checkpoint: str,
    station: StationMetadata,
    measurement_summary: dict[str, Any] | None,
    spatial_summary: dict[str, Any] | None,
    matched_precedents: list[dict[str, Any]] | None,
    external_citations: list[dict[str, Any]] | None,
) -> str:
    """Format verified structured evidence into a compact input dossier for ``gemini-decision-1``."""
    lines = [
        f"Checkpoint: {checkpoint}",
        f"Station: {station.name} ({station.station_id}), City: {station.city}, Zone: {station.zone_type}, Tier: {station.tier}",
    ]
    if measurement_summary:
        lines.append(
            "Measurement Gate: "
            f"sensor_status={measurement_summary.get('sensor_status')}, "
            f"hard_sensor_fault={measurement_summary.get('hard_sensor_fault')}, "
            f"flatline_hours={measurement_summary.get('flatline_hours')}, "
            f"is_saturated={measurement_summary.get('is_saturated')}, "
            f"pm25_gt_pm10={measurement_summary.get('pm25_gt_pm10')}, "
            f"pm25={measurement_summary.get('pm25_at_anchor')}, "
            f"pm10={measurement_summary.get('pm10_at_anchor')}, "
            f"pm25_pm10_ratio={measurement_summary.get('pm25_pm10_ratio')} ({measurement_summary.get('aerosol_regime')}), "
            f"combustion_gas_surge={measurement_summary.get('combustion_gas_surge')}, "
            f"rh_pct={measurement_summary.get('rh_pct')}, "
            f"blh_m={measurement_summary.get('blh_m')}, "
            f"diurnal_z_score={measurement_summary.get('diurnal_z_score')}, "
            f"flags={measurement_summary.get('flags')}"
        )
    if spatial_summary:
        lines.append(
            "Spatial & Wind Expansion: "
            f"wind_speed_ms={spatial_summary.get('wind_speed_ms')}, "
            f"wind_dir_deg={spatial_summary.get('wind_dir_deg')} ({spatial_summary.get('wind_cardinal')}), "
            f"nearest_active_km={spatial_summary.get('nearest_active_km')}, "
            f"is_sparse_district={spatial_summary.get('is_sparse_district')}, "
            f"regional_plume_disconfirmed={spatial_summary.get('regional_plume_disconfirmed')}, "
            f"multi_station_corroborated={spatial_summary.get('multi_station_corroborated')}, "
            f"urban_clean_count={spatial_summary.get('urban_clean_count')}, "
            f"urban_spiking_count={spatial_summary.get('urban_spiking_count')}"
        )
    if matched_precedents:
        prec_titles = [
            f"{p.get('approximate_cause_title')} ({p.get('dominant_hypothesis')}, {p.get('provenance_tier')})"
            for p in matched_precedents[:3]
        ]
        lines.append(f"Matched Precedents: {'; '.join(prec_titles)}")
    if external_citations:
        ext_snippets = [
            f"[{c.get('source_type')}/{c.get('language')}] {c.get('title')}: {c.get('snippet', '')[:120]}"
            for c in external_citations[:5]
        ]
        lines.append(f"External Corroboration ({len(external_citations)} items): {' | '.join(ext_snippets)}")
    else:
        lines.append("External Corroboration: 0 verified external media/notice citations so far.")
    return "\n".join(lines)


def _select_rule_authority(
    dominant: HypothesisId,
    station: StationMetadata,
    measurement_summary: dict[str, Any] | None,
    external_citations: list[dict[str, Any]] | None,
) -> AuthorityId:
    """Align ``AuthorityId`` with ``dominant_hypothesis`` and station physics per ``BR-08``."""
    if dominant == "sensor_fault":
        return "instrumentation_maintenance"
    if dominant in ("regional_or_festival_plume", "humidity_inversion_artifact", "routine_diurnal_traffic"):
        return "public_health_advisory"

    # localized_upwind_source: distinguish industrial inspectorate vs municipal ward enforcement
    meas = measurement_summary or {}
    co_deltas = meas.get("co_pollutant_deltas") or {}
    so2_elevated = bool((co_deltas.get("so2") or {}).get("elevated"))
    aerosol = meas.get("aerosol_regime")

    ext_text = " ".join(
        f"{c.get('title', '')} {c.get('snippet', '')}".lower()
        for c in (external_citations or [])
    )
    has_waste_or_dust_cue = any(
        kw in ext_text
        for kw in ("garbage", "waste", "trash", "construction", "road dust", "ಕಸ", "ಧೂಳು")
    )
    has_industrial_cue = any(
        kw in ext_text
        for kw in ("industrial", "boiler", "factory", "stack", "chemical", "peenya", "ಕೈಗಾರಿಕ", "ಕಾರ್ಖಾನೆ")
    )

    if aerosol == "coarse_dust":
        return "municipal_ward_enforcement"
    if station.zone_type == "industrial" or so2_elevated or has_industrial_cue:
        return "kspcb_industrial_inspectorate"
    if has_waste_or_dust_cue:
        return "municipal_ward_enforcement"
    return "municipal_ward_enforcement" if station.zone_type in ("residential", "traffic") else "kspcb_industrial_inspectorate"


def score_deterministic_fallback(
    *,
    checkpoint: str,
    station: StationMetadata,
    measurement_summary: dict[str, Any] | None,
    spatial_summary: dict[str, Any] | None,
    matched_precedents: list[dict[str, Any]] | None = None,
    external_citations: list[dict[str, Any]] | None = None,
) -> HypothesisScoresPayload:
    """Deterministic physics-grounded scorer matching ``gemini-decision-1`` output schema."""
    meas = measurement_summary or {}
    spat = spatial_summary or {}

    hard_fault = bool(meas.get("hard_sensor_fault"))
    mist_flag = bool(meas.get("hygroscopic_mist_flag"))
    inv_flag = bool(meas.get("shallow_inversion_flag"))
    gas_surge = bool(meas.get("combustion_gas_surge"))
    is_routine = bool(meas.get("is_routine_diurnal"))

    has_spatial = bool(spatial_summary)
    reg_disconfirmed = bool(spat.get("regional_plume_disconfirmed"))
    multi_station = bool(spat.get("multi_station_corroborated"))
    urban_multi_spike = int(spat.get("urban_spiking_count") or 0) >= 2
    is_sparse = bool(spat.get("is_sparse_district"))

    ext_text = " ".join(
        f"{c.get('title', '')} {c.get('snippet', '')}".lower()
        for c in (external_citations or [])
    )
    festival_or_regional_media = any(
        kw in ext_text
        for kw in ("diwali", "deepavali", "festival", "cracker", "city-wide", "ದೀಪಾವಳಿ", "ಪಟಾಕಿ")
    )
    local_media = bool(external_citations) and not festival_or_regional_media

    if hard_fault and not urban_multi_spike:
        raw_probs: dict[HypothesisId, float] = {
            "sensor_fault": 0.85,
            "humidity_inversion_artifact": 0.05,
            "localized_upwind_source": 0.05,
            "regional_or_festival_plume": 0.02,
            "routine_diurnal_traffic": 0.03,
        }
        support: dict[HypothesisId, float] = {
            "sensor_fault": 0.94,
            "humidity_inversion_artifact": 0.08,
            "localized_upwind_source": 0.07,
            "regional_or_festival_plume": 0.03,
            "routine_diurnal_traffic": 0.05,
        }
    elif is_routine:
        raw_probs = {
            "sensor_fault": 0.04,
            "humidity_inversion_artifact": 0.12,
            "localized_upwind_source": 0.10,
            "regional_or_festival_plume": 0.06,
            "routine_diurnal_traffic": 0.68,
        }
        support = {
            "sensor_fault": 0.05,
            "humidity_inversion_artifact": 0.22,
            "localized_upwind_source": 0.16,
            "regional_or_festival_plume": 0.09,
            "routine_diurnal_traffic": 0.82,
        }
    elif mist_flag and not gas_surge and not multi_station:
        # EX-03 + EX-02: High-RH optical mist / stagnant boundary layer without combustion gas surge
        raw_probs = {
            "sensor_fault": 0.07,
            "humidity_inversion_artifact": 0.58 if is_sparse else 0.64,
            "localized_upwind_source": 0.15,
            "regional_or_festival_plume": 0.14 if is_sparse else 0.08,
            "routine_diurnal_traffic": 0.06,
        }
        support = {
            "sensor_fault": 0.12,
            "humidity_inversion_artifact": 0.86,
            "localized_upwind_source": 0.28,
            "regional_or_festival_plume": 0.30 if is_sparse else 0.12,
            "routine_diurnal_traffic": 0.14,
        }
    elif not has_spatial:
        # Post-measurement, pre-spatial on a valid particulate spike:
        # Both regional_or_festival_plume and localized_upwind_source remain active candidates!
        raw_probs = {
            "sensor_fault": 0.05,
            "humidity_inversion_artifact": 0.15 if inv_flag else 0.09,
            "localized_upwind_source": 0.36,
            "regional_or_festival_plume": 0.44 if not inv_flag else 0.38,
            "routine_diurnal_traffic": 0.06,
        }
        support = {
            "sensor_fault": 0.06,
            "humidity_inversion_artifact": 0.35 if inv_flag else 0.16,
            "localized_upwind_source": 0.58,
            "regional_or_festival_plume": 0.62,
            "routine_diurnal_traffic": 0.12,
        }
    elif reg_disconfirmed:
        # AC-02 / BR-03: Nearby/upwind urban stations (< 15 km) are clean -> regional plume ruled out!
        loc_prob = 0.81 if local_media else 0.74
        hum_prob = 0.11 if inv_flag else 0.08
        raw_probs = {
            "sensor_fault": 0.05,
            "humidity_inversion_artifact": hum_prob,
            "localized_upwind_source": loc_prob,
            "regional_or_festival_plume": 0.05,
            "routine_diurnal_traffic": max(0.03, round(1.0 - (0.05 + hum_prob + loc_prob + 0.05), 3)),
        }
        support = {
            "sensor_fault": 0.06,
            "humidity_inversion_artifact": 0.38 if inv_flag else 0.18,
            "localized_upwind_source": 0.92 if local_media else 0.84,
            "regional_or_festival_plume": 0.06,
            "routine_diurnal_traffic": 0.11,
        }
    elif multi_station or festival_or_regional_media:
        raw_probs = {
            "sensor_fault": 0.02,
            "humidity_inversion_artifact": 0.12 if inv_flag else 0.07,
            "localized_upwind_source": 0.09,
            "regional_or_festival_plume": 0.78 if not inv_flag else 0.73,
            "routine_diurnal_traffic": 0.04,
        }
        support = {
            "sensor_fault": 0.03,
            "humidity_inversion_artifact": 0.46 if inv_flag else 0.20,
            "localized_upwind_source": 0.19,
            "regional_or_festival_plume": 0.93,
            "routine_diurnal_traffic": 0.09,
        }
    elif is_sparse:
        # EX-02: Isolated district station (> 50 km) -> keep both localized & city-scale plausible!
        raw_probs = {
            "sensor_fault": 0.06,
            "humidity_inversion_artifact": 0.22 if inv_flag else 0.14,
            "localized_upwind_source": 0.44 if not festival_or_regional_media else 0.26,
            "regional_or_festival_plume": 0.28 if not festival_or_regional_media else 0.46,
            "routine_diurnal_traffic": 0.08,
        }
        support = {
            "sensor_fault": 0.09,
            "humidity_inversion_artifact": 0.42 if inv_flag else 0.24,
            "localized_upwind_source": 0.64,
            "regional_or_festival_plume": 0.52,
            "routine_diurnal_traffic": 0.15,
        }
    else:
        # Slightly nudge if precedents strongly favor one hypothesis
        prec_dom = matched_precedents[0].get("dominant_hypothesis") if matched_precedents else None
        raw_probs = {
            "sensor_fault": 0.06,
            "humidity_inversion_artifact": 0.16 if inv_flag else 0.10,
            "localized_upwind_source": 0.52 if prec_dom != "regional_or_festival_plume" else 0.36,
            "regional_or_festival_plume": 0.20 if prec_dom != "regional_or_festival_plume" else 0.36,
            "routine_diurnal_traffic": 0.06,
        }
        support = {
            "sensor_fault": 0.08,
            "humidity_inversion_artifact": 0.32 if inv_flag else 0.18,
            "localized_upwind_source": 0.72,
            "regional_or_festival_plume": 0.35,
            "routine_diurnal_traffic": 0.12,
        }

    total = sum(raw_probs.values()) or 1.0
    norm_probs: dict[HypothesisId, float] = {
        h: round(raw_probs[h] / total, 4) for h in ALL_HYPOTHESIS_IDS
    }
    # Fix rounding residual on leading entry
    dominant = max(ALL_HYPOTHESIS_IDS, key=lambda h: norm_probs[h])
    residual = round(1.0 - sum(norm_probs.values()), 4)
    norm_probs[dominant] = round(max(0.0, min(1.0, norm_probs[dominant] + residual)), 4)

    authority = _select_rule_authority(dominant, station, measurement_summary, external_citations)
    return HypothesisScoresPayload(
        checkpoint=checkpoint,
        dominant_hypothesis=dominant,
        dominant_confidence=round(norm_probs[dominant], 4),
        recommended_authority=authority,
        probabilities=norm_probs,
        independent_support={h: round(support[h], 4) for h in ALL_HYPOTHESIS_IDS},
    )


async def score_hypotheses_and_authority(
    *,
    checkpoint: str,
    station: StationMetadata,
    measurement_summary: dict[str, Any] | None,
    spatial_summary: dict[str, Any] | None,
    matched_precedents: list[dict[str, Any]] | None = None,
    external_citations: list[dict[str, Any]] | None = None,
    v1beta_client: Any | None = None,
    decision_model: str = "gemini-decision-1",
) -> tuple[HypothesisScoresPayload, float, str | None]:
    """Score competing hypotheses & authority via ``gemini-decision-1`` (with rule fallback).

    Returns ``(scores_payload, authority_confidence, optional_warning_str)``.
    """
    fallback = score_deterministic_fallback(
        checkpoint=checkpoint,
        station=station,
        measurement_summary=measurement_summary,
        spatial_summary=spatial_summary,
        matched_precedents=matched_precedents,
        external_citations=external_citations,
    )

    # Hard BR-02 guardrail: if hard telemetry fault is confirmed and nearby urban neighbors are NOT spiking,
    # sensor_fault + instrumentation_maintenance is mandatory regardless of LLM calibration noise.
    hard_fault = bool((measurement_summary or {}).get("hard_sensor_fault"))
    urban_multi_spike = int((spatial_summary or {}).get("urban_spiking_count") or 0) >= 2

    if v1beta_client is None:
        return fallback, fallback.dominant_confidence, None

    evidence_text = build_evidence_summary_text(
        checkpoint=checkpoint,
        station=station,
        measurement_summary=measurement_summary,
        spatial_summary=spatial_summary,
        matched_precedents=matched_precedents,
        external_citations=external_citations,
    )

    try:
        if hasattr(v1beta_client, "aio") and hasattr(v1beta_client.aio, "decisions"):
            resp = await v1beta_client.aio.decisions.create(
                model=decision_model,
                input=evidence_text,
                questions=DECISION_QUESTIONS,
            )
        else:
            resp = await asyncio.to_thread(
                v1beta_client.decisions.create,
                model=decision_model,
                input=evidence_text,
                questions=DECISION_QUESTIONS,
            )

        answers = getattr(resp, "answers", None) or (
            resp.get("answers") if isinstance(resp, dict) else None
        )
        if not answers:
            return fallback, fallback.dominant_confidence, None

        dom_ans = answers["dominant_hypothesis"]
        auth_ans = answers["recommended_authority"]

        raw_choice = getattr(dom_ans, "choice", None) or dom_ans.get("choice")
        raw_probs_map = getattr(dom_ans, "probabilities", None) or dom_ans.get("probabilities") or {}
        dom_conf = float(
            getattr(dom_ans, "confidence", None)
            or (dom_ans.get("confidence") if isinstance(dom_ans, dict) else 0.0)
            or 0.0
        )

        raw_auth = getattr(auth_ans, "choice", None) or auth_ans.get("choice")
        auth_conf = float(
            getattr(auth_ans, "confidence", None)
            or (auth_ans.get("confidence") if isinstance(auth_ans, dict) else 0.0)
            or 0.85
        )

        probs: dict[HypothesisId, float] = {}
        for h_id in ALL_HYPOTHESIS_IDS:
            probs[h_id] = max(0.0, float(raw_probs_map.get(h_id, fallback.probabilities[h_id])))
        total_p = sum(probs.values()) or 1.0
        probs = {h_id: round(probs[h_id] / total_p, 4) for h_id in ALL_HYPOTHESIS_IDS}

        dominant: HypothesisId = (
            raw_choice
            if raw_choice in ALL_HYPOTHESIS_IDS
            else max(ALL_HYPOTHESIS_IDS, key=lambda h: probs[h])
        )
        authority: AuthorityId = (
            raw_auth if raw_auth in ALL_AUTHORITY_IDS else fallback.recommended_authority
        )

        # Enforce BR-02 hard sensor fault override if confirmed
        if hard_fault and not urban_multi_spike and probs["sensor_fault"] < 0.5:
            return fallback, fallback.dominant_confidence, None

        indep_support: dict[HypothesisId, float] = {}
        for h_id, q_key in _NOUL_KEY_MAP.items():
            ans_item = answers.get(q_key)
            if ans_item is not None:
                noul_val = getattr(ans_item, "noul", None)
                if noul_val is None and isinstance(ans_item, dict):
                    noul_val = ans_item.get("noul")
                indep_support[h_id] = round(
                    float(noul_val if noul_val is not None else fallback.independent_support[h_id]),
                    4,
                )
            else:
                indep_support[h_id] = fallback.independent_support[h_id]

        payload = HypothesisScoresPayload(
            checkpoint=checkpoint,
            dominant_hypothesis=dominant,
            dominant_confidence=round(dom_conf or probs[dominant], 4),
            recommended_authority=authority,
            probabilities=probs,
            independent_support=indep_support,
        )
        return payload, round(auth_conf, 4), None
    except Exception as exc:  # noqa: BLE001
        warn = f"[decision_scorer:{checkpoint}] gemini-decision-1 fallback activated: {type(exc).__name__}"
        logger.debug(warn)
        return fallback, fallback.dominant_confidence, warn


def detect_score_pivot(
    *,
    prev_scores: HypothesisScoresPayload | None,
    new_scores: HypothesisScoresPayload,
    checkpoint: str,
    trigger_source: str,
    pivot_seq: int,
    measurement_summary: dict[str, Any] | None = None,
    spatial_summary: dict[str, Any] | None = None,
) -> DirectionPivotPayload | None:
    """Detect a mandatory direction change per ARCHITECTURE.md Section 6.3."""
    meas = measurement_summary or {}
    spat = spatial_summary or {}

    # Stage 1: Hard sensor fault detected immediately at post_measurement (AC-01 / BR-02)
    if (
        prev_scores is None
        and checkpoint == "post_measurement"
        and new_scores.dominant_hypothesis == "sensor_fault"
        and meas.get("hard_sensor_fault")
    ):
        flags_txt = ", ".join(meas.get("flags") or ["telemetry_corruption"])
        return DirectionPivotPayload(
            pivot_id=f"piv_{pivot_seq}",
            seq_ts=now_utc_iso(),
            checkpoint=checkpoint,
            from_hypothesis="localized_upwind_source",
            to_hypothesis="sensor_fault",
            trigger_source=trigger_source,
            rationale=(
                f"Stage-1 Measurement Gate flagged telemetry fault ({flags_txt}; "
                f"status={meas.get('sensor_status')}, flatline={meas.get('flatline_hours')}h). "
                "Pivoting away from ambient emission blame toward instrumentation maintenance review."
            ),
        )

    if prev_scores is None:
        return None

    from_hyp: HypothesisId | None = None
    to_hyp: HypothesisId = new_scores.dominant_hypothesis

    if prev_scores.dominant_hypothesis != new_scores.dominant_hypothesis:
        from_hyp = prev_scores.dominant_hypothesis
    else:
        # Check if a previously leading/co-leading hypothesis (p >= 0.25) dropped by >= 0.18
        for h_id in ALL_HYPOTHESIS_IDS:
            if h_id == to_hyp:
                continue
            prev_p = prev_scores.probabilities.get(h_id, 0.0)
            new_p = new_scores.probabilities.get(h_id, 0.0)
            if prev_p >= 0.25 and (prev_p - new_p) >= 0.18:
                from_hyp = h_id
                break

    if from_hyp is None or from_hyp == to_hyp:
        return None

    if checkpoint == "post_spatial" and spat.get("regional_plume_disconfirmed"):
        rationale = (
            f"Nearby/upwind urban stations remain clean ({spat.get('urban_clean_count', 0)} clean within "
            f"cluster under {spat.get('wind_cardinal', 'steady')} wind), disconfirming "
            f"{HYPOTHESIS_LABELS[from_hyp]} and redirecting investigation toward "
            f"{HYPOTHESIS_LABELS[to_hyp]}."
        )
    else:
        prev_p = prev_scores.probabilities.get(from_hyp, 0.0)
        new_p = new_scores.probabilities.get(from_hyp, 0.0)
        rationale = (
            f"New evidence from `{trigger_source}` reduced `{from_hyp}` probability from "
            f"{prev_p:.2f} to {new_p:.2f}, elevating `{to_hyp}` ({HYPOTHESIS_LABELS[to_hyp]})."
        )

    return DirectionPivotPayload(
        pivot_id=f"piv_{pivot_seq}",
        seq_ts=now_utc_iso(),
        checkpoint=checkpoint,
        from_hypothesis=from_hyp,
        to_hypothesis=to_hyp,
        trigger_source=trigger_source,
        rationale=rationale,
    )
