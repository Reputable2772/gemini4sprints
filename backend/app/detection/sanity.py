"""Measurement & Sensor Integrity Gate (`FR-MEAS-01..04`, `BR-02`, `BR-04`, `EX-01`, `EX-03`, `AC-01`)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from statistics import median
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.detection.statistical import compute_robust_z_score
from app.schemas import SensorStatus, format_utc_ts, parse_utc_ts

AerosolRegime = Literal[
    "impossible_pm25_gt_pm10",
    "fine_combustion",
    "mixed_urban",
    "coarse_dust",
    "unknown",
]

GateRecommendation = Literal[
    "halt_external_blame_check_neighbors",
    "screen_humidity_inversion",
    "proceed_spatial_and_external",
    "routine_diurnal_pattern",
]


class MeasurementSanityResult(BaseModel):
    """Structured output of the mandatory Stage-1 Measurement Integrity Gate (`BR-02`)."""

    station_id: str
    anchor_ts: str
    window_points_count: int
    sensor_status: SensorStatus
    missing_rate: float
    flatline_hours: int
    pm25_at_anchor: float | None = None
    pm10_at_anchor: float | None = None
    peak_value: float | None = None
    pm25_pm10_ratio: float | None = None
    aerosol_regime: AerosolRegime = "unknown"
    vertical_jump_ratio: float | None = None
    z_score: float | None = None
    baseline_pm25_median: float | None = None
    baseline_pm25_iqr: float | None = None
    rh_pct: float | None = None
    blh_m: float | None = None
    wind_speed_ms: float | None = None
    temp_c: float | None = None
    co_pollutant_deltas: dict[str, float | None] = Field(default_factory=dict)
    gas_comovement: bool = False
    elevated_gases: list[str] = Field(default_factory=list)
    hygroscopic_mist_flag: bool = False
    uncorroborated_rh_artifact: bool = False
    shallow_inversion_flag: bool = False
    is_hard_sensor_fault: bool = False
    is_routine_diurnal_envelope: bool = False
    flags: list[str] = Field(default_factory=list)
    gate_recommendation: GateRecommendation = "proceed_spatial_and_external"
    summary: str = ""


def _num(val: Any) -> float | None:
    if val is None:
        return None
    f = float(val)
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def _longest_flatline_streak(values: list[float | None], tol: float = 1e-4) -> int:
    """Return longest run length of identical non-null consecutive values."""
    best = 0
    cur_len = 0
    prev_val: float | None = None
    for v in values:
        if v is None:
            cur_len = 0
            prev_val = None
            continue
        if prev_val is not None and abs(v - prev_val) <= tol:
            cur_len += 1
        else:
            cur_len = 1
            prev_val = v
        best = max(best, cur_len)
    return best


def evaluate_measurement_sanity(
    window_points: Sequence[Mapping[str, Any]],
    *,
    station_id: str,
    anchor_ts: str | datetime,
    expected_window_hours: int | None = None,
) -> MeasurementSanityResult:
    """Evaluate telemetry quality, multi-pollutant physics, RH mist, and diurnal baseline (`FR-MEAS-01..04`)."""
    anchor_dt = parse_utc_ts(anchor_ts)
    anchor_iso = format_utc_ts(anchor_dt)

    if not window_points:
        return MeasurementSanityResult(
            station_id=station_id,
            anchor_ts=anchor_iso,
            window_points_count=0,
            sensor_status="missing",
            missing_rate=1.0,
            flatline_hours=0,
            is_hard_sensor_fault=True,
            flags=["no_telemetry_in_window", "high_missing_rate"],
            gate_recommendation="halt_external_blame_check_neighbors",
            summary="No telemetry points available in the inspection window; sensor dropout suspected.",
        )

    ordered = sorted(window_points, key=lambda r: parse_utc_ts(r["ts"]))
    n_rows = len(ordered)

    # Locate the point closest to anchor_dt (or peak if anchor exact match missing)
    anchor_idx = min(
        range(n_rows),
        key=lambda i: abs((parse_utc_ts(ordered[i]["ts"]) - anchor_dt).total_seconds()),
    )
    anchor_row = ordered[anchor_idx]

    pm25_series = [_num(r.get("pm25")) for r in ordered]
    non_null_pm25 = [v for v in pm25_series if v is not None]

    # 1. Missing dropout rate (FR-MEAS-01)
    denom = max(n_rows, expected_window_hours or n_rows, 1)
    missing_count = max(0, denom - len(non_null_pm25))
    for r in ordered:
        if str(r.get("sensor_status") or "ok") == "missing" and _num(r.get("pm25")) is not None:
            missing_count += 1
    missing_rate = round(min(1.0, missing_count / denom), 4)

    flags: list[str] = []
    if missing_rate >= 0.35:
        flags.append("high_missing_rate")

    # 2. >= 4h flatline streak (FR-MEAS-01, EX-01)
    flatline_hours = _longest_flatline_streak(pm25_series)
    status_flatline_count = sum(
        1 for r in ordered if str(r.get("sensor_status") or "") == "flatlined"
    )
    flatline_hours = max(flatline_hours, status_flatline_count)
    if flatline_hours >= 4:
        flags.append("flatline_streak")

    # Anchor & peak readings
    pm25_anchor = _num(anchor_row.get("pm25"))
    pm10_anchor = _num(anchor_row.get("pm10"))
    peak_val = max(non_null_pm25) if non_null_pm25 else None
    eval_pm25 = pm25_anchor if pm25_anchor is not None else peak_val

    # 3. Out-of-range saturation >= 995 ug/m3 or negative values (FR-MEAS-01, EX-01)
    has_negative = any(v < 0.0 for v in non_null_pm25)
    if has_negative:
        flags.append("negative_reading")

    has_saturation = (
        (eval_pm25 is not None and eval_pm25 >= 995.0)
        or (peak_val is not None and peak_val >= 995.0)
        or (pm10_anchor is not None and pm10_anchor >= 1995.0)
        or any(str(r.get("sensor_status") or "") == "saturated" for r in ordered)
    )
    if has_saturation:
        flags.append("sensor_saturation")

    # 4. PM2.5 / PM10 ratio & physical impossibility pm25 > pm10 * 1.05 (FR-MEAS-02, BR-04, EX-01)
    pm25_pm10_ratio: float | None = None
    aerosol_regime: AerosolRegime = "unknown"
    if pm25_anchor is not None and pm10_anchor is not None and pm10_anchor > 0.0:
        pm25_pm10_ratio = round(pm25_anchor / pm10_anchor, 4)
        if pm25_anchor > pm10_anchor * 1.05:
            flags.append("pm25_gt_pm10")
            aerosol_regime = "impossible_pm25_gt_pm10"
        elif pm25_pm10_ratio > 0.6:
            aerosol_regime = "fine_combustion"
        elif pm25_pm10_ratio < 0.4:
            aerosol_regime = "coarse_dust"
        else:
            aerosol_regime = "mixed_urban"

    # 5. Co-located gas co-movement (NO2, SO2, CO) & PM10 delta (FR-MEAS-02, BR-04)
    # Build pre-spike reference from earlier half of window (excluding anchor ± 1h if enough points)
    ref_rows = [
        ordered[i]
        for i in range(n_rows)
        if i < max(1, anchor_idx - 1)
    ]
    if not ref_rows:
        ref_rows = [ordered[i] for i in range(n_rows) if i != anchor_idx] or ordered

    co_pollutant_deltas: dict[str, float | None] = {}
    co_pollutant_rel: dict[str, float | None] = {}
    for pol in ("pm10", "no2", "so2", "co", "o3"):
        anchor_pol = _num(anchor_row.get(pol))
        ref_vals = [_num(r.get(pol)) for r in ref_rows]
        clean_refs = [v for v in ref_vals if v is not None]
        if anchor_pol is not None and clean_refs:
            ref_med = float(median(clean_refs))
            delta = anchor_pol - ref_med
            co_pollutant_deltas[pol] = round(delta, 4)
            co_pollutant_rel[pol] = round(delta / max(abs(ref_med), 0.1), 4)
        else:
            co_pollutant_deltas[pol] = None
            co_pollutant_rel[pol] = None

    elevated_gases: list[str] = []
    no2_d, no2_r = co_pollutant_deltas.get("no2"), co_pollutant_rel.get("no2")
    if no2_d is not None and (no2_d >= 12.0 or (no2_d >= 6.0 and (no2_r or 0.0) >= 0.35)):
        elevated_gases.append("no2")

    so2_d, so2_r = co_pollutant_deltas.get("so2"), co_pollutant_rel.get("so2")
    if so2_d is not None and (so2_d >= 6.0 or (so2_d >= 3.5 and (so2_r or 0.0) >= 0.40)):
        elevated_gases.append("so2")

    co_d, co_r = co_pollutant_deltas.get("co"), co_pollutant_rel.get("co")
    if co_d is not None and (co_d >= 0.35 or (co_d >= 0.20 and (co_r or 0.0) >= 0.35)):
        elevated_gases.append("co")

    gas_comovement = len(elevated_gases) > 0

    # 6. Single-point vertical jump (FR-MEAS-01, EX-01, AC-01)
    prev_pm25: float | None = None
    for i in range(anchor_idx - 1, -1, -1):
        if pm25_series[i] is not None:
            prev_pm25 = pm25_series[i]
            break
    next_pm25: float | None = None
    for i in range(anchor_idx + 1, n_rows):
        if pm25_series[i] is not None:
            next_pm25 = pm25_series[i]
            break

    vertical_jump_ratio: float | None = None
    if pm25_anchor is not None and prev_pm25 is not None:
        vertical_jump_ratio = round(pm25_anchor / max(prev_pm25, 1.0), 4)
        abs_jump = pm25_anchor - prev_pm25
        pm10_d = co_pollutant_deltas.get("pm10")
        pm10_flat = pm10_d is None or pm10_d < abs_jump * 0.25
        reverted_immediately = next_pm25 is not None and next_pm25 <= max(prev_pm25 * 1.5, 65.0)
        if (
            vertical_jump_ratio >= 3.5
            and abs_jump >= 120.0
            and (reverted_immediately or (not gas_comovement and pm10_flat))
        ):
            flags.append("single_point_vertical_jump")

    # 7. Meteorology screening: RH >= 90% mist & BLH < 250m inversion (FR-MEAS-03, BR-04, EX-03)
    rh_pct = _num(anchor_row.get("rh_pct"))
    blh_m = _num(anchor_row.get("blh_m"))
    wind_speed_ms = _num(anchor_row.get("wind_speed_ms"))
    temp_c = _num(anchor_row.get("temp_c"))

    hygroscopic_mist_flag = rh_pct is not None and rh_pct >= 90.0
    if hygroscopic_mist_flag:
        flags.append("high_rh_mist_artifact")
    uncorroborated_rh_artifact = hygroscopic_mist_flag and not gas_comovement
    if uncorroborated_rh_artifact:
        flags.append("uncorroborated_high_rh_spike")

    shallow_inversion_flag = blh_m is not None and blh_m < 250.0
    if shallow_inversion_flag:
        flags.append("shallow_blh_inversion")

    if wind_speed_ms is not None and wind_speed_ms < 1.2:
        flags.append("calm_wind_stagnation")

    # 8. Diurnal / seasonal baseline z-score (FR-MEAS-04)
    base_med = _num(anchor_row.get("baseline_pm25_median"))
    base_iqr = _num(anchor_row.get("baseline_pm25_iqr"))
    if base_med is None and non_null_pm25:
        ref_pm25 = [_num(r.get("pm25")) for r in ref_rows]
        clean_ref_pm25 = [v for v in ref_pm25 if v is not None]
        if clean_ref_pm25:
            base_med = round(float(median(clean_ref_pm25)), 4)

    z_score: float | None = None
    if eval_pm25 is not None and base_med is not None:
        z_score = compute_robust_z_score(
            eval_pm25,
            baseline_median=base_med,
            baseline_iqr=base_iqr,
            pollutant="pm25",
        )

    # 9. Overall sensor status & hard sensor fault gate (BR-02, AC-01)
    raw_anchor_status = str(anchor_row.get("sensor_status") or "ok")
    is_hard_sensor_fault = (
        "pm25_gt_pm10" in flags
        or "sensor_saturation" in flags
        or "negative_reading" in flags
        or ("flatline_streak" in flags and not gas_comovement)
        or ("single_point_vertical_jump" in flags and not gas_comovement)
        or (raw_anchor_status in {"flatlined", "saturated", "suspect"} and not gas_comovement)
        or pm25_anchor is None
    )

    if pm25_anchor is None or raw_anchor_status == "missing":
        eff_status: SensorStatus = "missing"
    elif has_saturation or raw_anchor_status == "saturated":
        eff_status = "saturated"
    elif flatline_hours >= 4 and (
        raw_anchor_status == "flatlined"
        or (prev_pm25 is not None and abs(pm25_anchor - prev_pm25) <= 1e-4)
    ):
        eff_status = "flatlined"
    elif is_hard_sensor_fault or raw_anchor_status == "suspect":
        eff_status = "suspect"
    else:
        eff_status = "ok"

    is_routine_diurnal_envelope = (
        not is_hard_sensor_fault and z_score is not None and z_score < 2.2
    )

    if is_hard_sensor_fault:
        gate_rec: GateRecommendation = "halt_external_blame_check_neighbors"
    elif is_routine_diurnal_envelope:
        gate_rec = "routine_diurnal_pattern"
    elif uncorroborated_rh_artifact:
        gate_rec = "screen_humidity_inversion"
    else:
        gate_rec = "proceed_spatial_and_external"

    # Build concise forensic summary string
    summary_parts: list[str] = []
    if pm25_anchor is not None:
        summary_parts.append(f"PM2.5={pm25_anchor:.1f} ug/m3")
    if pm10_anchor is not None and pm25_pm10_ratio is not None:
        summary_parts.append(
            f"PM10={pm10_anchor:.1f} ug/m3 (ratio={pm25_pm10_ratio:.2f}, {aerosol_regime})"
        )
    if z_score is not None:
        summary_parts.append(f"diurnal z={z_score:.2f}")
    if flatline_hours >= 4:
        summary_parts.append(f"flatline_streak={flatline_hours}h")
    if gas_comovement:
        summary_parts.append(f"co-moving gases={','.join(elevated_gases)}")
    else:
        summary_parts.append("no combustion gas surge")
    if rh_pct is not None:
        summary_parts.append(f"RH={rh_pct:.0f}%")
    if blh_m is not None:
        summary_parts.append(f"BLH={blh_m:.0f}m")
    if flags:
        summary_parts.append(f"flags={flags}")

    return MeasurementSanityResult(
        station_id=station_id,
        anchor_ts=anchor_iso,
        window_points_count=n_rows,
        sensor_status=eff_status,
        missing_rate=missing_rate,
        flatline_hours=flatline_hours,
        pm25_at_anchor=round(pm25_anchor, 4) if pm25_anchor is not None else None,
        pm10_at_anchor=round(pm10_anchor, 4) if pm10_anchor is not None else None,
        peak_value=round(peak_val, 4) if peak_val is not None else None,
        pm25_pm10_ratio=pm25_pm10_ratio,
        aerosol_regime=aerosol_regime,
        vertical_jump_ratio=vertical_jump_ratio,
        z_score=z_score,
        baseline_pm25_median=round(base_med, 4) if base_med is not None else None,
        baseline_pm25_iqr=round(base_iqr, 4) if base_iqr is not None else None,
        rh_pct=round(rh_pct, 4) if rh_pct is not None else None,
        blh_m=round(blh_m, 4) if blh_m is not None else None,
        wind_speed_ms=round(wind_speed_ms, 4) if wind_speed_ms is not None else None,
        temp_c=round(temp_c, 4) if temp_c is not None else None,
        co_pollutant_deltas=co_pollutant_deltas,
        gas_comovement=gas_comovement,
        elevated_gases=elevated_gases,
        hygroscopic_mist_flag=hygroscopic_mist_flag,
        uncorroborated_rh_artifact=uncorroborated_rh_artifact,
        shallow_inversion_flag=shallow_inversion_flag,
        is_hard_sensor_fault=is_hard_sensor_fault,
        is_routine_diurnal_envelope=is_routine_diurnal_envelope,
        flags=flags,
        gate_recommendation=gate_rec,
        summary="; ".join(summary_parts),
    )
