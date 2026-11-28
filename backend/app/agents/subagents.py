"""Parallel ``gemini-4-hydrogen`` multilingual research subagents (ARCHITECTURE.md Sections 1.2 & 6.4).

Runs three concurrent corroboration subagents via ``asyncio.gather``:
- Subagent A (``corroboration_web``): English + Kannada news & environmental blogs (CSE + GNews RSS + GDELT).
- Subagent B (``corroboration_notice_rss``): Civic/KSPCB/BBMP regulatory notices + live-only RSS &
  live-only Gemini built-in ``{"type": "google_search"}`` (NEVER enabled in ``past_date`` or ``strict_replay``).
- Subagent C (``corroboration_youtube``): Quota-safe YouTube discovery + top-1 ``<= 240s`` multimodal video.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.agents.gemini_client import sanitize_generation_config
from app.agents.prompts import build_subagent_synthesis_prompt
from app.schemas import CitationItem, ResearchStepPayload, StationMetadata
from app.tools.temporal_gate import TemporalFence, format_utc_iso, now_utc
from app.tools.web_news_tools import search_multilingual_web_news
from app.tools.youtube_tools import discover_and_analyze_youtube

logger = logging.getLogger(__name__)


async def _synthesize_with_hydrogen(
    *,
    v1_client: Any | None,
    subagent_model: str,
    prompt_text: str,
    tools: list[dict[str, Any]] | None = None,
) -> tuple[str | None, str | None]:
    """Run ``gemini-4-hydrogen`` text synthesis (with optional live-only grounded search)."""
    if v1_client is None:
        return None, None

    kwargs: dict[str, Any] = {
        "model": subagent_model,
        "input": prompt_text,
        "generation_config": sanitize_generation_config(
            {"thinking_level": "low", "max_output_tokens": 16384}
        ),
    }
    if tools:
        kwargs["tools"] = tools

    try:
        if hasattr(v1_client, "aio") and hasattr(v1_client.aio, "interactions"):
            resp = await v1_client.aio.interactions.create(**kwargs)
        else:
            resp = await asyncio.to_thread(v1_client.interactions.create, **kwargs)
        text = (getattr(resp, "output_text", None) or "").strip()
        return text or None, None
    except Exception as exc:  # noqa: BLE001
        warn = f"[subagent:{subagent_model}] synthesis warning: {type(exc).__name__}"
        logger.debug(warn)
        return None, warn


async def _run_subagent_a_web_news(
    *,
    fence: TemporalFence,
    station: StationMetadata,
    focus_queries_en: list[str],
    focus_queries_kn: list[str],
    sqlite_repo: Any,
    v1_client: Any | None,
    subagent_model: str,
) -> dict[str, Any]:
    """Subagent A: English + Kannada news websites & civic/environmental blogs."""
    res = await search_multilingual_web_news(
        fence=fence,
        station=station,
        focus_queries_en=focus_queries_en,
        focus_queries_kn=focus_queries_kn,
        regional_rss_feeds=[],
        include_civic_notices=False,
        sqlite_repo=sqlite_repo,
        citation_prefix="CWA_",
    )
    citations = list(res.get("citations") or [])
    warnings = list(res.get("warnings") or [])
    dropped = int(res.get("temporal_dropped_count", 0))

    summary_text = (
        f"Found {len(citations)} matching local {'report' if len(citations) == 1 else 'reports'}."
        if citations
        else "No matching local reports."
    )
    if citations and v1_client is not None:
        cit_lines = "\n".join(
            f"- [{c['citation_id']}] ({c['language']}, {c['published_at']}) {c['title']}: {c['snippet']}"
            for c in citations[:6]
        )
        synth, warn = await _synthesize_with_hydrogen(
            v1_client=v1_client,
            subagent_model=subagent_model,
            prompt_text=build_subagent_synthesis_prompt(
                channel_label="Subagent A (EN+KN News & Blogs)",
                station_name=station.name,
                city=station.city,
                anchor_iso=format_utc_iso(fence.anchor_ts),
                citations_summary=cit_lines,
            ),
        )
        if warn:
            warnings.append(warn)
        if synth:
            summary_text = synth[:380]

    return {
        "phase": "corroboration_web",
        "tool_name": "web_news_search",
        "title": "Local News",
        "citations": citations,
        "temporal_dropped_count": dropped,
        "warnings": warnings,
        "summary": summary_text,
    }


async def _run_subagent_b_notices_and_live_rss(
    *,
    fence: TemporalFence,
    station: StationMetadata,
    focus_queries_en: list[str],
    focus_queries_kn: list[str],
    regional_rss_feeds: list[Any],
    sqlite_repo: Any,
    v1_client: Any | None,
    subagent_model: str,
) -> dict[str, Any]:
    """Subagent B: KSPCB/BBMP civic notices + live-only RSS & live-only grounded Google Search."""
    has_hindi = bool(station.local_search_aliases.get("hi"))
    if has_hindi:
        en_notice_queries = [
            f'"{station.name}" OR "{station.city}" DPCC OR CAQM OR MCD notice pollution smoke dust GRAP',
            *(focus_queries_en[:1]),
        ]
        hi_aliases = station.local_search_aliases.get("hi") or [station.city]
        kn_notice_queries = [
            f"{hi_aliases[0]} डीपीसीसी OR प्रदूषण नियंत्रण OR ग्रेप नोटिस धुआं",
            *(focus_queries_kn[:1]),
        ]
    else:
        en_notice_queries = [
            f'"{station.name}" OR "{station.city}" KSPCB OR BBMP notice pollution smoke waste',
            *(focus_queries_en[:1]),
        ]
        kn_aliases = station.local_search_aliases.get("kn") or [station.city]
        kn_notice_queries = [
            f"{kn_aliases[0]} ಮಾಲಿನ್ಯ ನಿಯಂತ್ರಣ ಮಂಡಳಿ OR ಬಿಬಿಎಂಪಿ ಪ್ರಕಟಣೆ ಹೊಗೆ",
            *(focus_queries_kn[:1]),
        ]

    # Only pass regional_rss_feeds when live RSS is permitted by TemporalFence
    allowed_rss = regional_rss_feeds if fence.allow_live_publisher_rss else []
    res = await search_multilingual_web_news(
        fence=fence,
        station=station,
        focus_queries_en=en_notice_queries,
        focus_queries_kn=kn_notice_queries,
        regional_rss_feeds=allowed_rss,
        include_civic_notices=True,
        sqlite_repo=sqlite_repo,
        citation_prefix="CWB_",
    )
    # Keep civic_notice, rss, or notice-matching items distinct from Subagent A URLs
    citations = list(res.get("citations") or [])
    warnings = list(res.get("warnings") or [])
    dropped = int(res.get("temporal_dropped_count", 0))

    # Built-in {"type": "google_search"} is STRICTLY restricted to live mode (AC-05)
    if (
        fence.operating_mode == "live"
        and fence.allow_builtin_google_search
        and v1_client is not None
    ):
        live_prompt = (
            f"Check current live Karnataka civic/environmental alerts around {station.name}, "
            f"{station.city} as of {format_utc_iso(now_utc())}. Summarize in 2 sentences if any "
            "verified official notice or active fire/smog alert is reported today."
        )
        grounded_text, warn = await _synthesize_with_hydrogen(
            v1_client=v1_client,
            subagent_model=subagent_model,
            prompt_text=live_prompt,
            tools=[{"type": "google_search"}],
        )
        if warn:
            warnings.append(warn)
        if grounded_text and "no verified" not in grounded_text.lower():
            citations.append(
                {
                    "citation_id": "CWB_LIVE",
                    "source_type": "grounded_search",
                    "title": f"Live Civic Alert — {station.name}",
                    "url": "#live-grounded-search",
                    "published_at": format_utc_iso(min(now_utc(), fence.window_end_ts)),
                    "language": "en",
                    "snippet": grounded_text[:340],
                    "spatial_relevance": f"Live search context around {station.name}",
                }
            )

    summary_text = (
        f"Found {len(citations)} matching civic {'notice' if len(citations) == 1 else 'notices'}."
        if citations
        else "No active civic notices."
    )
    return {
        "phase": "corroboration_notice_rss",
        "tool_name": "civic_notices_and_rss",
        "title": "Civic Notices",
        "citations": citations,
        "temporal_dropped_count": dropped,
        "warnings": warnings,
        "summary": summary_text,
    }


async def _run_subagent_c_youtube(
    *,
    fence: TemporalFence,
    station: StationMetadata,
    focus_queries_en: list[str],
    focus_queries_kn: list[str],
    regional_rss_feeds: list[Any],
    sqlite_repo: Any,
    v1_client: Any | None,
    subagent_model: str,
) -> dict[str, Any]:
    """Subagent C: Quota-safe YouTube discovery + top-1 <=240s multimodal video analysis."""
    allowed_atom = regional_rss_feeds if fence.allow_live_publisher_rss else []
    res = await discover_and_analyze_youtube(
        fence=fence,
        station=station,
        focus_queries_en=focus_queries_en,
        focus_queries_kn=focus_queries_kn,
        regional_rss_feeds=allowed_atom,
        sqlite_repo=sqlite_repo,
        v1_client=v1_client,
        subagent_model=subagent_model,
        citation_prefix="CYT_",
    )
    citations = list(res.get("citations") or [])
    warnings = list(res.get("warnings") or [])
    dropped = int(res.get("temporal_dropped_count", 0))
    analyzed_video = res.get("analyzed_video")

    if analyzed_video:
        clip_note = (analyzed_video.get("multimodal_analysis") or citations[0]["snippet"])[:240]
        summary_text = f"{analyzed_video['title']}: {clip_note}"
    elif citations:
        summary_text = (
            f"Found {len(citations)} matching local video {'clip' if len(citations) == 1 else 'clips'}."
        )
    else:
        summary_text = "No matching local video clips."

    return {
        "phase": "corroboration_youtube",
        "tool_name": "youtube_discovery_and_video",
        "title": "Local Video",
        "citations": citations,
        "analyzed_video": analyzed_video,
        "temporal_dropped_count": dropped,
        "warnings": warnings,
        "summary": summary_text,
    }


async def run_parallel_corroboration_subagents(
    *,
    fence: TemporalFence,
    station: StationMetadata,
    regional_rss_feeds: list[Any],
    sqlite_repo: Any,
    focus_queries_en: list[str] | None = None,
    focus_queries_kn: list[str] | None = None,
    source_focus: str = "all",
    v1_client: Any | None = None,
    subagent_model: str = "gemini-4-hydrogen",
    starting_citation_index: int = 3,
    starting_step_index: int = 4,
) -> dict[str, Any]:
    """Run Subagents A, B, and C concurrently via ``asyncio.gather`` and merge verified citations."""
    en_q = list(focus_queries_en or [])
    kn_q = list(focus_queries_kn or [])
    if source_focus == "localized_industrial_or_ward" and not en_q:
        en_q = [f'"{station.name}" "{station.city}" industrial smoke OR garbage fire OR boiler']
    elif source_focus == "regional_or_festival" and not en_q:
        en_q = [f'"{station.city}" smog OR firecrackers OR crop smoke air quality']

    res_a, res_b, res_c = await asyncio.gather(
        _run_subagent_a_web_news(
            fence=fence,
            station=station,
            focus_queries_en=en_q,
            focus_queries_kn=kn_q,
            sqlite_repo=sqlite_repo,
            v1_client=v1_client,
            subagent_model=subagent_model,
        ),
        _run_subagent_b_notices_and_live_rss(
            fence=fence,
            station=station,
            focus_queries_en=en_q,
            focus_queries_kn=kn_q,
            regional_rss_feeds=regional_rss_feeds,
            sqlite_repo=sqlite_repo,
            v1_client=v1_client,
            subagent_model=subagent_model,
        ),
        _run_subagent_c_youtube(
            fence=fence,
            station=station,
            focus_queries_en=en_q,
            focus_queries_kn=kn_q,
            regional_rss_feeds=regional_rss_feeds,
            sqlite_repo=sqlite_repo,
            v1_client=v1_client,
            subagent_model=subagent_model,
        ),
    )

    merged_citations: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    next_cit_num = starting_citation_index
    all_warnings: list[str] = []
    total_dropped = 0
    channel_steps: list[dict[str, Any]] = []

    for offset, chan in enumerate((res_a, res_b, res_c)):
        chan_warnings = list(chan.get("warnings") or [])
        all_warnings.extend(chan_warnings)
        chan_dropped = int(chan.get("temporal_dropped_count", 0))
        total_dropped += chan_dropped

        chan_kept_count = 0
        for raw_cit in chan.get("citations") or []:
            url_key = str(raw_cit.get("url") or "").strip()
            if not url_key or url_key in seen_urls:
                continue
            # Final defense-in-depth temporal check
            allowed, norm_iso, _ = fence.evaluate_timestamp(
                raw_cit.get("published_at"),
                fetched_live_at=fence.window_end_ts if fence.operating_mode == "live" else None,
            )
            if not allowed or norm_iso is None:
                total_dropped += 1
                chan_dropped += 1
                continue
            seen_urls.add(url_key)
            validated = CitationItem(
                citation_id=f"C{next_cit_num}",
                source_type=raw_cit["source_type"],
                title=raw_cit["title"],
                url=url_key,
                published_at=norm_iso,
                language=raw_cit.get("language", "en"),
                snippet=raw_cit["snippet"],
                spatial_relevance=raw_cit.get("spatial_relevance"),
            )
            merged_citations.append(validated.model_dump(mode="json"))
            next_cit_num += 1
            chan_kept_count += 1

        empty_by_phase = {
            "corroboration_web": "No matching local reports.",
            "corroboration_notice_rss": "No active civic notices.",
            "corroboration_youtube": "No matching local video clips.",
        }
        step_summary = (
            empty_by_phase.get(chan["phase"], chan["summary"])
            if chan_kept_count == 0
            else chan["summary"]
        )
        step_status = "warning" if (len(chan_warnings) >= 3 and chan_kept_count == 0) else "completed"
        local_lang_scope = "hi" if station.local_search_aliases.get("hi") else "kn"
        step_payload = ResearchStepPayload(
            step_id=f"step_{starting_step_index + offset}",
            phase=chan["phase"],
            tool_name=chan["tool_name"],
            status=step_status,
            title=chan["title"],
            summary=step_summary,
            language_scope=["en", local_lang_scope],
            citations_found=chan_kept_count,
            temporal_dropped_count=chan_dropped,
            metrics={"warnings_count": len(chan_warnings)},
        )
        channel_steps.append(step_payload.model_dump(mode="json"))

    return {
        "citations": merged_citations,
        "channel_steps": channel_steps,
        "analyzed_video": res_c.get("analyzed_video"),
        "temporal_dropped_count": total_dropped,
        "warnings": all_warnings,
        "summaries": {
            "web": res_a["summary"],
            "notice_rss": res_b["summary"],
            "youtube": res_c["summary"],
        },
    }
