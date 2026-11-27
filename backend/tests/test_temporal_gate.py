"""Unit tests for Slice A1: Deterministic TemporalFence, EN+KN media/YouTube tools, and <= T isolation.

Verifies:
- ``AC-05``: 100% blocking of ``> T`` (including ``T + 12h``), unparsed, and same-day date-only items
  in ``strict_replay`` across ``TemporalFence``, web/news/RSS, YouTube, telemetry, spatial, and precedents.
- ``AC-04``: English + Kannada multilingual corroboration preserving Kannada script titles & provenance,
  HTML metadata publication-date extraction, and top-1 ``<= 240s`` YouTube multimodal video input.
- ``FR-HIST-03`` / ``EX-08``: Precedent lookup capping on-the-fly uncataloged historical research to ``<= 2``
  and labeling inconclusive matches ``"Unattributed (Historical)"``.
- ``NFR-REL-01`` / ``EX-04``: Graceful per-channel ``ToolWarning`` fault isolation on HTTP/subprocess errors.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import duckdb
import httpx
import pytest

from app.db.duckdb_repo import DuckDBRepo
from app.db.registry import RegionRegistry
from app.db.sqlite_repo import SQLiteRepo
from app.schemas import MapCenter, RegionConfig, StationMetadata
from app.tools.precedent_tools import search_precedent_casebook
from app.tools.spatial_weather_tools import analyze_spatial_neighbors_and_wind
from app.tools.telemetry_tools import inspect_measurement_integrity
from app.tools.temporal_gate import (
    TemporalFence,
    extract_html_published_at,
    format_utc_iso,
)
from app.tools.web_news_tools import search_multilingual_web_news
from app.tools.youtube_tools import (
    discover_and_analyze_youtube,
    parse_iso8601_duration_seconds,
)

ANCHOR_ISO = "2025-11-14T02:00:00Z"
ANCHOR_DT = datetime(2025, 11, 14, 2, 0, 0, tzinfo=UTC)


def _sample_peenya_station() -> StationMetadata:
    return StationMetadata(
        station_id="ka_blr_peenya",
        name="Peenya",
        city="Bengaluru",
        district="Bengaluru Urban",
        lat=13.0270,
        lon=77.4940,
        zone_type="industrial",
        tier="core",
        authority="KSPCB Regional Office - Peenya",
        local_search_aliases={
            "en": ["Peenya", "Peenya Industrial Area", "Bengaluru"],
            "kn": ["ಪೀಣ್ಯ", "ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶ", "ಬೆಂಗಳೂರು"],
        },
    )


def _sample_neighbor_station() -> StationMetadata:
    return StationMetadata(
        station_id="ka_blr_sanegurava",
        name="Sanegurava Halli",
        city="Bengaluru",
        district="Bengaluru Urban",
        lat=12.9910,
        lon=77.5450,
        zone_type="residential",
        tier="core",
        authority="KSPCB Bengaluru",
        local_search_aliases={"en": ["Sanegurava Halli"], "kn": ["ಸಾಣೆಗುರವನಹಳ್ಳಿ"]},
    )


# ---------------------------------------------------------------------------
# 1. TemporalFence Mode Invariants & AC-05 Publication-Date Gate
# ---------------------------------------------------------------------------


def test_temporal_fence_modes_and_strict_replay_override_lock() -> None:
    # past_date default [T - 48h, T + 7d]
    past = TemporalFence.build("past_date", ANCHOR_ISO)
    assert past.window_start_ts == ANCHOR_DT - timedelta(hours=48)
    assert past.window_end_ts == ANCHOR_DT + timedelta(days=7)
    assert past.allow_builtin_google_search is False
    assert past.allow_live_publisher_rss is False

    # past_date user override allowed
    custom_past = TemporalFence.build(
        "past_date",
        ANCHOR_ISO,
        window_start_ts="2025-11-13T00:00:00Z",
        window_end_ts="2025-11-16T00:00:00Z",
    )
    assert format_utc_iso(custom_past.window_start_ts) == "2025-11-13T00:00:00Z"
    assert format_utc_iso(custom_past.window_end_ts) == "2025-11-16T00:00:00Z"

    # strict_replay forcibly locks window_end_ts == anchor_ts even if caller passes T + 7d
    replay = TemporalFence.build(
        "strict_replay",
        ANCHOR_ISO,
        window_end_ts="2025-11-21T02:00:00Z",
    )
    assert replay.window_end_ts == ANCHOR_DT
    assert replay.allow_builtin_google_search is False
    assert replay.allow_live_publisher_rss is False

    # Direct constructor also enforces strict_replay invariants
    direct = TemporalFence(
        operating_mode="strict_replay",
        anchor_ts=ANCHOR_DT,
        window_start_ts=ANCHOR_DT - timedelta(hours=24),
        window_end_ts=ANCHOR_DT + timedelta(hours=12),
        allow_builtin_google_search=True,
        allow_live_publisher_rss=True,
    )
    assert direct.window_end_ts == ANCHOR_DT
    assert direct.allow_builtin_google_search is False
    assert direct.allow_live_publisher_rss is False

    # live mode enables built-in search & live publisher RSS
    now_ref = datetime(2025, 11, 14, 5, 0, 0, tzinfo=UTC)
    live = TemporalFence.build("live", ANCHOR_ISO, now_override=now_ref)
    assert live.allow_builtin_google_search is True
    assert live.allow_live_publisher_rss is True
    assert live.window_end_ts == now_ref


def test_strict_replay_blocks_t_plus_12h_unparsed_and_same_day_date_only() -> None:
    fence = TemporalFence.build("strict_replay", ANCHOR_ISO)

    # T - 1h exact UTC -> allowed
    assert fence.allows("2025-11-14T01:00:00Z") is True
    # Exact T in IST (+05:30 -> 07:30 IST == 02:00 UTC) -> allowed
    assert fence.allows("2025-11-14T07:30:00+05:30") is True
    # T + 1 second -> blocked
    assert fence.allows("2025-11-14T02:00:01Z") is False
    # T + 12 hours (AC-05 post-incident coverage) -> blocked 100%
    assert fence.allows("2025-11-14T14:00:00Z") is False
    assert fence.allows("Fri, 14 Nov 2025 14:00:00 GMT") is False
    assert fence.allows("20251114140000") is False  # GDELT T + 12h

    # Missing or unparseable timestamps -> blocked 100%
    assert fence.allows(None) is False
    assert fence.allows("") is False
    assert fence.allows("not-a-valid-date") is False

    # Same-day date-only on day T ("2025-11-14" or yt-dlp "20251114") -> conservatively rejected!
    allowed_iso, _, reason_iso = fence.evaluate_timestamp("2025-11-14")
    assert allowed_iso is False
    assert "strict_replay" in reason_iso
    assert fence.allows("20251114") is False
    assert fence.allows("Nov 14, 2025") is False

    # Prior-day date-only ("2025-11-13", within [T-72h, T]) -> allowed safely (23:59:59Z < T)
    assert fence.allows("2025-11-13") is True
    assert fence.allows("20251113") is True


def test_html_published_at_priority_order() -> None:
    # 1. Meta property article:published_time wins over JSON-LD and <time>
    html_meta = """
    <html><head>
      <meta property="article:published_time" content="2025-11-14T01:15:00Z" />
      <script type="application/ld+json">{"datePublished": "2025-11-14T14:00:00Z"}</script>
    </head><body><time datetime="2025-11-14T18:00:00Z"></time></body></html>
    """
    ts1 = extract_html_published_at(html_meta)
    assert ts1 is not None
    assert format_utc_iso(ts1.dt_utc) == "2025-11-14T01:15:00Z"
    assert ts1.is_date_only is False

    # 2. JSON-LD datePublished wins over <time>
    html_ld = """
    <html><head>
      <script type="application/ld+json">
        {"@context": "https://schema.org", "@graph": [{"datePublished": "2025-11-14T06:45:00+05:30"}]}
      </script>
    </head><body><time datetime="2025-11-14T18:00:00Z"></time></body></html>
    """
    ts2 = extract_html_published_at(html_ld)
    assert ts2 is not None
    assert format_utc_iso(ts2.dt_utc) == "2025-11-14T01:15:00Z"

    # 3. <time datetime> fallback
    html_time = '<html><body><article><time datetime="2025-11-14T14:00:00Z">Later</time></article></body></html>'
    ts3 = extract_html_published_at(html_time)
    assert ts3 is not None
    assert format_utc_iso(ts3.dt_utc) == "2025-11-14T14:00:00Z"


# ---------------------------------------------------------------------------
# 2. Multilingual Web/News/RSS Tool Tests (AC-04, AC-05, NFR-REL-01)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web_news_strict_replay_vs_past_date_and_kannada_provenance() -> None:
    sqlite_repo = SQLiteRepo(":memory:")
    station = _sample_peenya_station()
    live_feeds = [
        {
            "feed_id": "prajavani_karnataka",
            "name": "Prajavani",
            "lang": "kn",
            "kind": "rss",
            "url": "https://www.prajavani.net/karnataka/feed",
        }
    ]
    live_rss_hit = {"called": False}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "prajavani.net/karnataka/feed" in url:
            live_rss_hit["called"] = True
            return httpx.Response(200, text="<rss><channel></channel></rss>")

        if "customsearch.googleapis.com" in url:
            # Return one date-only same-day item (needs HTML check) + one civic notice
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "title": "KSPCB Inspection Notice — Peenya Phase II",
                            "link": "https://kspcb.karnataka.gov.in/notices/peenya-20251114",
                            "snippet": "Nov 14, 2025 ... Boiler stack inspection in Peenya.",
                        },
                        {
                            "title": "Post-incident afternoon report (T + 12h)",
                            "link": "https://example.com/news/peenya-afternoon-report",
                            "snippet": "Nov 14, 2025 ... Follow-up report published at 14:00 UTC.",
                        },
                    ]
                },
            )

        if "kspcb.karnataka.gov.in/notices/peenya-20251114" in url:
            # Exact meta timestamp at T - 45m -> allowed in strict_replay
            return httpx.Response(
                200,
                text='<meta property="article:published_time" content="2025-11-14T01:15:00Z">',
            )

        if "example.com/news/peenya-afternoon-report" in url:
            # Exact meta timestamp at T + 12h -> MUST BE BLOCKED in strict_replay, ALLOWED in past_date
            return httpx.Response(
                200,
                text='<meta property="article:published_time" content="2025-11-14T14:00:00Z">',
            )

        if "news.google.com/rss/search" in url:
            qs = parse_qs(urlparse(url).query)
            hl = (qs.get("hl") or ["en-IN"])[0]
            if hl == "kn":
                rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
                <rss version="2.0"><channel>
                  <item>
                    <title>ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ರಾತ್ರಿ ದಟ್ಟ ಹೊಗೆ ಪತ್ತೆ</title>
                    <link>https://prajavani.example.com/peenya-night-smoke</link>
                    <pubDate>Fri, 14 Nov 2025 01:30:00 GMT</pubDate>
                    <description>ಪೀಣ್ಯ ವಾರ್ಡ್ ಬಳಿ ವಾಯು ಮಾಲಿನ್ಯ ಹೆಚ್ಚಳ.</description>
                  </item>
                  <item>
                    <title>ಪೀಣ್ಯ ವರದಿ ಸಂಜೆ (T+12h Kannada)</title>
                    <link>https://prajavani.example.com/peenya-evening-t12h</link>
                    <pubDate>Fri, 14 Nov 2025 14:00:00 GMT</pubDate>
                    <description>ಸಂಜೆ ವರದಿ.</description>
                  </item>
                </channel></rss>"""
                return httpx.Response(200, text=rss_xml)
            return httpx.Response(200, text="<rss version='2.0'><channel></channel></rss>")

        if "api.gdeltproject.org" in url:
            # Simulate partial-source outage (HTTP 503) to prove NFR-REL-01 resilience!
            return httpx.Response(503, text="Service Unavailable")

        return httpx.Response(404, text="Not found")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
        # 1. Run in past_date mode FIRST so T+12h items are cached under past_date
        past_fence = TemporalFence.build("past_date", ANCHOR_ISO)
        past_res = await search_multilingual_web_news(
            fence=past_fence,
            station=station,
            regional_rss_feeds=live_feeds,
            sqlite_repo=sqlite_repo,
            cse_api_key="test-cse-key",
            cse_cx="test-cx",
            http_client=mock_client,
        )
        assert live_rss_hit["called"] is False
        past_urls = {c["url"] for c in past_res["citations"]}
        assert "https://example.com/news/peenya-afternoon-report" in past_urls
        assert "https://prajavani.example.com/peenya-evening-t12h" in past_urls

        # 2. Now run in strict_replay at T -> ZERO T+12h items may leak (even with cache warm!)
        strict_fence = TemporalFence.build("strict_replay", ANCHOR_ISO)
        strict_res = await search_multilingual_web_news(
            fence=strict_fence,
            station=station,
            regional_rss_feeds=live_feeds,
            sqlite_repo=sqlite_repo,
            cse_api_key="test-cse-key",
            cse_cx="test-cx",
            http_client=mock_client,
        )

    assert live_rss_hit["called"] is False
    strict_citations = strict_res["citations"]
    strict_urls = {c["url"] for c in strict_citations}

    # Both T+12h items (English & Kannada) MUST be blocked 100%
    assert "https://example.com/news/peenya-afternoon-report" not in strict_urls
    assert "https://prajavani.example.com/peenya-evening-t12h" not in strict_urls
    assert strict_res["temporal_dropped_count"] >= 2

    # Both <= T items (civic notice at 01:15Z + Kannada news at 01:30Z) MUST be kept with provenance
    assert "https://kspcb.karnataka.gov.in/notices/peenya-20251114" in strict_urls
    assert "https://prajavani.example.com/peenya-night-smoke" in strict_urls

    kn_cit = next(c for c in strict_citations if c["language"] == "kn")
    assert "ಪೀಣ್ಯ" in kn_cit["title"]
    assert kn_cit["published_at"] <= ANCHOR_ISO

    civic_cit = next(c for c in strict_citations if c["source_type"] == "civic_notice")
    assert civic_cit["published_at"] == "2025-11-14T01:15:00Z"

    # NFR-REL-01: GDELT 503 recorded as structured warning without crashing
    assert any("gdelt_doc_v2" in w for w in strict_res["warnings"])


# ---------------------------------------------------------------------------
# 3. Quota-Safe YouTube Discovery, <= T & <= 240s Gate, Top-1 Multimodal Video
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_youtube_quota_safe_discovery_strict_gate_and_top1_multimodal() -> None:
    assert parse_iso8601_duration_seconds("PT2M35S") == 155
    assert parse_iso8601_duration_seconds("PT1H2M") == 3720

    sqlite_repo = SQLiteRepo(":memory:")
    station = _sample_peenya_station()
    strict_fence = TemporalFence.build("strict_replay", ANCHOR_ISO)

    # Mock yt-dlp flat-playlist returning 3 videos:
    # 1. Valid <= T (01:20Z) & 145s Kannada broadcast clip
    # 2. T + 12h (14:00Z) clip -> must be blocked by TemporalFence
    # 3. Valid <= T (01:00Z) but 480s (> 240s) -> must be blocked by duration gate
    async def fake_ytdlp_runner(args: list[str], timeout_sec: float = 12.0) -> list[dict[str, Any]]:
        joined = " ".join(args)
        if "--flat-playlist" in joined and "ಪೀಣ್ಯ" in joined:
            return [
                {"id": "VidKnValid1", "title": "ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ಹೊಗೆ | TV9 Kannada"},
                {"id": "VidAfterT12", "title": "Peenya Smoke Followup Evening T+12h"},
                {"id": "VidTooLong9", "title": "Peenya Full Debate 8 Mins"},
            ]
        return []

    videos_api_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "googleapis.com/youtube/v3/videos" in url:
            videos_api_calls.append(url)
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "VidKnValid1",
                            "snippet": {
                                "title": "ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ಹೊಗೆ | TV9 Kannada",
                                "channelTitle": "TV9 Kannada",
                                "description": "Black smoke near Peenya industrial estate at night.",
                                "publishedAt": "2025-11-14T01:20:00Z",
                                "liveBroadcastContent": "none",
                            },
                            "contentDetails": {"duration": "PT2M25S"},
                            "status": {"privacyStatus": "public"},
                        },
                        {
                            "id": "VidAfterT12",
                            "snippet": {
                                "title": "Peenya Smoke Followup Evening T+12h",
                                "channelTitle": "News Channel",
                                "publishedAt": "2025-11-14T14:00:00Z",
                                "liveBroadcastContent": "none",
                            },
                            "contentDetails": {"duration": "PT1M50S"},
                            "status": {"privacyStatus": "public"},
                        },
                        {
                            "id": "VidTooLong9",
                            "snippet": {
                                "title": "Peenya Full Debate 8 Mins",
                                "channelTitle": "News Channel",
                                "publishedAt": "2025-11-14T01:00:00Z",
                                "liveBroadcastContent": "none",
                            },
                            "contentDetails": {"duration": "PT8M00S"},
                            "status": {"privacyStatus": "public"},
                        },
                    ]
                },
            )
        if "news.google.com/rss/search" in url:
            return httpx.Response(200, text="<rss version='2.0'><channel></channel></rss>")
        return httpx.Response(404)

    gemini_calls: list[dict[str, Any]] = []

    class FakeInteractions:
        def create(self, **kwargs: Any) -> Any:
            gemini_calls.append(kwargs)

            class _Resp:
                output_text = (
                    "00:18 Peenya Phase-2 industrial area chyron in Kannada; thick dark plume "
                    "rising from factory lane before 07:00 IST."
                )

            return _Resp()

    class FakeV1Client:
        interactions = FakeInteractions()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
        res = await discover_and_analyze_youtube(
            fence=strict_fence,
            station=station,
            sqlite_repo=sqlite_repo,
            youtube_api_key="yt-test-key",
            v1_client=FakeV1Client(),
            subagent_model="gemini-4-hydrogen",
            http_client=mock_client,
            ytdlp_runner=fake_ytdlp_runner,
        )

    # Exactly 1 batched 1-unit videos.list call (never 100-unit search.list)
    assert len(videos_api_calls) == 1
    assert "search" not in videos_api_calls[0]

    # T + 12h dropped by temporal gate; 8-min clip dropped by <= 240s duration gate
    assert res["temporal_dropped_count"] == 1
    assert res["duration_dropped_count"] == 1
    assert res["candidate_count"] == 1
    assert len(res["citations"]) == 1

    cit = res["citations"][0]
    assert cit["url"] == "https://www.youtube.com/watch?v=VidKnValid1"
    assert cit["published_at"] == "2025-11-14T01:20:00Z"
    assert cit["language"] == "kn"
    assert "ಪೀಣ್ಯ" in cit["title"]

    # Verify exact Gemini 4 multimodal video input block & zero deprecated parameters
    assert len(gemini_calls) == 1
    call_kw = gemini_calls[0]
    assert call_kw["model"] == "gemini-4-hydrogen"
    assert call_kw["input"][0] == {
        "type": "video",
        "uri": "https://www.youtube.com/watch?v=VidKnValid1",
        "mime_type": "video/mp4",
    }
    for forbidden in ("temperature", "top_p", "top_k", "thinking_budget"):
        assert forbidden not in call_kw.get("generation_config", {})


# ---------------------------------------------------------------------------
# 4. Telemetry, Spatial & Precedent Tools <= T Isolation & FR-HIST-03 Cap
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_telemetry_spatial_and_precedent_strict_replay_and_uncataloged_cap(
    tmp_path: Path,
) -> None:
    telemetry_pq = tmp_path / "telemetry.parquet"
    anomalies_pq = tmp_path / "anomalies.parquet"

    conn = duckdb.connect(":memory:")
    conn.execute("SET TimeZone = 'UTC';")
    # Insert Peenya & Sanegurava Halli rows BEFORE T (01:00Z, 02:00Z) and AFTER T (T + 12h = 14:00Z)
    conn.execute(
        f"""
        COPY (
            SELECT * FROM (VALUES
                ('ka_blr_peenya', TIMESTAMPTZ '2025-11-14 01:00:00+00', 180.0, 240.0, 48.0, 22.0, 1.8, 18.0, 21.0, 62.0, 2.8, 290.0, 0.0, 350.0, 'ok', 'seeded_golden', 45.0, 16.0),
                ('ka_blr_peenya', TIMESTAMPTZ '2025-11-14 02:00:00+00', 248.4, 318.0, 58.2, 31.4, 2.15, 19.0, 20.4, 64.0, 2.9, 292.0, 0.0, 340.0, 'ok', 'seeded_golden', 46.0, 18.5),
                ('ka_blr_peenya', TIMESTAMPTZ '2025-11-14 14:00:00+00', 999.0, 999.0, 90.0, 80.0, 5.0, 30.0, 25.0, 50.0, 3.0, 290.0, 0.0, 600.0, 'saturated', 'seeded_golden', 46.0, 18.5),
                ('ka_blr_sanegurava', TIMESTAMPTZ '2025-11-14 02:00:00+00', 36.0, 68.0, 21.0, 6.0, 0.7, 24.0, 20.6, 63.0, 2.7, 292.0, 0.0, 360.0, 'ok', 'seeded_golden', 38.0, 14.0),
                ('ka_blr_sanegurava', TIMESTAMPTZ '2025-11-14 14:00:00+00', 310.0, 400.0, 70.0, 30.0, 2.4, 20.0, 25.0, 50.0, 2.7, 292.0, 0.0, 500.0, 'ok', 'seeded_golden', 38.0, 14.0)
            ) AS t(
                station_id, ts, pm25, pm10, no2, so2, co, o3,
                temp_c, rh_pct, wind_speed_ms, wind_dir_deg, precip_mm, blh_m,
                sensor_status, data_source, baseline_pm25_median, baseline_pm25_iqr
            )
        ) TO '{telemetry_pq}' (FORMAT PARQUET);
        """
    )

    # Seed 4 historical uncataloged anomalies (< T - 24h) + 1 future anomaly (T + 12h)
    conn.execute(
        f"""
        COPY (
            SELECT * FROM (VALUES
                ('anom_hist_1', 'ka_blr_peenya', 'pm25', TIMESTAMPTZ '2025-10-01 01:00:00+00', TIMESTAMPTZ '2025-10-01 02:00:00+00', TIMESTAMPTZ '2025-10-01 05:00:00+00', 4, 210.0, 44.0, 7.1, 0.95, 'extreme', 'rolling_seasonal_mad', 0.76, 66.0, 2.5, 288.0, 240.0, '[]'),
                ('anom_hist_2', 'ka_blr_peenya', 'pm25', TIMESTAMPTZ '2025-09-15 01:00:00+00', TIMESTAMPTZ '2025-09-15 02:00:00+00', TIMESTAMPTZ '2025-09-15 05:00:00+00', 4, 195.0, 44.0, 6.4, 0.92, 'high', 'rolling_seasonal_mad', 0.74, 68.0, 2.2, 290.0, 230.0, '[]'),
                ('anom_hist_3', 'ka_blr_peenya', 'pm25', TIMESTAMPTZ '2025-08-10 01:00:00+00', TIMESTAMPTZ '2025-08-10 02:00:00+00', TIMESTAMPTZ '2025-08-10 05:00:00+00', 4, 185.0, 44.0, 6.0, 0.90, 'high', 'rolling_seasonal_mad', 0.72, 70.0, 2.0, 285.0, 220.0, '[]'),
                ('anom_hist_4', 'ka_blr_peenya', 'pm25', TIMESTAMPTZ '2025-07-05 01:00:00+00', TIMESTAMPTZ '2025-07-05 02:00:00+00', TIMESTAMPTZ '2025-07-05 05:00:00+00', 4, 175.0, 44.0, 5.8, 0.88, 'high', 'rolling_seasonal_mad', 0.70, 72.0, 2.1, 280.0, 210.0, '[]'),
                ('anom_future_t12', 'ka_blr_peenya', 'pm25', TIMESTAMPTZ '2025-11-14 13:00:00+00', TIMESTAMPTZ '2025-11-14 14:00:00+00', TIMESTAMPTZ '2025-11-14 16:00:00+00', 3, 999.0, 46.0, 12.0, 0.99, 'extreme', 'rolling_seasonal_mad', 1.0, 50.0, 3.0, 290.0, 600.0, '[]')
            ) AS a(
                anomaly_id, station_id, pollutant, onset_ts, peak_ts, end_ts, duration_hours,
                peak_value, baseline_value, z_score, anomaly_probability, severity, detector_source,
                pm25_pm10_ratio, rh_at_peak, wind_speed_at_peak, wind_dir_at_peak, blh_at_peak, pre_sanity_flags
            )
        ) TO '{anomalies_pq}' (FORMAT PARQUET);
        """
    )
    conn.close()

    duck_repo = DuckDBRepo(telemetry_pq, anomalies_pq)
    sqlite_repo = SQLiteRepo(":memory:")
    peenya = _sample_peenya_station()
    sanegurava = _sample_neighbor_station()
    reg = RegionRegistry.from_region_config(
        RegionConfig(
            region_id="karnataka",
            display_name="Karnataka Test",
            default_center=MapCenter(lat=13.0, lon=77.5, zoom=10),
            stations=[peenya, sanegurava],
        )
    )

    # Seed one valid curated precedent (< T) and one future precedent (T + 12h)
    sqlite_repo.upsert_precedent(
        {
            "precedent_id": "prec_valid_2024",
            "station_id": "ka_blr_peenya",
            "zone_type": "industrial",
            "episode_ts": "2024-11-10T02:00:00Z",
            "peak_value": 235.0,
            "pm25_pm10_ratio": 0.77,
            "rh_pct": 65.0,
            "wind_speed_ms": 2.6,
            "wind_dir_deg": 290.0,
            "blh_m": 310.0,
            "season": "postmonsoon_festive",
            "hour_of_day": 2,
            "signature_tags": ["high_pm25_pm10_ratio"],
            "approximate_cause_title": "Approximate Cause: Peenya Nocturnal Boiler Plume",
            "approximate_cause_summary": "Corroborated industrial stack emission.",
            "dominant_hypothesis": "localized_upwind_source",
            "citations": [
                {
                    "citation_id": "C_FUTURE",
                    "source_type": "news",
                    "title": "Retrospective 2025-11-14T14:00Z citation",
                    "url": "https://example.com/retro-t12h",
                    "published_at": "2025-11-14T14:00:00Z",
                    "language": "en",
                    "snippet": "Should be stripped in strict_replay!",
                }
            ],
            "provenance_tier": "curated",
        }
    )
    sqlite_repo.upsert_precedent(
        {
            "precedent_id": "prec_future_t12h",
            "station_id": "ka_blr_peenya",
            "zone_type": "industrial",
            "episode_ts": "2025-11-14T14:00:00Z",
            "peak_value": 400.0,
            "season": "postmonsoon_festive",
            "hour_of_day": 14,
            "approximate_cause_title": "Approximate Cause: Future Episode T+12h",
            "approximate_cause_summary": "Must never leak in strict_replay.",
            "dominant_hypothesis": "localized_upwind_source",
            "provenance_tier": "curated",
        }
    )

    strict_fence = TemporalFence.build("strict_replay", ANCHOR_ISO)

    # A. Measurement tool forces window_hours_after=0 and ignores T+12h 999.0 saturated row!
    meas = inspect_measurement_integrity(
        duckdb_repo=duck_repo,
        station=peenya,
        fence=strict_fence,
        window_hours_before=6,
        window_hours_after=12,
    )
    assert meas["window_hours_after"] == 0
    assert meas["peak_value"] == 248.4
    assert meas["is_saturated"] is False
    assert meas["hard_sensor_fault"] is False

    # B. Spatial tool ignores Sanegurava Halli's T+12h spike and sees it clean at T!
    spatial = analyze_spatial_neighbors_and_wind(
        duckdb_repo=duck_repo,
        registry=reg,
        station_id="ka_blr_peenya",
        fence=strict_fence,
    )
    assert spatial["regional_plume_disconfirmed"] is True
    assert spatial["neighbors"][0]["spike_relationship"] == "clean_normal"

    # C. Precedent tool blocks prec_future_t12h, strips > T embedded citation, and caps uncataloged research to 2!
    research_calls: list[TemporalFence] = []

    async def fake_web_research(*, fence: TemporalFence, **kwargs: Any) -> dict[str, Any]:
        research_calls.append(fence)
        return {"citations": [], "temporal_dropped_count": 0, "warnings": []}

    prec_res = await search_precedent_casebook(
        sqlite_repo=sqlite_repo,
        duckdb_repo=duck_repo,
        registry=reg,
        station=peenya,
        fence=strict_fence,
        top_k=5,
        research_uncataloged_matches=True,
        max_uncataloged=5,  # Even if caller passes 5, FR-HIST-03 enforces <= 2!
        web_research_fn=fake_web_research,
    )

    prec_ids = {p["precedent_id"] for p in prec_res["matched_precedents"]}
    assert "prec_future_t12h" not in prec_ids
    assert "uncat_anom_future_t12" not in prec_ids
    assert "prec_valid_2024" in prec_ids

    # Embedded > T citation on prec_valid_2024 was stripped
    valid_prec = next(p for p in prec_res["matched_precedents"] if p["precedent_id"] == "prec_valid_2024")
    assert valid_prec["citations"] == []

    # Exactly 2 uncataloged historical episodes researched (FR-HIST-03) and labeled Unattributed (EX-08)
    assert len(research_calls) == 2
    assert prec_res["uncataloged_researched_count"] == 2
    for rf in research_calls:
        assert rf.window_end_ts <= ANCHOR_DT
    uncat_items = [p for p in prec_res["matched_precedents"] if p["precedent_id"].startswith("uncat_")]
    assert len(uncat_items) == 2
    assert all(p["approximate_cause_title"] == "Unattributed (Historical)" for p in uncat_items)
    assert json.dumps(prec_res)  # JSON-serializable for Gemini function_result

    duck_repo.close()


def test_spatial_lagged_spike_uses_per_row_diurnal_baseline_and_75_floor(tmp_path: Path) -> None:
    """Verify 6h-earlier morning readings (~46 ug/m3) never trigger false lagged_spike at midday."""
    telemetry_pq = tmp_path / "telemetry_diurnal.parquet"
    anomalies_pq = tmp_path / "anomalies_diurnal.parquet"

    conn = duckdb.connect(":memory:")
    conn.execute("SET TimeZone = 'UTC';")
    conn.execute(
        f"""
        COPY (
            SELECT * FROM (VALUES
                ('ka_blr_peenya', TIMESTAMPTZ '2025-11-10 09:00:00+00', 999.0, 62.0, 24.0, 6.0, 0.8, 20.0, 24.0, 54.0, 3.1, 78.0, 0.0, 1120.0, 'saturated', 'seeded_golden', 39.5, 14.0),
                ('ka_blr_sanegurava', TIMESTAMPTZ '2025-11-10 04:00:00+00', 48.0, 82.0, 24.0, 6.0, 0.8, 18.0, 21.0, 66.0, 2.5, 80.0, 0.0, 420.0, 'ok', 'seeded_golden', 46.0, 12.0),
                ('ka_blr_sanegurava', TIMESTAMPTZ '2025-11-10 09:00:00+00', 26.0, 58.0, 18.0, 5.0, 0.6, 24.0, 25.0, 52.0, 3.0, 78.0, 0.0, 1100.0, 'ok', 'seeded_golden', 29.5, 5.5)
            ) AS t(
                station_id, ts, pm25, pm10, no2, so2, co, o3,
                temp_c, rh_pct, wind_speed_ms, wind_dir_deg, precip_mm, blh_m,
                sensor_status, data_source, baseline_pm25_median, baseline_pm25_iqr
            )
        ) TO '{telemetry_pq}' (FORMAT PARQUET);
        """
    )
    conn.close()

    duck_repo = DuckDBRepo(telemetry_pq, anomalies_pq)
    reg = RegionRegistry.from_region_config(
        RegionConfig(
            region_id="karnataka",
            display_name="Karnataka Test",
            default_center=MapCenter(lat=13.0, lon=77.5, zoom=10),
            stations=[_sample_peenya_station(), _sample_neighbor_station()],
        )
    )
    fence = TemporalFence.build("past_date", "2025-11-10T09:00:00Z")
    spatial = analyze_spatial_neighbors_and_wind(
        duckdb_repo=duck_repo,
        registry=reg,
        station_id="ka_blr_peenya",
        fence=fence,
    )

    assert spatial["multi_station_corroborated"] is False
    assert spatial["regional_plume_disconfirmed"] is True
    assert spatial["neighbors"][0]["spike_relationship"] == "clean_normal"
    duck_repo.close()

