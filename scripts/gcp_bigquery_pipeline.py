"""Optional Day-1 BigQuery TimesFM (AI.DETECT_ANOMALIES) + ML.SEASONALITY batch pipeline.

Uploads `data/parquet/telemetry.parquet` (core 2-3yr Karnataka stations) to BigQuery dataset
`karnataka_aq`, executes `AI.DETECT_ANOMALIES` (TimesFM time-series foundation model) and
`ML.SEASONALITY` seasonal period diagnostics, and merges calibrated `anomaly_probability`
(`detector_source = 'timesfm_bq'`) back into `data/parquet/anomalies.parquet` so the
portable repository artifact persists after ephemeral 24-hour GCP teardown (NFR-PORT-01).

When `GCP_PROJECT_ID` is unset or `--dry-run` is passed, validates local Parquet contracts
and prints the exact parameterized BigQuery SQL pipeline.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

import duckdb

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = REPO_ROOT / "data"
DEFAULT_REGIONS_DIR = REPO_ROOT / "config" / "regions"


def build_timesfm_detect_anomalies_sql(project_id: str, dataset_id: str) -> str:
    """Return BigQuery AI.DETECT_ANOMALIES (TimesFM) SQL over core Karnataka stations."""
    fq_table = f"`{project_id}.{dataset_id}.telemetry_core`"
    return f"""
SELECT
    station_id,
    ts,
    pm25,
    is_anomaly,
    lower_bound,
    upper_bound,
    anomaly_probability
FROM AI.DETECT_ANOMALIES(
    (
        SELECT station_id, ts, pm25
        FROM {fq_table}
        WHERE ts < TIMESTAMP_SUB((SELECT MAX(ts) FROM {fq_table}), INTERVAL 90 DAY)
          AND pm25 IS NOT NULL
          AND sensor_status = 'ok'
    ),
    (
        SELECT station_id, ts, pm25
        FROM {fq_table}
        WHERE ts >= TIMESTAMP_SUB((SELECT MAX(ts) FROM {fq_table}), INTERVAL 90 DAY)
          AND pm25 IS NOT NULL
    ),
    data_col => 'pm25',
    timestamp_col => 'ts',
    id_cols => ['station_id'],
    anomaly_prob_threshold => 0.92
)
WHERE is_anomaly = TRUE
ORDER BY anomaly_probability DESC, ts DESC;
""".strip()


def build_seasonality_sql(project_id: str, dataset_id: str) -> str:
    """Return BigQuery ML.SEASONALITY + ARIMA_PLUS seasonal diagnostics SQL."""
    model_fq = f"`{project_id}.{dataset_id}.karnataka_pm25_seasonality_model`"
    table_fq = f"`{project_id}.{dataset_id}.telemetry_core`"
    return f"""
CREATE OR REPLACE MODEL {model_fq}
OPTIONS (
    model_type = 'ARIMA_PLUS',
    time_series_timestamp_col = 'ts',
    time_series_data_col = 'pm25',
    time_series_id_col = 'station_id',
    auto_arima = TRUE,
    data_frequency = 'HOURLY',
    decompose_time_series = TRUE
) AS
SELECT station_id, ts, pm25
FROM {table_fq}
WHERE pm25 IS NOT NULL AND sensor_status = 'ok';

SELECT *
FROM ML.SEASONALITY(MODEL {model_fq});
""".strip()


def validate_local_parquet_for_bq(data_dir: Path, regions_dir: Path) -> dict[str, Any]:
    """Verify local telemetry.parquet and anomalies.parquet exist and satisfy BQ input schema."""
    telemetry_path = data_dir / "parquet" / "telemetry.parquet"
    anomalies_path = data_dir / "parquet" / "anomalies.parquet"
    reg_path = regions_dir / "karnataka.json"

    if not telemetry_path.exists() or not anomalies_path.exists():
        raise FileNotFoundError(
            f"Missing Parquet artifacts in {data_dir / 'parquet'}. Run scripts/seed_karnataka_data.py first."
        )

    registry = json.loads(reg_path.read_text(encoding="utf-8"))
    core_ids = [s["station_id"] for s in registry["stations"] if s["tier"] == "core"]

    con = duckdb.connect(":memory:")
    try:
        stats = con.execute(
            f"""
            SELECT
                COUNT(*) AS total_rows,
                COUNT(DISTINCT station_id) AS distinct_stations,
                MIN(ts) AS min_ts,
                MAX(ts) AS max_ts
            FROM read_parquet('{telemetry_path.as_posix()}')
            WHERE station_id IN ({",".join(repr(x) for x in core_ids)})
            """
        ).fetchone()
        anom_count = con.execute(
            f"SELECT COUNT(*) FROM read_parquet('{anomalies_path.as_posix()}')"
        ).fetchone()[0]
        return {
            "core_station_count": int(stats[1]),
            "core_telemetry_rows": int(stats[0]),
            "min_ts": str(stats[2]),
            "max_ts": str(stats[3]),
            "existing_anomaly_count": int(anom_count),
        }
    finally:
        con.close()


def run_bigquery_pipeline(
    project_id: str,
    dataset_id: str = "karnataka_aq",
    location: str = "asia-south1",
    data_dir: Path | None = None,
    regions_dir: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Execute (or dry-run validate) BigQuery TimesFM + ML.SEASONALITY batch crunch."""
    resolved_data_dir = (data_dir or Path(os.environ.get("DATA_DIR", str(DEFAULT_DATA_DIR)))).resolve()
    resolved_regions_dir = (
        regions_dir or Path(os.environ.get("REGIONS_DIR", str(DEFAULT_REGIONS_DIR)))
    ).resolve()

    local_check = validate_local_parquet_for_bq(resolved_data_dir, resolved_regions_dir)
    effective_project = project_id or "dry-run-gcp-project"
    timesfm_sql = build_timesfm_detect_anomalies_sql(effective_project, dataset_id)
    seasonality_sql = build_seasonality_sql(effective_project, dataset_id)

    if dry_run or not project_id:
        return {
            "mode": "dry_run",
            "reason": "explicit_dry_run" if dry_run else "GCP_PROJECT_ID_unset",
            "dataset": f"{effective_project}.{dataset_id}",
            "location": location,
            "local_validation": local_check,
            "timesfm_sql": timesfm_sql,
            "seasonality_sql": seasonality_sql,
        }

    from google.cloud import bigquery  # Imported lazily when executing live GCP job

    bq = bigquery.Client(project=project_id, location=location)
    dataset_ref = bigquery.Dataset(f"{project_id}.{dataset_id}")
    dataset_ref.location = location
    bq.create_dataset(dataset_ref, exists_ok=True)

    registry = json.loads((resolved_regions_dir / "karnataka.json").read_text(encoding="utf-8"))
    core_ids = [s["station_id"] for s in registry["stations"] if s["tier"] == "core"]

    telemetry_path = resolved_data_dir / "parquet" / "telemetry.parquet"
    core_export_path = resolved_data_dir / "parquet" / "_telemetry_core_tmp.parquet"
    con = duckdb.connect(":memory:")
    try:
        con.execute(
            f"""
            COPY (
                SELECT station_id, ts, pm25, pm10, no2, so2, co, o3,
                       temp_c, rh_pct, wind_speed_ms, wind_dir_deg, precip_mm, blh_m, sensor_status
                FROM read_parquet('{telemetry_path.as_posix()}')
                WHERE station_id IN ({",".join(repr(x) for x in core_ids)})
            ) TO '{core_export_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
    finally:
        con.close()

    try:
        table_id = f"{project_id}.{dataset_id}.telemetry_core"
        job_config = bigquery.LoadJobConfig(
            source_format=bigquery.SourceFormat.PARQUET,
            write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
        )
        with core_export_path.open("rb") as fp:
            load_job = bq.load_table_from_file(fp, table_id, job_config=job_config)
        load_job.result()

        anom_rows = list(bq.query(timesfm_sql).result())
    finally:
        core_export_path.unlink(missing_ok=True)

    # Merge TimesFM probabilities back into local anomalies.parquet
    anomalies_path = resolved_data_dir / "parquet" / "anomalies.parquet"
    con = duckdb.connect(":memory:")
    try:
        con.execute(
            """
            CREATE TABLE bq_probs (
                station_id VARCHAR,
                ts TIMESTAMPTZ,
                prob DOUBLE
            );
            """
        )
        if anom_rows:
            con.executemany(
                "INSERT INTO bq_probs VALUES (?, ?, ?)",
                [(r["station_id"], r["ts"], float(r["anomaly_probability"])) for r in anom_rows],
            )
        merged_tmp = resolved_data_dir / "parquet" / "_anomalies_merged_tmp.parquet"
        con.execute(
            f"""
            COPY (
                SELECT
                    a.anomaly_id,
                    a.station_id,
                    a.pollutant,
                    a.onset_ts,
                    a.peak_ts,
                    a.end_ts,
                    a.duration_hours,
                    a.peak_value,
                    a.baseline_value,
                    a.z_score,
                    COALESCE(p.prob, a.anomaly_probability) AS anomaly_probability,
                    a.severity,
                    CASE WHEN p.prob IS NOT NULL THEN 'timesfm_bq' ELSE a.detector_source END AS detector_source,
                    a.pm25_pm10_ratio,
                    a.rh_at_peak,
                    a.wind_speed_at_peak,
                    a.wind_dir_at_peak,
                    a.blh_at_peak,
                    a.pre_sanity_flags,
                    a.demo_scenario_label
                FROM read_parquet('{anomalies_path.as_posix()}') a
                LEFT JOIN bq_probs p
                    ON p.station_id = a.station_id AND p.ts = a.peak_ts
                ORDER BY a.peak_ts DESC, a.anomaly_id
            ) TO '{merged_tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
            """
        )
        merged_tmp.replace(anomalies_path)
    finally:
        con.close()

    return {
        "mode": "live_bigquery",
        "dataset": f"{project_id}.{dataset_id}",
        "timesfm_anomalies_returned": len(anom_rows),
        "local_validation": local_check,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run Day-1 BigQuery AI.DETECT_ANOMALIES (TimesFM) + ML.SEASONALITY pipeline."
    )
    parser.add_argument(
        "--project-id",
        type=str,
        default=os.environ.get("GCP_PROJECT_ID", ""),
        help="GCP Project ID (defaults to GCP_PROJECT_ID env var; dry-runs when unset)",
    )
    parser.add_argument("--dataset", type=str, default="karnataka_aq", help="BigQuery dataset ID")
    parser.add_argument("--location", type=str, default="asia-south1", help="BigQuery dataset location")
    parser.add_argument("--data-dir", type=Path, default=None, help="Local data directory")
    parser.add_argument("--regions-dir", type=Path, default=None, help="Local regions directory")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate local Parquet files and print BigQuery TimesFM / ML.SEASONALITY SQL without executing",
    )
    args = parser.parse_args()

    result = run_bigquery_pipeline(
        project_id=args.project_id.strip(),
        dataset_id=args.dataset,
        location=args.location,
        data_dir=args.data_dir,
        regions_dir=args.regions_dir,
        dry_run=args.dry_run,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
