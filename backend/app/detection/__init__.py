"""Deterministic anomaly detection, telemetry sanity gates, and spatial wind alignment."""

from app.detection.sanity import MeasurementSanityResult, evaluate_measurement_sanity
from app.detection.spatial import (
    SpatialAnalysisResult,
    analyze_spatial_context,
    classify_wind_sector,
    haversine_distance_km,
    initial_bearing_deg,
)
from app.detection.statistical import (
    BaselineStats,
    DetectedAnomalyEpisode,
    calibrate_anomaly_probability,
    classify_anomaly_severity,
    compute_diurnal_seasonal_baselines,
    compute_robust_z_score,
    detect_anomalies_mad,
)

__all__ = [
    "BaselineStats",
    "DetectedAnomalyEpisode",
    "MeasurementSanityResult",
    "SpatialAnalysisResult",
    "analyze_spatial_context",
    "calibrate_anomaly_probability",
    "classify_anomaly_severity",
    "classify_wind_sector",
    "compute_diurnal_seasonal_baselines",
    "compute_robust_z_score",
    "detect_anomalies_mad",
    "evaluate_measurement_sanity",
    "haversine_distance_km",
    "initial_bearing_deg",
]
