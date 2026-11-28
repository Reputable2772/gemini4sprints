"""Agent Stage-2 Spatial Neighbors & Wind Sector Analysis (`analyze_spatial_neighbors_and_wind`).

Enforces ``FR-SPAT-01..03``, ``BR-03`` (Distance-Aware Spatial Disconfirmation & Pivot),
``EX-02`` (Sparse District Guard > 50 km), and ``AC-05`` (``ts <= anchor_ts`` in ``strict_replay``).
"""

from __future__ import annotations

import math
from typing import Any, Literal

from app.schemas import NeighborComparisonItem
from app.tools.temporal_gate import TemporalFence, format_utc_iso

SectorAlignment = Literal["upwind", "downwind", "crosswind", "calm_indeterminate"]
SpikeRelationship = Literal["synchronous_spike", "lagged_spike", "clean_normal", "no_data"]


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in kilometers between two WGS84 coordinates."""
    r_earth = 6371.0088
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2.0) ** 2
    return 2.0 * r_earth * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def forward_bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute initial compass bearing in ``[0, 360)`` FROM ``(lat1, lon1)`` TO ``(lat2, lon2)``."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_lam = math.radians(lon2 - lon1)
    y = math.sin(d_lam) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(d_lam)
    deg = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
    return round(deg, 1)


def angular_diff_deg(a: float, b: float) -> float:
    """Smallest absolute angular difference in ``[0, 180]`` degrees."""
    diff = abs((a - b) % 360.0)
    return 360.0 - diff if diff > 180.0 else diff


def classify_sector_alignment(
    bearing_to_neighbor_deg: float,
    wind_from_deg: float | None,
    wind_speed_ms: float | None,
) -> SectorAlignment:
    """Classify neighbor bearing relative to meteorological wind-FROM vector (Section 6.5 #2)."""
    if wind_speed_ms is None or wind_from_deg is None or float(wind_speed_ms) < 1.0:
        return "calm_indeterminate"
    diff = angular_diff_deg(bearing_to_neighbor_deg, float(wind_from_deg))
    if diff <= 45.0:
        return "upwind"
    if 135.0 <= diff <= 225.0:
        return "downwind"
    return "crosswind"


def _compass_cardinal(deg: float | None) -> str:
    if deg is None:
        return "Calm"
    dirs = (
        "N", "NNE", "NE", "ENE",
        "E", "ESE", "SE", "SSE",
        "S", "SSW", "SW", "WSW",
        "W", "WNW", "NW", "NNW",
    )
    idx = int(((float(deg) + 11.25) % 360.0) // 22.5)
    return dirs[idx]


def analyze_spatial_neighbors_and_wind(
    *,
    duckdb_repo: Any,
    registry: Any,
    station_id: str,
    fence: TemporalFence,
    region_id: str = "karnataka",
    radius_km: float = 50.0,
    citation_id: str = "C2",
) -> dict[str, Any]:
    """Compare target station against neighboring Karnataka stations and wind vectors at ``anchor_ts``."""
    region = registry.get_region(region_id)
    target = registry.require_station(station_id, region_id=region_id)
    all_stations = registry.get_stations(region_id=region_id)
    all_ids = [s.station_id for s in all_stations]

    max_ts = fence.anchor_ts if fence.operating_mode == "strict_replay" else fence.window_end_ts
    anchor_iso = format_utc_iso(fence.anchor_ts)

    snapshots_at_anchor = duckdb_repo.get_telemetry_at_anchor(
        anchor_ts=fence.anchor_ts,
        station_ids=all_ids,
        tolerance_hours=2,
        max_ts=max_ts,
    )

    target_row = snapshots_at_anchor.get(station_id) or {}
    wind_speed_ms = target_row.get("wind_speed_ms")
    wind_dir_deg = target_row.get("wind_dir_deg")
    rh_pct = target_row.get("rh_pct")
    temp_c = target_row.get("temp_c")
    precip_mm = target_row.get("precip_mm")
    blh_m = target_row.get("blh_m")
    target_pm25 = target_row.get("pm25")

    all_neighbor_distances_active: list[float] = []
    within_radius_items: list[NeighborComparisonItem] = []

    for st in all_stations:
        if st.station_id == station_id:
            continue
        dist_km = round(haversine_km(target.lat, target.lon, st.lat, st.lon), 2)
        bearing = forward_bearing_deg(target.lat, target.lon, st.lat, st.lon)
        sector = classify_sector_alignment(bearing, wind_dir_deg, wind_speed_ms)

        row = snapshots_at_anchor.get(st.station_id)
        pm25_val = row.get("pm25") if row else None
        status_val = str(row.get("sensor_status", "ok")) if row else "missing"
        base_med = row.get("baseline_pm25_median") if row else None
        base_iqr = row.get("baseline_pm25_iqr") if row else None

        is_active = pm25_val is not None and status_val not in ("missing", "flatlined", "saturated")
        if is_active:
            all_neighbor_distances_active.append(dist_km)

        if dist_km > float(radius_km):
            continue

        z_val: float | None = None
        rel: SpikeRelationship = "no_data"
        if pm25_val is not None and status_val not in ("missing", "flatlined", "saturated"):
            eff_med = float(base_med) if base_med is not None else 40.0
            eff_sigma = max((float(base_iqr) if base_iqr is not None else 15.0) * 0.7413, 4.0)
            z_val = round((float(pm25_val) - eff_med) / eff_sigma, 2)
            if (z_val >= 2.5 and float(pm25_val) >= 75.0) or float(pm25_val) >= 105.0:
                rel = "synchronous_spike"
            else:
                # Check trailing 6h up to anchor_ts (strictly <= max_ts) for wind-lagged spike
                trailing_rows = duckdb_repo.get_window_around_anchor(
                    station_id=st.station_id,
                    anchor_ts=fence.anchor_ts,
                    hours_before=6,
                    hours_after=0 if fence.operating_mode == "strict_replay" else 2,
                    max_ts=max_ts,
                )
                lagged_hit = False
                for tr in trailing_rows:
                    tr_pm = tr.get("pm25")
                    tr_status = str(tr.get("sensor_status") or "ok")
                    if tr_pm is None or tr_status in ("missing", "flatlined", "saturated"):
                        continue
                    if float(tr_pm) < 75.0:
                        continue
                    tr_med_raw = tr.get("baseline_pm25_median")
                    tr_iqr_raw = tr.get("baseline_pm25_iqr")
                    tr_med = float(tr_med_raw) if tr_med_raw is not None else eff_med
                    fallback_iqr = float(base_iqr) if base_iqr is not None else 15.0
                    tr_sigma = max(
                        (float(tr_iqr_raw) if tr_iqr_raw is not None else fallback_iqr) * 0.7413,
                        4.0,
                    )
                    tr_z = (float(tr_pm) - tr_med) / tr_sigma
                    if tr_z >= 2.5 or float(tr_pm) >= 105.0:
                        lagged_hit = True
                        break
                rel = "lagged_spike" if lagged_hit else "clean_normal"

        within_radius_items.append(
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
                pm25_at_anchor=pm25_val,
                baseline_pm25=base_med,
                z_score_at_anchor=z_val,
                spike_relationship=rel,
            )
        )

    within_radius_items.sort(key=lambda item: item.distance_km)

    nearest_active_km = (
        round(min(all_neighbor_distances_active), 2) if all_neighbor_distances_active else None
    )
    sparse_threshold = float(getattr(region, "sparse_neighbor_threshold_km", 50.0))
    urban_radius = float(getattr(region, "urban_cluster_radius_km", 15.0))

    is_sparse_district = bool(nearest_active_km is None or nearest_active_km > sparse_threshold)

    urban_neighbors = [n for n in within_radius_items if n.distance_km <= urban_radius]
    urban_clean = [n for n in urban_neighbors if n.spike_relationship == "clean_normal"]
    urban_spiking = [
        n for n in urban_neighbors if n.spike_relationship in ("synchronous_spike", "lagged_spike")
    ]

    upwind_neighbors = [n for n in within_radius_items if n.sector_alignment == "upwind"]
    upwind_clean = [n for n in upwind_neighbors if n.spike_relationship == "clean_normal"]
    upwind_spiking = [
        n for n in upwind_neighbors if n.spike_relationship in ("synchronous_spike", "lagged_spike")
    ]

    spiking_within_radius = [
        n for n in within_radius_items if n.spike_relationship in ("synchronous_spike", "lagged_spike")
    ]

    # BR-03: Distance-Aware Spatial Disconfirmation
    # NEVER disconfirm regional/city-scale plume if is_sparse_district is True (EX-02)!
    regional_plume_disconfirmed = bool(
        not is_sparse_district
        and len(spiking_within_radius) == 0
        and (len(urban_clean) >= 1 or len(upwind_clean) >= 1)
    )
    multi_station_corroborated = bool(
        len(spiking_within_radius) >= 2
        or (len(urban_spiking) >= 1 and len(upwind_spiking) >= 1)
    )

    wind_cardinal = _compass_cardinal(wind_dir_deg)
    compact_ts = anchor_iso.replace("-", "").replace(":", "")
    if wind_speed_ms is not None and wind_dir_deg is not None and float(wind_speed_ms) >= 1.0:
        wind_clause = f"Wind {float(wind_speed_ms):g} m/s from {wind_cardinal}"
    elif wind_speed_ms is not None:
        wind_clause = f"Calm wind ({float(wind_speed_ms):g} m/s)"
    else:
        wind_clause = "Wind unavailable"

    met_clauses = [wind_clause]
    if rh_pct is not None:
        met_clauses.append(f"humidity {float(rh_pct):g}%")
    if blh_m is not None:
        met_clauses.append(f"mixing height {float(blh_m):g} m")

    if is_sparse_district:
        network_clause = (
            f"Nearest active monitor is {nearest_active_km} km away (sparse regional coverage)."
            if nearest_active_km is not None
            else "No active nearby monitors in region."
        )
    elif len(spiking_within_radius) == 0 and len(urban_clean) > 0:
        network_clause = (
            f"{len(urban_clean)} nearby urban {'monitor' if len(urban_clean) == 1 else 'monitors'} "
            f"normal (nearest {nearest_active_km} km)."
        )
    elif len(spiking_within_radius) > 0:
        network_clause = (
            f"{len(spiking_within_radius)} nearby {'monitor' if len(spiking_within_radius) == 1 else 'monitors'} "
            f"also elevated (nearest {nearest_active_km} km)."
        )
    else:
        network_clause = (
            f"{len(within_radius_items)} nearby {'monitor' if len(within_radius_items) == 1 else 'monitors'} checked."
        )

    citation = {
        "citation_id": citation_id,
        "source_type": "weather",
        "title": "Wind & Nearby Monitors",
        "url": f"#spatial-{station_id}-{compact_ts}",
        "published_at": anchor_iso,
        "language": "en",
        "snippet": f"{', '.join(met_clauses)}. {network_clause}",
        "spatial_relevance": f"{wind_cardinal} sector around {target.name}",
    }

    if is_sparse_district:
        summary = (
            f"Sparse monitoring coverage around {target.name} ({target.city}): nearest active monitor "
            f"is {nearest_active_km if nearest_active_km is not None else 'over 100'} km away, "
            "so city-wide haze cannot be ruled out."
        )
    elif regional_plume_disconfirmed:
        clean_names = ", ".join(
            f"{n.name} ({n.distance_km} km, {n.pm25_at_anchor} µg/m³)"
            for n in (upwind_clean or urban_clean)[:3]
        )
        summary = (
            f"{wind_cardinal} wind at {wind_speed_ms} m/s. Nearby monitors — {clean_names} — "
            f"stayed normal, ruling out city-wide haze and isolating the source near {target.name}."
        )
    elif multi_station_corroborated:
        spike_names = ", ".join(
            f"{n.name} ({n.distance_km} km, {n.pm25_at_anchor} µg/m³)"
            for n in spiking_within_radius[:3]
        )
        summary = (
            f"Multiple nearby monitors — {spike_names} — rose together under "
            f"{wind_cardinal} wind ({wind_speed_ms} m/s), confirming a broader plume."
        )
    else:
        summary = (
            f"{wind_clause}, mixing height {blh_m} m; {len(within_radius_items)} monitors within "
            f"{float(radius_km):g} km checked ({len(spiking_within_radius)} elevated, {len(urban_clean)} normal)."
        )

    neighbors_dumped = [n.model_dump(mode="json") for n in within_radius_items]

    return {
        "station_id": station_id,
        "station_name": target.name,
        "city": target.city,
        "anchor_ts": anchor_iso,
        "target_pm25": target_pm25,
        "wind_speed_ms": wind_speed_ms,
        "wind_dir_deg": wind_dir_deg,
        "wind_cardinal": wind_cardinal,
        "rh_pct": rh_pct,
        "temp_c": temp_c,
        "precip_mm": precip_mm,
        "blh_m": blh_m,
        "nearest_active_km": nearest_active_km,
        "is_sparse_district": is_sparse_district,
        "regional_plume_disconfirmed": regional_plume_disconfirmed,
        "multi_station_corroborated": multi_station_corroborated,
        "upwind_clean_count": len(upwind_clean),
        "upwind_spiking_count": len(upwind_spiking),
        "urban_clean_count": len(urban_clean),
        "urban_spiking_count": len(urban_spiking),
        "neighbors": neighbors_dumped,
        "summary": summary,
        "citations": [citation],
    }
