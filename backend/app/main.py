"""FastAPI REST + SSE server and SPA static asset host (Sections 8, 9, and 11 of ARCHITECTURE.md)."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sse_starlette.sse import EventSourceResponse

from app.config import Settings, get_settings
from app.db import DuckDBRepo, RegionRegistry, SQLiteRepo
from app.db.duckdb_repo import classify_pm25_severity
from app.detection import analyze_spatial_context, evaluate_measurement_sanity
from app.export import render_investigation_markdown
from app.schemas import (
    HYPOTHESIS_LABELS,
    IST_TZ,
    AnomalyItem,
    AnomalyListResponse,
    AnomalySeverity,
    AuthorityRecommendation,
    CitationItem,
    CreateInvestigationRequest,
    CreateInvestigationResponse,
    DayRibbonHourSlot,
    DossierReadyPayload,
    HandoffNoteRequest,
    HandoffNoteResponse,
    HealthResponse,
    HypothesisEvaluation,
    HypothesisId,
    InvestigationDetailResponse,
    InvestigationDossier,
    OperatingMode,
    PinInvestigationRequest,
    PinInvestigationResponse,
    PrecedentEpisodeItem,
    PrecedentListResponse,
    ProvenanceTier,
    PublicConfigResponse,
    RunErrorPayload,
    RunStartedPayload,
    SeverityLevel,
    SSEEventEnvelope,
    StationDayRibbonResponse,
    StationInspectorResponse,
    StationListResponse,
    StationSummaryItem,
    StationTimeseriesResponse,
    TelemetryPoint,
    format_utc_ts,
    format_wind_display,
    infer_karnataka_season,
    now_utc,
    now_utc_iso,
    parse_utc_ts,
)

logger = logging.getLogger(__name__)

InvestigationRunner = Callable[..., Awaitable[Any]]


def _redact_secrets(message: str, cfg: Settings) -> str:
    """Ensure API keys never leak into error messages or SSE `run_error` frames (`NFR-SEC-01`)."""
    sanitized = message
    for secret in (
        cfg.GEMINI_API_KEY,
        cfg.GOOGLE_CSE_API_KEY,
        cfg.YOUTUBE_API_KEY,
        cfg.OPENAQ_API_KEY,
        cfg.DATA_GOV_IN_API_KEY,
        cfg.GOOGLE_MAPS_API_KEY,
        cfg.VITE_GOOGLE_MAPS_API_KEY,
    ):
        if secret and len(secret.strip()) >= 6:
            sanitized = sanitized.replace(secret.strip(), "[REDACTED]")
    sanitized = re.sub(r"key=[A-Za-z0-9_\-]{12,}", "key=[REDACTED]", sanitized)
    return sanitized


class InvestigationStreamBroker:
    """Manages live `asyncio.Queue` SSE subscribers and sequence-deduped SQLite persistence."""

    def __init__(self, sqlite_repo: SQLiteRepo) -> None:
        self._sqlite_repo = sqlite_repo
        self._subscribers: dict[str, set[asyncio.Queue[SSEEventEnvelope | None]]] = defaultdict(set)
        self._seq_counters: dict[str, int] = {}
        self._persisted_seqs: dict[str, set[int]] = defaultdict(set)
        self._lock = asyncio.Lock()

    def subscribe(self, investigation_id: str) -> asyncio.Queue[SSEEventEnvelope | None]:
        q: asyncio.Queue[SSEEventEnvelope | None] = asyncio.Queue()
        self._subscribers[investigation_id].add(q)
        return q

    def unsubscribe(
        self,
        investigation_id: str,
        q: asyncio.Queue[SSEEventEnvelope | None],
    ) -> None:
        subs = self._subscribers.get(investigation_id)
        if subs is not None:
            subs.discard(q)
            if not subs:
                self._subscribers.pop(investigation_id, None)

    async def next_seq(self, investigation_id: str) -> int:
        async with self._lock:
            if investigation_id not in self._seq_counters:
                existing = self._sqlite_repo.get_investigation(investigation_id)
                traces = (existing or {}).get("trace_events") or []
                max_seq = max((int(ev.get("seq", 0)) for ev in traces), default=0)
                self._seq_counters[investigation_id] = max_seq
                self._persisted_seqs[investigation_id] = {
                    int(ev["seq"]) for ev in traces if "seq" in ev
                }
            self._seq_counters[investigation_id] += 1
            return self._seq_counters[investigation_id]

    async def emit(self, event: SSEEventEnvelope | dict[str, Any]) -> SSEEventEnvelope:
        """Persist `event` to SQLite (if not already persisted by `seq`) and fan out to live queues."""
        if isinstance(event, SSEEventEnvelope):
            env = event
        else:
            raw = dict(event)
            inv_id = str(raw["investigation_id"])
            if not raw.get("seq"):
                raw["seq"] = await self.next_seq(inv_id)
            if not raw.get("ts"):
                raw["ts"] = now_utc_iso()
            env = SSEEventEnvelope.model_validate(raw)

        inv_id = env.investigation_id
        async with self._lock:
            if inv_id not in self._persisted_seqs:
                existing = self._sqlite_repo.get_investigation(inv_id)
                traces = (existing or {}).get("trace_events") or []
                self._persisted_seqs[inv_id] = {
                    int(ev["seq"]) for ev in traces if "seq" in ev
                }
                self._seq_counters[inv_id] = max(
                    self._persisted_seqs[inv_id], default=0
                )

            if env.seq not in self._persisted_seqs[inv_id]:
                # Double-check SQLite in case agent-engine persisted directly before calling emit_event
                latest_inv = self._sqlite_repo.get_investigation(inv_id)
                db_seqs = {
                    int(ev["seq"])
                    for ev in ((latest_inv or {}).get("trace_events") or [])
                    if "seq" in ev
                }
                if env.seq not in db_seqs:
                    self._sqlite_repo.append_trace_event(inv_id, env)
                self._persisted_seqs[inv_id].add(env.seq)
                self._seq_counters[inv_id] = max(self._seq_counters[inv_id], env.seq)

        for q in list(self._subscribers.get(inv_id, ())):
            q.put_nowait(env)

        if env.event_type in {"dossier_ready", "run_error"}:
            for q in list(self._subscribers.get(inv_id, ())):
                q.put_nowait(None)

        return env


async def _fallback_deterministic_runner(
    *,
    investigation_id: str,
    req: CreateInvestigationRequest,
    registry: RegionRegistry,
    duckdb_repo: DuckDBRepo,
    sqlite_repo: SQLiteRepo,
    emit_event: Callable[[SSEEventEnvelope], Awaitable[None] | None],
    settings: Settings,
) -> InvestigationDossier:
    """Rule-grounded physics fallback used only if `app.agents.investigator` is unavailable."""
    station = registry.require_station(req.station_id, region_id=req.region_id)
    assert req.anchor_ts is not None
    assert req.window_start_ts is not None
    assert req.window_end_ts is not None
    cutoff = req.anchor_ts if req.operating_mode == "strict_replay" else None

    seq = 0

    async def _send(event_type: str, payload: dict[str, Any]) -> None:
        nonlocal seq
        seq += 1
        env = SSEEventEnvelope(
            seq=seq,
            event_type=event_type,  # type: ignore[arg-type]
            investigation_id=investigation_id,
            ts=now_utc_iso(),
            payload=payload,
        )
        res = emit_event(env)
        if inspect.isawaitable(res):
            await res

    await _send(
        "run_started",
        RunStartedPayload(
            station_id=station.station_id,
            station_name=station.name,
            city=station.city,
            pollutant=req.pollutant,
            operating_mode=req.operating_mode,
            anchor_ts=req.anchor_ts,
            window_start_ts=req.window_start_ts,
            window_end_ts=req.window_end_ts,
            lead_model=settings.GEMINI_LEAD_MODEL,
        ).model_dump(mode="json"),
    )

    window_pts = duckdb_repo.get_window_around_anchor(
        station.station_id,
        req.anchor_ts,
        hours_before=12,
        hours_after=0 if req.operating_mode == "strict_replay" else 4,
        max_ts=cutoff,
    )
    sanity = evaluate_measurement_sanity(
        window_pts,
        station_id=station.station_id,
        anchor_ts=req.anchor_ts,
    )
    all_stations = registry.get_stations(req.region_id)
    snaps = duckdb_repo.get_telemetry_at_anchor(
        req.anchor_ts,
        station_ids=[s.station_id for s in all_stations],
        max_ts=cutoff,
    )
    spatial = analyze_spatial_context(
        station,
        all_stations,
        snaps,
        target_has_hard_sensor_fault=sanity.is_hard_sensor_fault,
    )

    if sanity.is_hard_sensor_fault:
        dom: HypothesisId = "sensor_fault"
        auth_id = "instrumentation_maintenance"
    elif sanity.uncorroborated_rh_artifact:
        dom = "humidity_inversion_artifact"
        auth_id = "public_health_advisory"
    elif spatial.regional_plume_corroborated:
        dom = "regional_or_festival_plume"
        auth_id = "public_health_advisory"
    elif sanity.is_routine_diurnal_envelope:
        dom = "routine_diurnal_traffic"
        auth_id = "public_health_advisory"
    else:
        dom = "localized_upwind_source"
        auth_id = (
            "kspcb_industrial_inspectorate"
            if station.zone_type == "industrial"
            else "municipal_ward_enforcement"
        )

    auth_def = registry.get_authority(auth_id, region_id=req.region_id)
    cite = CitationItem(
        citation_id="C1",
        source_type="telemetry",
        title=f"{station.name} Telemetry & Meteorology ({req.anchor_ts})",
        url=f"#telemetry-{station.station_id}-{req.anchor_ts}",
        published_at=req.anchor_ts,
        language="en",
        snippet=sanity.summary or "Telemetry snapshot inspected.",
    )
    hyps = [
        HypothesisEvaluation(
            hypothesis_id=hid,
            label=HYPOTHESIS_LABELS[hid],
            probability=0.72 if hid == dom else 0.07,
            independent_support=0.80 if hid == dom else 0.12,
            status="leading" if hid == dom else "downgraded",
            supporting_evidence=[sanity.summary, spatial.summary] if hid == dom else [],
            contradicting_evidence=[],
            citation_ids=["C1"] if hid == dom else [],
        )
        for hid in (
            dom,
            *(h for h in HYPOTHESIS_LABELS if h != dom),
        )
    ]
    unresolved = list(spatial.unresolved_questions) or [
        "Field verification of local emission sources and analyzer calibration logs is recommended."
    ]
    dossier = InvestigationDossier(
        headline_conclusion=f"Approximate Assessment: {HYPOTHESIS_LABELS[dom]} at {station.name}",
        executive_summary_markdown=(
            f"Telemetry and spatial checks at **{station.name}** (`{req.anchor_ts}`) point primarily to "
            f"**{HYPOTHESIS_LABELS[dom]}** [C1]. {spatial.summary}"
        ),
        certainty_level="moderate",
        dominant_hypothesis=dom,
        hypotheses=hyps,
        direction_pivots=[],
        spatial_summary=spatial.model_dump(mode="json"),
        measurement_summary=sanity.model_dump(mode="json"),
        matched_precedents=[],
        citations=[cite],
        unresolved_questions=unresolved,
        tool_warnings=["Deterministic fallback executed (agent engine module not loaded)."],
        authority_recommendation=AuthorityRecommendation(
            authority_id=auth_id,  # type: ignore[arg-type]
            authority_title=auth_def.title if auth_def else station.authority,
            confidence=0.78,
            rationale=f"Aligned with dominant hypothesis `{dom}` and station zone `{station.zone_type}`.",
            recommended_actions=["Review station telemetry and local field reports."],
        ),
    )

    prec_id = f"prec_{investigation_id}"
    sqlite_repo.upsert_precedent(
        {
            "precedent_id": prec_id,
            "region_id": req.region_id,
            "station_id": station.station_id,
            "zone_type": station.zone_type,
            "episode_ts": req.anchor_ts,
            "pollutant": req.pollutant,
            "peak_value": float(sanity.peak_value or sanity.pm25_at_anchor or 0.0),
            "pm25_pm10_ratio": sanity.pm25_pm10_ratio,
            "rh_pct": sanity.rh_pct,
            "wind_speed_ms": spatial.wind_speed_ms,
            "wind_dir_deg": spatial.wind_dir_deg,
            "blh_m": sanity.blh_m,
            "season": infer_karnataka_season(req.anchor_ts),
            "hour_of_day": parse_utc_ts(req.anchor_ts).hour,
            "signature_tags": sanity.flags,
            "approximate_cause_title": dossier.headline_conclusion,
            "approximate_cause_summary": dossier.executive_summary_markdown,
            "dominant_hypothesis": dom,
            "citations": [cite.model_dump(mode="json")],
            "provenance_tier": "agent_inferred",
            "source_investigation_id": investigation_id,
            "created_at": now_utc_iso(),
            "updated_at": now_utc_iso(),
        }
    )
    sqlite_repo.complete_investigation(
        investigation_id,
        dossier,
        pinned_precedent_id=prec_id,
    )
    await _send(
        "dossier_ready",
        DossierReadyPayload(
            investigation_id=investigation_id,
            provenance_tier="agent_inferred",
            pinned_precedent_id=prec_id,
            lead_interaction_id=None,
            dossier=dossier,
        ).model_dump(mode="json"),
    )
    return dossier


def _resolve_runner(custom_runner: InvestigationRunner | None) -> InvestigationRunner:
    if custom_runner is not None:
        return custom_runner
    try:
        from app.agents.investigator import run_autonomous_investigation  # type: ignore[import-not-found]

        return run_autonomous_investigation
    except ImportError:
        logger.warning(
            "app.agents.investigator not importable yet; falling back to deterministic physics runner."
        )
        return _fallback_deterministic_runner


async def _invoke_runner_compat(
    runner: InvestigationRunner,
    *,
    investigation_id: str,
    req: CreateInvestigationRequest,
    registry: RegionRegistry,
    duckdb_repo: DuckDBRepo,
    sqlite_repo: SQLiteRepo,
    emit_event: Callable[[SSEEventEnvelope], Awaitable[None] | None],
    settings: Settings,
) -> Any:
    """Invoke `run_autonomous_investigation` adapting cleanly to its exact keyword parameter signature."""
    candidate_kwargs: dict[str, Any] = {
        "investigation_id": investigation_id,
        "req": req,
        "request": req,
        "region_id": req.region_id,
        "station_id": req.station_id,
        "anomaly_id": req.anomaly_id,
        "pollutant": req.pollutant,
        "operating_mode": req.operating_mode,
        "anchor_ts": req.anchor_ts,
        "window_start_ts": req.window_start_ts,
        "window_end_ts": req.window_end_ts,
        "registry": registry,
        "region_registry": registry,
        "duckdb_repo": duckdb_repo,
        "sqlite_repo": sqlite_repo,
        "emit_event": emit_event,
        "event_callback": emit_event,
        "on_event": emit_event,
        "settings": settings,
    }
    sig = inspect.signature(runner)
    accepts_var_kw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    if accepts_var_kw:
        filtered = {
            k: v
            for k, v in candidate_kwargs.items()
            if k in sig.parameters
            or k
            in {
                "investigation_id",
                "req",
                "registry",
                "duckdb_repo",
                "sqlite_repo",
                "emit_event",
                "settings",
            }
        }
    else:
        filtered = {k: v for k, v in candidate_kwargs.items() if k in sig.parameters}
    return await runner(**filtered)


def create_app(
    *,
    settings: Settings | None = None,
    registry: RegionRegistry | None = None,
    duckdb_repo: DuckDBRepo | None = None,
    sqlite_repo: SQLiteRepo | None = None,
    investigation_runner: InvestigationRunner | None = None,
    auto_seed: bool = True,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    cfg = settings or get_settings()
    reg = registry or RegionRegistry(regions_dir=cfg.regions_dir_path)
    duck = duckdb_repo or DuckDBRepo(
        telemetry_parquet_path=cfg.telemetry_parquet_path,
        anomalies_parquet_path=cfg.anomalies_parquet_path,
    )
    sql = sqlite_repo or SQLiteRepo(db_path=cfg.sqlite_db_path)
    broker = InvestigationStreamBroker(sql)
    bg_tasks: set[asyncio.Task[Any]] = set()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if auto_seed and not cfg.telemetry_parquet_path.exists():
            seed_script = cfg.repo_root / "scripts" / "seed_karnataka_data.py"
            if seed_script.exists():
                logger.info(
                    "Telemetry parquet not found at %s; running seed_karnataka_data.py...",
                    cfg.telemetry_parquet_path,
                )
                try:
                    await asyncio.to_thread(
                        subprocess.run,
                        [
                            sys.executable,
                            str(seed_script),
                            "--offline",
                        ],
                        cwd=str(cfg.repo_root / "backend"),
                        check=True,
                        timeout=120,
                    )
                    duck.refresh_views()
                    sql.init_schema()
                except (OSError, subprocess.SubprocessError) as exc:
                    logger.warning("Auto-seed script execution failed: %s", exc)
        yield
        for t in list(bg_tasks):
            if not t.done():
                t.cancel()

    app = FastAPI(
        title="Karnataka Air-Quality Anomaly Investigator API",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.state.settings = cfg
    app.state.registry = reg
    app.state.duckdb_repo = duck
    app.state.sqlite_repo = sql
    app.state.broker = broker
    app.state.bg_tasks = bg_tasks

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition"],
    )

    # ------------------------------------------------------------------
    # 0. GET /api/public-config (Runtime Browser-Safe Public Config Only)
    # ------------------------------------------------------------------

    @app.get("/api/public-config", response_model=PublicConfigResponse)
    async def get_public_config() -> PublicConfigResponse:
        return PublicConfigResponse(
            region_id=cfg.DEFAULT_REGION_ID,
            google_maps_api_key=cfg.effective_google_maps_api_key,
        )

    @app.get("/api/regions")
    async def list_regions() -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for rid in reg.list_regions():
            rcfg = reg.get_region(rid)
            items.append(
                {
                    "region_id": rcfg.region_id,
                    "display_name": rcfg.display_name,
                    "default_center": rcfg.default_center.model_dump(mode="json"),
                    "languages": rcfg.languages,
                    "language_names": rcfg.language_names,
                    "station_count": len(rcfg.stations),
                }
            )
        return {"regions": items}

    # ------------------------------------------------------------------
    # 1. GET /api/health
    # ------------------------------------------------------------------

    @app.get("/api/health", response_model=HealthResponse)
    async def get_health() -> HealthResponse:
        region_id = cfg.DEFAULT_REGION_ID
        try:
            stations = reg.get_stations(region_id=region_id)
            station_count = len(stations)
            core_count = sum(1 for s in stations if s.tier == "core")
            health_status: str = "ok"
        except FileNotFoundError:
            station_count = 0
            core_count = 0
            health_status = "degraded"

        counts = duck.get_counts()
        curated_count = sql.count_curated_precedents(region_id=region_id)
        return HealthResponse(
            status="ok" if health_status == "ok" else "degraded",
            region_id=region_id,
            station_count=station_count,
            core_station_count=core_count,
            telemetry_row_count=counts["telemetry_row_count"],
            anomaly_count=counts["anomaly_count"],
            curated_precedent_count=curated_count,
            gemini_configured=cfg.gemini_configured,
            maps_configured=cfg.maps_configured,
        )

    # ------------------------------------------------------------------
    # 2. GET /api/stations
    # ------------------------------------------------------------------

    @app.get("/api/stations", response_model=StationListResponse)
    async def list_stations(
        region_id: Annotated[str, Query()] = "karnataka",
        mode: Annotated[OperatingMode, Query()] = "live",
        as_of_ts: Annotated[str | None, Query()] = None,
    ) -> StationListResponse:
        try:
            region = reg.get_region(region_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        cutoff: str | None = format_utc_ts(as_of_ts) if as_of_ts is not None else None
        _ = mode

        station_ids = [s.station_id for s in region.stations]
        snapshots = duck.get_latest_station_snapshots(station_ids=station_ids, max_ts=cutoff)

        items: list[StationSummaryItem] = []
        observed_latest: list[str] = []
        for s in region.stations:
            snap = snapshots.get(s.station_id, {})
            if snap.get("latest_ts"):
                observed_latest.append(str(snap["latest_ts"]))
            items.append(
                StationSummaryItem(
                    station_id=s.station_id,
                    name=s.name,
                    city=s.city,
                    district=s.district,
                    lat=s.lat,
                    lon=s.lon,
                    zone_type=s.zone_type,
                    tier=s.tier,
                    authority=s.authority,
                    monitored_pollutants=s.monitored_pollutants,
                    latest_ts=snap.get("latest_ts"),
                    latest_pm25=snap.get("latest_pm25"),
                    latest_pm10=snap.get("latest_pm10"),
                    latest_wind_speed_ms=snap.get("latest_wind_speed_ms"),
                    latest_wind_dir_deg=snap.get("latest_wind_dir_deg"),
                    latest_rh_pct=snap.get("latest_rh_pct"),
                    sensor_status=snap.get("sensor_status", "missing"),
                    severity=snap.get("severity", "normal"),
                    active_anomaly_id=snap.get("active_anomaly_id"),
                )
            )

        effective_as_of = (
            cutoff
            if cutoff is not None
            else (max(observed_latest) if observed_latest else None)
        )
        return StationListResponse(
            region_id=region.region_id,
            display_name=region.display_name,
            default_center=region.default_center,
            languages=region.languages,
            as_of_ts=effective_as_of,
            stations=items,
        )

    # ------------------------------------------------------------------
    # 3. GET /api/stations/{station_id}/timeseries
    # ------------------------------------------------------------------

    @app.get(
        "/api/stations/{station_id}/timeseries",
        response_model=StationTimeseriesResponse,
    )
    async def get_station_timeseries(
        station_id: str,
        start_ts: Annotated[str | None, Query()] = None,
        end_ts: Annotated[str | None, Query()] = None,
        mode: Annotated[OperatingMode, Query()] = "live",
        as_of_ts: Annotated[str | None, Query()] = None,
        region_id: Annotated[str, Query()] = "karnataka",
    ) -> StationTimeseriesResponse:
        try:
            station = reg.get_station(station_id, region_id=region_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if station is None:
            raise HTTPException(
                status_code=404, detail=f"Unknown station_id '{station_id}'"
            )

        cutoff_dt = None
        if mode == "strict_replay":
            if as_of_ts is not None:
                cutoff_dt = parse_utc_ts(as_of_ts)
            elif end_ts is not None:
                cutoff_dt = parse_utc_ts(end_ts)

        if end_ts is not None:
            eff_end_dt = parse_utc_ts(end_ts)
        elif as_of_ts is not None:
            eff_end_dt = parse_utc_ts(as_of_ts)
        else:
            eff_end_dt = (
                duck.get_latest_timestamp(station_id=station_id, max_ts=cutoff_dt)
                or now_utc()
            )

        if cutoff_dt is not None and eff_end_dt > cutoff_dt:
            eff_end_dt = cutoff_dt

        eff_start_dt = (
            parse_utc_ts(start_ts)
            if start_ts is not None
            else (eff_end_dt - timedelta(days=7))
        )

        raw_points = duck.get_station_timeseries(
            station_id=station_id,
            start_ts=eff_start_dt,
            end_ts=eff_end_dt,
            max_ts=cutoff_dt,
        )
        span_summary = duck.get_station_history_summary(
            station_id=station_id,
            anchor_ts=eff_end_dt,
            max_ts=cutoff_dt,
        )
        raw_anoms = duck.list_anomalies(
            station_id=station_id,
            start_ts=eff_start_dt,
            end_ts=eff_end_dt,
            max_ts=cutoff_dt,
            limit=50,
        )
        flagged = [
            AnomalyItem.model_validate(
                {**a, "station_name": station.name, "city": station.city}
            )
            for a in raw_anoms
        ]
        points = [TelemetryPoint.model_validate(p) for p in raw_points]

        return StationTimeseriesResponse(
            station_id=station_id,
            tier=station.tier,
            start_ts=format_utc_ts(eff_start_dt),
            end_ts=format_utc_ts(eff_end_dt),
            history_span_summary=span_summary,
            points=points,
            flagged_anomalies=flagged,
        )

    # ------------------------------------------------------------------
    # 3b. GET /api/stations/{station_id}/inspector
    # ------------------------------------------------------------------

    @app.get(
        "/api/stations/{station_id}/inspector",
        response_model=StationInspectorResponse,
    )
    async def get_station_inspector(
        station_id: str,
        mode: Annotated[OperatingMode, Query()] = "live",
        as_of_ts: Annotated[str | None, Query()] = None,
        region_id: Annotated[str, Query()] = "karnataka",
    ) -> StationInspectorResponse:
        resolved = reg.resolve_station_region(station_id, preferred_region_id=region_id)
        if resolved is None:
            raise HTTPException(
                status_code=404, detail=f"Unknown station_id '{station_id}'"
            )
        region, station = resolved
        region_id = region.region_id
        station_map = {s.station_id: s for s in region.stations}

        effective_dt = (
            parse_utc_ts(as_of_ts)
            if as_of_ts is not None
            else (duck.get_latest_timestamp() or now_utc())
        )
        effective_iso = format_utc_ts(effective_dt)

        snap = duck.get_station_inspector_snapshot(
            station_id=station_id,
            max_ts=effective_dt,
        )
        if snap is None:
            is_no_recent_data = True
            wind_card, wind_disp = None, "No Data"
            sensor_status = "missing"
            severity: SeverityLevel = "normal"
            latest_ts_val: str | None = None
        else:
            latest_ts_val = str(snap["latest_ts"])
            latest_dt = parse_utc_ts(latest_ts_val)
            sensor_status = str(snap.get("sensor_status") or "missing")
            has_reading = snap.get("pm25") is not None or snap.get("pm10") is not None
            is_stale = (effective_dt - latest_dt) > timedelta(hours=6)
            is_no_recent_data = bool(
                sensor_status == "missing" or not has_reading or is_stale
            )
            wind_card, wind_disp = format_wind_display(
                snap.get("wind_speed_ms"),
                snap.get("wind_dir_deg"),
            )
            severity = snap.get("severity", "normal")

        prec_cutoff = effective_dt if mode == "strict_replay" else None
        raw_precs = sql.search_similar_precedents(
            region_id=region_id,
            station_id=station_id,
            zone_type=station.zone_type,
            pm25_pm10_ratio=snap.get("pm25_pm10_ratio") if snap else None,
            season=infer_karnataka_season(effective_dt),
            hour_of_day=effective_dt.hour,
            rh_pct=snap.get("rh_pct") if snap else None,
            wind_dir_deg=snap.get("wind_dir_deg") if snap else None,
            max_ts=prec_cutoff,
            top_k=3,
        )
        precedent_items = [
            PrecedentEpisodeItem.model_validate(
                {
                    **p,
                    "station_name": (
                        station_map[p["station_id"]].name
                        if p["station_id"] in station_map
                        else p.get("station_name", "")
                    ),
                    "city": (
                        station_map[p["station_id"]].city
                        if p["station_id"] in station_map
                        else p.get("city", "")
                    ),
                }
            )
            for p in raw_precs
        ]

        return StationInspectorResponse(
            station_id=station.station_id,
            name=station.name,
            city=station.city,
            district=station.district,
            lat=station.lat,
            lon=station.lon,
            zone_type=station.zone_type,
            tier=station.tier,
            authority=station.authority,
            operating_mode=mode,
            effective_ts=effective_iso,
            latest_ts=latest_ts_val,
            pm25=snap.get("pm25") if snap else None,
            pm10=snap.get("pm10") if snap else None,
            no2=snap.get("no2") if snap else None,
            so2=snap.get("so2") if snap else None,
            co=snap.get("co") if snap else None,
            o3=snap.get("o3") if snap else None,
            temp_c=snap.get("temp_c") if snap else None,
            wind_speed_ms=snap.get("wind_speed_ms") if snap else None,
            wind_dir_deg=snap.get("wind_dir_deg") if snap else None,
            wind_cardinal=wind_card,
            wind_display=wind_disp,
            rh_pct=snap.get("rh_pct") if snap else None,
            blh_m=snap.get("blh_m") if snap else None,
            baseline_pm25=snap.get("baseline_pm25") if snap else None,
            pm25_pm10_ratio=snap.get("pm25_pm10_ratio") if snap else None,
            sensor_status=sensor_status,
            severity=severity,
            active_anomaly_id=snap.get("active_anomaly_id") if snap else None,
            is_no_recent_data=is_no_recent_data,
            precedents=precedent_items,
        )

    # ------------------------------------------------------------------
    # 3c. GET /api/stations/{station_id}/day-ribbon
    # ------------------------------------------------------------------

    @app.get(
        "/api/stations/{station_id}/day-ribbon",
        response_model=StationDayRibbonResponse,
    )
    async def get_station_day_ribbon(
        station_id: str,
        date: Annotated[str | None, Query()] = None,
        mode: Annotated[OperatingMode, Query()] = "past_date",
        as_of_ts: Annotated[str | None, Query()] = None,
        region_id: Annotated[str, Query()] = "karnataka",
    ) -> StationDayRibbonResponse:
        resolved = reg.resolve_station_region(station_id, preferred_region_id=region_id)
        if resolved is None:
            raise HTTPException(
                status_code=404, detail=f"Unknown station_id '{station_id}'"
            )
        region, _station = resolved
        region_id = region.region_id
        station_map = {s.station_id: s for s in region.stations}

        cutoff_dt = (
            parse_utc_ts(as_of_ts)
            if (mode == "strict_replay" and as_of_ts is not None)
            else None
        )

        if date is not None and date.strip():
            try:
                target_date = datetime.strptime(date.strip(), "%Y-%m-%d").date()
            except ValueError as exc:
                raise HTTPException(
                    status_code=422,
                    detail="Invalid `date` query parameter; expected YYYY-MM-DD.",
                ) from exc
        elif as_of_ts is not None:
            target_date = parse_utc_ts(as_of_ts).astimezone(IST_TZ).date()
        else:
            ref_dt = (
                duck.get_latest_timestamp(station_id=station_id, max_ts=cutoff_dt)
                or duck.get_latest_timestamp(max_ts=cutoff_dt)
                or now_utc()
            )
            target_date = ref_dt.astimezone(IST_TZ).date()

        date_str = target_date.strftime("%Y-%m-%d")
        min_dt, max_dt = duck.get_station_date_bounds(
            station_id=station_id,
            max_ts=cutoff_dt,
        )
        min_date_str = (
            min_dt.astimezone(IST_TZ).strftime("%Y-%m-%d")
            if min_dt is not None
            else None
        )
        max_date_str = (
            max_dt.astimezone(IST_TZ).strftime("%Y-%m-%d")
            if max_dt is not None
            else None
        )

        day_start_ist = datetime(
            target_date.year,
            target_date.month,
            target_date.day,
            0,
            0,
            tzinfo=IST_TZ,
        )
        day_start_utc = day_start_ist.astimezone(UTC)
        day_end_utc = day_start_utc + timedelta(hours=24)

        day_points = duck.get_station_timeseries(
            station_id=station_id,
            start_ts=day_start_utc,
            end_ts=day_end_utc,
            max_ts=cutoff_dt,
        )
        day_anoms = duck.list_anomalies(
            station_id=station_id,
            start_ts=day_start_utc,
            end_ts=day_end_utc,
            max_ts=cutoff_dt,
            limit=50,
        )

        points_by_hour: dict[int, dict[str, Any]] = {}
        for pt in day_points:
            pt_dt = parse_utc_ts(pt["ts"])
            offset_sec = (pt_dt - day_start_utc).total_seconds()
            if 0.0 <= offset_sec < 86400.0:
                h_idx = int(offset_sec // 3600)
                points_by_hour[h_idx] = pt

        sev_rank = {"extreme": 3, "high": 2, "moderate": 1}
        hour_slots: list[DayRibbonHourSlot] = []
        for hour_ist in range(24):
            label_ist = f"{hour_ist:02d}:00"
            slot_start_utc = day_start_utc + timedelta(hours=hour_ist)
            pt = points_by_hour.get(hour_ist)
            slot_anchor_dt = (
                parse_utc_ts(pt["ts"])
                if pt is not None
                else (slot_start_utc + timedelta(minutes=30))
            )
            is_locked_future = bool(
                mode == "strict_replay"
                and cutoff_dt is not None
                and slot_anchor_dt > cutoff_dt
            )
            if is_locked_future:
                pm25_val: float | None = None
                base_val: float | None = None
                slot_sev: SeverityLevel = "normal"
                has_spike = False
            else:
                pm25_val = pt.get("pm25") if pt is not None else None
                base_val = pt.get("baseline_pm25_median") if pt is not None else None
                iqr_val = pt.get("baseline_pm25_iqr") if pt is not None else None
                overlapping_sevs = [
                    str(a["severity"])
                    for a in day_anoms
                    if parse_utc_ts(a["onset_ts"])
                    <= slot_anchor_dt
                    <= parse_utc_ts(a["end_ts"])
                ]
                top_anom_sev = (
                    max(overlapping_sevs, key=lambda s: sev_rank.get(s, 0))
                    if overlapping_sevs
                    else None
                )
                slot_sev = classify_pm25_severity(
                    pm25_val,
                    base_val,
                    iqr_val,
                    top_anom_sev if pm25_val is not None else None,
                )
                has_spike = slot_sev in ("moderate", "high", "extreme")

            hour_slots.append(
                DayRibbonHourSlot(
                    hour_ist=hour_ist,
                    label_ist=label_ist,
                    anchor_ts=format_utc_ts(slot_anchor_dt),
                    pm25=pm25_val,
                    baseline_pm25=base_val,
                    severity=slot_sev,
                    has_spike=has_spike,
                    is_locked_future=is_locked_future,
                )
            )

        raw_notable = duck.list_anomalies(
            station_ids=list(station_map.keys()),
            max_ts=cutoff_dt,
            limit=100,
        )
        raw_notable.sort(
            key=lambda a: (
                0 if a.get("demo_scenario_label") else 1,
                0 if a["station_id"] == station_id else 1,
                -float(a.get("z_score") or 0.0),
            )
        )
        notable_items = [
            AnomalyItem.model_validate(
                {
                    **a,
                    "station_name": (
                        station_map[a["station_id"]].name
                        if a["station_id"] in station_map
                        else a.get("station_name", "")
                    ),
                    "city": (
                        station_map[a["station_id"]].city
                        if a["station_id"] in station_map
                        else a.get("city", "")
                    ),
                }
            )
            for a in raw_notable[:20]
        ]

        return StationDayRibbonResponse(
            station_id=station_id,
            date=date_str,
            min_date=min_date_str,
            max_date=max_date_str,
            hours=hour_slots,
            notable_anomalies=notable_items,
        )

    # ------------------------------------------------------------------
    # 4. GET /api/anomalies
    # ------------------------------------------------------------------

    @app.get("/api/anomalies", response_model=AnomalyListResponse)
    async def get_anomalies(
        region_id: Annotated[str, Query()] = "karnataka",
        station_id: Annotated[str | None, Query()] = None,
        start_ts: Annotated[str | None, Query()] = None,
        end_ts: Annotated[str | None, Query()] = None,
        severity: Annotated[AnomalySeverity | None, Query()] = None,
        mode: Annotated[OperatingMode, Query()] = "live",
        as_of_ts: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> AnomalyListResponse:
        try:
            region = reg.get_region(region_id)
            station_map = {s.station_id: s for s in region.stations}
        except FileNotFoundError:
            station_map = {}

        cutoff = None
        if mode == "strict_replay" and (as_of_ts is not None or end_ts is not None):
            cutoff = as_of_ts or end_ts
        elif mode == "past_date" and as_of_ts is not None and end_ts is None:
            end_ts = as_of_ts

        region_station_ids = list(station_map.keys()) if station_map and not station_id else None
        rows = duck.list_anomalies(
            station_id=station_id,
            station_ids=region_station_ids,
            start_ts=start_ts,
            end_ts=end_ts,
            severity=severity,
            max_ts=cutoff,
            limit=limit,
        )
        items: list[AnomalyItem] = []
        for row in rows:
            s_meta = station_map.get(row["station_id"])
            items.append(
                AnomalyItem.model_validate(
                    {
                        **row,
                        "station_name": s_meta.name if s_meta else row.get("station_name", ""),
                        "city": s_meta.city if s_meta else row.get("city", ""),
                    }
                )
            )
        return AnomalyListResponse(anomalies=items)

    # ------------------------------------------------------------------
    # 5. GET /api/precedents
    # ------------------------------------------------------------------

    @app.get("/api/precedents", response_model=PrecedentListResponse)
    async def get_precedents(
        region_id: Annotated[str, Query()] = "karnataka",
        station_id: Annotated[str | None, Query()] = None,
        provenance_tier: Annotated[ProvenanceTier | None, Query()] = None,
        dominant_hypothesis: Annotated[HypothesisId | None, Query()] = None,
        mode: Annotated[OperatingMode, Query()] = "live",
        as_of_ts: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> PrecedentListResponse:
        try:
            region = reg.get_region(region_id)
            station_map = {s.station_id: s for s in region.stations}
        except FileNotFoundError:
            station_map = {}

        cutoff = as_of_ts if (mode == "strict_replay" and as_of_ts is not None) else None
        rows = sql.list_precedents(
            region_id=region_id,
            station_id=station_id,
            provenance_tier=provenance_tier,
            dominant_hypothesis=dominant_hypothesis,
            max_ts=cutoff,
            limit=limit,
        )
        items: list[PrecedentEpisodeItem] = []
        for row in rows:
            s_meta = station_map.get(row["station_id"])
            items.append(
                PrecedentEpisodeItem.model_validate(
                    {
                        **row,
                        "station_name": s_meta.name if s_meta else row.get("station_name", ""),
                        "city": s_meta.city if s_meta else row.get("city", ""),
                    }
                )
            )
        return PrecedentListResponse(precedents=items)

    # ------------------------------------------------------------------
    # 6. POST /api/investigations
    # ------------------------------------------------------------------

    @app.post(
        "/api/investigations",
        response_model=CreateInvestigationResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def create_investigation(
        body: CreateInvestigationRequest,
    ) -> CreateInvestigationResponse:
        resolved = reg.resolve_station_region(
            body.station_id, preferred_region_id=body.region_id
        )
        if resolved is None:
            raise HTTPException(
                status_code=404, detail=f"Unknown station_id '{body.station_id}'"
            )
        region, _station = resolved
        if body.region_id != region.region_id:
            body = body.model_copy(update={"region_id": region.region_id})

        # Resolve anchor_ts
        if body.anchor_ts is not None:
            anchor_dt = parse_utc_ts(body.anchor_ts)
        elif body.anomaly_id is not None:
            anom = duck.get_anomaly(body.anomaly_id)
            if anom is None:
                raise HTTPException(
                    status_code=404, detail=f"Unknown anomaly_id '{body.anomaly_id}'"
                )
            anchor_dt = parse_utc_ts(anom["peak_ts"])
        else:
            anchor_dt = duck.get_latest_timestamp(station_id=body.station_id) or now_utc()

        # Resolve temporal fence [window_start_ts, window_end_ts] per Section 7.1 & 8.2
        if body.operating_mode == "strict_replay":
            # HARD SERVER-SIDE OVERRIDE: window_end_ts == anchor_ts (AC-05)
            win_end_dt = anchor_dt
            win_start_dt = (
                parse_utc_ts(body.window_start_ts)
                if body.window_start_ts is not None
                else (anchor_dt - timedelta(hours=72))
            )
            if win_start_dt > win_end_dt:
                win_start_dt = win_end_dt - timedelta(hours=72)
        elif body.operating_mode == "past_date":
            win_start_dt = (
                parse_utc_ts(body.window_start_ts)
                if body.window_start_ts is not None
                else (anchor_dt - timedelta(hours=48))
            )
            win_end_dt = (
                parse_utc_ts(body.window_end_ts)
                if body.window_end_ts is not None
                else (anchor_dt + timedelta(days=7))
            )
            if win_end_dt < win_start_dt:
                raise HTTPException(
                    status_code=422,
                    detail="window_end_ts must be greater than or equal to window_start_ts",
                )
        else:
            win_start_dt = anchor_dt - timedelta(hours=72)
            win_end_dt = max(now_utc(), anchor_dt)

        anchor_iso = format_utc_ts(anchor_dt)
        win_start_iso = format_utc_ts(win_start_dt)
        win_end_iso = format_utc_ts(win_end_dt)

        # Return cached completed investigation immediately when matching parameters already succeeded
        cached_inv = sql.find_cached_investigation(
            region_id=body.region_id,
            station_id=body.station_id,
            pollutant=body.pollutant,
            operating_mode=body.operating_mode,
            anchor_ts=anchor_iso,
            window_start_ts=win_start_iso,
            window_end_ts=win_end_iso,
        )
        if cached_inv is not None and any(
            ev.get("event_type") == "dossier_ready"
            for ev in (cached_inv.get("trace_events") or [])
        ):
            cached_id = str(cached_inv["investigation_id"])
            return CreateInvestigationResponse(
                investigation_id=cached_id,
                status="completed",
                operating_mode=body.operating_mode,
                station_id=body.station_id,
                anchor_ts=anchor_iso,
                window_start_ts=win_start_iso,
                window_end_ts=win_end_iso,
                stream_url=f"/api/investigations/{cached_id}/stream",
            )

        created = sql.create_investigation(
            station_id=body.station_id,
            region_id=body.region_id,
            anomaly_id=body.anomaly_id,
            pollutant=body.pollutant,
            operating_mode=body.operating_mode,
            anchor_ts=anchor_iso,
            window_start_ts=win_start_iso,
            window_end_ts=win_end_iso,
            lead_model_used=cfg.GEMINI_LEAD_MODEL,
        )
        inv_id = str(created["investigation_id"])

        effective_req = body.model_copy(
            update={
                "anchor_ts": anchor_iso,
                "window_start_ts": win_start_iso,
                "window_end_ts": win_end_iso,
            }
        )

        async def _emit_callback(ev: SSEEventEnvelope | dict[str, Any]) -> None:
            await broker.emit(ev)

        async def _execute_background() -> None:
            runner = _resolve_runner(investigation_runner)
            try:
                await _invoke_runner_compat(
                    runner,
                    investigation_id=inv_id,
                    req=effective_req,
                    registry=reg,
                    duckdb_repo=duck,
                    sqlite_repo=sql,
                    emit_event=_emit_callback,
                    settings=cfg,
                )
                # Ensure terminal state if custom runner returned a Dossier without emitting dossier_ready
                latest = sql.get_investigation(inv_id)
                if latest is not None and latest["status"] == "completed":
                    has_ready = any(
                        ev.get("event_type") == "dossier_ready"
                        for ev in (latest.get("trace_events") or [])
                    )
                    if not has_ready and latest.get("dossier") is not None:
                        seq_num = await broker.next_seq(inv_id)
                        await broker.emit(
                            SSEEventEnvelope(
                                seq=seq_num,
                                event_type="dossier_ready",
                                investigation_id=inv_id,
                                ts=now_utc_iso(),
                                payload=DossierReadyPayload(
                                    investigation_id=inv_id,
                                    provenance_tier=latest["provenance_tier"],
                                    pinned_precedent_id=latest.get("pinned_precedent_id"),
                                    lead_interaction_id=latest.get("lead_interaction_id"),
                                    dossier=InvestigationDossier.model_validate(
                                        latest["dossier"]
                                    ),
                                ).model_dump(mode="json"),
                            )
                        )
            except Exception as exc:
                safe_msg = _redact_secrets(str(exc), cfg)
                logger.exception("Investigation %s failed: %s", inv_id, safe_msg)
                sql.fail_investigation(inv_id, safe_msg)
                seq_num = await broker.next_seq(inv_id)
                await broker.emit(
                    SSEEventEnvelope(
                        seq=seq_num,
                        event_type="run_error",
                        investigation_id=inv_id,
                        ts=now_utc_iso(),
                        payload=RunErrorPayload(
                            code="investigation_runtime_error",
                            message=safe_msg,
                            recoverable=False,
                        ).model_dump(mode="json"),
                    )
                )

        task = asyncio.create_task(_execute_background())
        bg_tasks.add(task)
        task.add_done_callback(bg_tasks.discard)

        return CreateInvestigationResponse(
            investigation_id=inv_id,
            status="running",
            operating_mode=body.operating_mode,
            station_id=body.station_id,
            anchor_ts=anchor_iso,
            window_start_ts=win_start_iso,
            window_end_ts=win_end_iso,
            stream_url=f"/api/investigations/{inv_id}/stream",
        )

    # ------------------------------------------------------------------
    # 7. GET /api/investigations/{investigation_id}
    # ------------------------------------------------------------------

    @app.get(
        "/api/investigations/{investigation_id}",
        response_model=InvestigationDetailResponse,
    )
    async def get_investigation_detail(
        investigation_id: str,
    ) -> InvestigationDetailResponse:
        inv = sql.get_investigation(investigation_id)
        if inv is None:
            raise HTTPException(
                status_code=404, detail=f"Unknown investigation_id '{investigation_id}'"
            )
        return InvestigationDetailResponse.model_validate(inv)

    # ------------------------------------------------------------------
    # 8. GET /api/investigations/{investigation_id}/stream
    # ------------------------------------------------------------------

    @app.get("/api/investigations/{investigation_id}/stream")
    async def stream_investigation(
        investigation_id: str,
        request: Request,
    ) -> EventSourceResponse:
        initial = sql.get_investigation(investigation_id)
        if initial is None:
            raise HTTPException(
                status_code=404, detail=f"Unknown investigation_id '{investigation_id}'"
            )

        async def _event_generator() -> AsyncIterator[dict[str, str]]:
            # Subscribe BEFORE reading persisted trace_events so zero events fall between the cracks
            queue = broker.subscribe(investigation_id)
            seen_seqs: set[int] = set()
            terminal_reached = False
            try:
                snapshot = sql.get_investigation(investigation_id)
                persisted = sorted(
                    (snapshot or {}).get("trace_events") or [],
                    key=lambda ev: int(ev.get("seq", 0)),
                )
                for ev in persisted:
                    seq_val = int(ev.get("seq", 0))
                    if seq_val in seen_seqs:
                        continue
                    seen_seqs.add(seq_val)
                    ev_type = str(ev.get("event_type", "research_step"))
                    yield {
                        "event": ev_type,
                        "id": str(seq_val),
                        "data": json.dumps(ev, ensure_ascii=False),
                    }
                    if ev_type in {"dossier_ready", "run_error"}:
                        terminal_reached = True

                if terminal_reached or (snapshot or {}).get("status") in {
                    "completed",
                    "failed",
                }:
                    # Drain any remaining queued items not yet replayed, then exit cleanly
                    while not queue.empty():
                        queued = queue.get_nowait()
                        if queued is None or queued.seq in seen_seqs:
                            continue
                        seen_seqs.add(queued.seq)
                        yield {
                            "event": queued.event_type,
                            "id": str(queued.seq),
                            "data": json.dumps(
                                queued.model_dump(mode="json"), ensure_ascii=False
                            ),
                        }
                    return

                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=0.5)
                    except TimeoutError:
                        # Check if background run finished via direct SQLite write without broker sentinel
                        curr = sql.get_investigation(investigation_id)
                        if curr is not None:
                            for ev in sorted(
                                curr.get("trace_events") or [],
                                key=lambda x: int(x.get("seq", 0)),
                            ):
                                s_num = int(ev.get("seq", 0))
                                if s_num not in seen_seqs:
                                    seen_seqs.add(s_num)
                                    ev_t = str(ev.get("event_type", "research_step"))
                                    yield {
                                        "event": ev_t,
                                        "id": str(s_num),
                                        "data": json.dumps(ev, ensure_ascii=False),
                                    }
                                    if ev_t in {"dossier_ready", "run_error"}:
                                        return
                            if curr["status"] in {"completed", "failed"}:
                                return
                        continue

                    if item is None:
                        break
                    if item.seq in seen_seqs:
                        continue
                    seen_seqs.add(item.seq)
                    yield {
                        "event": item.event_type,
                        "id": str(item.seq),
                        "data": json.dumps(
                            item.model_dump(mode="json"), ensure_ascii=False
                        ),
                    }
                    if item.event_type in {"dossier_ready", "run_error"}:
                        break
            finally:
                broker.unsubscribe(investigation_id, queue)

        return EventSourceResponse(
            _event_generator(),
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    # ------------------------------------------------------------------
    # 9. POST /api/investigations/{investigation_id}/pin
    # ------------------------------------------------------------------

    @app.post(
        "/api/investigations/{investigation_id}/pin",
        response_model=PinInvestigationResponse,
    )
    async def pin_investigation_endpoint(
        investigation_id: str,
        body: PinInvestigationRequest | None = None,
    ) -> PinInvestigationResponse:
        inv = sql.get_investigation(investigation_id)
        if inv is None:
            raise HTTPException(
                status_code=404, detail=f"Unknown investigation_id '{investigation_id}'"
            )
        station_meta = None
        try:
            station_meta = reg.get_station(
                inv["station_id"], region_id=inv["region_id"]
            )
        except FileNotFoundError:
            station_meta = None

        req_body = body or PinInvestigationRequest()
        return sql.pin_investigation(
            investigation_id,
            approximate_cause_title=req_body.approximate_cause_title,
            curator_note=req_body.curator_note,
            station_meta=station_meta,
        )

    # ------------------------------------------------------------------
    # 9b. POST /api/investigations/{investigation_id}/handoff
    # ------------------------------------------------------------------

    @app.post(
        "/api/investigations/{investigation_id}/handoff",
        response_model=HandoffNoteResponse,
    )
    async def save_investigation_handoff(
        investigation_id: str,
        body: HandoffNoteRequest,
    ) -> HandoffNoteResponse:
        cleaned_note = body.handoff_note.strip()
        if not cleaned_note:
            raise HTTPException(
                status_code=422,
                detail="handoff_note must not be empty.",
            )
        try:
            return sql.save_handoff_note(investigation_id, cleaned_note)
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown investigation_id '{investigation_id}'",
            ) from exc

    # ------------------------------------------------------------------
    # 10. GET /api/investigations/{investigation_id}/export.md
    # ------------------------------------------------------------------

    @app.get("/api/investigations/{investigation_id}/export.md")
    async def export_investigation_markdown(investigation_id: str) -> Response:
        inv = sql.get_investigation(investigation_id)
        if inv is None:
            raise HTTPException(
                status_code=404, detail=f"Unknown investigation_id '{investigation_id}'"
            )
        if inv.get("dossier") is None:
            raise HTTPException(
                status_code=409,
                detail=f"Investigation '{investigation_id}' has not produced a completed dossier yet.",
            )

        station_meta = None
        try:
            station_meta = reg.get_station(
                inv["station_id"], region_id=inv["region_id"]
            )
        except FileNotFoundError:
            station_meta = None

        markdown_content = render_investigation_markdown(inv, station=station_meta)
        filename = f"karnataka_aq_dossier_{investigation_id}.md"
        return Response(
            content=markdown_content,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
            },
        )

    # ------------------------------------------------------------------
    # SPA Static Serving (`frontend/dist`) for Cloud Run / Production
    # ------------------------------------------------------------------

    dist_dir: Path = cfg.frontend_dist_dir
    if dist_dir.exists() and (dist_dir / "index.html").exists():
        assets_dir = dist_dir / "assets"
        if assets_dir.exists():
            app.mount(
                "/assets",
                StaticFiles(directory=str(assets_dir)),
                name="frontend_assets",
            )

        resolved_dist = dist_dir.resolve()

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str) -> Response:
            if full_path.startswith("api/") or full_path == "api":
                raise HTTPException(status_code=404, detail="API endpoint not found")
            if full_path:
                candidate = (resolved_dist / full_path).resolve()
                if (
                    candidate.is_relative_to(resolved_dist)
                    and candidate.is_file()
                ):
                    return FileResponse(str(candidate))
            return FileResponse(str(resolved_dist / "index.html"))

    return app


app = create_app()
