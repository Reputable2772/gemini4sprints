"""Embedded SQLite WAL repository for investigations, precedent episodes, and tool cache (Section 5.2)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.schemas import (
    CitationItem,
    DirectionPivotPayload,
    HandoffNoteResponse,
    HypothesisScoresPayload,
    InvestigationDossier,
    PinInvestigationResponse,
    PrecedentEpisodeItem,
    SSEEventEnvelope,
    StationMetadata,
    format_utc_ts,
    infer_karnataka_season,
    now_utc,
    now_utc_iso,
    parse_utc_ts,
)

SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS investigations (
    investigation_id        TEXT PRIMARY KEY,
    region_id               TEXT NOT NULL DEFAULT 'karnataka',
    station_id              TEXT NOT NULL,
    anomaly_id              TEXT,
    pollutant               TEXT NOT NULL DEFAULT 'pm25',
    operating_mode          TEXT NOT NULL CHECK (operating_mode IN ('live', 'past_date', 'strict_replay')),
    anchor_ts               TEXT NOT NULL,
    window_start_ts         TEXT NOT NULL,
    window_end_ts           TEXT NOT NULL,
    status                  TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
    lead_model_used         TEXT NOT NULL,
    lead_interaction_id     TEXT,
    dominant_hypothesis     TEXT,
    recommended_authority   TEXT,
    hypothesis_scores_json  TEXT NOT NULL DEFAULT '{}',
    pivots_json             TEXT NOT NULL DEFAULT '[]',
    trace_events_json       TEXT NOT NULL DEFAULT '[]',
    dossier_json            TEXT,
    provenance_tier         TEXT NOT NULL DEFAULT 'agent_inferred'
                            CHECK (provenance_tier IN ('curated', 'agent_inferred')),
    pinned_precedent_id     TEXT,
    error_message           TEXT,
    handoff_note            TEXT,
    handoff_dispatched_at   TEXT,
    created_at              TEXT NOT NULL,
    completed_at            TEXT
);

CREATE INDEX IF NOT EXISTS idx_investigations_station_ts
    ON investigations(station_id, anchor_ts DESC);

CREATE TABLE IF NOT EXISTS precedent_episodes (
    precedent_id              TEXT PRIMARY KEY,
    region_id                 TEXT NOT NULL DEFAULT 'karnataka',
    station_id                TEXT NOT NULL,
    zone_type                 TEXT NOT NULL,
    episode_ts                TEXT NOT NULL,
    pollutant                 TEXT NOT NULL DEFAULT 'pm25',
    peak_value                REAL NOT NULL,
    pm25_pm10_ratio           REAL,
    rh_pct                    REAL,
    wind_speed_ms             REAL,
    wind_dir_deg              REAL,
    blh_m                     REAL,
    season                    TEXT NOT NULL CHECK (season IN ('winter_dry', 'summer_premonsoon', 'monsoon', 'postmonsoon_festive')),
    hour_of_day               INTEGER NOT NULL CHECK (hour_of_day BETWEEN 0 AND 23),
    signature_tags_json       TEXT NOT NULL DEFAULT '[]',
    approximate_cause_title   TEXT NOT NULL,
    approximate_cause_summary TEXT NOT NULL,
    dominant_hypothesis       TEXT NOT NULL,
    citations_json            TEXT NOT NULL DEFAULT '[]',
    provenance_tier           TEXT NOT NULL CHECK (provenance_tier IN ('curated', 'agent_inferred')),
    source_investigation_id   TEXT,
    created_at                TEXT NOT NULL,
    updated_at                TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_precedents_lookup
    ON precedent_episodes(region_id, provenance_tier, episode_ts DESC);

CREATE INDEX IF NOT EXISTS idx_precedents_station
    ON precedent_episodes(station_id, episode_ts DESC);

CREATE TABLE IF NOT EXISTS tool_cache (
    cache_key          TEXT PRIMARY KEY,
    tool_name          TEXT NOT NULL,
    query_fingerprint  TEXT NOT NULL,
    window_start_ts    TEXT NOT NULL,
    window_end_ts      TEXT NOT NULL,
    response_json      TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    expires_at         TEXT
);
"""


def _angular_diff_deg(a: float, b: float) -> float:
    diff = abs((a - b) % 360.0)
    return 360.0 - diff if diff > 180.0 else diff


import re as _re


def _clean_precedent_summary_text(raw: str) -> str:
    """Strip markdown headings, bullet prefixes, bold/code syntax, and citation tags for clean UI display."""
    if not raw:
        return ""
    lines: list[str] = []
    for line in str(raw).splitlines():
        trimmed = line.strip()
        if not trimmed or _re.match(r"^#{1,6}\s+", trimmed):
            continue
        trimmed = _re.sub(r"^[-*•+]\s+", "", trimmed)
        trimmed = _re.sub(r"^\*\*[^*]{2,45}:\*\*\s*", "", trimmed)
        if trimmed:
            lines.append(trimmed)
    joined = " ".join(lines) if lines else str(raw).strip()
    joined = _re.sub(r"#{1,6}\s*Forensic Summary\s*", "", joined, flags=_re.IGNORECASE)
    joined = _re.sub(r"-\s*\*\*[^*]{2,55}:\*\*\s*", "", joined)
    joined = _re.sub(r"\[\[(C\d+)\]\]\(#citation-C\d+\)", "", joined)
    joined = _re.sub(r"\s*\[C\d+(?:,\s*C\d+)*\]", "", joined)
    joined = _re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", joined)
    joined = _re.sub(r"\*\*([^*]+)\*\*", r"\1", joined)
    joined = _re.sub(r"__([^_]+)__", r"\1", joined)
    joined = _re.sub(r"`([^`]+)`", r"\1", joined)
    joined = _re.sub(r"\bug/m3\b", "µg/m³", joined, flags=_re.IGNORECASE)
    joined = _re.sub(r"\s{2,}", " ", joined).strip()
    return joined



def _filter_citations_by_cutoff(
    citations: list[dict[str, Any]],
    cutoff: datetime,
    *,
    strict_before: bool = False,
) -> list[dict[str, Any]]:
    """Keep only citations whose `published_at` is valid and `< cutoff` (or `<= cutoff`)."""
    kept: list[dict[str, Any]] = []
    for c in citations:
        raw_pub = c.get("published_at")
        if not raw_pub or not str(raw_pub).strip():
            continue
        try:
            pub_dt = parse_utc_ts(str(raw_pub))
        except (TypeError, ValueError):
            continue
        if strict_before and pub_dt >= cutoff:
            continue
        if not strict_before and pub_dt > cutoff:
            continue
        kept.append(c)
    return kept


class SQLiteRepo:
    """Thread-safe SQLite repository in WAL mode for `data/casebook.db`."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        raw_target = db_path if db_path is not None else get_settings().sqlite_db_path
        self._is_memory = str(raw_target) == ":memory:"
        self.db_path = Path(raw_target) if not self._is_memory else Path(":memory:")
        self._lock = threading.RLock()
        self._memory_conn: sqlite3.Connection | None = None
        if not self._is_memory:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        if self._is_memory:
            if self._memory_conn is None:
                conn = sqlite3.connect(":memory:", check_same_thread=False)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys=ON;")
                self._memory_conn = conn
            return self._memory_conn

        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    def _close_if_file(self, conn: sqlite3.Connection) -> None:
        if not self._is_memory:
            conn.close()

    def init_schema(self) -> None:
        """Ensure WAL mode, exact Section 5.2 DDL, and idempotent handoff columns exist."""
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(SQLITE_DDL)
                existing_cols = {
                    str(r["name"])
                    for r in conn.execute("PRAGMA table_info(investigations);").fetchall()
                }
                if "handoff_note" not in existing_cols:
                    conn.execute("ALTER TABLE investigations ADD COLUMN handoff_note TEXT;")
                if "handoff_dispatched_at" not in existing_cols:
                    conn.execute(
                        "ALTER TABLE investigations ADD COLUMN handoff_dispatched_at TEXT;"
                    )
                conn.commit()
            finally:
                self._close_if_file(conn)

    # ------------------------------------------------------------------
    # Counts
    # ------------------------------------------------------------------

    def count_curated_precedents(self, region_id: str = "karnataka") -> int:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM precedent_episodes
                    WHERE region_id = ? AND provenance_tier = 'curated'
                    """,
                    (region_id,),
                ).fetchone()
                return int(row["cnt"]) if row else 0
            finally:
                self._close_if_file(conn)

    # ------------------------------------------------------------------
    # Investigations CRUD
    # ------------------------------------------------------------------

    def create_investigation(
        self,
        *,
        station_id: str,
        operating_mode: str,
        anchor_ts: str | datetime,
        window_start_ts: str | datetime,
        window_end_ts: str | datetime,
        lead_model_used: str,
        region_id: str = "karnataka",
        anomaly_id: str | None = None,
        pollutant: str = "pm25",
        investigation_id: str | None = None,
    ) -> dict[str, Any]:
        inv_id = investigation_id or f"inv_{uuid.uuid4().hex[:12]}"
        anchor_iso = format_utc_ts(anchor_ts)
        win_start_iso = format_utc_ts(window_start_ts)
        win_end_iso = anchor_iso if operating_mode == "strict_replay" else format_utc_ts(window_end_ts)
        created_iso = now_utc_iso()

        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO investigations (
                        investigation_id, region_id, station_id, anomaly_id, pollutant,
                        operating_mode, anchor_ts, window_start_ts, window_end_ts,
                        status, lead_model_used, provenance_tier, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, 'agent_inferred', ?)
                    """,
                    (
                        inv_id,
                        region_id,
                        station_id,
                        anomaly_id,
                        pollutant,
                        operating_mode,
                        anchor_iso,
                        win_start_iso,
                        win_end_iso,
                        lead_model_used,
                        created_iso,
                    ),
                )
                conn.commit()
            finally:
                self._close_if_file(conn)

        created = self.get_investigation(inv_id)
        assert created is not None
        return created

    def get_investigation(self, investigation_id: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM investigations WHERE investigation_id = ?",
                    (investigation_id,),
                ).fetchone()
                if row is None:
                    return None
                return self._row_to_investigation_dict(row)
            finally:
                self._close_if_file(conn)

    def find_cached_investigation(
        self,
        *,
        region_id: str,
        station_id: str,
        pollutant: str,
        operating_mode: str,
        anchor_ts: str | datetime,
        window_start_ts: str | datetime,
        window_end_ts: str | datetime,
    ) -> dict[str, Any] | None:
        """Return the most recent completed investigation matching the exact query parameters."""
        anchor_iso = format_utc_ts(anchor_ts)
        win_start_iso = format_utc_ts(window_start_ts)
        win_end_iso = anchor_iso if operating_mode == "strict_replay" else format_utc_ts(window_end_ts)
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT * FROM investigations
                    WHERE region_id = ?
                      AND station_id = ?
                      AND pollutant = ?
                      AND operating_mode = ?
                      AND anchor_ts = ?
                      AND window_start_ts = ?
                      AND window_end_ts = ?
                      AND status = 'completed'
                      AND dossier_json IS NOT NULL
                    ORDER BY completed_at DESC, created_at DESC
                    LIMIT 1
                    """,
                    (
                        region_id,
                        station_id,
                        pollutant,
                        operating_mode,
                        anchor_iso,
                        win_start_iso,
                        win_end_iso,
                    ),
                ).fetchone()
                if row is None:
                    return None
                return self._row_to_investigation_dict(row)
            finally:
                self._close_if_file(conn)

    def list_investigations(
        self,
        station_id: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                if station_id:
                    rows = conn.execute(
                        """
                        SELECT * FROM investigations
                        WHERE station_id = ?
                        ORDER BY created_at DESC
                        LIMIT ?
                        """,
                        (station_id, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM investigations ORDER BY created_at DESC LIMIT ?",
                        (limit,),
                    ).fetchall()
                return [self._row_to_investigation_dict(r) for r in rows]
            finally:
                self._close_if_file(conn)

    def append_trace_event(
        self,
        investigation_id: str,
        event: SSEEventEnvelope | dict[str, Any],
    ) -> None:
        payload_dict = (
            event.model_dump(mode="json") if isinstance(event, SSEEventEnvelope) else dict(event)
        )
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT trace_events_json FROM investigations WHERE investigation_id = ?",
                    (investigation_id,),
                ).fetchone()
                if row is None:
                    return
                events = json.loads(row["trace_events_json"] or "[]")
                events.append(payload_dict)
                conn.execute(
                    "UPDATE investigations SET trace_events_json = ? WHERE investigation_id = ?",
                    (json.dumps(events, ensure_ascii=False), investigation_id),
                )
                conn.commit()
            finally:
                self._close_if_file(conn)

    def record_pivot(
        self,
        investigation_id: str,
        pivot: DirectionPivotPayload | dict[str, Any],
    ) -> None:
        pivot_dict = (
            pivot.model_dump(mode="json")
            if isinstance(pivot, DirectionPivotPayload)
            else dict(pivot)
        )
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT pivots_json FROM investigations WHERE investigation_id = ?",
                    (investigation_id,),
                ).fetchone()
                if row is None:
                    return
                pivots = json.loads(row["pivots_json"] or "[]")
                pivots.append(pivot_dict)
                conn.execute(
                    "UPDATE investigations SET pivots_json = ? WHERE investigation_id = ?",
                    (json.dumps(pivots, ensure_ascii=False), investigation_id),
                )
                conn.commit()
            finally:
                self._close_if_file(conn)

    def update_hypothesis_scores(
        self,
        investigation_id: str,
        scores: HypothesisScoresPayload | dict[str, Any],
        dominant_hypothesis: str | None = None,
        recommended_authority: str | None = None,
    ) -> None:
        scores_dict = (
            scores.model_dump(mode="json")
            if isinstance(scores, HypothesisScoresPayload)
            else dict(scores)
        )
        dom = dominant_hypothesis or scores_dict.get("dominant_hypothesis")
        auth = recommended_authority or scores_dict.get("recommended_authority")
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE investigations
                    SET hypothesis_scores_json = ?,
                        dominant_hypothesis = COALESCE(?, dominant_hypothesis),
                        recommended_authority = COALESCE(?, recommended_authority)
                    WHERE investigation_id = ?
                    """,
                    (
                        json.dumps(scores_dict, ensure_ascii=False),
                        dom,
                        auth,
                        investigation_id,
                    ),
                )
                conn.commit()
            finally:
                self._close_if_file(conn)

    def update_investigation_model(
        self,
        investigation_id: str,
        lead_model_used: str,
        lead_interaction_id: str | None = None,
    ) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE investigations
                    SET lead_model_used = ?,
                        lead_interaction_id = COALESCE(?, lead_interaction_id)
                    WHERE investigation_id = ?
                    """,
                    (lead_model_used, lead_interaction_id, investigation_id),
                )
                conn.commit()
            finally:
                self._close_if_file(conn)

    def complete_investigation(
        self,
        investigation_id: str,
        dossier: InvestigationDossier | dict[str, Any],
        *,
        lead_model_used: str | None = None,
        lead_interaction_id: str | None = None,
        pinned_precedent_id: str | None = None,
        hypothesis_scores: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        dossier_model = (
            dossier
            if isinstance(dossier, InvestigationDossier)
            else InvestigationDossier.model_validate(dossier)
        )
        dossier_dict = dossier_model.model_dump(mode="json")
        completed_iso = now_utc_iso()

        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE investigations
                    SET status = 'completed',
                        lead_model_used = COALESCE(?, lead_model_used),
                        lead_interaction_id = COALESCE(?, lead_interaction_id),
                        dominant_hypothesis = ?,
                        recommended_authority = ?,
                        hypothesis_scores_json = COALESCE(?, hypothesis_scores_json),
                        dossier_json = ?,
                        pinned_precedent_id = COALESCE(?, pinned_precedent_id),
                        completed_at = ?
                    WHERE investigation_id = ?
                    """,
                    (
                        lead_model_used,
                        lead_interaction_id,
                        dossier_model.dominant_hypothesis,
                        dossier_model.authority_recommendation.authority_id,
                        (
                            json.dumps(hypothesis_scores, ensure_ascii=False)
                            if hypothesis_scores is not None
                            else None
                        ),
                        json.dumps(dossier_dict, ensure_ascii=False),
                        pinned_precedent_id,
                        completed_iso,
                        investigation_id,
                    ),
                )
                conn.commit()
            finally:
                self._close_if_file(conn)

        updated = self.get_investigation(investigation_id)
        if updated is None:
            raise KeyError(f"Unknown investigation_id '{investigation_id}'")
        return updated

    def fail_investigation(self, investigation_id: str, error_message: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE investigations
                    SET status = 'failed',
                        error_message = ?,
                        completed_at = ?
                    WHERE investigation_id = ?
                    """,
                    (error_message, now_utc_iso(), investigation_id),
                )
                conn.commit()
            finally:
                self._close_if_file(conn)

    def save_handoff_note(
        self,
        investigation_id: str,
        handoff_note: str,
    ) -> HandoffNoteResponse:
        """Persist local officer handoff note & timestamp (`BR-08` advisory log only)."""
        existing = self.get_investigation(investigation_id)
        if existing is None:
            raise KeyError(f"Unknown investigation_id '{investigation_id}'")
        dispatched_iso = now_utc_iso()
        cleaned = handoff_note.strip()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE investigations
                    SET handoff_note = ?,
                        handoff_dispatched_at = ?
                    WHERE investigation_id = ?
                    """,
                    (cleaned, dispatched_iso, investigation_id),
                )
                conn.commit()
            finally:
                self._close_if_file(conn)
        return HandoffNoteResponse(
            investigation_id=investigation_id,
            handoff_note=cleaned,
            dispatched_at=dispatched_iso,
        )

    # ------------------------------------------------------------------
    # Precedent Episodes CRUD & Similarity Search
    # ------------------------------------------------------------------

    def upsert_precedent(self, precedent: PrecedentEpisodeItem | dict[str, Any]) -> str:
        raw = (
            precedent.model_dump(mode="json")
            if isinstance(precedent, PrecedentEpisodeItem)
            else dict(precedent)
        )
        prec_id = str(raw["precedent_id"])
        episode_iso = format_utc_ts(raw["episode_ts"])
        now_iso = now_utc_iso()
        created_iso = format_utc_ts(raw["created_at"]) if raw.get("created_at") else now_iso
        updated_iso = format_utc_ts(raw["updated_at"]) if raw.get("updated_at") else now_iso
        season = raw.get("season") or infer_karnataka_season(episode_iso)
        hour_of_day = (
            int(raw["hour_of_day"])
            if raw.get("hour_of_day") is not None
            else parse_utc_ts(episode_iso).hour
        )
        tags = raw.get("signature_tags")
        if tags is None and raw.get("signature_tags_json"):
            tags = json.loads(raw["signature_tags_json"])
        citations = raw.get("citations")
        if citations is None and raw.get("citations_json"):
            citations = json.loads(raw["citations_json"])

        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO precedent_episodes (
                        precedent_id, region_id, station_id, zone_type, episode_ts,
                        pollutant, peak_value, pm25_pm10_ratio, rh_pct, wind_speed_ms,
                        wind_dir_deg, blh_m, season, hour_of_day, signature_tags_json,
                        approximate_cause_title, approximate_cause_summary,
                        dominant_hypothesis, citations_json, provenance_tier,
                        source_investigation_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(precedent_id) DO UPDATE SET
                        region_id = excluded.region_id,
                        station_id = excluded.station_id,
                        zone_type = excluded.zone_type,
                        episode_ts = excluded.episode_ts,
                        pollutant = excluded.pollutant,
                        peak_value = excluded.peak_value,
                        pm25_pm10_ratio = excluded.pm25_pm10_ratio,
                        rh_pct = excluded.rh_pct,
                        wind_speed_ms = excluded.wind_speed_ms,
                        wind_dir_deg = excluded.wind_dir_deg,
                        blh_m = excluded.blh_m,
                        season = excluded.season,
                        hour_of_day = excluded.hour_of_day,
                        signature_tags_json = excluded.signature_tags_json,
                        approximate_cause_title = excluded.approximate_cause_title,
                        approximate_cause_summary = excluded.approximate_cause_summary,
                        dominant_hypothesis = excluded.dominant_hypothesis,
                        citations_json = excluded.citations_json,
                        provenance_tier = excluded.provenance_tier,
                        source_investigation_id = COALESCE(excluded.source_investigation_id, precedent_episodes.source_investigation_id),
                        updated_at = excluded.updated_at
                    """,
                    (
                        prec_id,
                        raw.get("region_id", "karnataka"),
                        raw["station_id"],
                        raw.get("zone_type", "residential"),
                        episode_iso,
                        raw.get("pollutant", "pm25"),
                        float(raw.get("peak_value", 0.0)),
                        raw.get("pm25_pm10_ratio"),
                        raw.get("rh_pct"),
                        raw.get("wind_speed_ms"),
                        raw.get("wind_dir_deg"),
                        raw.get("blh_m"),
                        season,
                        hour_of_day,
                        json.dumps(tags or [], ensure_ascii=False),
                        raw["approximate_cause_title"],
                        raw["approximate_cause_summary"],
                        raw["dominant_hypothesis"],
                        json.dumps(citations or [], ensure_ascii=False),
                        raw["provenance_tier"],
                        raw.get("source_investigation_id"),
                        created_iso,
                        updated_iso,
                    ),
                )
                conn.commit()
                return prec_id
            finally:
                self._close_if_file(conn)

    def get_precedent(
        self,
        precedent_id: str,
        max_ts: datetime | str | None = None,
        *,
        strict_before: bool = False,
    ) -> dict[str, Any] | None:
        cutoff = parse_utc_ts(max_ts) if max_ts is not None else None
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM precedent_episodes WHERE precedent_id = ?",
                    (precedent_id,),
                ).fetchone()
                if row is None:
                    return None
                parsed = self._row_to_precedent_dict(row)
                if cutoff is not None:
                    ep_dt = parse_utc_ts(parsed["episode_ts"])
                    if strict_before and ep_dt >= cutoff:
                        return None
                    if not strict_before and ep_dt > cutoff:
                        return None
                    parsed["citations"] = _filter_citations_by_cutoff(
                        parsed["citations"],
                        cutoff,
                        strict_before=strict_before,
                    )
                return parsed
            finally:
                self._close_if_file(conn)

    def list_precedents(
        self,
        *,
        region_id: str = "karnataka",
        station_id: str | None = None,
        provenance_tier: str | None = None,
        dominant_hypothesis: str | None = None,
        max_ts: datetime | str | None = None,
        strict_before: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List precedent episodes with hard Python + SQL `episode_ts <= max_ts` filtering (`AC-05`)."""
        cutoff = parse_utc_ts(max_ts) if max_ts is not None else None
        clauses = ["region_id = ?"]
        params: list[Any] = [region_id]

        if station_id is not None:
            clauses.append("station_id = ?")
            params.append(station_id)
        if provenance_tier is not None:
            clauses.append("provenance_tier = ?")
            params.append(provenance_tier)
        if dominant_hypothesis is not None:
            clauses.append("dominant_hypothesis = ?")
            params.append(dominant_hypothesis)

        where_sql = " AND ".join(clauses)
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    f"""
                    SELECT * FROM precedent_episodes
                    WHERE {where_sql}
                    ORDER BY episode_ts DESC
                    """,
                    tuple(params),
                ).fetchall()
            finally:
                self._close_if_file(conn)

        items: list[dict[str, Any]] = []
        for row in rows:
            item = self._row_to_precedent_dict(row)
            if cutoff is not None:
                ep_dt = parse_utc_ts(item["episode_ts"])
                if strict_before and ep_dt >= cutoff:
                    continue
                if not strict_before and ep_dt > cutoff:
                    continue
                item["citations"] = _filter_citations_by_cutoff(
                    item["citations"],
                    cutoff,
                    strict_before=strict_before,
                )
            items.append(item)
            if len(items) >= max(1, int(limit)):
                break
        return items

    def search_similar_precedents(
        self,
        *,
        region_id: str = "karnataka",
        station_id: str | None = None,
        zone_type: str | None = None,
        pm25_pm10_ratio: float | None = None,
        season: str | None = None,
        hour_of_day: int | None = None,
        rh_pct: float | None = None,
        wind_dir_deg: float | None = None,
        max_ts: datetime | str | None = None,
        strict_before: bool = False,
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        """Rank precedents by multi-feature similarity while enforcing `max_ts` cutoff."""
        candidates = self.list_precedents(
            region_id=region_id,
            max_ts=max_ts,
            strict_before=strict_before,
            limit=500,
        )

        scored: list[tuple[float, dict[str, Any]]] = []
        for cand in candidates:
            score = 0.0
            if station_id and cand["station_id"] == station_id:
                score += 3.0
            if zone_type and cand["zone_type"] == zone_type:
                score += 1.5
            if season and cand["season"] == season:
                score += 1.5
            if cand["provenance_tier"] == "curated":
                score += 0.5
            if pm25_pm10_ratio is not None and cand["pm25_pm10_ratio"] is not None:
                score += max(0.0, 2.0 - abs(pm25_pm10_ratio - float(cand["pm25_pm10_ratio"])) * 4.0)
            if hour_of_day is not None and cand["hour_of_day"] is not None:
                h_diff = abs(int(hour_of_day) - int(cand["hour_of_day"]))
                h_circ = min(h_diff, 24 - h_diff)
                score += max(0.0, 1.2 - (h_circ / 6.0))
            if rh_pct is not None and cand["rh_pct"] is not None:
                score += max(0.0, 1.0 - abs(rh_pct - float(cand["rh_pct"])) / 25.0)
            if wind_dir_deg is not None and cand["wind_dir_deg"] is not None:
                ang = _angular_diff_deg(wind_dir_deg, float(cand["wind_dir_deg"]))
                score += max(0.0, 1.0 - ang / 90.0)

            enriched = dict(cand)
            enriched["similarity_score"] = round(score, 3)
            scored.append((score, enriched))

        scored.sort(key=lambda pair: (pair[0], pair[1]["episode_ts"]), reverse=True)
        return [item for _, item in scored[: max(1, int(top_k))]]

    def pin_investigation(
        self,
        investigation_id: str,
        *,
        approximate_cause_title: str | None = None,
        curator_note: str | None = None,
        station_meta: StationMetadata | None = None,
    ) -> PinInvestigationResponse:
        """Promote an `agent_inferred` investigation and its precedent record to `curated` (`FR-HIST-04`)."""
        inv = self.get_investigation(investigation_id)
        if inv is None:
            raise KeyError(f"Unknown investigation_id '{investigation_id}'")

        updated_iso = now_utc_iso()
        prec_id = inv.get("pinned_precedent_id") or f"prec_{investigation_id}"
        existing_prec = self.get_precedent(prec_id)

        if existing_prec is not None:
            title = approximate_cause_title or existing_prec["approximate_cause_title"]
            summary = existing_prec["approximate_cause_summary"]
            if curator_note:
                note_suffix = f" [Curator Note: {curator_note.strip()}]"
                if note_suffix not in summary:
                    summary = f"{summary}{note_suffix}"
            existing_prec.update(
                {
                    "approximate_cause_title": title,
                    "approximate_cause_summary": summary,
                    "provenance_tier": "curated",
                    "updated_at": updated_iso,
                }
            )
            self.upsert_precedent(existing_prec)
        else:
            dossier = inv.get("dossier") or {}
            meas = dossier.get("measurement_summary") or {}
            spat = dossier.get("spatial_summary") or {}
            anchor_iso = inv["anchor_ts"]
            default_title = (
                dossier.get("headline_conclusion")
                or f"Approximate Cause: Verified Episode at {inv['station_id']}"
            )
            if not str(default_title).lower().startswith("approximate"):
                default_title = f"Approximate Cause: {default_title}"
            title = approximate_cause_title or default_title
            summary = (
                dossier.get("executive_summary_markdown")
                or "Investigation promoted to curated precedent casebook."
            )
            if curator_note:
                summary = f"{summary}\n\nCurator Note: {curator_note.strip()}"
            dominant_hyp = (
                dossier.get("dominant_hypothesis")
                or inv.get("dominant_hypothesis")
                or "localized_upwind_source"
            )
            peak_val = float(
                meas.get("peak_value")
                or meas.get("pm25_at_anchor")
                or spat.get("target_pm25")
                or 0.0
            )
            self.upsert_precedent(
                {
                    "precedent_id": prec_id,
                    "region_id": inv["region_id"],
                    "station_id": inv["station_id"],
                    "zone_type": station_meta.zone_type if station_meta else "residential",
                    "episode_ts": anchor_iso,
                    "pollutant": inv["pollutant"],
                    "peak_value": peak_val,
                    "pm25_pm10_ratio": meas.get("pm25_pm10_ratio"),
                    "rh_pct": spat.get("rh_pct") or meas.get("rh_pct"),
                    "wind_speed_ms": spat.get("wind_speed_ms"),
                    "wind_dir_deg": spat.get("wind_dir_deg"),
                    "blh_m": spat.get("blh_m") or meas.get("blh_m"),
                    "season": infer_karnataka_season(anchor_iso),
                    "hour_of_day": parse_utc_ts(anchor_iso).hour,
                    "signature_tags": meas.get("flags") or [],
                    "approximate_cause_title": title,
                    "approximate_cause_summary": summary,
                    "dominant_hypothesis": dominant_hyp,
                    "citations": dossier.get("citations") or [],
                    "provenance_tier": "curated",
                    "source_investigation_id": investigation_id,
                    "created_at": updated_iso,
                    "updated_at": updated_iso,
                }
            )

        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    UPDATE investigations
                    SET provenance_tier = 'curated',
                        pinned_precedent_id = ?
                    WHERE investigation_id = ?
                    """,
                    (prec_id, investigation_id),
                )
                conn.commit()
            finally:
                self._close_if_file(conn)

        return PinInvestigationResponse(
            investigation_id=investigation_id,
            precedent_id=prec_id,
            provenance_tier="curated",
            updated_at=updated_iso,
        )

    # ------------------------------------------------------------------
    # Tool Cache CRUD
    # ------------------------------------------------------------------

    @staticmethod
    def make_cache_key(
        tool_name: str,
        query_fingerprint: str,
        window_start_ts: str | datetime,
        window_end_ts: str | datetime,
    ) -> str:
        """Build deterministic SHA-256 cache key per Section 5.2."""
        w_start = format_utc_ts(window_start_ts)
        w_end = format_utc_ts(window_end_ts)
        raw = f"{tool_name}|{query_fingerprint.strip()}|{w_start}|{w_end}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get_cached_tool_response(
        self,
        cache_key: str,
        now: datetime | None = None,
    ) -> Any | None:
        ref_now = parse_utc_ts(now) if now is not None else now_utc()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT response_json, expires_at FROM tool_cache WHERE cache_key = ?",
                    (cache_key,),
                ).fetchone()
                if row is None:
                    return None
                expires_raw = row["expires_at"]
                if expires_raw is not None and parse_utc_ts(expires_raw) <= ref_now:
                    return None
                return json.loads(row["response_json"])
            finally:
                self._close_if_file(conn)

    def set_cached_tool_response(
        self,
        cache_key: str,
        *,
        tool_name: str,
        query_fingerprint: str,
        window_start_ts: str | datetime,
        window_end_ts: str | datetime,
        response_data: Any,
        ttl_seconds: int | None = None,
    ) -> None:
        created_dt = now_utc()
        expires_iso = (
            format_utc_ts(created_dt + timedelta(seconds=ttl_seconds))
            if ttl_seconds is not None
            else None
        )
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO tool_cache (
                        cache_key, tool_name, query_fingerprint,
                        window_start_ts, window_end_ts, response_json,
                        created_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        response_json = excluded.response_json,
                        created_at = excluded.created_at,
                        expires_at = excluded.expires_at
                    """,
                    (
                        cache_key,
                        tool_name,
                        query_fingerprint.strip(),
                        format_utc_ts(window_start_ts),
                        format_utc_ts(window_end_ts),
                        json.dumps(response_data, ensure_ascii=False),
                        format_utc_ts(created_dt),
                        expires_iso,
                    ),
                )
                conn.commit()
            finally:
                self._close_if_file(conn)

    # ------------------------------------------------------------------
    # Row Deserializers
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_investigation_dict(row: sqlite3.Row) -> dict[str, Any]:
        row_map = dict(row)
        scores_raw = json.loads(row["hypothesis_scores_json"] or "{}")
        pivots_raw = json.loads(row["pivots_json"] or "[]")
        traces_raw = json.loads(row["trace_events_json"] or "[]")
        dossier_raw = json.loads(row["dossier_json"]) if row["dossier_json"] else None
        if isinstance(dossier_raw, dict):
            for prec in dossier_raw.get("matched_precedents") or []:
                if isinstance(prec, dict) and isinstance(prec.get("approximate_cause_summary"), str):
                    prec["approximate_cause_summary"] = _clean_precedent_summary_text(
                        prec["approximate_cause_summary"]
                    )
            for cit in dossier_raw.get("citations") or []:
                if isinstance(cit, dict) and isinstance(cit.get("snippet"), str):
                    cit["snippet"] = _clean_precedent_summary_text(cit["snippet"])
        for ev in traces_raw:
            if isinstance(ev, dict) and ev.get("event_type") == "dossier_ready":
                ev_dos = (ev.get("payload") or {}).get("dossier")
                if isinstance(ev_dos, dict):
                    for prec in ev_dos.get("matched_precedents") or []:
                        if isinstance(prec, dict) and isinstance(prec.get("approximate_cause_summary"), str):
                            prec["approximate_cause_summary"] = _clean_precedent_summary_text(
                                prec["approximate_cause_summary"]
                            )
                    for cit in ev_dos.get("citations") or []:
                        if isinstance(cit, dict) and isinstance(cit.get("snippet"), str):
                            cit["snippet"] = _clean_precedent_summary_text(cit["snippet"])
        raw_handoff_note = row_map.get("handoff_note")
        raw_handoff_ts = row_map.get("handoff_dispatched_at")
        return {
            "investigation_id": str(row["investigation_id"]),
            "region_id": str(row["region_id"]),
            "station_id": str(row["station_id"]),
            "anomaly_id": str(row["anomaly_id"]) if row["anomaly_id"] is not None else None,
            "pollutant": str(row["pollutant"]),
            "operating_mode": str(row["operating_mode"]),
            "anchor_ts": format_utc_ts(row["anchor_ts"]),
            "window_start_ts": format_utc_ts(row["window_start_ts"]),
            "window_end_ts": format_utc_ts(row["window_end_ts"]),
            "status": str(row["status"]),
            "lead_model_used": str(row["lead_model_used"]),
            "lead_interaction_id": (
                str(row["lead_interaction_id"]) if row["lead_interaction_id"] is not None else None
            ),
            "dominant_hypothesis": (
                str(row["dominant_hypothesis"]) if row["dominant_hypothesis"] is not None else None
            ),
            "recommended_authority": (
                str(row["recommended_authority"])
                if row["recommended_authority"] is not None
                else None
            ),
            "provenance_tier": str(row["provenance_tier"]),
            "pinned_precedent_id": (
                str(row["pinned_precedent_id"]) if row["pinned_precedent_id"] is not None else None
            ),
            "hypothesis_scores": scores_raw,
            "pivots": pivots_raw,
            "trace_events": traces_raw,
            "dossier": dossier_raw,
            "error_message": str(row["error_message"]) if row["error_message"] is not None else None,
            "handoff_note": str(raw_handoff_note) if raw_handoff_note is not None else None,
            "handoff_dispatched_at": (
                format_utc_ts(raw_handoff_ts) if raw_handoff_ts is not None else None
            ),
            "created_at": format_utc_ts(row["created_at"]),
            "completed_at": (
                format_utc_ts(row["completed_at"]) if row["completed_at"] is not None else None
            ),
        }

    @staticmethod
    def _row_to_precedent_dict(row: sqlite3.Row) -> dict[str, Any]:
        citations_raw = json.loads(row["citations_json"] or "[]")
        validated_citations = [
            CitationItem.model_validate(c).model_dump(mode="json") for c in citations_raw
        ]
        return {
            "precedent_id": str(row["precedent_id"]),
            "region_id": str(row["region_id"]),
            "station_id": str(row["station_id"]),
            "zone_type": str(row["zone_type"]),
            "episode_ts": format_utc_ts(row["episode_ts"]),
            "pollutant": str(row["pollutant"]),
            "peak_value": float(row["peak_value"]),
            "pm25_pm10_ratio": (
                float(row["pm25_pm10_ratio"]) if row["pm25_pm10_ratio"] is not None else None
            ),
            "rh_pct": float(row["rh_pct"]) if row["rh_pct"] is not None else None,
            "wind_speed_ms": (
                float(row["wind_speed_ms"]) if row["wind_speed_ms"] is not None else None
            ),
            "wind_dir_deg": float(row["wind_dir_deg"]) if row["wind_dir_deg"] is not None else None,
            "blh_m": float(row["blh_m"]) if row["blh_m"] is not None else None,
            "season": str(row["season"]),
            "hour_of_day": int(row["hour_of_day"]),
            "signature_tags": [str(x) for x in json.loads(row["signature_tags_json"] or "[]")],
            "approximate_cause_title": str(row["approximate_cause_title"]),
            "approximate_cause_summary": _clean_precedent_summary_text(
                str(row["approximate_cause_summary"])
            ),
            "dominant_hypothesis": str(row["dominant_hypothesis"]),
            "citations": validated_citations,
            "provenance_tier": str(row["provenance_tier"]),
            "source_investigation_id": (
                str(row["source_investigation_id"])
                if row["source_investigation_id"] is not None
                else None
            ),
            "created_at": format_utc_ts(row["created_at"]),
            "updated_at": format_utc_ts(row["updated_at"]),
        }
