"""Deterministic rolling, diurnal, and seasonal MAD anomaly detector (`FR-DET-02`, `FR-MEAS-04`)."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.schemas import (
    AnomalySeverity,
    PollutantId,
    SeverityLevel,
    format_utc_ts,
    infer_karnataka_season,
    parse_utc_ts,
)

_MIN_SIGMA_BY_POLLUTANT: dict[str, float] = {
    "pm25": 4.0,
    "pm10": 8.0,
    "no2": 3.0,
    "so2": 2.0,
    "co": 0.15,
    "o3": 4.0,
}

_SEVERITY_FLOORS: dict[str, tuple[float, float, float]] = {
    # (moderate_abs, high_abs, extreme_abs)
    "pm25": (75.0, 115.0, 180.0),
    "pm10": (140.0, 220.0, 340.0),
    "no2": (60.0, 95.0, 140.0),
    "so2": (30.0, 55.0, 90.0),
    "co": (1.8, 2.8, 4.2),
    "o3": (100.0, 140.0, 180.0),
}


class BaselineStats(BaseModel):
    """Robust statistical baseline for a `(season, hour_of_day)` bucket."""

    median: float
    iqr: float
    mad: float
    robust_sigma: float
    sample_count: int


class DetectedAnomalyEpisode(BaseModel):
    """Contiguous anomaly episode flagged by `rolling_seasonal_mad`."""

    anomaly_id: str
    station_id: str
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
    detector_source: str = "rolling_seasonal_mad"
    pm25_pm10_ratio: float | None = None
    rh_at_peak: float | None = None
    wind_speed_at_peak: float | None = None
    wind_dir_at_peak: float | None = None
    blh_at_peak: float | None = None
    pre_sanity_flags: list[str] = Field(default_factory=list)


def _quantile_sorted(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _build_stats(values: list[float], min_sigma: float) -> BaselineStats:
    if not values:
        return BaselineStats(
            median=0.0,
            iqr=min_sigma / 0.7413,
            mad=min_sigma / 1.4826,
            robust_sigma=min_sigma,
            sample_count=0,
        )
    s = sorted(values)
    med = _quantile_sorted(s, 0.50)
    p25 = _quantile_sorted(s, 0.25)
    p75 = _quantile_sorted(s, 0.75)
    iqr = max(0.0, p75 - p25)
    abs_devs = sorted(abs(v - med) for v in s)
    mad = _quantile_sorted(abs_devs, 0.50)
    sigma = max(min_sigma, 1.4826 * mad, 0.7413 * iqr)
    return BaselineStats(
        median=round(med, 4),
        iqr=round(iqr, 4),
        mad=round(mad, 4),
        robust_sigma=round(sigma, 4),
        sample_count=len(s),
    )


def compute_robust_z_score(
    value: float,
    baseline_median: float,
    baseline_iqr: float | None = None,
    baseline_mad: float | None = None,
    pollutant: str = "pm25",
    min_sigma: float | None = None,
) -> float:
    """Compute robust MAD / IQR standardized z-score above station diurnal/seasonal baseline."""
    floor_sigma = (
        min_sigma
        if min_sigma is not None
        else _MIN_SIGMA_BY_POLLUTANT.get(pollutant, 4.0)
    )
    sigma_candidates = [floor_sigma]
    if baseline_mad is not None and baseline_mad > 0:
        sigma_candidates.append(1.4826 * baseline_mad)
    if baseline_iqr is not None and baseline_iqr > 0:
        sigma_candidates.append(0.7413 * baseline_iqr)
    sigma = max(sigma_candidates)
    return round((float(value) - float(baseline_median)) / sigma, 4)


def calibrate_anomaly_probability(z_score: float) -> float:
    """Map robust z-score onto calibrated `[0.01, 0.999]` anomaly probability."""
    exponent = max(-20.0, min(20.0, -(z_score - 2.5) * 1.15))
    prob = 1.0 / (1.0 + math.exp(exponent))
    return round(min(0.999, max(0.01, prob)), 4)


def classify_anomaly_severity(
    z_score: float,
    peak_value: float,
    pollutant: str = "pm25",
) -> SeverityLevel:
    """Classify reading severity combining robust baseline z-score and absolute concentration."""
    mod_abs, high_abs, ext_abs = _SEVERITY_FLOORS.get(pollutant, (75.0, 115.0, 180.0))
    if z_score < 2.5 and peak_value < mod_abs:
        return "normal"
    if z_score >= 5.5 or peak_value >= ext_abs:
        return "extreme"
    if z_score >= 3.8 or peak_value >= high_abs:
        return "high"
    if z_score >= 2.5 or peak_value >= mod_abs:
        return "moderate"
    return "normal"


def compute_diurnal_seasonal_baselines(
    points: Sequence[Mapping[str, Any]],
    pollutant: str = "pm25",
) -> dict[tuple[str, int], BaselineStats]:
    """Compute `(season, hour_of_day)` robust median/IQR/MAD baselines from historical telemetry."""
    min_sigma = _MIN_SIGMA_BY_POLLUTANT.get(pollutant, 4.0)
    by_season_hour: dict[tuple[str, int], list[float]] = defaultdict(list)
    by_hour: dict[int, list[float]] = defaultdict(list)
    all_vals: list[float] = []

    for row in points:
        val = row.get(pollutant)
        ts_raw = row.get("ts")
        status = str(row.get("sensor_status") or "ok")
        if val is None or ts_raw is None:
            continue
        if status in {"missing", "flatlined", "saturated"}:
            continue
        fval = float(val)
        if math.isnan(fval) or math.isinf(fval) or fval < 0:
            continue
        dt = parse_utc_ts(ts_raw)
        season = infer_karnataka_season(dt)
        by_season_hour[(season, dt.hour)].append(fval)
        by_hour[dt.hour].append(fval)
        all_vals.append(fval)

    global_stats = _build_stats(all_vals, min_sigma=min_sigma)
    hour_stats = {h: _build_stats(vals, min_sigma=min_sigma) for h, vals in by_hour.items()}

    seasons = ("winter_dry", "summer_premonsoon", "monsoon", "postmonsoon_festive")
    result: dict[tuple[str, int], BaselineStats] = {}
    for season in seasons:
        for hour in range(24):
            bucket = by_season_hour.get((season, hour), [])
            if len(bucket) >= 5:
                result[(season, hour)] = _build_stats(bucket, min_sigma=min_sigma)
            elif hour in hour_stats and hour_stats[hour].sample_count >= 3:
                result[(season, hour)] = hour_stats[hour]
            else:
                result[(season, hour)] = global_stats
    return result


def detect_anomalies_mad(
    points: Sequence[Mapping[str, Any]],
    station_id: str,
    pollutant: PollutantId = "pm25",
    *,
    z_threshold: float = 2.8,
    min_peak_value: float | None = None,
    max_gap_hours: int = 1,
) -> list[DetectedAnomalyEpisode]:
    """Detect contiguous pollutant anomaly episodes using rolling/seasonal MAD baselines."""
    if not points:
        return []

    ordered = sorted(points, key=lambda p: parse_utc_ts(p["ts"]))
    computed_baselines = compute_diurnal_seasonal_baselines(ordered, pollutant=pollutant)
    mod_floor = _SEVERITY_FLOORS.get(pollutant, (75.0, 115.0, 180.0))[0]
    eff_min_peak = min_peak_value if min_peak_value is not None else mod_floor * 0.85

    flagged_rows: list[tuple[datetime, Mapping[str, Any], float, float]] = []
    for row in ordered:
        val = row.get(pollutant)
        if val is None:
            continue
        fval = float(val)
        if math.isnan(fval) or math.isinf(fval):
            continue
        dt = parse_utc_ts(row["ts"])

        row_med = row.get("baseline_pm25_median") if pollutant == "pm25" else None
        row_iqr = row.get("baseline_pm25_iqr") if pollutant == "pm25" else None
        if row_med is not None:
            base_med = float(row_med)
            z = compute_robust_z_score(
                fval,
                baseline_median=base_med,
                baseline_iqr=float(row_iqr) if row_iqr is not None else None,
                pollutant=pollutant,
            )
        else:
            bstats = computed_baselines[(infer_karnataka_season(dt), dt.hour)]
            base_med = bstats.median
            z = compute_robust_z_score(
                fval,
                baseline_median=bstats.median,
                baseline_iqr=bstats.iqr,
                baseline_mad=bstats.mad,
                pollutant=pollutant,
            )

        if z >= z_threshold:
            flagged_rows.append((dt, row, base_med, z))

    if not flagged_rows:
        return []

    # Group contiguous or 1-hour-bridged exceedance points into episodes
    clusters: list[list[tuple[datetime, Mapping[str, Any], float, float]]] = [[flagged_rows[0]]]
    max_gap_sec = max(1, max_gap_hours + 1) * 3600
    for item in flagged_rows[1:]:
        prev_dt = clusters[-1][-1][0]
        if (item[0] - prev_dt).total_seconds() <= max_gap_sec:
            clusters[-1].append(item)
        else:
            clusters.append([item])

    episodes: list[DetectedAnomalyEpisode] = []
    for cluster in clusters:
        peak_dt, peak_row, peak_base, peak_z = max(
            cluster, key=lambda item: (float(item[1][pollutant]), item[3])
        )
        peak_val = float(peak_row[pollutant])
        if peak_val < eff_min_peak:
            continue

        onset_dt = cluster[0][0]
        end_dt = cluster[-1][0]
        duration_h = max(1, int((end_dt - onset_dt).total_seconds() // 3600) + 1)
        sev = classify_anomaly_severity(peak_z, peak_val, pollutant=pollutant)
        if sev == "normal":
            sev = "moderate"

        pm25_v = peak_row.get("pm25")
        pm10_v = peak_row.get("pm10")
        ratio: float | None = None
        pre_flags: list[str] = []
        if pm25_v is not None and pm10_v is not None and float(pm10_v) > 0:
            ratio = round(float(pm25_v) / float(pm10_v), 4)
            if float(pm25_v) > float(pm10_v) * 1.05:
                pre_flags.append("pm25_gt_pm10")
        if pm25_v is not None and float(pm25_v) >= 995.0:
            pre_flags.append("sensor_saturation")
        rh_v = peak_row.get("rh_pct")
        if rh_v is not None and float(rh_v) >= 90.0:
            pre_flags.append("high_rh_mist_artifact")
        status_str = str(peak_row.get("sensor_status") or "ok")
        if status_str in {"flatlined", "saturated", "suspect"}:
            pre_flags.append(f"status_{status_str}")

        stamp = peak_dt.strftime("%Y%m%dT%H%MZ")
        anom_id = f"anom_{station_id}_{stamp}"

        episodes.append(
            DetectedAnomalyEpisode(
                anomaly_id=anom_id,
                station_id=station_id,
                pollutant=pollutant,
                onset_ts=format_utc_ts(onset_dt),
                peak_ts=format_utc_ts(peak_dt),
                end_ts=format_utc_ts(end_dt),
                duration_hours=duration_h,
                peak_value=round(peak_val, 4),
                baseline_value=round(peak_base, 4),
                z_score=round(peak_z, 4),
                anomaly_probability=calibrate_anomaly_probability(peak_z),
                severity=sev,
                detector_source="rolling_seasonal_mad",
                pm25_pm10_ratio=ratio,
                rh_at_peak=round(float(rh_v), 4) if rh_v is not None else None,
                wind_speed_at_peak=(
                    round(float(peak_row["wind_speed_ms"]), 4)
                    if peak_row.get("wind_speed_ms") is not None
                    else None
                ),
                wind_dir_at_peak=(
                    round(float(peak_row["wind_dir_deg"]), 4)
                    if peak_row.get("wind_dir_deg") is not None
                    else None
                ),
                blh_at_peak=(
                    round(float(peak_row["blh_m"]), 4)
                    if peak_row.get("blh_m") is not None
                    else None
                ),
                pre_sanity_flags=pre_flags,
            )
        )

    return episodes
