"""Agent Stage-3 Precedent Casebook & Bounded Historical Research (`search_precedent_casebook`).

Enforces ``FR-HIST-01..04``, ``EX-08``, ``AC-03``, and ``AC-05``:
- Queries pre-indexed ``curated`` and ``agent_inferred`` precedents in SQLite, enforcing
  hard ``episode_ts <= anchor_ts`` in ``strict_replay`` (never leaking ``> T`` episodes).
- Scans 2–3 years of DuckDB historical ``anomalies`` for uncataloged similar episodes and
  hard-caps on-the-fly past-date media research on uncataloged matches to ``max_uncataloged <= 2``
  (with ``window_end_ts <= anchor_ts`` clamped when ``fence.operating_mode == "strict_replay"``).
- Labels inconclusive historical matches as ``"Unattributed (Historical)"`` with physical tags.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.schemas import infer_karnataka_season, parse_utc_ts
from app.tools.temporal_gate import TemporalFence, ensure_utc, format_utc_iso
from app.tools.web_news_tools import _station_attr, search_multilingual_web_news


def _build_signature_tags(anom: dict[str, Any]) -> list[str]:
    tags: list[str] = []
    ratio = anom.get("pm25_pm10_ratio")
    if ratio is not None:
        if float(ratio) > 0.6:
            tags.append("high_pm25_pm10_ratio")
        elif float(ratio) < 0.4:
            tags.append("low_pm25_pm10_coarse_dust")
    rh = anom.get("rh_at_peak")
    if rh is not None and float(rh) >= 90.0:
        tags.append("high_rh_mist")
    blh = anom.get("blh_at_peak")
    if blh is not None and float(blh) < 250.0:
        tags.append("nocturnal_inversion")
    peak_dt = parse_utc_ts(anom["peak_ts"])
    if peak_dt.hour in (20, 21, 22, 23, 0, 1, 2, 3, 4, 5):
        tags.append("nocturnal_window")
    if not tags:
        tags.append("elevated_particulate_episode")
    return tags


async def search_precedent_casebook(
    *,
    sqlite_repo: Any,
    duckdb_repo: Any,
    registry: Any | None = None,
    station: Any,
    fence: TemporalFence,
    region_id: str = "karnataka",
    pm25_pm10_ratio: float | None = None,
    rh_pct: float | None = None,
    wind_dir_deg: float | None = None,
    top_k: int = 5,
    research_uncataloged_matches: bool = True,
    max_uncataloged: int = 2,
    exclude_investigation_id: str | None = None,
    web_research_fn: Any | None = None,
    citation_prefix: str = "CP",
) -> dict[str, Any]:
    """Search ``precedent_episodes`` + bounded uncataloged historical anomalies."""
    station_id = str(_station_attr(station, "station_id", "unknown"))
    station_name = str(_station_attr(station, "name", station_id))
    city = str(_station_attr(station, "city", "Karnataka"))
    zone_type = str(_station_attr(station, "zone_type", "residential"))

    anchor_dt = ensure_utc(fence.anchor_ts)
    season = infer_karnataka_season(anchor_dt)
    hour_of_day = anchor_dt.hour

    # Hard cutoff in strict_replay: episode_ts <= anchor_ts (AC-05)
    max_ts = fence.anchor_ts if fence.operating_mode == "strict_replay" else fence.window_end_ts

    cataloged_matches = sqlite_repo.search_similar_precedents(
        region_id=region_id,
        station_id=station_id,
        zone_type=zone_type,
        pm25_pm10_ratio=pm25_pm10_ratio,
        season=season,
        hour_of_day=hour_of_day,
        rh_pct=rh_pct,
        wind_dir_deg=wind_dir_deg,
        max_ts=max_ts,
        strict_before=False,
        top_k=max(1, int(top_k)),
    )

    # Defense-in-depth Python filter: drop any precedent > anchor_ts in strict_replay
    # and exclude self-referential investigation records.
    filtered_cataloged: list[dict[str, Any]] = []
    temporal_dropped_count = 0
    for item in cataloged_matches:
        if exclude_investigation_id and item.get("source_investigation_id") == exclude_investigation_id:
            continue
        ep_dt = parse_utc_ts(item["episode_ts"])
        if fence.operating_mode == "strict_replay" and ep_dt > anchor_dt:
            temporal_dropped_count += 1
            continue
        # Also filter precedent's embedded citations if in strict_replay so > T articles never leak
        if fence.operating_mode == "strict_replay" and item.get("citations"):
            kept_cits = []
            for cit in item["citations"]:
                c_dt = parse_utc_ts(cit["published_at"])
                if c_dt <= anchor_dt:
                    kept_cits.append(cit)
                else:
                    temporal_dropped_count += 1
            item = {**item, "citations": kept_cits}
        if not item.get("station_name") and registry is not None:
            st_meta = registry.get_station(item["station_id"], region_id=region_id)
            if st_meta is not None:
                item = {**item, "station_name": st_meta.name, "city": st_meta.city}
        filtered_cataloged.append(item)

    # Identify uncataloged historical anomalies (> 24h before anchor_ts)
    hard_cap = max(0, min(int(max_uncataloged), 2))
    uncataloged_results: list[dict[str, Any]] = []
    warnings: list[str] = []
    uncataloged_researched_count = 0

    if duckdb_repo is not None and hard_cap > 0:
        hist_anoms = duckdb_repo.list_anomalies(
            station_id=station_id,
            max_ts=max_ts,
            limit=25,
        )
        cataloged_ts_list = [parse_utc_ts(p["episode_ts"]) for p in filtered_cataloged]

        uncataloged_candidates: list[dict[str, Any]] = []
        for anom in hist_anoms:
            anom_dt = parse_utc_ts(anom["peak_ts"])
            if fence.operating_mode == "strict_replay" and anom_dt > anchor_dt:
                temporal_dropped_count += 1
                continue
            # Only treat prior historical episodes (> 24h before current anchor) as precedents
            if anom_dt >= anchor_dt - timedelta(hours=24):
                continue
            already_cataloged = any(
                abs((anom_dt - cat_dt).total_seconds()) <= 86400 for cat_dt in cataloged_ts_list
            )
            if not already_cataloged:
                uncataloged_candidates.append(anom)

        # Enforce FR-HIST-03 cap: research at most top 1-2 uncataloged matches
        research_fn = web_research_fn or search_multilingual_web_news
        for anom in uncataloged_candidates[:hard_cap]:
            ep_dt = parse_utc_ts(anom["peak_ts"])
            ep_iso = format_utc_iso(ep_dt)
            sig_tags = _build_signature_tags(anom)

            corroborated_citations: list[dict[str, Any]] = []
            if research_uncataloged_matches:
                ep_start = ep_dt - timedelta(hours=48)
                ep_end = ep_dt + timedelta(days=7)
                if fence.operating_mode == "strict_replay":
                    # Never look ahead past T even when researching an earlier episode (AC-05)
                    ep_end = min(ep_end, anchor_dt)
                if ep_start <= ep_end:
                    ep_fence = TemporalFence(
                        operating_mode=(
                            "strict_replay"
                            if fence.operating_mode == "strict_replay"
                            else "past_date"
                        ),
                        anchor_ts=ep_end if fence.operating_mode == "strict_replay" else ep_dt,
                        window_start_ts=ep_start,
                        window_end_ts=ep_end,
                        allow_builtin_google_search=False,
                        allow_live_publisher_rss=False,
                    )
                    uncataloged_researched_count += 1
                    try:
                        res = await research_fn(
                            fence=ep_fence,
                            station=station,
                            sqlite_repo=sqlite_repo,
                            include_civic_notices=False,
                            citation_prefix=f"{citation_prefix}U{uncataloged_researched_count}_",
                        )
                        corroborated_citations = list(res.get("citations") or [])[:2]
                        temporal_dropped_count += int(res.get("temporal_dropped_count", 0))
                        warnings.extend(res.get("warnings") or [])
                    except Exception as exc:  # noqa: BLE001
                        warnings.append(
                            f"[precedent_tools:uncataloged_research] Historical lookup failed: {type(exc).__name__}"
                        )

            if corroborated_citations:
                lead_title = corroborated_citations[0]["title"][:80]
                cause_title = lead_title
                cause_summary = (
                    f"Past spike on {ep_dt.strftime('%d %b %Y')} ({anom['peak_value']} µg/m³) "
                    "matched contemporaneous local reporting."
                )
            else:
                # EX-08: Unattributed (Historical) with physical signature tags
                cause_title = "Unattributed (Historical)"
                cause_summary = (
                    f"Past spike at {station_name} on {ep_dt.strftime('%d %b %Y')} "
                    f"(peak {anom['peak_value']} µg/m³) with no confirmed external report."
                )

            uncataloged_results.append(
                {
                    "precedent_id": f"uncat_{anom['anomaly_id']}",
                    "region_id": region_id,
                    "station_id": station_id,
                    "station_name": station_name,
                    "city": city,
                    "zone_type": zone_type,
                    "episode_ts": ep_iso,
                    "pollutant": anom.get("pollutant", "pm25"),
                    "peak_value": anom.get("peak_value", 0.0),
                    "pm25_pm10_ratio": anom.get("pm25_pm10_ratio"),
                    "rh_pct": anom.get("rh_at_peak"),
                    "wind_speed_ms": anom.get("wind_speed_at_peak"),
                    "wind_dir_deg": anom.get("wind_dir_at_peak"),
                    "blh_m": anom.get("blh_at_peak"),
                    "season": infer_karnataka_season(ep_dt),
                    "hour_of_day": ep_dt.hour,
                    "signature_tags": sig_tags,
                    "approximate_cause_title": cause_title,
                    "approximate_cause_summary": cause_summary,
                    "dominant_hypothesis": "localized_upwind_source",
                    "citations": corroborated_citations,
                    "provenance_tier": "agent_inferred",
                    "source_investigation_id": None,
                    "updated_at": ep_iso,
                }
            )

    combined = (filtered_cataloged + uncataloged_results)[: max(1, int(top_k))]

    citations: list[dict[str, Any]] = []
    for idx, prec in enumerate(combined, start=1):
        clean_title = str(prec["approximate_cause_title"]).strip()
        for prefix in (
            "Approximate Cause: Historical Corroborated Episode ",
            "Approximate Corroborated Cause: ",
            "Approximate Cause: ",
            "Historical Corroborated Episode ",
        ):
            if clean_title.startswith(prefix):
                clean_title = clean_title[len(prefix) :].strip()
        if clean_title.startswith("(") and clean_title.endswith(")"):
            clean_title = clean_title[1:-1].strip()
        st_label = str(prec.get("station_name") or prec["station_id"])
        if st_label.lower() not in clean_title.lower():
            clean_title = f"{clean_title} — {st_label}"

        ep_date = parse_utc_ts(prec["episode_ts"]).strftime("%d %b %Y")
        tier_label = "Curated episode" if prec.get("provenance_tier") == "curated" else "Past episode"
        citations.append(
            {
                "citation_id": f"{citation_prefix}{idx}",
                "source_type": "precedent",
                "title": clean_title,
                "url": f"#precedent-{prec['precedent_id']}",
                "published_at": prec["episode_ts"],
                "language": "en",
                "snippet": (
                    f"{tier_label} ({ep_date}, peak {prec['peak_value']} µg/m³) — "
                    f"{prec['approximate_cause_summary'][:220]}"
                ),
                "spatial_relevance": f"Past episode · {st_label}",
            }
        )

    curated_count = sum(1 for p in combined if p.get("provenance_tier") == "curated")
    if not combined:
        summary = "No matching past episodes in the casebook."
    elif curated_count > 0:
        summary = (
            f"Matched {len(combined)} similar past {'episode' if len(combined) == 1 else 'episodes'} "
            f"({curated_count} curated)."
        )
    else:
        summary = (
            f"Matched {len(combined)} similar past {'episode' if len(combined) == 1 else 'episodes'}."
        )

    return {
        "matched_precedents": combined,
        "curated_count": curated_count,
        "uncataloged_researched_count": uncataloged_researched_count,
        "max_uncataloged_cap": hard_cap,
        "temporal_dropped_count": temporal_dropped_count,
        "warnings": warnings,
        "summary": summary,
        "citations": citations,
    }
