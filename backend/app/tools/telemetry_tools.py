"""Agent Stage-1 Measurement & Sensor Integrity Gate (`inspect_measurement_integrity`).

Enforces ``FR-MEAS-01..04``, ``BR-02`` (Measurement-First Gate), ``BR-04`` (Multi-Pollutant
Physics), ``EX-01`` (Stuck/Impossible Sensor), ``EX-03`` (High-Humidity Mist), and ``AC-05``
(forcing ``window_hours_after = 0`` and ``ts <= anchor_ts`` in ``strict_replay``).
"""

from __future__ import annotations

import logging
import statistics
from typing import Any

from app.tools.temporal_gate import TemporalFence, format_utc_iso

logger = logging.getLogger(__name__)


def _station_attr(station: Any, name: str, default: Any = None) -> Any:
    if isinstance(station, dict):
        return station.get(name, default)
    return getattr(station, name, default)


def _longest_flatline_streak(values: list[float | None]) -> int:
    """Return longest run of identical non-null readings (rounded to 2 decimals)."""
    best = 0
    current = 0
    prev: float | None = None
    for val in values:
        if val is None:
            current = 0
            prev = None
            continue
        rounded = round(float(val), 2)
        if prev is not None and abs(rounded - prev) < 1e-4:
            current += 1
        else:
            current = 1
            prev = rounded
        best = max(best, current)
    return best


def _find_anchor_row(rows: list[dict[str, Any]], anchor_iso: str) -> tuple[int, dict[str, Any] | None]:
    if not rows:
        return -1, None
    for idx, row in enumerate(rows):
        if row.get("ts") == anchor_iso:
            return idx, row
    # Closest <= anchor_iso or trailing row
    best_idx = len(rows) - 1
    for idx, row in enumerate(rows):
        if str(row.get("ts", "")) <= anchor_iso:
            best_idx = idx
    return best_idx, rows[best_idx]


def inspect_measurement_integrity(
    *,
    duckdb_repo: Any,
    station: Any,
    fence: TemporalFence,
    pollutant: str = "pm25",
    window_hours_before: int = 12,
    window_hours_after: int = 4,
    anomaly_record: dict[str, Any] | None = None,
    citation_id: str = "C1",
) -> dict[str, Any]:
    """Inspect target station telemetry integrity and co-pollutant physics around ``anchor_ts``."""
    station_id = str(_station_attr(station, "station_id", "unknown"))
    station_name = str(_station_attr(station, "name", station_id))
    city = str(_station_attr(station, "city", "Karnataka"))

    # Hard temporal clamp: force window_hours_after = 0 in strict_replay (ARCHITECTURE.md 6.5 #1)
    effective_before = max(1, int(window_hours_before))
    effective_after = 0 if fence.operating_mode == "strict_replay" else max(0, int(window_hours_after))
    max_ts = fence.anchor_ts if fence.operating_mode == "strict_replay" else fence.window_end_ts

    rows = duckdb_repo.get_window_around_anchor(
        station_id=station_id,
        anchor_ts=fence.anchor_ts,
        hours_before=effective_before,
        hours_after=effective_after,
        max_ts=max_ts,
    )
    # Extra defense-in-depth Python filter in strict_replay
    anchor_iso = format_utc_iso(fence.anchor_ts)
    if fence.operating_mode == "strict_replay":
        rows = [r for r in rows if str(r.get("ts", "")) <= anchor_iso]

    history_summary_obj = duckdb_repo.get_station_history_summary(
        station_id=station_id,
        anchor_ts=fence.anchor_ts,
        max_ts=max_ts,
    )
    history_summary = (
        history_summary_obj.model_dump(mode="json")
        if hasattr(history_summary_obj, "model_dump")
        else dict(history_summary_obj or {})
    )

    expected_hours = max(1, effective_before + effective_after + 1)
    non_null_primary = [r.get(pollutant) for r in rows if r.get(pollutant) is not None]
    missing_rate = round(max(0.0, 1.0 - (len(non_null_primary) / max(len(rows), expected_hours))), 3)

    pm25_series = [r.get("pm25") for r in rows]
    # Flatline check before spike and across window (exclude the spike point itself if preceded by flatline)
    anchor_idx, anchor_row = _find_anchor_row(rows, anchor_iso)
    pre_spike_pm25 = pm25_series[:anchor_idx] if anchor_idx > 0 else pm25_pm10_safe(pm25_series)
    flatline_hours = max(
        _longest_flatline_streak(pm25_series),
        _longest_flatline_streak(pre_spike_pm25),
    )

    flags: list[str] = []
    if anomaly_record and anomaly_record.get("pre_sanity_flags"):
        for pre_flag in anomaly_record["pre_sanity_flags"]:
            if str(pre_flag) not in flags:
                flags.append(str(pre_flag))

    if not rows or anchor_row is None:
        flags.append("missing_telemetry_window")
        return {
            "station_id": station_id,
            "station_name": station_name,
            "pollutant": pollutant,
            "anchor_ts": anchor_iso,
            "window_hours_before": effective_before,
            "window_hours_after": effective_after,
            "points_inspected": 0,
            "sensor_status": "missing",
            "missing_rate": 1.0,
            "flatline_hours": 0,
            "is_saturated": False,
            "pm25_gt_pm10": False,
            "single_sample_jump_ratio": None,
            "hard_sensor_fault": False,
            "pm25_at_anchor": None,
            "pm10_at_anchor": None,
            "peak_value": None,
            "pm25_pm10_ratio": None,
            "aerosol_regime": "unknown",
            "co_pollutant_deltas": {},
            "combustion_gas_surge": False,
            "rh_pct": None,
            "blh_m": None,
            "wind_speed_ms": None,
            "wind_dir_deg": None,
            "hygroscopic_mist_flag": False,
            "shallow_inversion_flag": False,
            "baseline_pm25_median": None,
            "baseline_pm25_iqr": None,
            "diurnal_z_score": None,
            "is_routine_diurnal": False,
            "history_span_summary": history_summary,
            "flags": flags,
            "summary": f"No telemetry available for {station_name} at or before {anchor_iso}.",
            "citations": [],
        }

    pm25_anchor = anchor_row.get("pm25")
    pm10_anchor = anchor_row.get("pm10")
    valid_pm25 = [float(x) for x in pm25_series if x is not None]
    peak_value = max(valid_pm25) if valid_pm25 else pm25_anchor
    raw_status = str(anchor_row.get("sensor_status") or "ok")

    if missing_rate >= 0.4:
        flags.append("high_dropout_rate")

    if flatline_hours >= 4 and "flatline_streak" not in flags:
        flags.append("flatline_streak")

    is_saturated = bool(
        (pm25_anchor is not None and float(pm25_anchor) >= 995.0)
        or (peak_value is not None and float(peak_value) >= 995.0)
        or raw_status == "saturated"
    )
    if is_saturated and "saturated_channel" not in flags:
        flags.append("saturated_channel")

    pm25_gt_pm10 = bool(
        pm25_anchor is not None
        and pm10_anchor is not None
        and float(pm10_anchor) > 0.0
        and float(pm25_anchor) > float(pm10_anchor) * 1.05
    )
    if pm25_gt_pm10 and "pm25_gt_pm10" not in flags:
        flags.append("pm25_gt_pm10")

    # Single-sample vertical jump check vs surrounding window points
    other_pm25 = [
        float(r["pm25"])
        for i, r in enumerate(rows)
        if i != anchor_idx and r.get("pm25") is not None and float(r["pm25"]) < 900.0
    ]
    single_sample_jump_ratio: float | None = None
    if pm25_anchor is not None and len(other_pm25) >= 3:
        neighbor_med = max(statistics.median(other_pm25), 5.0)
        elevated_count = sum(1 for r in rows if (r.get("pm25") or 0.0) >= float(pm25_anchor) * 0.55)
        single_sample_jump_ratio = round(float(pm25_anchor) / neighbor_med, 2)
        if single_sample_jump_ratio >= 5.0 and elevated_count <= 1 and "single_sample_vertical_jump" not in flags:
            flags.append("single_sample_vertical_jump")

    # Co-located gases (NO2, SO2, CO, O3) co-movement check (FR-MEAS-02, BR-04)
    co_pollutant_deltas: dict[str, dict[str, float | bool | None]] = {}
    combustion_gas_surge = False
    for gas, rel_thresh, abs_thresh in (
        ("no2", 1.35, 12.0),
        ("so2", 1.45, 6.0),
        ("co", 1.35, 0.45),
        ("o3", 1.40, 20.0),
    ):
        gas_anchor = anchor_row.get(gas)
        gas_bg = [
            float(r[gas])
            for i, r in enumerate(rows)
            if abs(i - anchor_idx) >= 2 and r.get(gas) is not None
        ]
        if not gas_bg:
            gas_bg = [float(r[gas]) for r in rows if r.get(gas) is not None]
        bg_med = round(statistics.median(gas_bg), 3) if gas_bg else None
        if gas_anchor is not None and bg_med is not None:
            delta = round(float(gas_anchor) - bg_med, 3)
            ratio_g = round(float(gas_anchor) / max(bg_med, 0.1), 2)
            elevated = bool(ratio_g >= rel_thresh and delta >= abs_thresh)
            if elevated and gas in ("no2", "so2", "co"):
                combustion_gas_surge = True
            co_pollutant_deltas[gas] = {
                "at_anchor": round(float(gas_anchor), 3),
                "window_median": bg_med,
                "delta": delta,
                "elevated": elevated,
            }
        else:
            co_pollutant_deltas[gas] = {
                "at_anchor": round(float(gas_anchor), 3) if gas_anchor is not None else None,
                "window_median": bg_med,
                "delta": None,
                "elevated": False,
            }

    if combustion_gas_surge and "combustion_gas_co_movement" not in flags:
        flags.append("combustion_gas_co_movement")

    # PM2.5 / PM10 ratio & aerosol physics (BR-04)
    pm25_pm10_ratio: float | None = None
    aerosol_regime = "unknown"
    if pm25_anchor is not None and pm10_anchor is not None and float(pm10_anchor) > 0:
        pm25_pm10_ratio = round(float(pm25_anchor) / float(pm10_anchor), 3)
        if pm25_gt_pm10:
            aerosol_regime = "invalid_ratio"
        elif pm25_pm10_ratio > 0.6:
            aerosol_regime = "fine_combustion"
            if "high_pm25_pm10_ratio" not in flags:
                flags.append("high_pm25_pm10_ratio")
        elif pm25_pm10_ratio < 0.4:
            aerosol_regime = "coarse_dust"
            if "low_pm25_pm10_coarse_dust" not in flags:
                flags.append("low_pm25_pm10_coarse_dust")
        else:
            aerosol_regime = "mixed"

    # Meteorology & artifact checks (FR-MEAS-03, EX-03)
    rh_pct = anchor_row.get("rh_pct")
    blh_m = anchor_row.get("blh_m")
    wind_speed_ms = anchor_row.get("wind_speed_ms")
    wind_dir_deg = anchor_row.get("wind_dir_deg")

    hygroscopic_mist_flag = bool(rh_pct is not None and float(rh_pct) >= 90.0)
    if hygroscopic_mist_flag and "high_rh_hygroscopic_risk" not in flags:
        flags.append("high_rh_hygroscopic_risk")

    shallow_inversion_flag = bool(blh_m is not None and float(blh_m) < 250.0)
    if shallow_inversion_flag and "shallow_boundary_layer_inversion" not in flags:
        flags.append("shallow_boundary_layer_inversion")

    # Diurnal & seasonal baseline z-score (FR-MEAS-04)
    base_med = anchor_row.get("baseline_pm25_median")
    if base_med is None and anomaly_record:
        base_med = anomaly_record.get("baseline_value")
    base_iqr = anchor_row.get("baseline_pm25_iqr")
    diurnal_z_score: float | None = None
    if pm25_anchor is not None and base_med is not None:
        robust_sigma = max((float(base_iqr) if base_iqr is not None else 15.0) * 0.7413, 4.0)
        diurnal_z_score = round((float(pm25_anchor) - float(base_med)) / robust_sigma, 2)
    elif anomaly_record and anomaly_record.get("z_score") is not None:
        diurnal_z_score = round(float(anomaly_record["z_score"]), 2)

    # Determine effective sensor_status and hard_sensor_fault (BR-02, EX-01)
    hard_sensor_fault = bool(
        raw_status in ("flatlined", "saturated", "suspect")
        or is_saturated
        or pm25_gt_pm10
        or flatline_hours >= 4
        or ("single_sample_vertical_jump" in flags and not combustion_gas_surge)
    )

    if is_saturated:
        effective_status = "saturated"
    elif flatline_hours >= 4 or raw_status == "flatlined":
        effective_status = "flatlined"
    elif pm25_gt_pm10 or hard_sensor_fault:
        effective_status = "suspect"
    else:
        effective_status = raw_status if raw_status in ("ok", "missing") else "ok"

    # Optionally enrich from core-backend's app.detection.sanity if present
    try:
        from app.detection import sanity as sanity_mod

        eval_fn = getattr(sanity_mod, "evaluate_measurement_sanity", None) or getattr(
            sanity_mod, "assess_measurement_integrity", None
        )
        if callable(eval_fn):
            extra = eval_fn(rows, anchor_ts=anchor_iso)
            if isinstance(extra, dict):
                for f_item in extra.get("flags") or []:
                    if str(f_item) not in flags:
                        flags.append(str(f_item))
    except (ImportError, TypeError, ValueError, KeyError, AttributeError) as exc:
        logger.debug("Optional sanity module enrichment skipped: %s", exc)

    is_routine_diurnal = bool(
        not hard_sensor_fault
        and diurnal_z_score is not None
        and diurnal_z_score < 2.2
    )

    compact_ts = anchor_iso.replace("-", "").replace(":", "")
    if hard_sensor_fault:
        snippet_text = (
            f"Sensor fault ({effective_status}; {flatline_hours}h flatline). "
            f"PM2.5 {pm25_anchor} µg/m³ vs PM10 {pm10_anchor} µg/m³."
        )
    else:
        snippet_parts: list[str] = []
        if pm25_anchor is not None:
            snippet_parts.append(f"PM2.5 {float(pm25_anchor):g} µg/m³")
        if pm10_anchor is not None:
            snippet_parts.append(f"PM10 {float(pm10_anchor):g} µg/m³")
        if pm25_pm10_ratio is not None and not pm25_gt_pm10:
            snippet_parts.append(f"{round(pm25_pm10_ratio * 100)}% fine particles")
        if rh_pct is not None:
            snippet_parts.append(f"humidity {float(rh_pct):g}%")
        if blh_m is not None:
            snippet_parts.append(f"mixing height {float(blh_m):g} m")
        if combustion_gas_surge:
            snippet_parts.append("elevated NO₂/SO₂/CO")
        snippet_text = f"{', '.join(snippet_parts)}." if snippet_parts else f"Readings verified at {station_name}."

    citation = {
        "citation_id": citation_id,
        "source_type": "telemetry",
        "title": f"{station_name} Sensor",
        "url": f"#telemetry-{station_id}-{compact_ts}",
        "published_at": anchor_iso,
        "language": "en",
        "snippet": snippet_text,
        "spatial_relevance": f"On-site monitor · {city}",
    }

    if hard_sensor_fault:
        summary = (
            f"Sensor fault detected at {station_name} ({effective_status}, "
            f"{flatline_hours}h flatline; PM2.5 {pm25_anchor} µg/m³ vs PM10 {pm10_anchor} µg/m³)."
        )
    elif hygroscopic_mist_flag and not combustion_gas_surge:
        summary = (
            f"Sensor verified at {station_name}, with high humidity ({rh_pct}%) "
            f"and shallow mixing height ({blh_m} m) pointing to mist or trapped air."
        )
    else:
        detail_parts: list[str] = []
        if pm25_pm10_ratio is not None:
            if aerosol_regime == "coarse_dust":
                detail_parts.append(f"{round(pm25_pm10_ratio * 100)}% fine share, coarse dust")
            else:
                detail_parts.append(f"{round(pm25_pm10_ratio * 100)}% fine particles")
        detail_parts.append(
            "elevated combustion gases" if combustion_gas_surge else "normal background gases"
        )
        if rh_pct is not None:
            detail_parts.append(f"humidity {float(rh_pct):g}%")
        pm_disp = f"{float(pm25_anchor):g} µg/m³" if pm25_anchor is not None else "recorded"
        summary = f"Sensor verified at {station_name}: PM2.5 at {pm_disp} ({', '.join(detail_parts)})."

    return {
        "station_id": station_id,
        "station_name": station_name,
        "pollutant": pollutant,
        "anchor_ts": anchor_iso,
        "window_hours_before": effective_before,
        "window_hours_after": effective_after,
        "points_inspected": len(rows),
        "sensor_status": effective_status,
        "missing_rate": missing_rate,
        "flatline_hours": flatline_hours,
        "is_saturated": is_saturated,
        "pm25_gt_pm10": pm25_gt_pm10,
        "single_sample_jump_ratio": single_sample_jump_ratio,
        "hard_sensor_fault": hard_sensor_fault,
        "pm25_at_anchor": pm25_anchor,
        "pm10_at_anchor": pm10_anchor,
        "peak_value": peak_value,
        "pm25_pm10_ratio": pm25_pm10_ratio,
        "aerosol_regime": aerosol_regime,
        "co_pollutant_deltas": co_pollutant_deltas,
        "combustion_gas_surge": combustion_gas_surge,
        "rh_pct": rh_pct,
        "blh_m": blh_m,
        "wind_speed_ms": wind_speed_ms,
        "wind_dir_deg": wind_dir_deg,
        "hygroscopic_mist_flag": hygroscopic_mist_flag,
        "shallow_inversion_flag": shallow_inversion_flag,
        "baseline_pm25_median": base_med,
        "baseline_pm25_iqr": base_iqr,
        "diurnal_z_score": diurnal_z_score,
        "is_routine_diurnal": is_routine_diurnal,
        "history_span_summary": history_summary,
        "flags": flags,
        "summary": summary,
        "citations": [citation],
    }


def pm25_pm10_safe(values: list[float | None]) -> list[float | None]:
    return list(values)
