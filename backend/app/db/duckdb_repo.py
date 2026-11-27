"""Embedded DuckDB repository over `telemetry.parquet` and `anomalies.parquet` (Section 5.1)."""

from __future__ import annotations

import json
import math
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb

from app.config import get_settings
from app.schemas import HistorySpanSummary, SeverityLevel, format_utc_ts, parse_utc_ts

_EMPTY_TELEMETRY_DDL = """
CREATE OR REPLACE VIEW telemetry AS
SELECT
    CAST(NULL AS VARCHAR)            AS station_id,
    CAST(NULL AS TIMESTAMPTZ)        AS ts,
    CAST(NULL AS DOUBLE)             AS pm25,
    CAST(NULL AS DOUBLE)             AS pm10,
    CAST(NULL AS DOUBLE)             AS no2,
    CAST(NULL AS DOUBLE)             AS so2,
    CAST(NULL AS DOUBLE)             AS co,
    CAST(NULL AS DOUBLE)             AS o3,
    CAST(NULL AS DOUBLE)             AS temp_c,
    CAST(NULL AS DOUBLE)             AS rh_pct,
    CAST(NULL AS DOUBLE)             AS wind_speed_ms,
    CAST(NULL AS DOUBLE)             AS wind_dir_deg,
    CAST(NULL AS DOUBLE)             AS precip_mm,
    CAST(NULL AS DOUBLE)             AS blh_m,
    CAST(NULL AS VARCHAR)            AS sensor_status,
    CAST(NULL AS VARCHAR)            AS data_source,
    CAST(NULL AS DOUBLE)             AS baseline_pm25_median,
    CAST(NULL AS DOUBLE)             AS baseline_pm25_iqr
WHERE FALSE;
"""

_EMPTY_ANOMALIES_DDL = """
CREATE OR REPLACE VIEW anomalies AS
SELECT
    CAST(NULL AS VARCHAR)            AS anomaly_id,
    CAST(NULL AS VARCHAR)            AS station_id,
    CAST(NULL AS VARCHAR)            AS pollutant,
    CAST(NULL AS TIMESTAMPTZ)        AS onset_ts,
    CAST(NULL AS TIMESTAMPTZ)        AS peak_ts,
    CAST(NULL AS TIMESTAMPTZ)        AS end_ts,
    CAST(NULL AS INTEGER)            AS duration_hours,
    CAST(NULL AS DOUBLE)             AS peak_value,
    CAST(NULL AS DOUBLE)             AS baseline_value,
    CAST(NULL AS DOUBLE)             AS z_score,
    CAST(NULL AS DOUBLE)             AS anomaly_probability,
    CAST(NULL AS VARCHAR)            AS severity,
    CAST(NULL AS VARCHAR)            AS detector_source,
    CAST(NULL AS DOUBLE)             AS pm25_pm10_ratio,
    CAST(NULL AS DOUBLE)             AS rh_at_peak,
    CAST(NULL AS DOUBLE)             AS wind_speed_at_peak,
    CAST(NULL AS DOUBLE)             AS wind_dir_at_peak,
    CAST(NULL AS DOUBLE)             AS blh_at_peak,
    CAST(NULL AS VARCHAR)            AS pre_sanity_flags,
    CAST(NULL AS VARCHAR)            AS demo_scenario_label
WHERE FALSE;
"""

_GOLDEN_DEMO_LABELS: dict[str, str] = {
    "anom_ka_blr_hebbal_sensor_fault": "Golden 1: Sensor Fault / Telemetry Gate Pivot",
    "anom_ka_blr_peenya_20251114T0200Z": "Golden 2: Localized Industrial/Waste Plume Pivot",
    "anom_ka_blr_btm_diwali_plume": "Golden 3: Multi-Station Festival Plume & Replay",
    "anom_ka_klb_dawn_mist_silent": "Golden 4: Sparse District & High-RH Mist Humility",
}


def _clean_float(val: Any) -> float | None:
    if val is None:
        return None
    f = float(val)
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, 4)


def classify_pm25_severity(
    pm25: float | None,
    med: float | None,
    iqr: float | None,
    anom_sev: str | None = None,
) -> SeverityLevel:
    """Compute canonical `SeverityLevel` from `pm25`, robust baseline, and active anomaly."""
    if anom_sev in ("moderate", "high", "extreme"):
        return anom_sev  # type: ignore[return-value]
    if pm25 is None:
        return "normal"
    z_est = (
        (pm25 - med) / max((iqr or 15.0) * 0.7413, 4.0)
        if med is not None
        else (pm25 - 40.0) / 15.0
    )
    if pm25 >= 180.0 or z_est >= 5.0:
        return "extreme"
    if pm25 >= 110.0 or z_est >= 3.5:
        return "high"
    if pm25 >= 75.0 or z_est >= 2.5:
        return "moderate"
    return "normal"


def _sql_quote_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "''")


def _parse_flags(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return []
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
        except json.JSONDecodeError:
            return [stripped]
    return []


def _infer_demo_label(anomaly_id: str, explicit_label: str | None) -> str | None:
    if explicit_label:
        return explicit_label
    if anomaly_id in _GOLDEN_DEMO_LABELS:
        return _GOLDEN_DEMO_LABELS[anomaly_id]
    low = anomaly_id.lower()
    if "sensor_fault" in low or "flatline" in low:
        return "Golden 1: Sensor Fault / Telemetry Gate Pivot"
    if "peenya_20251114" in low or "peenya_localized" in low:
        return "Golden 2: Localized Industrial/Waste Plume Pivot"
    if "diwali" in low:
        return "Golden 3: Multi-Station Festival Plume & Replay"
    if "dawn_mist" in low or "mist_silent" in low:
        return "Golden 4: Sparse District & High-RH Mist Humility"
    return None


class DuckDBRepo:
    """Thread-safe DuckDB Parquet query engine enforcing `max_ts` (`<= T`) temporal clamping."""

    def __init__(
        self,
        telemetry_parquet_path: Path | str | None = None,
        anomalies_parquet_path: Path | str | None = None,
    ) -> None:
        cfg = get_settings()
        self.telemetry_parquet_path = (
            Path(telemetry_parquet_path)
            if telemetry_parquet_path is not None
            else cfg.telemetry_parquet_path
        )
        self.anomalies_parquet_path = (
            Path(anomalies_parquet_path)
            if anomalies_parquet_path is not None
            else cfg.anomalies_parquet_path
        )
        self._lock = threading.RLock()
        self._conn = duckdb.connect(":memory:")
        self._conn.execute("SET TimeZone = 'UTC';")
        self._telemetry_mtime: int | None = -1
        self._anomalies_mtime: int | None = -1
        self.refresh_views()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def refresh_views(self) -> None:
        """Create or refresh `telemetry` and `anomalies` views when Parquet files appear or change."""
        with self._lock:
            t_mtime = (
                self.telemetry_parquet_path.stat().st_mtime_ns
                if self.telemetry_parquet_path.exists()
                else None
            )
            if t_mtime != self._telemetry_mtime:
                if t_mtime is None:
                    self._conn.execute(_EMPTY_TELEMETRY_DDL)
                else:
                    quoted = _sql_quote_path(self.telemetry_parquet_path)
                    self._conn.execute(
                        f"""
                        CREATE OR REPLACE VIEW telemetry AS
                        SELECT
                            CAST(station_id AS VARCHAR)            AS station_id,
                            CAST(ts AS TIMESTAMPTZ)                AS ts,
                            CAST(pm25 AS DOUBLE)                   AS pm25,
                            CAST(pm10 AS DOUBLE)                   AS pm10,
                            CAST(no2 AS DOUBLE)                    AS no2,
                            CAST(so2 AS DOUBLE)                    AS so2,
                            CAST(co AS DOUBLE)                     AS co,
                            CAST(o3 AS DOUBLE)                     AS o3,
                            CAST(temp_c AS DOUBLE)                 AS temp_c,
                            CAST(rh_pct AS DOUBLE)                 AS rh_pct,
                            CAST(wind_speed_ms AS DOUBLE)          AS wind_speed_ms,
                            CAST(wind_dir_deg AS DOUBLE)           AS wind_dir_deg,
                            CAST(precip_mm AS DOUBLE)              AS precip_mm,
                            CAST(blh_m AS DOUBLE)                  AS blh_m,
                            CAST(sensor_status AS VARCHAR)         AS sensor_status,
                            CAST(data_source AS VARCHAR)           AS data_source,
                            CAST(baseline_pm25_median AS DOUBLE)   AS baseline_pm25_median,
                            CAST(baseline_pm25_iqr AS DOUBLE)      AS baseline_pm25_iqr
                        FROM read_parquet('{quoted}');
                        """
                    )
                self._telemetry_mtime = t_mtime

            a_mtime = (
                self.anomalies_parquet_path.stat().st_mtime_ns
                if self.anomalies_parquet_path.exists()
                else None
            )
            if a_mtime != self._anomalies_mtime:
                if a_mtime is None:
                    self._conn.execute(_EMPTY_ANOMALIES_DDL)
                else:
                    quoted = _sql_quote_path(self.anomalies_parquet_path)
                    cols_rows = self._conn.execute(
                        f"DESCRIBE SELECT * FROM read_parquet('{quoted}');"
                    ).fetchall()
                    col_names = {str(r[0]) for r in cols_rows}
                    label_expr = (
                        "CAST(demo_scenario_label AS VARCHAR)"
                        if "demo_scenario_label" in col_names
                        else "CAST(NULL AS VARCHAR)"
                    )
                    self._conn.execute(
                        f"""
                        CREATE OR REPLACE VIEW anomalies AS
                        SELECT
                            CAST(anomaly_id AS VARCHAR)            AS anomaly_id,
                            CAST(station_id AS VARCHAR)            AS station_id,
                            CAST(pollutant AS VARCHAR)             AS pollutant,
                            CAST(onset_ts AS TIMESTAMPTZ)          AS onset_ts,
                            CAST(peak_ts AS TIMESTAMPTZ)           AS peak_ts,
                            CAST(end_ts AS TIMESTAMPTZ)            AS end_ts,
                            CAST(duration_hours AS INTEGER)        AS duration_hours,
                            CAST(peak_value AS DOUBLE)             AS peak_value,
                            CAST(baseline_value AS DOUBLE)         AS baseline_value,
                            CAST(z_score AS DOUBLE)                AS z_score,
                            CAST(anomaly_probability AS DOUBLE)    AS anomaly_probability,
                            CAST(severity AS VARCHAR)              AS severity,
                            CAST(detector_source AS VARCHAR)       AS detector_source,
                            CAST(pm25_pm10_ratio AS DOUBLE)        AS pm25_pm10_ratio,
                            CAST(rh_at_peak AS DOUBLE)             AS rh_at_peak,
                            CAST(wind_speed_at_peak AS DOUBLE)     AS wind_speed_at_peak,
                            CAST(wind_dir_at_peak AS DOUBLE)       AS wind_dir_at_peak,
                            CAST(blh_at_peak AS DOUBLE)            AS blh_at_peak,
                            CAST(pre_sanity_flags AS VARCHAR)      AS pre_sanity_flags,
                            {label_expr}                           AS demo_scenario_label
                        FROM read_parquet('{quoted}');
                        """
                    )
                self._anomalies_mtime = a_mtime

    def _cursor(self) -> duckdb.DuckDBPyConnection:
        self.refresh_views()
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("SET TimeZone = 'UTC';")
            return cur

    @staticmethod
    def _coerce_ts(val: datetime | str | None) -> datetime | None:
        if val is None:
            return None
        return parse_utc_ts(val)

    def get_counts(self, max_ts: datetime | str | None = None) -> dict[str, int]:
        """Return total telemetry and anomaly counts (respecting `max_ts` if provided)."""
        cutoff = self._coerce_ts(max_ts)
        cur = self._cursor()
        if cutoff is None:
            t_count = cur.execute("SELECT COUNT(*) FROM telemetry").fetchone()[0]
            a_count = cur.execute("SELECT COUNT(*) FROM anomalies").fetchone()[0]
        else:
            t_count = cur.execute(
                "SELECT COUNT(*) FROM telemetry WHERE ts <= $max_ts",
                {"max_ts": cutoff},
            ).fetchone()[0]
            a_count = cur.execute(
                "SELECT COUNT(*) FROM anomalies WHERE onset_ts <= $max_ts",
                {"max_ts": cutoff},
            ).fetchone()[0]
        return {
            "telemetry_row_count": int(t_count or 0),
            "anomaly_count": int(a_count or 0),
        }

    def get_latest_timestamp(
        self,
        station_id: str | None = None,
        max_ts: datetime | str | None = None,
    ) -> datetime | None:
        """Return the latest telemetry timestamp available (`<= max_ts` when clamped)."""
        cutoff = self._coerce_ts(max_ts)
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if station_id is not None:
            clauses.append("station_id = $station_id")
            params["station_id"] = station_id
        if cutoff is not None:
            clauses.append("ts <= $max_ts")
            params["max_ts"] = cutoff
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        row = self._cursor().execute(
            f"SELECT MAX(ts) FROM telemetry {where_sql}", params
        ).fetchone()
        if not row or row[0] is None:
            return None
        return parse_utc_ts(row[0])

    def get_latest_station_snapshots(
        self,
        station_ids: list[str] | None = None,
        max_ts: datetime | str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Return latest telemetry + active anomaly state per station up to `max_ts`."""
        cutoff = self._coerce_ts(max_ts)
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if station_ids:
            clauses.append("station_id IN $station_ids")
            params["station_ids"] = list(station_ids)
        if cutoff is not None:
            clauses.append("ts <= $max_ts")
            params["max_ts"] = cutoff
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        cur = self._cursor()
        rows = cur.execute(
            f"""
            WITH latest AS (
                SELECT
                    station_id,
                    ts,
                    pm25,
                    pm10,
                    no2,
                    so2,
                    co,
                    o3,
                    temp_c,
                    rh_pct,
                    wind_speed_ms,
                    wind_dir_deg,
                    precip_mm,
                    blh_m,
                    sensor_status,
                    baseline_pm25_median,
                    baseline_pm25_iqr,
                    ROW_NUMBER() OVER (PARTITION BY station_id ORDER BY ts DESC) AS rn
                FROM telemetry
                {where_sql}
            )
            SELECT
                l.station_id,
                l.ts,
                l.pm25,
                l.pm10,
                l.wind_speed_ms,
                l.wind_dir_deg,
                l.rh_pct,
                l.sensor_status,
                l.baseline_pm25_median,
                l.baseline_pm25_iqr,
                a.anomaly_id,
                a.severity
            FROM latest l
            LEFT JOIN (
                SELECT
                    station_id,
                    anomaly_id,
                    severity,
                    onset_ts,
                    end_ts
                FROM anomalies
                {"WHERE onset_ts <= $max_ts" if cutoff is not None else ""}
            ) a
              ON a.station_id = l.station_id
             AND a.onset_ts <= l.ts
             AND a.end_ts >= l.ts
            WHERE l.rn = 1
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY l.station_id
                ORDER BY
                    CASE a.severity
                        WHEN 'extreme' THEN 3
                        WHEN 'high' THEN 2
                        WHEN 'moderate' THEN 1
                        ELSE 0
                    END DESC,
                    a.onset_ts DESC NULLS LAST
            ) = 1
            """,
            params,
        ).fetchall()

        snapshots: dict[str, dict[str, Any]] = {}
        for r in rows:
            sid = str(r[0])
            pm25 = _clean_float(r[2])
            med = _clean_float(r[8])
            iqr = _clean_float(r[9])
            anom_id = str(r[10]) if r[10] is not None else None
            anom_sev = str(r[11]) if r[11] is not None else None
            severity = classify_pm25_severity(pm25, med, iqr, anom_sev)

            snapshots[sid] = {
                "latest_ts": format_utc_ts(r[1]) if r[1] is not None else None,
                "latest_pm25": pm25,
                "latest_pm10": _clean_float(r[3]),
                "latest_wind_speed_ms": _clean_float(r[4]),
                "latest_wind_dir_deg": _clean_float(r[5]),
                "latest_rh_pct": _clean_float(r[6]),
                "sensor_status": str(r[7]) if r[7] is not None else "missing",
                "severity": severity,
                "active_anomaly_id": anom_id,
            }
        return snapshots

    def get_station_inspector_snapshot(
        self,
        station_id: str,
        max_ts: datetime | str | None = None,
    ) -> dict[str, Any] | None:
        """Return full multi-pollutant + weather snapshot and active anomaly for `station_id` (`<= max_ts`)."""
        cutoff = self._coerce_ts(max_ts)
        clauses = ["station_id = $station_id"]
        params: dict[str, Any] = {"station_id": station_id}
        if cutoff is not None:
            clauses.append("ts <= $max_ts")
            params["max_ts"] = cutoff
        where_sql = f"WHERE {' AND '.join(clauses)}"

        cur = self._cursor()
        row = cur.execute(
            f"""
            WITH latest AS (
                SELECT
                    station_id,
                    ts,
                    pm25,
                    pm10,
                    no2,
                    so2,
                    co,
                    o3,
                    temp_c,
                    rh_pct,
                    wind_speed_ms,
                    wind_dir_deg,
                    blh_m,
                    sensor_status,
                    baseline_pm25_median,
                    baseline_pm25_iqr,
                    ROW_NUMBER() OVER (PARTITION BY station_id ORDER BY ts DESC) AS rn
                FROM telemetry
                {where_sql}
            )
            SELECT
                l.ts,
                l.pm25,
                l.pm10,
                l.no2,
                l.so2,
                l.co,
                l.o3,
                l.temp_c,
                l.rh_pct,
                l.wind_speed_ms,
                l.wind_dir_deg,
                l.blh_m,
                l.sensor_status,
                l.baseline_pm25_median,
                l.baseline_pm25_iqr,
                a.anomaly_id,
                a.severity
            FROM latest l
            LEFT JOIN (
                SELECT
                    station_id,
                    anomaly_id,
                    severity,
                    onset_ts,
                    end_ts
                FROM anomalies
                {"WHERE onset_ts <= $max_ts" if cutoff is not None else ""}
            ) a
              ON a.station_id = l.station_id
             AND a.onset_ts <= l.ts
             AND a.end_ts >= l.ts
            WHERE l.rn = 1
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY l.station_id
                ORDER BY
                    CASE a.severity
                        WHEN 'extreme' THEN 3
                        WHEN 'high' THEN 2
                        WHEN 'moderate' THEN 1
                        ELSE 0
                    END DESC,
                    a.onset_ts DESC NULLS LAST
            ) = 1
            """,
            params,
        ).fetchone()

        if row is None or row[0] is None:
            return None

        pm25 = _clean_float(row[1])
        pm10 = _clean_float(row[2])
        med = _clean_float(row[13])
        iqr = _clean_float(row[14])
        anom_id = str(row[15]) if row[15] is not None else None
        anom_sev = str(row[16]) if row[16] is not None else None
        severity = classify_pm25_severity(pm25, med, iqr, anom_sev)
        ratio = (
            round(pm25 / pm10, 4)
            if pm25 is not None and pm10 is not None and pm10 > 0.0
            else None
        )

        return {
            "latest_ts": format_utc_ts(row[0]),
            "pm25": pm25,
            "pm10": pm10,
            "no2": _clean_float(row[3]),
            "so2": _clean_float(row[4]),
            "co": _clean_float(row[5]),
            "o3": _clean_float(row[6]),
            "temp_c": _clean_float(row[7]),
            "rh_pct": _clean_float(row[8]),
            "wind_speed_ms": _clean_float(row[9]),
            "wind_dir_deg": _clean_float(row[10]),
            "blh_m": _clean_float(row[11]),
            "sensor_status": str(row[12]) if row[12] is not None else "missing",
            "baseline_pm25": med,
            "baseline_pm25_iqr": iqr,
            "pm25_pm10_ratio": ratio,
            "severity": severity,
            "active_anomaly_id": anom_id,
        }

    def get_station_date_bounds(
        self,
        station_id: str | None = None,
        max_ts: datetime | str | None = None,
    ) -> tuple[datetime | None, datetime | None]:
        """Return `(min_ts, max_ts)` for `station_id` (`<= max_ts`), falling back to regional span."""
        cutoff = self._coerce_ts(max_ts)
        cur = self._cursor()
        if station_id is not None:
            clauses = ["station_id = $station_id"]
            params: dict[str, Any] = {"station_id": station_id}
            if cutoff is not None:
                clauses.append("ts <= $max_ts")
                params["max_ts"] = cutoff
            row = cur.execute(
                f"SELECT MIN(ts), MAX(ts) FROM telemetry WHERE {' AND '.join(clauses)}",
                params,
            ).fetchone()
            if row and row[0] is not None and row[1] is not None:
                return parse_utc_ts(row[0]), parse_utc_ts(row[1])

        g_params: dict[str, Any] = {}
        g_where = ""
        if cutoff is not None:
            g_where = "WHERE ts <= $max_ts"
            g_params["max_ts"] = cutoff
        g_row = cur.execute(
            f"SELECT MIN(ts), MAX(ts) FROM telemetry {g_where}",
            g_params,
        ).fetchone()
        if not g_row or g_row[0] is None or g_row[1] is None:
            return None, None
        return parse_utc_ts(g_row[0]), parse_utc_ts(g_row[1])

    def get_station_timeseries(
        self,
        station_id: str,
        start_ts: datetime | str | None = None,
        end_ts: datetime | str | None = None,
        max_ts: datetime | str | None = None,
    ) -> list[dict[str, Any]]:
        """Return ordered hourly telemetry rows for `station_id`, clamped at `<= max_ts`."""
        cutoff = self._coerce_ts(max_ts)
        eff_end = self._coerce_ts(end_ts)
        if cutoff is not None:
            eff_end = min(eff_end, cutoff) if eff_end is not None else cutoff
        if eff_end is None:
            eff_end = self.get_latest_timestamp(station_id=station_id, max_ts=cutoff)
        if eff_end is None:
            return []

        eff_start = self._coerce_ts(start_ts)
        if eff_start is None:
            eff_start = eff_end - timedelta(days=7)
        if cutoff is not None and eff_start > cutoff:
            return []

        params: dict[str, Any] = {
            "station_id": station_id,
            "start_ts": eff_start,
            "end_ts": eff_end,
        }
        max_clause = ""
        if cutoff is not None:
            max_clause = "AND ts <= $max_ts"
            params["max_ts"] = cutoff

        rows = self._cursor().execute(
            f"""
            SELECT
                ts,
                pm25,
                pm10,
                no2,
                so2,
                co,
                o3,
                temp_c,
                rh_pct,
                wind_speed_ms,
                wind_dir_deg,
                precip_mm,
                blh_m,
                sensor_status,
                data_source,
                baseline_pm25_median,
                baseline_pm25_iqr
            FROM telemetry
            WHERE station_id = $station_id
              AND ts >= $start_ts
              AND ts <= $end_ts
              {max_clause}
            ORDER BY ts ASC
            """,
            params,
        ).fetchall()

        return [self._row_to_telemetry_dict(station_id, r) for r in rows]

    def get_window_around_anchor(
        self,
        station_id: str,
        anchor_ts: datetime | str,
        hours_before: int = 12,
        hours_after: int = 4,
        max_ts: datetime | str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch `[anchor_ts - hours_before, anchor_ts + hours_after]`, clamped at `<= max_ts`."""
        anchor = parse_utc_ts(anchor_ts)
        cutoff = self._coerce_ts(max_ts)
        start = anchor - timedelta(hours=max(0, hours_before))
        end = anchor + timedelta(hours=max(0, hours_after))
        if cutoff is not None and end > cutoff:
            end = cutoff
        return self.get_station_timeseries(
            station_id=station_id,
            start_ts=start,
            end_ts=end,
            max_ts=cutoff,
        )

    def get_telemetry_at_anchor(
        self,
        anchor_ts: datetime | str,
        station_ids: list[str] | None = None,
        tolerance_hours: int = 2,
        max_ts: datetime | str | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Return each station's nearest telemetry row to `anchor_ts` within `tolerance_hours` (`<= max_ts`)."""
        anchor = parse_utc_ts(anchor_ts)
        cutoff = self._coerce_ts(max_ts)
        lower = anchor - timedelta(hours=tolerance_hours)
        upper = anchor + timedelta(hours=tolerance_hours)
        if cutoff is not None and upper > cutoff:
            upper = cutoff
        if lower > upper:
            return {}

        clauses = ["ts >= $lower", "ts <= $upper"]
        params: dict[str, Any] = {
            "anchor_ts": anchor,
            "lower": lower,
            "upper": upper,
        }
        if station_ids:
            clauses.append("station_id IN $station_ids")
            params["station_ids"] = list(station_ids)
        if cutoff is not None:
            clauses.append("ts <= $max_ts")
            params["max_ts"] = cutoff

        rows = self._cursor().execute(
            f"""
            SELECT
                station_id,
                ts,
                pm25,
                pm10,
                no2,
                so2,
                co,
                o3,
                temp_c,
                rh_pct,
                wind_speed_ms,
                wind_dir_deg,
                precip_mm,
                blh_m,
                sensor_status,
                data_source,
                baseline_pm25_median,
                baseline_pm25_iqr
            FROM telemetry
            WHERE {' AND '.join(clauses)}
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY station_id
                ORDER BY ABS(EXTRACT(EPOCH FROM (ts - $anchor_ts))) ASC, ts DESC
            ) = 1
            """,
            params,
        ).fetchall()

        result: dict[str, dict[str, Any]] = {}
        for r in rows:
            sid = str(r[0])
            result[sid] = self._row_to_telemetry_dict(sid, r[1:])
        return result

    def get_station_history_summary(
        self,
        station_id: str,
        anchor_ts: datetime | str | None = None,
        max_ts: datetime | str | None = None,
    ) -> HistorySpanSummary:
        """Compute multi-year station history statistics (`min_ts`, `max_ts`, quantiles, prior-year median)."""
        cutoff = self._coerce_ts(max_ts)
        clauses = ["station_id = $station_id"]
        params: dict[str, Any] = {"station_id": station_id}
        if cutoff is not None:
            clauses.append("ts <= $max_ts")
            params["max_ts"] = cutoff

        cur = self._cursor()
        row = cur.execute(
            f"""
            SELECT
                MIN(ts) AS min_ts,
                MAX(ts) AS max_ts,
                COUNT(pm25) AS non_null_pm25_hours,
                QUANTILE_CONT(pm25, 0.50) AS p50_pm25,
                QUANTILE_CONT(pm25, 0.95) AS p95_pm25
            FROM telemetry
            WHERE {' AND '.join(clauses)}
            """,
            params,
        ).fetchone()

        if not row or row[0] is None or row[1] is None:
            return HistorySpanSummary()

        min_dt = parse_utc_ts(row[0])
        max_dt = parse_utc_ts(row[1])
        avail_hours = int(row[2] or 0)
        span_hours = max(1.0, (max_dt - min_dt).total_seconds() / 3600.0 + 1.0)
        completeness = round(min(100.0, (avail_hours / span_hours) * 100.0), 1)

        ref_dt = self._coerce_ts(anchor_ts) or max_dt
        if cutoff is not None and ref_dt > cutoff:
            ref_dt = cutoff
        prior_center = ref_dt - timedelta(days=365)
        prior_start = prior_center - timedelta(days=30)
        prior_end = prior_center + timedelta(days=30)
        if cutoff is not None and prior_end > cutoff:
            prior_end = cutoff

        prior_median: float | None = None
        if prior_start <= prior_end:
            p_params: dict[str, Any] = {
                "station_id": station_id,
                "p_start": prior_start,
                "p_end": prior_end,
            }
            p_max_clause = ""
            if cutoff is not None:
                p_max_clause = "AND ts <= $max_ts"
                p_params["max_ts"] = cutoff
            p_row = cur.execute(
                f"""
                SELECT QUANTILE_CONT(pm25, 0.50)
                FROM telemetry
                WHERE station_id = $station_id
                  AND ts >= $p_start
                  AND ts <= $p_end
                  {p_max_clause}
                """,
                p_params,
            ).fetchone()
            if p_row and p_row[0] is not None:
                prior_median = _clean_float(p_row[0])

        return HistorySpanSummary(
            min_ts=format_utc_ts(min_dt),
            max_ts=format_utc_ts(max_dt),
            total_hours_available=avail_hours,
            completeness_pct=completeness,
            annual_p50_pm25=_clean_float(row[3]),
            annual_p95_pm25=_clean_float(row[4]),
            same_season_prior_year_median_pm25=prior_median,
        )

    def list_anomalies(
        self,
        station_id: str | None = None,
        station_ids: list[str] | None = None,
        start_ts: datetime | str | None = None,
        end_ts: datetime | str | None = None,
        severity: str | None = None,
        max_ts: datetime | str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Query flagged anomalies, enforcing `onset_ts <= max_ts` and clamping future peaks/ends."""
        cutoff = self._coerce_ts(max_ts)
        clauses: list[str] = []
        params: dict[str, Any] = {"limit": max(1, int(limit))}

        if station_id is not None:
            clauses.append("station_id = $station_id")
            params["station_id"] = station_id
        elif station_ids:
            clauses.append("station_id IN $station_ids")
            params["station_ids"] = list(station_ids)

        if start_ts is not None:
            clauses.append("end_ts >= $start_ts")
            params["start_ts"] = self._coerce_ts(start_ts)
        if end_ts is not None:
            clauses.append("onset_ts <= $end_ts")
            params["end_ts"] = self._coerce_ts(end_ts)
        if severity is not None:
            clauses.append("severity = $severity")
            params["severity"] = severity
        if cutoff is not None:
            clauses.append("onset_ts <= $max_ts")
            params["max_ts"] = cutoff

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        cur = self._cursor()
        rows = cur.execute(
            f"""
            SELECT
                anomaly_id,
                station_id,
                pollutant,
                onset_ts,
                peak_ts,
                end_ts,
                duration_hours,
                peak_value,
                baseline_value,
                z_score,
                anomaly_probability,
                severity,
                detector_source,
                pm25_pm10_ratio,
                rh_at_peak,
                wind_speed_at_peak,
                wind_dir_at_peak,
                blh_at_peak,
                pre_sanity_flags,
                demo_scenario_label
            FROM anomalies
            {where_sql}
            ORDER BY peak_ts DESC, z_score DESC
            LIMIT $limit
            """,
            params,
        ).fetchall()

        return [self._row_to_anomaly_dict(cur, r, cutoff=cutoff) for r in rows]

    def get_anomaly(
        self,
        anomaly_id: str,
        max_ts: datetime | str | None = None,
    ) -> dict[str, Any] | None:
        """Fetch a single anomaly by `anomaly_id`, respecting `onset_ts <= max_ts`."""
        cutoff = self._coerce_ts(max_ts)
        clauses = ["anomaly_id = $anomaly_id"]
        params: dict[str, Any] = {"anomaly_id": anomaly_id}
        if cutoff is not None:
            clauses.append("onset_ts <= $max_ts")
            params["max_ts"] = cutoff

        cur = self._cursor()
        row = cur.execute(
            f"""
            SELECT
                anomaly_id,
                station_id,
                pollutant,
                onset_ts,
                peak_ts,
                end_ts,
                duration_hours,
                peak_value,
                baseline_value,
                z_score,
                anomaly_probability,
                severity,
                detector_source,
                pm25_pm10_ratio,
                rh_at_peak,
                wind_speed_at_peak,
                wind_dir_at_peak,
                blh_at_peak,
                pre_sanity_flags,
                demo_scenario_label
            FROM anomalies
            WHERE {' AND '.join(clauses)}
            LIMIT 1
            """,
            params,
        ).fetchone()
        if row is None:
            return None
        return self._row_to_anomaly_dict(cur, row, cutoff=cutoff)

    @staticmethod
    def _row_to_telemetry_dict(station_id: str, r: tuple[Any, ...]) -> dict[str, Any]:
        ts_dt = parse_utc_ts(r[0]) if r[0] is not None else datetime.now(UTC)
        return {
            "station_id": station_id,
            "ts": format_utc_ts(ts_dt),
            "pm25": _clean_float(r[1]),
            "pm10": _clean_float(r[2]),
            "no2": _clean_float(r[3]),
            "so2": _clean_float(r[4]),
            "co": _clean_float(r[5]),
            "o3": _clean_float(r[6]),
            "temp_c": _clean_float(r[7]),
            "rh_pct": _clean_float(r[8]),
            "wind_speed_ms": _clean_float(r[9]),
            "wind_dir_deg": _clean_float(r[10]),
            "precip_mm": _clean_float(r[11]),
            "blh_m": _clean_float(r[12]),
            "sensor_status": str(r[13]) if r[13] is not None else "ok",
            "data_source": str(r[14]) if r[14] is not None else "openaq_archive",
            "baseline_pm25_median": _clean_float(r[15]),
            "baseline_pm25_iqr": _clean_float(r[16]),
        }

    @staticmethod
    def _row_to_anomaly_dict(
        cur: duckdb.DuckDBPyConnection,
        r: tuple[Any, ...],
        cutoff: datetime | None,
    ) -> dict[str, Any]:
        anomaly_id = str(r[0])
        station_id = str(r[1])
        pollutant = str(r[2])
        onset_dt = parse_utc_ts(r[3])
        peak_dt = parse_utc_ts(r[4])
        end_dt = parse_utc_ts(r[5])
        duration_hours = int(r[6] or 1)
        peak_val = float(r[7] or 0.0)
        baseline_val = float(r[8] or 0.0)
        z_score = float(r[9] or 0.0)
        prob = float(r[10] or 0.0)
        severity = str(r[11] or "moderate")
        detector_source = str(r[12] or "rolling_seasonal_mad")
        ratio = _clean_float(r[13])
        rh_peak = _clean_float(r[14])
        ws_peak = _clean_float(r[15])
        wd_peak = _clean_float(r[16])
        blh_peak = _clean_float(r[17])
        flags = _parse_flags(r[18])
        demo_label = _infer_demo_label(anomaly_id, str(r[19]) if r[19] is not None else None)

        if cutoff is not None and (peak_dt > cutoff or end_dt > cutoff):
            if end_dt > cutoff:
                end_dt = cutoff
                duration_hours = max(1, int((end_dt - onset_dt).total_seconds() // 3600) + 1)
            if peak_dt > cutoff:
                col = pollutant if pollutant in {"pm25", "pm10", "no2", "so2", "co", "o3"} else "pm25"
                recomp = cur.execute(
                    f"""
                    SELECT
                        ts,
                        {col} AS val,
                        pm25,
                        pm10,
                        rh_pct,
                        wind_speed_ms,
                        wind_dir_deg,
                        blh_m
                    FROM telemetry
                    WHERE station_id = $station_id
                      AND ts >= $onset_ts
                      AND ts <= $cutoff
                      AND {col} IS NOT NULL
                    ORDER BY {col} DESC, ts DESC
                    LIMIT 1
                    """,
                    {"station_id": station_id, "onset_ts": onset_dt, "cutoff": cutoff},
                ).fetchone()
                if recomp is not None and recomp[0] is not None:
                    peak_dt = parse_utc_ts(recomp[0])
                    if recomp[1] is not None:
                        peak_val = float(recomp[1])
                    pm25_v = _clean_float(recomp[2])
                    pm10_v = _clean_float(recomp[3])
                    if pm25_v is not None and pm10_v is not None and pm10_v > 0:
                        ratio = round(pm25_v / pm10_v, 4)
                    rh_peak = _clean_float(recomp[4])
                    ws_peak = _clean_float(recomp[5])
                    wd_peak = _clean_float(recomp[6])
                    blh_peak = _clean_float(recomp[7])
                else:
                    peak_dt = cutoff

        return {
            "anomaly_id": anomaly_id,
            "station_id": station_id,
            "pollutant": pollutant,
            "onset_ts": format_utc_ts(onset_dt),
            "peak_ts": format_utc_ts(peak_dt),
            "end_ts": format_utc_ts(end_dt),
            "duration_hours": duration_hours,
            "peak_value": round(peak_val, 4),
            "baseline_value": round(baseline_val, 4),
            "z_score": round(z_score, 4),
            "anomaly_probability": round(prob, 4),
            "severity": severity,
            "detector_source": detector_source,
            "pm25_pm10_ratio": ratio,
            "rh_at_peak": rh_peak,
            "wind_speed_at_peak": ws_peak,
            "wind_dir_at_peak": wd_peak,
            "blh_at_peak": blh_peak,
            "pre_sanity_flags": flags,
            "demo_scenario_label": demo_label,
        }
