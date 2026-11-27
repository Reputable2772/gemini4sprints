"""Spatial neighbor comparison, wind-cone alignment, and sparse-district guardrails (`FR-SPAT-01..03`, `BR-03`, `EX-02`, `AC-02`)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.detection.statistical import compute_robust_z_score
from app.schemas import HypothesisId, NeighborComparisonItem, StationMetadata

EARTH_RADIUS_KM = 6371.0088

SectorAlignment = Literal["upwind", "downwind", "crosswind", "calm_indeterminate"]
SpatialClassification = Literal[
    "regional_or_citywide_plume",
    "localized_urban_anomaly",
    "isolated_sensor_glitch_confirmed",
    "sparse_district_blind_spot",
    "indeterminate",
]


class SpatialAnalysisResult(BaseModel):
    """Structured output of spatial neighbor & wind-sector expansion (`FR-SPAT-01..03`)."""

    target_station_id: str
    target_station_name: str
    target_city: str
    wind_speed_ms: float | None = None
    wind_dir_deg: float | None = None
    blh_m: float | None = None
    rh_pct: float | None = None
    temp_c: float | None = None
    precip_mm: float | None = None
    target_pm25: float | None = None
    nearest_active_km: float | None = None
    is_sparse_district: bool = False
    urban_cluster_radius_km: float = 15.0
    sparse_neighbor_threshold_km: float = 50.0
    urban_cluster_spike_count: int = 0
    urban_cluster_clean_count: int = 0
    upwind_spike_count: int = 0
    upwind_clean_count: int = 0
    regional_plume_corroborated: bool = False
    disconfirms_regional_plume: bool = False
    spatial_classification: SpatialClassification = "indeterminate"
    recommended_pivot_to: HypothesisId | None = None
    pivot_rationale: str | None = None
    unresolved_questions: list[str] = Field(default_factory=list)
    summary: str = ""
    neighbors: list[NeighborComparisonItem] = Field(default_factory=list)


def _num(val: Any) -> float | None:
    if val is None:
        return None
    f = float(val)
    if math.isnan(f) or math.isinf(f):
        return None
    return f


def haversine_distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute exact Haversine great-circle distance in kilometers."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return round(EARTH_RADIUS_KM * c, 2)


def initial_bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute initial compass bearing `[0.0, 360.0)` FROM `(lat1, lon1)` TO `(lat2, lon2)`."""
    if abs(lat1 - lat2) < 1e-12 and abs(lon1 - lon2) < 1e-12:
        return 0.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlambda = math.radians(lon2 - lon1)
    x = math.sin(dlambda) * math.cos(phi2)
    y = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlambda)
    theta = math.degrees(math.atan2(x, y))
    return round((theta + 360.0) % 360.0, 2)


def angular_difference_deg(angle_a: float, angle_b: float) -> float:
    """Return shortest angular separation in `[0.0, 180.0]` degrees."""
    diff = abs((angle_a - angle_b) % 360.0)
    return 360.0 - diff if diff > 180.0 else diff


def classify_wind_sector(
    bearing_to_neighbor_deg: float,
    wind_from_dir_deg: float | None,
    wind_speed_ms: float | None,
    *,
    calm_threshold_ms: float = 1.0,
    cone_half_angle_deg: float = 45.0,
) -> SectorAlignment:
    """Classify neighbor alignment relative to meteorological FROM wind vector (`FR-SPAT-03`).

    - `upwind`: `wind_speed_ms >= 1.0` and `|bearing - wind_dir_deg| <= 45 deg`
    - `downwind`: `wind_speed_ms >= 1.0` and `|bearing - wind_dir_deg| >= 135 deg` (`135..225 deg`)
    - `crosswind`: `45 deg < |bearing - wind_dir_deg| < 135 deg`
    - `calm_indeterminate`: `wind_speed_ms < 1.0` or wind metadata missing
    """
    if (
        wind_speed_ms is None
        or wind_from_dir_deg is None
        or wind_speed_ms < calm_threshold_ms
    ):
        return "calm_indeterminate"

    diff = angular_difference_deg(bearing_to_neighbor_deg, wind_from_dir_deg)
    if diff <= cone_half_angle_deg:
        return "upwind"
    if diff >= (180.0 - cone_half_angle_deg):
        return "downwind"
    return "crosswind"


def analyze_spatial_context(
    target_station: StationMetadata,
    all_stations: Sequence[StationMetadata],
    anchor_snapshots: Mapping[str, Mapping[str, Any]],
    *,
    neighbor_windows: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    radius_km: float = 50.0,
    urban_cluster_radius_km: float = 15.0,
    sparse_neighbor_threshold_km: float = 50.0,
    target_has_hard_sensor_fault: bool = False,
    spike_z_threshold: float = 2.5,
    spike_pm25_floor: float = 90.0,
) -> SpatialAnalysisResult:
    """Compare target station against regional network, wind sectors, and sparse-district thresholds."""
    target_snap = anchor_snapshots.get(target_station.station_id, {})
    wind_speed = _num(target_snap.get("wind_speed_ms"))
    wind_dir = _num(target_snap.get("wind_dir_deg"))
    blh_m = _num(target_snap.get("blh_m"))
    rh_pct = _num(target_snap.get("rh_pct"))
    temp_c = _num(target_snap.get("temp_c"))
    precip_mm = _num(target_snap.get("precip_mm"))
    target_pm25 = _num(target_snap.get("pm25"))

    all_neighbor_items: list[NeighborComparisonItem] = []
    active_distances_all: list[float] = []

    for st in all_stations:
        if st.station_id == target_station.station_id:
            continue

        dist_km = haversine_distance_km(
            target_station.lat, target_station.lon, st.lat, st.lon
        )
        bearing = initial_bearing_deg(
            target_station.lat, target_station.lon, st.lat, st.lon
        )
        sector = classify_wind_sector(bearing, wind_dir, wind_speed)

        snap = anchor_snapshots.get(st.station_id)
        pm25_val = _num(snap.get("pm25")) if snap else None
        status_str = str(snap.get("sensor_status") or "ok") if snap else "missing"
        base_med = _num(snap.get("baseline_pm25_median")) if snap else None
        base_iqr = _num(snap.get("baseline_pm25_iqr")) if snap else None

        is_usable = (
            snap is not None
            and pm25_val is not None
            and status_str not in {"missing", "flatlined", "saturated"}
        )

        z_at_anchor: float | None = None
        if not is_usable:
            rel: Literal["synchronous_spike", "lagged_spike", "clean_normal", "no_data"] = (
                "no_data"
            )
            pm25_clean: float | None = None
        else:
            assert pm25_val is not None
            active_distances_all.append(dist_km)
            eff_med = base_med if base_med is not None else 40.0
            z_at_anchor = compute_robust_z_score(
                pm25_val,
                baseline_median=eff_med,
                baseline_iqr=base_iqr,
                pollutant="pm25",
            )
            pm25_clean = round(pm25_val, 4)

            if z_at_anchor >= spike_z_threshold or pm25_val >= spike_pm25_floor:
                rel = "synchronous_spike"
            else:
                lagged_hit = False
                if neighbor_windows and st.station_id in neighbor_windows:
                    for w_row in neighbor_windows[st.station_id]:
                        w_pm = _num(w_row.get("pm25"))
                        w_status = str(w_row.get("sensor_status") or "ok")
                        if w_pm is None or w_status in {"missing", "flatlined", "saturated"}:
                            continue
                        w_med = _num(w_row.get("baseline_pm25_median")) or eff_med
                        w_iqr = _num(w_row.get("baseline_pm25_iqr")) or base_iqr
                        w_z = compute_robust_z_score(
                            w_pm, baseline_median=w_med, baseline_iqr=w_iqr, pollutant="pm25"
                        )
                        if w_z >= spike_z_threshold or w_pm >= spike_pm25_floor:
                            lagged_hit = True
                            break
                rel = "lagged_spike" if lagged_hit else "clean_normal"

        all_neighbor_items.append(
            NeighborComparisonItem(
                station_id=st.station_id,
                name=st.name,
                city=st.city,
                lat=st.lat,
                lon=st.lon,
                tier=st.tier,
                distance_km=dist_km,
                bearing_deg=bearing,
                sector_alignment=sector,
                pm25_at_anchor=pm25_clean,
                baseline_pm25=round(base_med, 4) if base_med is not None else None,
                z_score_at_anchor=z_at_anchor,
                spike_relationship=rel,
            )
        )

    all_neighbor_items.sort(key=lambda item: item.distance_km)

    nearest_active_km = min(active_distances_all) if active_distances_all else None
    is_sparse_district = (
        nearest_active_km is None or nearest_active_km > sparse_neighbor_threshold_km
    )

    # Filter displayed neighbor list to `radius_km`, or include nearest 3 stations when sparse
    within_radius = [n for n in all_neighbor_items if n.distance_km <= radius_km]
    selected_neighbors = within_radius if within_radius else all_neighbor_items[:3]

    # Urban cluster (< 15 km) & upwind cone metrics
    urban_active = [
        n
        for n in all_neighbor_items
        if n.distance_km <= urban_cluster_radius_km and n.spike_relationship != "no_data"
    ]
    urban_spikes = [
        n for n in urban_active if n.spike_relationship in {"synchronous_spike", "lagged_spike"}
    ]
    urban_clean = [n for n in urban_active if n.spike_relationship == "clean_normal"]

    upwind_within_cone = [
        n
        for n in all_neighbor_items
        if n.distance_km <= max(radius_km, 25.0)
        and n.sector_alignment == "upwind"
        and n.spike_relationship != "no_data"
    ]
    upwind_spikes = [
        n
        for n in upwind_within_cone
        if n.spike_relationship in {"synchronous_spike", "lagged_spike"}
    ]
    upwind_clean = [n for n in upwind_within_cone if n.spike_relationship == "clean_normal"]

    any_radius_spikes = [
        n
        for n in within_radius
        if n.spike_relationship in {"synchronous_spike", "lagged_spike"}
    ]

    unresolved_questions: list[str] = []
    recommended_pivot_to: HypothesisId | None = None
    pivot_rationale: str | None = None

    # Distance-aware spatial classification (BR-03, EX-02, AC-02)
    if len(any_radius_spikes) >= 2 or (len(urban_spikes) >= 1 and len(upwind_spikes) >= 1):
        regional_plume_corroborated = True
        disconfirms_regional_plume = False
        spatial_class: SpatialClassification = "regional_or_citywide_plume"
    elif is_sparse_district:
        # EX-02 / BR-03: Nearest active station > 50 km -> NEVER rule out a city-scale event!
        regional_plume_corroborated = False
        disconfirms_regional_plume = False
        spatial_class = "sparse_district_blind_spot"
        dist_desc = (
            f"{nearest_active_km:.1f} km away"
            if nearest_active_km is not None
            else "unavailable across the network"
        )
        unresolved_questions.append(
            f"Spatial blind spot ({target_station.city}): nearest active monitoring station is "
            f"{dist_desc} (> {sparse_neighbor_threshold_km:.0f} km sparse-network threshold), so "
            f"distant clean stations cannot disconfirm a city-wide plume in {target_station.city}."
        )
    elif len(urban_clean) >= 1 and len(urban_spikes) == 0 and len(upwind_spikes) == 0:
        # BR-03 / AC-02: Close urban neighbors (< 15 km) and upwind stations stay clean -> mandatory pivot!
        regional_plume_corroborated = False
        disconfirms_regional_plume = True
        clean_names = ", ".join(
            f"{n.name} ({n.distance_km:.1f} km, PM2.5={n.pm25_at_anchor:.1f})"
            for n in urban_clean[:3]
            if n.pm25_at_anchor is not None
        )
        if target_has_hard_sensor_fault:
            spatial_class = "isolated_sensor_glitch_confirmed"
            recommended_pivot_to = "sensor_fault"
            pivot_rationale = (
                f"Nearby stations within {urban_cluster_radius_km:.0f} km ({clean_names}) remain "
                f"normal while {target_station.name} exhibits hard telemetry corruption, ruling out "
                "an ambient regional plume and confirming an isolated instrumentation fault."
            )
        else:
            spatial_class = "localized_urban_anomaly"
            recommended_pivot_to = "localized_upwind_source"
            wind_clause = (
                f" under {wind_speed:.1f} m/s wind from {wind_dir:.0f} deg"
                if wind_speed is not None and wind_dir is not None and wind_speed >= 1.0
                else ""
            )
            pivot_rationale = (
                f"Nearby stations within {urban_cluster_radius_km:.0f} km ({clean_names}) remain "
                f"normal{wind_clause}, ruling out a city-wide/regional plume and redirecting the "
                f"investigation toward a localized upwind emission source near {target_station.name}."
            )
    elif len(any_radius_spikes) == 1:
        regional_plume_corroborated = True
        disconfirms_regional_plume = False
        spatial_class = "regional_or_citywide_plume"
    else:
        regional_plume_corroborated = False
        disconfirms_regional_plume = len(upwind_clean) >= 1 and len(any_radius_spikes) == 0
        spatial_class = (
            "localized_urban_anomaly" if disconfirms_regional_plume else "indeterminate"
        )
        if disconfirms_regional_plume:
            recommended_pivot_to = (
                "sensor_fault" if target_has_hard_sensor_fault else "localized_upwind_source"
            )
            pivot_rationale = (
                f"Upwind stations remain clean with zero regional corroboration within "
                f"{radius_km:.0f} km, downgrading regional plume in favor of {recommended_pivot_to}."
            )

    # Human-readable summary
    wind_text = (
        f"Wind {wind_speed:.1f} m/s from {wind_dir:.0f} deg"
        if wind_speed is not None and wind_dir is not None
        else "Wind calm/unavailable"
    )
    if spatial_class == "regional_or_citywide_plume":
        spiking_desc = ", ".join(f"{n.name} ({n.distance_km:.1f} km)" for n in any_radius_spikes[:3])
        summary = f"{wind_text}. Regional plume corroborated by spiking neighbors: {spiking_desc}."
    elif spatial_class in {"localized_urban_anomaly", "isolated_sensor_glitch_confirmed"}:
        summary = f"{wind_text}. {pivot_rationale}"
    elif spatial_class == "sparse_district_blind_spot":
        summary = (
            f"{wind_text}. Sparse district station (nearest active neighbor "
            f"{nearest_active_km if nearest_active_km is not None else 'N/A'} km > "
            f"{sparse_neighbor_threshold_km:.0f} km); regional scale remains open."
        )
    else:
        summary = f"{wind_text}. Spatial neighbor comparison inconclusive across {len(selected_neighbors)} stations."

    return SpatialAnalysisResult(
        target_station_id=target_station.station_id,
        target_station_name=target_station.name,
        target_city=target_station.city,
        wind_speed_ms=round(wind_speed, 4) if wind_speed is not None else None,
        wind_dir_deg=round(wind_dir, 4) if wind_dir is not None else None,
        blh_m=round(blh_m, 4) if blh_m is not None else None,
        rh_pct=round(rh_pct, 4) if rh_pct is not None else None,
        temp_c=round(temp_c, 4) if temp_c is not None else None,
        precip_mm=round(precip_mm, 4) if precip_mm is not None else None,
        target_pm25=round(target_pm25, 4) if target_pm25 is not None else None,
        nearest_active_km=nearest_active_km,
        is_sparse_district=is_sparse_district,
        urban_cluster_radius_km=urban_cluster_radius_km,
        sparse_neighbor_threshold_km=sparse_neighbor_threshold_km,
        urban_cluster_spike_count=len(urban_spikes),
        urban_cluster_clean_count=len(urban_clean),
        upwind_spike_count=len(upwind_spikes),
        upwind_clean_count=len(upwind_clean),
        regional_plume_corroborated=regional_plume_corroborated,
        disconfirms_regional_plume=disconfirms_regional_plume,
        spatial_classification=spatial_class,
        recommended_pivot_to=recommended_pivot_to,
        pivot_rationale=pivot_rationale,
        unresolved_questions=unresolved_questions,
        summary=summary,
        neighbors=selected_neighbors,
    )
