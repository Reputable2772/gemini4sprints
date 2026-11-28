"""Quota-safe multilingual (English + Kannada) YouTube discovery & multimodal video analysis.

Implements ARCHITECTURE.md Section 7.3:
- Zero batch backfill YouTube API calls.
- SQLite ``tool_cache`` checked before any network/subprocess call.
- Candidate discovery via ``yt-dlp --dump-json --skip-download --flat-playlist "ytsearch8:..."``
  in English + Kannada, ``site:youtube.com/watch`` Google News RSS/CSE search, and
  live-only YouTube channel Atom feeds (``youtube.com/feeds/videos.xml``).
- Exact UTC ``publishedAt`` & ``duration`` verification via 1-unit ``youtube.videos.list``
  (when ``YOUTUBE_API_KEY`` is configured) or ``yt-dlp`` per-video JSON metadata.
- Hard Python ``TemporalFence`` (``<= T`` in ``strict_replay``) & ``<= 240s`` duration gate.
- Direct ``gemini-4-hydrogen`` multimodal inspection of ONLY the top-1 public clip via
  ``{"type": "video", "uri": youtube_url, "mime_type": "video/mp4"}``.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

import feedparser
import httpx

from app.tools.temporal_gate import (
    TemporalFence,
    ToolWarning,
    compute_tool_cache_key,
)
from app.tools.web_news_tools import (
    _read_cache,
    _station_attr,
    _write_cache,
    detect_text_language,
)

_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_ISO8601_DURATION_RE = re.compile(
    r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$",
    re.IGNORECASE,
)


def extract_youtube_video_id(url_or_id: str) -> str | None:
    """Extract a canonical 11-char YouTube ``video_id`` from URL or raw ID."""
    text = (url_or_id or "").strip()
    if not text:
        return None
    if _YT_ID_RE.match(text):
        return text
    parsed = urlparse(text)
    host = parsed.netloc.lower()
    if "youtu.be" in host:
        candidate = parsed.path.strip("/").split("/")[0]
        return candidate if _YT_ID_RE.match(candidate) else None
    if "youtube.com" in host:
        qs = parse_qs(parsed.query)
        v_list = qs.get("v")
        if v_list and _YT_ID_RE.match(v_list[0]):
            return v_list[0]
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("shorts", "embed", "v") and _YT_ID_RE.match(parts[1]):
            return parts[1]
    return None


def parse_iso8601_duration_seconds(duration_str: str | None) -> int | None:
    """Convert YouTube ISO-8601 duration (e.g. ``PT2M35S``) to integer seconds."""
    if not duration_str or not isinstance(duration_str, str):
        return None
    text = duration_str.strip().upper()
    if text in ("P0D", "PT0S"):
        return 0
    m = _ISO8601_DURATION_RE.match(text)
    if not m:
        return None
    hours = int(m.group(1) or 0)
    minutes = int(m.group(2) or 0)
    seconds = int(m.group(3) or 0)
    return hours * 3600 + minutes * 60 + seconds


async def _run_ytdlp_json(args: list[str], timeout_sec: float = 12.0) -> list[dict[str, Any]]:
    """Run ``yt-dlp`` subprocess safely and parse JSON-lines stdout."""
    proc = await asyncio.create_subprocess_exec(
        "yt-dlp",
        "--dump-json",
        "--skip-download",
        "--no-warnings",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
    except TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        raise

    items: list[dict[str, Any]] = []
    for line in stdout_bytes.decode("utf-8", errors="ignore").splitlines():
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            items.append(json.loads(stripped))
        except json.JSONDecodeError:
            continue
    return items


async def _discover_via_ytdlp_search(
    queries: list[tuple[str, str]],
    runner: Any,
) -> tuple[list[dict[str, Any]], list[ToolWarning]]:
    """Discover candidate video IDs via ``yt-dlp --flat-playlist ytsearch8:...``."""
    candidates: list[dict[str, Any]] = []
    warnings: list[ToolWarning] = []
    for query_text, lang_code in queries:
        try:
            rows = await runner(["--flat-playlist", f"ytsearch8:{query_text}"], 12.0)
            for row in rows:
                vid = extract_youtube_video_id(row.get("id") or row.get("url") or "")
                if not vid:
                    continue
                title = (row.get("title") or "").strip()
                candidates.append(
                    {
                        "video_id": vid,
                        "title": title,
                        "channel_title": (row.get("channel") or row.get("uploader") or "").strip(),
                        "language": detect_text_language(title, lang_code),
                        "duration_sec": row.get("duration"),
                        "raw_published_at": row.get("timestamp") or row.get("upload_date"),
                        "is_live": bool(row.get("is_live") or row.get("live_status") == "is_live"),
                        "discovery_channel": f"ytdlp_search_{lang_code}",
                    }
                )
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                ToolWarning(
                    tool_name="youtube_discovery",
                    channel=f"ytdlp_search_{lang_code}",
                    message=f"yt-dlp search ({lang_code}) failed: {type(exc).__name__}",
                )
            )
    return candidates, warnings


async def _discover_via_site_search_and_atom(
    en_query: str,
    kn_query: str,
    regional_rss_feeds: list[Any],
    match_terms: list[str],
    fence: TemporalFence,
    client: httpx.AsyncClient,
) -> tuple[list[dict[str, Any]], list[ToolWarning]]:
    """Discover YouTube watch URLs via ``site:youtube.com/watch`` RSS + live Atom feeds."""
    candidates: list[dict[str, Any]] = []
    warnings: list[ToolWarning] = []

    after_str = fence.window_start_ts.strftime("%Y-%m-%d")
    before_date = fence.window_end_ts.strftime("%Y-%m-%d")
    for q_text, lang_code, hl, ceid in (
        (en_query, "en", "en-IN", "IN:en"),
        (kn_query, "kn", "kn", "IN:kn"),
    ):
        scoped = f"site:youtube.com/watch {q_text} after:{after_str} before:{before_date}"
        rss_url = f"https://news.google.com/rss/search?q={quote_plus(scoped)}&hl={hl}&gl=IN&ceid={ceid}"
        try:
            resp = await client.get(rss_url, timeout=6.0, follow_redirects=True)
            if resp.status_code == 200:
                parsed = feedparser.parse(resp.text)
                for entry in (parsed.entries or [])[:6]:
                    link = (getattr(entry, "link", "") or "").strip()
                    vid = extract_youtube_video_id(link)
                    if not vid:
                        continue
                    title = (getattr(entry, "title", "") or "").strip()
                    candidates.append(
                        {
                            "video_id": vid,
                            "title": title,
                            "channel_title": "",
                            "language": detect_text_language(title, lang_code),
                            "duration_sec": None,
                            "raw_published_at": getattr(entry, "published", None),
                            "is_live": False,
                            "discovery_channel": f"site_search_{lang_code}",
                        }
                    )
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                ToolWarning(
                    tool_name="youtube_discovery",
                    channel=f"site_youtube_{lang_code}",
                    message=f"site:youtube.com search ({lang_code}) failed: {type(exc).__name__}",
                )
            )

    # Live-only YouTube channel Atom XML feeds
    if fence.allow_live_publisher_rss and fence.operating_mode == "live":
        lowered_terms = [t.lower() for t in match_terms if t and len(t.strip()) >= 3]
        for feed_cfg in regional_rss_feeds:
            if _station_attr(feed_cfg, "kind", "") != "youtube_atom":
                continue
            atom_url = _station_attr(feed_cfg, "url", "")
            feed_id = _station_attr(feed_cfg, "feed_id", "youtube_atom")
            feed_lang = _station_attr(feed_cfg, "lang", "kn")
            if not atom_url:
                continue
            try:
                resp = await client.get(atom_url, timeout=6.0, follow_redirects=True)
                if resp.status_code != 200:
                    warnings.append(
                        ToolWarning(
                            tool_name="youtube_discovery",
                            channel=f"youtube_atom:{feed_id}",
                            message=f"YouTube Atom feed {feed_id} returned HTTP {resp.status_code}",
                        )
                    )
                    continue
                parsed = feedparser.parse(resp.text)
                for entry in (parsed.entries or [])[:15]:
                    title = (getattr(entry, "title", "") or "").strip()
                    summary = (getattr(entry, "summary", "") or "").strip()
                    haystack = f"{title} {summary}".lower()
                    if lowered_terms and not any(t in haystack for t in lowered_terms):
                        continue
                    vid = getattr(entry, "yt_videoid", None) or extract_youtube_video_id(
                        getattr(entry, "link", "")
                    )
                    if not vid:
                        continue
                    candidates.append(
                        {
                            "video_id": vid,
                            "title": title,
                            "channel_title": _station_attr(feed_cfg, "name", ""),
                            "language": detect_text_language(title, feed_lang),
                            "duration_sec": None,
                            "raw_published_at": getattr(entry, "published", None),
                            "is_live": False,
                            "discovery_channel": f"youtube_atom:{feed_id}",
                        }
                    )
            except Exception as exc:  # noqa: BLE001
                warnings.append(
                    ToolWarning(
                        tool_name="youtube_discovery",
                        channel=f"youtube_atom:{feed_id}",
                        message=f"YouTube Atom {feed_id} failed: {type(exc).__name__}",
                    )
                )

    return candidates, warnings


async def _verify_videos_metadata(
    candidates: list[dict[str, Any]],
    youtube_api_key: str,
    client: httpx.AsyncClient,
    ytdlp_runner: Any,
) -> tuple[list[dict[str, Any]], list[ToolWarning]]:
    """Verify exact UTC publish timestamp, duration, and public status via 1-unit API or yt-dlp."""
    warnings: list[ToolWarning] = []
    if not candidates:
        return [], warnings

    by_id: dict[str, dict[str, Any]] = {}
    for cand in candidates:
        vid = cand["video_id"]
        if vid not in by_id:
            by_id[vid] = dict(cand)

    video_ids = list(by_id.keys())[:10]
    verified_ids: set[str] = set()

    if youtube_api_key:
        try:
            resp = await client.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={
                    "part": "snippet,contentDetails,status",
                    "id": ",".join(video_ids),
                    "key": youtube_api_key,
                },
                timeout=8.0,
            )
            if resp.status_code == 200:
                payload = resp.json()
                for item in payload.get("items") or []:
                    vid = item.get("id")
                    if not vid or vid not in by_id:
                        continue
                    snippet = item.get("snippet") or {}
                    content_details = item.get("contentDetails") or {}
                    status = item.get("status") or {}
                    rec = by_id[vid]
                    rec["title"] = (snippet.get("title") or rec.get("title") or "").strip()
                    rec["channel_title"] = (
                        snippet.get("channelTitle") or rec.get("channel_title") or ""
                    ).strip()
                    rec["description"] = (snippet.get("description") or "").strip()[:360]
                    rec["raw_published_at"] = snippet.get("publishedAt")
                    rec["duration_sec"] = parse_iso8601_duration_seconds(
                        content_details.get("duration")
                    )
                    rec["privacy_status"] = status.get("privacyStatus", "public")
                    rec["is_live"] = snippet.get("liveBroadcastContent") in ("live", "upcoming")
                    rec["language"] = detect_text_language(
                        f"{rec['title']} {rec.get('description', '')}",
                        rec.get("language", "en"),
                    )
                    verified_ids.add(vid)
            else:
                warnings.append(
                    ToolWarning(
                        tool_name="youtube_discovery",
                        channel="youtube_videos_list",
                        message=f"youtube.videos.list returned HTTP {resp.status_code}",
                    )
                )
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                ToolWarning(
                    tool_name="youtube_discovery",
                    channel="youtube_videos_list",
                    message=f"youtube.videos.list failed: {type(exc).__name__}",
                )
            )

    # Fallback to per-video yt-dlp metadata lookup for unverified top candidates
    unverified = [vid for vid in video_ids[:5] if vid not in verified_ids]
    for vid in unverified:
        rec = by_id[vid]
        # If flat-playlist already supplied an integer epoch timestamp + numeric duration, keep it
        if isinstance(rec.get("raw_published_at"), (int, float)) and isinstance(
            rec.get("duration_sec"), (int, float)
        ):
            rec.setdefault("privacy_status", "public")
            verified_ids.add(vid)
            continue
        try:
            rows = await ytdlp_runner([f"https://www.youtube.com/watch?v={vid}"], 12.0)
            if not rows:
                continue
            meta = rows[0]
            rec["title"] = (meta.get("title") or rec.get("title") or "").strip()
            rec["channel_title"] = (
                meta.get("channel") or meta.get("uploader") or rec.get("channel_title") or ""
            ).strip()
            rec["description"] = (meta.get("description") or "").strip()[:360]
            rec["raw_published_at"] = (
                meta.get("timestamp")
                or meta.get("release_timestamp")
                or meta.get("upload_date")
                or rec.get("raw_published_at")
            )
            dur = meta.get("duration")
            rec["duration_sec"] = int(dur) if isinstance(dur, (int, float)) else None
            avail = (meta.get("availability") or "public").lower()
            rec["privacy_status"] = "public" if avail in ("public", "") else avail
            rec["is_live"] = bool(meta.get("is_live") or meta.get("live_status") == "is_live")
            rec["language"] = detect_text_language(
                f"{rec['title']} {rec.get('description', '')}",
                rec.get("language", "en"),
            )
            verified_ids.add(vid)
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                ToolWarning(
                    tool_name="youtube_discovery",
                    channel=f"ytdlp_video:{vid}",
                    message=f"yt-dlp metadata check failed: {type(exc).__name__}",
                )
            )

    return [by_id[vid] for vid in video_ids if vid in by_id], warnings


def _score_video_relevance(video: dict[str, Any], match_terms: list[str]) -> float:
    haystack = f"{video.get('title', '')} {video.get('description', '')} {video.get('channel_title', '')}".lower()
    score = 0.0
    for term in match_terms:
        t = (term or "").strip().lower()
        if t and t in haystack:
            score += 2.0
    dur = video.get("duration_sec") or 120
    if 20 <= dur <= 180:
        score += 1.0
    return score


async def _analyze_top_youtube_video_with_gemini(
    *,
    youtube_url: str,
    video_title: str,
    published_at_iso: str,
    station: Any,
    fence: TemporalFence,
    sqlite_repo: Any | None,
    v1_client: Any | None,
    subagent_model: str,
) -> tuple[str | None, ToolWarning | None]:
    """Pass ONLY the top-1 short public YouTube URL to ``gemini-4-hydrogen`` multimodal video."""
    station_name = _station_attr(station, "name", "Station")
    city = _station_attr(station, "city", "Karnataka")
    fingerprint = json.dumps(
        {"youtube_url": youtube_url, "station": station_name, "city": city},
        sort_keys=True,
    )
    cache_key = compute_tool_cache_key("youtube_video_analysis", fingerprint, fence)
    cached = _read_cache(sqlite_repo, cache_key)
    if cached is not None and isinstance(cached.get("analysis_text"), str):
        return cached["analysis_text"], None

    if v1_client is None:
        return (
            None,
            ToolWarning(
                tool_name="youtube_video_analysis",
                channel="gemini_multimodal",
                message="GEMINI_API_KEY not configured; skipped live multimodal video inspection.",
            ),
        )

    prompt_text = (
        f"Inspect this Karnataka news broadcast ({video_title}, published {published_at_iso}). "
        f"Target station: {station_name}, {city}. "
        "Extract: (1) exact location/ward/industrial area mentioned in audio, chyrons, or visuals "
        "(comprehending Kannada and/or English), (2) visible emission type (black smoke, white mist/fog, "
        "firecrackers, garbage fire, construction dust, industrial stack), (3) key video timestamps (MM:SS), "
        "and (4) whether it corroborates an air-quality spike around the target station."
    )
    input_blocks = [
        {
            "type": "video",
            "uri": youtube_url,
            "mime_type": "video/mp4",
        },
        {
            "type": "text",
            "text": prompt_text,
        },
    ]
    gen_cfg = {
        "thinking_level": "medium",
        "max_output_tokens": 32768,
    }

    try:
        if hasattr(v1_client, "aio") and hasattr(v1_client.aio, "interactions"):
            interaction = await v1_client.aio.interactions.create(
                model=subagent_model,
                input=input_blocks,
                generation_config=gen_cfg,
            )
        else:
            interaction = await asyncio.to_thread(
                v1_client.interactions.create,
                model=subagent_model,
                input=input_blocks,
                generation_config=gen_cfg,
            )
        analysis_text = (getattr(interaction, "output_text", None) or "").strip()
        if analysis_text:
            _write_cache(
                sqlite_repo,
                cache_key=cache_key,
                tool_name="youtube_video_analysis",
                query_fingerprint=fingerprint,
                fence=fence,
                payload={"analysis_text": analysis_text, "youtube_url": youtube_url},
            )
            return analysis_text, None
        return None, None
    except Exception as exc:  # noqa: BLE001
        return (
            None,
            ToolWarning(
                tool_name="youtube_video_analysis",
                channel="gemini_multimodal",
                message=f"Multimodal YouTube inspection failed: {type(exc).__name__}",
            ),
        )


async def discover_and_analyze_youtube(
    *,
    fence: TemporalFence,
    station: Any,
    focus_queries_en: list[str] | None = None,
    focus_queries_kn: list[str] | None = None,
    regional_rss_feeds: list[Any] | None = None,
    sqlite_repo: Any | None = None,
    youtube_api_key: str | None = None,
    v1_client: Any | None = None,
    subagent_model: str = "gemini-4-hydrogen",
    max_duration_sec: int = 240,
    http_client: httpx.AsyncClient | None = None,
    ytdlp_runner: Any | None = None,
    citation_prefix: str = "CY",
) -> dict[str, Any]:
    """Quota-safe multilingual YouTube discovery, temporal/duration gating & top-1 video inspection."""
    if youtube_api_key is None:
        try:
            from app.config import get_settings

            youtube_api_key = get_settings().YOUTUBE_API_KEY
        except (ImportError, AttributeError, OSError, ValueError):
            youtube_api_key = ""

    station_id = _station_attr(station, "station_id", "unknown")
    station_name = _station_attr(station, "name", "Station")
    city = _station_attr(station, "city", "Bengaluru")
    aliases = _station_attr(station, "local_search_aliases", {}) or {}
    en_aliases = list(aliases.get("en") or [station_name, city])
    hi_aliases = list(aliases.get("hi") or [])
    kn_aliases = list(aliases.get("kn") or [])
    has_hindi = bool(hi_aliases)
    local_lang = "hi" if has_hindi else "kn"

    en_query = (
        focus_queries_en[0].strip()
        if focus_queries_en and focus_queries_en[0].strip()
        else f"{en_aliases[0]} {city} air pollution smoke fire news"
    )
    if has_hindi:
        hi_alias = hi_aliases[0] if hi_aliases else city
        kn_query = (
            focus_queries_kn[0].strip()
            if focus_queries_kn and focus_queries_kn[0].strip()
            else f"{hi_alias} वायु प्रदूषण धुआं आग समाचार"
        )
    else:
        kn_alias = kn_aliases[0] if kn_aliases else city
        kn_query = (
            focus_queries_kn[0].strip()
            if focus_queries_kn and focus_queries_kn[0].strip()
            else f"{kn_alias} ವಾಯು ಮಾಲಿನ್ಯ ಹೊಗೆ ಬೆಂಕಿ ಸುದ್ದಿ"
        )
    match_terms = (
        en_aliases
        + hi_aliases
        + kn_aliases
        + ["pollution", "smoke", "fire", "ವಾಯು ಮಾಲಿನ್ಯ", "ಹೊಗೆ", "ಬೆಂಕಿ", "प्रदूषण", "धुआं"]
    )

    fingerprint = json.dumps(
        {
            "station_id": station_id,
            "en_query": en_query,
            "kn_query": kn_query,
            "max_duration_sec": max_duration_sec,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    discovery_cache_key = compute_tool_cache_key("youtube_discovery", fingerprint, fence)
    cached_discovery = _read_cache(sqlite_repo, discovery_cache_key)

    runner = ytdlp_runner or _run_ytdlp_json
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(
        headers={"User-Agent": "KarnatakaAQInvestigator/1.0"},
        timeout=8.0,
    )

    warnings: list[ToolWarning] = []
    temporal_dropped_count = 0
    duration_dropped_count = 0

    try:
        if cached_discovery is not None and isinstance(cached_discovery.get("gated_videos"), list):
            # Re-verify cached videos against active TemporalFence & duration gate
            gated_videos: list[dict[str, Any]] = []
            for vid_item in cached_discovery["gated_videos"]:
                allowed, norm_iso, _ = fence.evaluate_timestamp(vid_item.get("published_at"))
                dur = vid_item.get("duration_sec")
                if not allowed or norm_iso is None:
                    temporal_dropped_count += 1
                    continue
                if not isinstance(dur, (int, float)) or dur <= 0 or dur > max_duration_sec:
                    duration_dropped_count += 1
                    continue
                copy_item = dict(vid_item)
                copy_item["published_at"] = norm_iso
                gated_videos.append(copy_item)
            temporal_dropped_count += int(cached_discovery.get("temporal_dropped_count", 0))
            duration_dropped_count += int(cached_discovery.get("duration_dropped_count", 0))
            warning_strings = list(cached_discovery.get("warnings", []))
        else:
            ytdlp_task = _discover_via_ytdlp_search(
                [(en_query, "en"), (kn_query, local_lang)],
                runner,
            )
            web_atom_task = _discover_via_site_search_and_atom(
                en_query,
                kn_query,
                regional_rss_feeds or [],
                match_terms,
                fence,
                client,
            )
            (ytdlp_cands, ytdlp_warns), (web_cands, web_warns) = await asyncio.gather(
                ytdlp_task,
                web_atom_task,
            )
            warnings.extend(ytdlp_warns)
            warnings.extend(web_warns)

            verified_cands, meta_warns = await _verify_videos_metadata(
                ytdlp_cands + web_cands,
                youtube_api_key or "",
                client,
                runner,
            )
            warnings.extend(meta_warns)

            gated_videos = []
            for vid_rec in verified_cands:
                if vid_rec.get("privacy_status", "public") != "public" or vid_rec.get("is_live"):
                    duration_dropped_count += 1
                    continue
                allowed, norm_iso, _ = fence.evaluate_timestamp(vid_rec.get("raw_published_at"))
                if not allowed or norm_iso is None:
                    temporal_dropped_count += 1
                    continue
                dur = vid_rec.get("duration_sec")
                if not isinstance(dur, (int, float)) or dur <= 0 or dur > max_duration_sec:
                    duration_dropped_count += 1
                    continue
                gated_videos.append(
                    {
                        "video_id": vid_rec["video_id"],
                        "url": f"https://www.youtube.com/watch?v={vid_rec['video_id']}",
                        "title": vid_rec["title"],
                        "channel_title": vid_rec.get("channel_title", ""),
                        "description": vid_rec.get("description", ""),
                        "published_at": norm_iso,
                        "duration_sec": int(dur),
                        "language": vid_rec.get("language", "en"),
                        "relevance_score": _score_video_relevance(vid_rec, match_terms),
                    }
                )

            gated_videos.sort(key=lambda item: item["relevance_score"], reverse=True)
            warning_strings = [w.to_display_str() for w in warnings]
            _write_cache(
                sqlite_repo,
                cache_key=discovery_cache_key,
                tool_name="youtube_discovery",
                query_fingerprint=fingerprint,
                fence=fence,
                payload={
                    "gated_videos": gated_videos,
                    "temporal_dropped_count": temporal_dropped_count,
                    "duration_dropped_count": duration_dropped_count,
                    "warnings": warning_strings,
                },
            )

        # Top-1 short public clip multimodal analysis via gemini-4-hydrogen
        analyzed_video: dict[str, Any] | None = None
        citations: list[dict[str, Any]] = []

        if gated_videos:
            top_clip = gated_videos[0]
            analysis_text, analysis_warn = await _analyze_top_youtube_video_with_gemini(
                youtube_url=top_clip["url"],
                video_title=top_clip["title"],
                published_at_iso=top_clip["published_at"],
                station=station,
                fence=fence,
                sqlite_repo=sqlite_repo,
                v1_client=v1_client,
                subagent_model=subagent_model,
            )
            if analysis_warn is not None:
                warning_strings.append(analysis_warn.to_display_str())

            snippet_text = (
                analysis_text[:400]
                if analysis_text
                else (
                    f"{top_clip['title']} ({top_clip['duration_sec']}s broadcast on "
                    f"{top_clip.get('channel_title') or 'YouTube'})"
                )[:360]
            )
            analyzed_video = {
                **top_clip,
                "multimodal_analysis": analysis_text,
            }
            citations.append(
                {
                    "citation_id": f"{citation_prefix}1",
                    "source_type": "youtube_video",
                    "title": top_clip["title"],
                    "url": top_clip["url"],
                    "published_at": top_clip["published_at"],
                    "language": top_clip["language"],
                    "snippet": snippet_text,
                    "spatial_relevance": f"Top verified <= {max_duration_sec}s broadcast clip near {station_name}",
                }
            )

        return {
            "citations": citations,
            "analyzed_video": analyzed_video,
            "candidate_count": len(gated_videos),
            "temporal_dropped_count": temporal_dropped_count,
            "duration_dropped_count": duration_dropped_count,
            "warnings": warning_strings,
            "queries_executed": {"en": [en_query], "kn": [kn_query]},
        }
    finally:
        if owns_client:
            await client.aclose()
