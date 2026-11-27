"""Unit tests for Measurement Integrity Gate, Statistical MAD Detector, and Spatial/Wind Pivots.

Proves `AC-01`, `AC-02`, `BR-02`, `BR-03`, `BR-04`, and `EX-01..03`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.detection import (
    analyze_spatial_context,
    classify_wind_sector,
    detect_anomalies_mad,
    evaluate_measurement_sanity,
    haversine_distance_km,
    initial_bearing_deg,
)
from app.schemas import StationMetadata, format_utc_ts


def _make_station(
    station_id: str,
    name: str,
    city: str,
    lat: float,
    lon: float,
    *,
    zone_type: str = "residential",
    tier: str = "core",
) -> StationMetadata:
    return StationMetadata(
        station_id=station_id,
        name=name,
        city=city,
        district=city,
        lat=lat,
        lon=lon,
        zone_type=zone_type,  # type: ignore[arg-type]
        tier=tier,  # type: ignore[arg-type]
        authority=f"KSPCB - {city}",
    )


# ---------------------------------------------------------------------------
# Measurement & Sensor Integrity Tests (`AC-01`, `BR-02`, `BR-04`, `EX-01`, `EX-03`)
# ---------------------------------------------------------------------------


def test_sensor_fault_flatline_and_impossible_pm25_gt_pm10_triggers_gate() -> None:
    """AC-01 / EX-01 / BR-02: 8h flatline + 999 ug/m3 jump with PM2.5 > PM10 & flat gases."""
    base_dt = datetime(2025, 11, 10, 0, 0, tzinfo=UTC)
    points = []
    # 8 consecutive identical flatlined hours (42.0 ug/m3)
    for h in range(8):
        points.append(
            {
                "ts": format_utc_ts(base_dt + timedelta(hours=h)),
                "pm25": 42.0,
                "pm10": 60.0,
                "no2": 22.0,
                "so2": 5.0,
                "co": 0.6,
                "rh_pct": 58.0,
                "blh_m": 520.0,
                "wind_speed_ms": 2.4,
                "sensor_status": "flatlined",
                "baseline_pm25_median": 40.0,
                "baseline_pm25_iqr": 14.0,
            }
        )
    # Hour 8: abrupt single-channel vertical jump to 999.0 while PM10=62.0 and gases stay flat
    anchor_dt = base_dt + timedelta(hours=8)
    points.append(
        {
            "ts": format_utc_ts(anchor_dt),
            "pm25": 999.0,
            "pm10": 62.0,
            "no2": 22.4,
            "so2": 5.1,
            "co": 0.62,
            "rh_pct": 59.0,
            "blh_m": 510.0,
            "wind_speed_ms": 2.5,
            "sensor_status": "saturated",
            "baseline_pm25_median": 40.0,
            "baseline_pm25_iqr": 14.0,
        }
    )

    res = evaluate_measurement_sanity(
        points,
        station_id="ka_blr_hebbal",
        anchor_ts=anchor_dt,
    )

    assert res.is_hard_sensor_fault is True
    assert res.flatline_hours == 8
    assert "flatline_streak" in res.flags
    assert "sensor_saturation" in res.flags
    assert "pm25_gt_pm10" in res.flags
    assert "single_point_vertical_jump" in res.flags
    assert res.aerosol_regime == "impossible_pm25_gt_pm10"
    assert res.gas_comovement is False
    assert res.sensor_status == "saturated"
    assert res.gate_recommendation == "halt_external_blame_check_neighbors"


def test_fine_combustion_plume_vs_coarse_dust_classification() -> None:
    """BR-04 / FR-MEAS-02: PM2.5/PM10 > 0.6 + gas surge => fine_combustion; < 0.4 => coarse_dust."""
    base_dt = datetime(2025, 11, 14, 0, 0, tzinfo=UTC)
    # Combustion plume at Peenya
    comb_points = [
        {
            "ts": format_utc_ts(base_dt + timedelta(hours=h)),
            "pm25": 44.0 + h * 2.0,
            "pm10": 78.0 + h * 2.0,
            "no2": 28.0,
            "so2": 8.0,
            "co": 0.75,
            "rh_pct": 62.0,
            "blh_m": 380.0,
            "wind_speed_ms": 2.8,
            "sensor_status": "ok",
            "baseline_pm25_median": 46.0,
            "baseline_pm25_iqr": 18.5,
        }
        for h in range(4)
    ]
    anchor_dt = base_dt + timedelta(hours=4)
    comb_points.append(
        {
            "ts": format_utc_ts(anchor_dt),
            "pm25": 248.4,
            "pm10": 318.0,
            "no2": 58.2,
            "so2": 31.4,
            "co": 2.15,
            "rh_pct": 64.0,
            "blh_m": 340.0,
            "wind_speed_ms": 2.9,
            "sensor_status": "ok",
            "baseline_pm25_median": 46.0,
            "baseline_pm25_iqr": 18.5,
        }
    )

    comb = evaluate_measurement_sanity(
        comb_points,
        station_id="ka_blr_peenya",
        anchor_ts=anchor_dt,
    )
    assert comb.is_hard_sensor_fault is False
    assert comb.sensor_status == "ok"
    assert comb.pm25_pm10_ratio == pytest.approx(248.4 / 318.0, rel=1e-3)
    assert comb.aerosol_regime == "fine_combustion"
    assert comb.gas_comovement is True
    assert set(comb.elevated_gases) >= {"no2", "so2", "co"}
    assert comb.gate_recommendation == "proceed_spatial_and_external"

    # Coarse dust resuspension (PM2.5/PM10 = 0.28 < 0.4, flat combustion gases)
    dust_points = [
        {
            "ts": format_utc_ts(base_dt + timedelta(hours=h)),
            "pm25": 32.0 + h,
            "pm10": 95.0 + h * 3.0,
            "no2": 20.0,
            "so2": 4.0,
            "co": 0.55,
            "rh_pct": 38.0,
            "blh_m": 920.0,
            "wind_speed_ms": 4.5,
            "sensor_status": "ok",
            "baseline_pm25_median": 34.0,
            "baseline_pm25_iqr": 12.0,
        }
        for h in range(4)
    ]
    dust_points.append(
        {
            "ts": format_utc_ts(anchor_dt),
            "pm25": 84.0,
            "pm10": 300.0,
            "no2": 21.5,
            "so2": 4.2,
            "co": 0.58,
            "rh_pct": 35.0,
            "blh_m": 950.0,
            "wind_speed_ms": 4.8,
            "sensor_status": "ok",
            "baseline_pm25_median": 34.0,
            "baseline_pm25_iqr": 12.0,
        }
    )
    dust = evaluate_measurement_sanity(
        dust_points,
        station_id="ka_blr_silk_board",
        anchor_ts=anchor_dt,
    )
    assert dust.is_hard_sensor_fault is False
    assert dust.aerosol_regime == "coarse_dust"
    assert dust.gas_comovement is False


def test_high_humidity_mist_and_shallow_inversion_screening() -> None:
    """EX-03 / BR-04 / FR-MEAS-03: RH >= 90% + BLH < 250m + calm winds + flat gases."""
    base_dt = datetime(2025, 12, 18, 0, 0, tzinfo=UTC)
    points = [
        {
            "ts": format_utc_ts(base_dt + timedelta(hours=h)),
            "pm25": 50.0 + h * 8.0,
            "pm10": 85.0 + h * 10.0,
            "no2": 18.0,
            "so2": 3.5,
            "co": 0.52,
            "rh_pct": 88.0,
            "blh_m": 280.0,
            "wind_speed_ms": 1.1,
            "sensor_status": "ok",
            "baseline_pm25_median": 42.0,
            "baseline_pm25_iqr": 15.0,
        }
        for h in range(3)
    ]
    dawn_dt = base_dt + timedelta(hours=3)
    points.append(
        {
            "ts": format_utc_ts(dawn_dt),
            "pm25": 156.0,
            "pm10": 198.0,
            "no2": 19.0,
            "so2": 3.6,
            "co": 0.55,
            "rh_pct": 95.0,
            "blh_m": 165.0,
            "wind_speed_ms": 0.6,
            "sensor_status": "ok",
            "baseline_pm25_median": 42.0,
            "baseline_pm25_iqr": 15.0,
        }
    )

    res = evaluate_measurement_sanity(
        points,
        station_id="ka_klb_lbs_nagar",
        anchor_ts=dawn_dt,
    )
    assert res.is_hard_sensor_fault is False
    assert res.hygroscopic_mist_flag is True
    assert res.uncorroborated_rh_artifact is True
    assert res.shallow_inversion_flag is True
    assert "high_rh_mist_artifact" in res.flags
    assert "shallow_blh_inversion" in res.flags
    assert "calm_wind_stagnation" in res.flags
    assert res.gate_recommendation == "screen_humidity_inversion"


def test_statistical_mad_detector_flags_contiguous_episode() -> None:
    """FR-DET-02: Rolling/diurnal/seasonal MAD detector groups contiguous anomalous hours."""
    start = datetime(2025, 11, 1, 0, 0, tzinfo=UTC)
    series = []
    for h in range(48):
        is_spike = 20 <= h <= 23
        pm25 = 260.0 if h == 22 else (175.0 if is_spike else 36.0 + (h % 5) * 1.5)
        series.append(
            {
                "ts": format_utc_ts(start + timedelta(hours=h)),
                "pm25": pm25,
                "pm10": pm25 * 1.3,
                "rh_pct": 68.0,
                "wind_speed_ms": 2.2,
                "wind_dir_deg": 95.0,
                "blh_m": 290.0,
                "sensor_status": "ok",
                "baseline_pm25_median": 38.0,
                "baseline_pm25_iqr": 14.0,
            }
        )

    episodes = detect_anomalies_mad(series, station_id="ka_blr_btm", pollutant="pm25")
    assert len(episodes) == 1
    ep = episodes[0]
    assert ep.duration_hours == 4
    assert ep.peak_value == 260.0
    assert ep.severity == "extreme"
    assert ep.peak_ts == format_utc_ts(start + timedelta(hours=22))


# ---------------------------------------------------------------------------
# Spatial & Wind Alignment Tests (`AC-02`, `BR-03`, `EX-02`, `FR-SPAT-01..03`)
# ---------------------------------------------------------------------------


def test_geodesic_bearing_and_wind_sector_cone_alignment() -> None:
    """FR-SPAT-01..03: Haversine distance, 0..360 bearing, and +-45 deg upwind cone."""
    peenya = (13.0270, 77.4940)
    # Station directly due West (~270 deg) vs East (~90 deg) vs North (~0 deg)
    west_neighbor = (13.0270, 77.4000)
    east_neighbor = (13.0270, 77.5900)
    north_neighbor = (13.1170, 77.4940)

    d_west = haversine_distance_km(*peenya, *west_neighbor)
    assert 9.5 <= d_west <= 11.0

    b_west = initial_bearing_deg(*peenya, *west_neighbor)
    b_east = initial_bearing_deg(*peenya, *east_neighbor)
    b_north = initial_bearing_deg(*peenya, *north_neighbor)
    assert 268.0 <= b_west <= 272.0
    assert 88.0 <= b_east <= 92.0
    assert b_north <= 2.0 or b_north >= 358.0

    # Wind blowing FROM WNW (290 deg) at 2.9 m/s:
    # West neighbor (270 deg, diff 20 deg <= 45) => upwind
    # East neighbor (90 deg, diff 160 deg >= 135) => downwind
    # North neighbor (0 deg, diff 70 deg) => crosswind
    assert classify_wind_sector(b_west, 290.0, 2.9) == "upwind"
    assert classify_wind_sector(b_east, 290.0, 2.9) == "downwind"
    assert classify_wind_sector(b_north, 290.0, 2.9) == "crosswind"
    # Calm wind < 1.0 m/s => calm_indeterminate
    assert classify_wind_sector(b_west, 290.0, 0.5) == "calm_indeterminate"


def test_contrasting_urban_spikes_regional_vs_localized_pivot() -> None:
    """AC-02 / BR-03: Synchronous urban spike vs isolated Peenya spike with clean upwind neighbors."""
    peenya = _make_station("ka_blr_peenya", "Peenya", "Bengaluru", 13.0270, 77.4940, zone_type="industrial")
    sanegurava = _make_station("ka_blr_sanegurava", "Sanegurava Halli", "Bengaluru", 12.9910, 77.5450)
    hebbal = _make_station("ka_blr_hebbal", "Hebbal", "Bengaluru", 13.0358, 77.5970, zone_type="traffic")
    nelamangala_upwind = _make_station("ka_blr_upwind_test", "Dasarahalli West", "Bengaluru", 13.0520, 77.4350)
    stations = [peenya, sanegurava, hebbal, nelamangala_upwind]

    # Case 1: Synchronous Bengaluru regional/festival plume
    sync_snaps = {
        "ka_blr_peenya": {
            "pm25": 265.0,
            "wind_speed_ms": 2.4,
            "wind_dir_deg": 292.0,
            "rh_pct": 68.0,
            "blh_m": 260.0,
            "sensor_status": "ok",
            "baseline_pm25_median": 46.0,
            "baseline_pm25_iqr": 18.0,
        },
        "ka_blr_sanegurava": {
            "pm25": 210.0,
            "sensor_status": "ok",
            "baseline_pm25_median": 38.0,
            "baseline_pm25_iqr": 15.0,
        },
        "ka_blr_hebbal": {
            "pm25": 230.0,
            "sensor_status": "ok",
            "baseline_pm25_median": 42.0,
            "baseline_pm25_iqr": 16.0,
        },
        "ka_blr_upwind_test": {
            "pm25": 195.0,
            "sensor_status": "ok",
            "baseline_pm25_median": 36.0,
            "baseline_pm25_iqr": 14.0,
        },
    }
    sync_res = analyze_spatial_context(peenya, stations, sync_snaps)
    assert sync_res.is_sparse_district is False
    assert sync_res.regional_plume_corroborated is True
    assert sync_res.disconfirms_regional_plume is False
    assert sync_res.spatial_classification == "regional_or_citywide_plume"
    assert sync_res.recommended_pivot_to is None

    # Case 2: Isolated Peenya spike while close (< 15 km) and WNW upwind neighbors remain clean
    local_snaps = {
        "ka_blr_peenya": {
            "pm25": 248.4,
            "wind_speed_ms": 2.9,
            "wind_dir_deg": 292.0,
            "rh_pct": 64.0,
            "blh_m": 340.0,
            "sensor_status": "ok",
            "baseline_pm25_median": 46.0,
            "baseline_pm25_iqr": 18.5,
        },
        "ka_blr_sanegurava": {
            "pm25": 35.0,
            "sensor_status": "ok",
            "baseline_pm25_median": 38.0,
            "baseline_pm25_iqr": 15.0,
        },
        "ka_blr_hebbal": {
            "pm25": 39.0,
            "sensor_status": "ok",
            "baseline_pm25_median": 42.0,
            "baseline_pm25_iqr": 16.0,
        },
        "ka_blr_upwind_test": {
            "pm25": 33.0,
            "sensor_status": "ok",
            "baseline_pm25_median": 36.0,
            "baseline_pm25_iqr": 14.0,
        },
    }
    local_res = analyze_spatial_context(peenya, stations, local_snaps)
    assert local_res.is_sparse_district is False
    assert local_res.nearest_active_km is not None and local_res.nearest_active_km < 15.0
    assert local_res.disconfirms_regional_plume is True
    assert local_res.spatial_classification == "localized_urban_anomaly"
    assert local_res.recommended_pivot_to == "localized_upwind_source"
    assert local_res.pivot_rationale is not None and "ruling out" in local_res.pivot_rationale

    # Also verify that if target has hard sensor fault + clean close neighbors => sensor_fault pivot
    fault_res = analyze_spatial_context(
        peenya,
        stations,
        local_snaps,
        target_has_hard_sensor_fault=True,
    )
    assert fault_res.disconfirms_regional_plume is True
    assert fault_res.spatial_classification == "isolated_sensor_glitch_confirmed"
    assert fault_res.recommended_pivot_to == "sensor_fault"


def test_sparse_district_station_does_not_falsely_disconfirm_citywide_plume() -> None:
    """EX-02 / BR-03: Nearest active station > 50 km sets is_sparse_district=True & avoids false dismissal."""
    kalaburagi = _make_station("ka_klb_lbs_nagar", "LBS Nagar", "Kalaburagi", 17.3297, 76.8343)
    bidar = _make_station("ka_bdr_naubad", "Naubad", "Bidar", 17.9104, 77.5199, tier="live_sparse")
    vijayapura = _make_station("ka_vjp_ibrahimpur", "Ibrahimpur", "Vijayapura", 16.8302, 75.7100, tier="live_sparse")
    stations = [kalaburagi, bidar, vijayapura]

    snaps = {
        "ka_klb_lbs_nagar": {
            "pm25": 162.0,
            "wind_speed_ms": 1.8,
            "wind_dir_deg": 75.0,
            "rh_pct": 94.0,
            "blh_m": 190.0,
            "sensor_status": "ok",
            "baseline_pm25_median": 44.0,
            "baseline_pm25_iqr": 16.0,
        },
        "ka_bdr_naubad": {
            "pm25": 36.0,
            "sensor_status": "ok",
            "baseline_pm25_median": 38.0,
            "baseline_pm25_iqr": 14.0,
        },
        "ka_vjp_ibrahimpur": {
            "pm25": 39.0,
            "sensor_status": "ok",
            "baseline_pm25_median": 40.0,
            "baseline_pm25_iqr": 15.0,
        },
    }

    res = analyze_spatial_context(kalaburagi, stations, snaps)
    assert res.nearest_active_km is not None and res.nearest_active_km > 50.0
    assert res.is_sparse_district is True
    assert res.disconfirms_regional_plume is False
    assert res.spatial_classification == "sparse_district_blind_spot"
    assert res.recommended_pivot_to is None
    assert len(res.unresolved_questions) == 1
    assert "sparse-network threshold" in res.unresolved_questions[0]
