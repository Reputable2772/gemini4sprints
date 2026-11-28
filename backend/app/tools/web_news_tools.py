"""Multilingual (English + Kannada) web, news, blog, civic notice & RSS research tools.

Implements ARCHITECTURE.md Section 7.2 with deterministic ``TemporalFence`` enforcement,
SQLite ``tool_cache`` persistence, HTML publication-date metadata extraction, and
per-channel ``ToolWarning`` fault isolation (``NFR-REL-01``, ``AC-04``, ``AC-05``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote_plus, urlparse

import feedparser
import httpx

from app.tools.temporal_gate import (
    ParsedTimestamp,
    TemporalFence,
    ToolWarning,
    compute_tool_cache_key,
    extract_html_published_at,
    format_utc_iso,
    now_utc,
    parse_publication_timestamp,
)

logger = logging.getLogger(__name__)

_KANNADA_CHAR_RE = re.compile(r"[\u0C80-\u0CFF]")
_HINDI_CHAR_RE = re.compile(r"[\u0900-\u097F]")
_CIVIC_DOMAINS = (
    "kspcb.karnataka.gov.in",
    "karnataka.gov.in",
    "bbmp.gov.in",
    "cpcb.nic.in",
    "data.gov.in",
    "parivesh.nic.in",
    "dpcc.delhigovt.nic.in",
    "caqm.nic.in",
    "mcdonline.nic.in",
    "ndmc.gov.in",
    "delhigovt.nic.in",
)
_BLOG_DOMAINS_OR_HINTS = (
    "citizenmatters.in",
    "wordpress.com",
    "medium.com",
    "substack.com",
    "blogspot.",
    "/blog/",
    "/opinion/",
)

DEFAULT_KANNADA_AQ_TERMS = (
    "ವಾಯು ಮಾಲಿನ್ಯ",
    "ಹೊಗೆ",
    "ಬೆಂಕಿ",
    "ಕೈಗಾರಿಕೆ",
)
DEFAULT_HINDI_AQ_TERMS = (
    "वायु प्रदूषण",
    "धुआं",
    "आग",
    "पराली",
    "स्मॉग",
)


def detect_text_language(text: str, fallback: str = "en") -> str:
    """Return ``'kn'`` or ``'hi'`` when Kannada or Devanagari script codepoints are present, else ``fallback``."""
    if text and _KANNADA_CHAR_RE.search(text):
        return "kn"
    if text and _HINDI_CHAR_RE.search(text):
        return "hi"
    return fallback if fallback in ("en", "kn", "hi", "other") else "en"


def classify_citation_source_type(url: str, default_type: str = "news") -> str:
    """Classify URL into canonical ``CitationSourceType``."""
    lowered = (url or "").lower()
    if "youtube.com/watch" in lowered or "youtu.be/" in lowered:
        return "youtube_video"
    if any(dom in lowered for dom in _CIVIC_DOMAINS):
        return "civic_notice"
    if any(hint in lowered for hint in _BLOG_DOMAINS_OR_HINTS):
        return "blog"
    return default_type


def _station_attr(station: Any, name: str, default: Any = None) -> Any:
    if isinstance(station, dict):
        return station.get(name, default)
    return getattr(station, name, default)


def _normalize_url(url: str) -> str:
    text = (url or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    if not parsed.scheme or not parsed.netloc:
        return text
    clean_path = parsed.path.rstrip("/") or "/"
    query_part = f"?{parsed.query}" if parsed.query else ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{clean_path}{query_part}"


def _read_cache(sqlite_repo: Any, cache_key: str) -> dict[str, Any] | None:
    """Read cached tool JSON from ``SQLiteRepo`` supporting canonical and fallback methods."""
    if sqlite_repo is None:
        return None
    for method_name in ("get_cached_tool_response", "get_tool_cache", "read_tool_cache"):
        fn = getattr(sqlite_repo, method_name, None)
        if callable(fn):
            try:
                val = fn(cache_key)
                if val is None:
                    return None
                if isinstance(val, str):
                    return json.loads(val)
                if isinstance(val, dict):
                    if "response_json" in val and isinstance(val["response_json"], str):
                        return json.loads(val["response_json"])
                    return val
            except (json.JSONDecodeError, KeyError, TypeError, ValueError, OSError) as exc:
                logger.debug("Cache read skipped: %s", exc)
                return None
    return None


def _write_cache(
    sqlite_repo: Any,
    *,
    cache_key: str,
    tool_name: str,
    query_fingerprint: str,
    fence: TemporalFence,
    payload: dict[str, Any],
) -> None:
    """Persist cached tool JSON to ``SQLiteRepo`` using ``set_cached_tool_response``."""
    if sqlite_repo is None:
        return
    w_start = format_utc_iso(fence.window_start_ts)
    w_end = format_utc_iso(fence.window_end_ts)
    ttl_seconds = 1800 if fence.operating_mode == "live" else None

    canonical_fn = getattr(sqlite_repo, "set_cached_tool_response", None)
    if callable(canonical_fn):
        try:
            canonical_fn(
                cache_key,
                tool_name=tool_name,
                query_fingerprint=query_fingerprint,
                window_start_ts=w_start,
                window_end_ts=w_end,
                response_data=payload,
                ttl_seconds=ttl_seconds,
            )
            return
        except (TypeError, ValueError, OSError) as exc:
            logger.debug("Canonical cache write fallback: %s", exc)

    expires_at: str | None = None
    if fence.operating_mode == "live":
        expires_at = format_utc_iso(now_utc() + timedelta(minutes=30))
    serialized = json.dumps(payload, ensure_ascii=False)

    for method_name in ("set_tool_cache", "upsert_tool_cache", "save_cached_tool_response"):
        fn = getattr(sqlite_repo, method_name, None)
        if callable(fn):
            try:
                fn(
                    cache_key=cache_key,
                    tool_name=tool_name,
                    query_fingerprint=query_fingerprint,
                    window_start_ts=w_start,
                    window_end_ts=w_end,
                    response_json=serialized,
                    expires_at=expires_at,
                )
                return
            except TypeError:
                try:
                    fn(cache_key, tool_name, query_fingerprint, w_start, w_end, serialized, expires_at)
                    return
                except (TypeError, ValueError, OSError) as exc:
                    logger.debug("Positional cache write failed: %s", exc)
            except (ValueError, OSError) as exc:
                logger.debug("Cache write skipped: %s", exc)
                return


def _extract_cse_candidate_date(item: dict[str, Any]) -> Any:
    """Extract best candidate publication timestamp from Google CSE item metadata."""
    pagemap = item.get("pagemap") or {}
    metatags = pagemap.get("metatags") or []
    for meta in metatags:
        if not isinstance(meta, dict):
            continue
        for key in (
            "article:published_time",
            "og:published_time",
            "pubdate",
            "publishdate",
            "date",
            "sortdate",
        ):
            if meta.get(key):
                return meta[key]
    snippet = item.get("snippet") or ""
    # Google CSE snippets sometimes start with 'Nov 14, 2025 ...'
    m = re.match(r"^([A-Z][a-z]{2,8}\s+\d{1,2},\s+\d{4})\s+\.\.\.", snippet)
    if m:
        return m.group(1)
    return None


async def _refine_timestamp_via_html_if_needed(
    raw_pub: Any,
    url: str,
    fence: TemporalFence,
    client: httpx.AsyncClient,
) -> ParsedTimestamp | Any:
    """Fetch page HTML to resolve missing or day-only timestamps when required."""
    parsed = parse_publication_timestamp(raw_pub)
    needs_html = False
    if parsed is None:
        needs_html = fence.operating_mode in ("strict_replay", "past_date")
    elif (
        parsed.is_date_only
        and fence.operating_mode == "strict_replay"
        and parsed.dt_utc.date() == fence.anchor_ts.date()
    ):
        needs_html = True

    if not needs_html or not url.startswith(("http://", "https://")):
        return parsed if parsed is not None else raw_pub

    try:
        resp = await client.get(url, timeout=5.0, follow_redirects=True)
        if resp.status_code == 200 and resp.text:
            html_ts = extract_html_published_at(resp.text)
            if html_ts is not None:
                return html_ts
    except (httpx.HTTPError, ValueError, OSError) as exc:
        logger.debug("HTML metadata fetch skipped for %s: %s", url, exc)
    return parsed if parsed is not None else raw_pub


async def _search_google_cse(
    queries: list[tuple[str, str, str]],
    fence: TemporalFence,
    api_key: str,
    cx: str,
    client: httpx.AsyncClient,
) -> tuple[list[dict[str, Any]], list[ToolWarning]]:
    """Query Google Custom Search JSON API with ``sort=date:r:YYYYMMDD:YYYYMMDD``."""
    candidates: list[dict[str, Any]] = []
    warnings: list[ToolWarning] = []
    if not api_key or not cx:
        return candidates, warnings

    start_ymd = fence.window_start_ts.strftime("%Y%m%d")
    end_ymd = fence.window_end_ts.strftime("%Y%m%d")
    sort_expr = f"date:r:{start_ymd}:{end_ymd}"

    for query_text, lang_hint, default_source_type in queries[:4]:
        try:
            resp = await client.get(
                "https://customsearch.googleapis.com/customsearch/v1",
                params={
                    "key": api_key,
                    "cx": cx,
                    "q": query_text,
                    "num": 8,
                    "sort": sort_expr,
                },
                timeout=8.0,
            )
            if resp.status_code != 200:
                warnings.append(
                    ToolWarning(
                        tool_name="web_news_search",
                        channel=f"google_cse_{lang_hint}",
                        message=f"Google CSE returned HTTP {resp.status_code}",
                    )
                )
                continue
            data = resp.json()
            for item in data.get("items") or []:
                link = (item.get("link") or "").strip()
                title = (item.get("title") or "").strip()
                if not link or not title:
                    continue
                raw_pub = _extract_cse_candidate_date(item)
                candidates.append(
                    {
                        "source_type": classify_citation_source_type(link, default_source_type),
                        "title": title,
                        "url": link,
                        "raw_published_at": raw_pub,
                        "language": detect_text_language(f"{title} {item.get('snippet', '')}", lang_hint),
                        "snippet": (item.get("snippet") or "").strip()[:360],
                        "fetched_live_at": None,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                ToolWarning(
                    tool_name="web_news_search",
                    channel=f"google_cse_{lang_hint}",
                    message=f"Google CSE lookup failed: {type(exc).__name__}",
                )
            )
    return candidates, warnings


async def _search_google_news_rss(
    queries_en: list[str],
    queries_kn: list[str],
    fence: TemporalFence,
    client: httpx.AsyncClient,
    local_lang: str = "kn",
) -> tuple[list[dict[str, Any]], list[ToolWarning]]:
    """Query Google News RSS in ``en-IN`` and ``kn``/``hi`` with ``after:``/``before:`` bounds."""
    candidates: list[dict[str, Any]] = []
    warnings: list[ToolWarning] = []

    after_str = fence.window_start_ts.strftime("%Y-%m-%d")
    before_str = (fence.window_end_ts + timedelta(days=1)).strftime("%Y-%m-%d")

    local_hl = "hi" if local_lang == "hi" else "kn"
    local_ceid = "IN:hi" if local_lang == "hi" else "IN:kn"

    tasks_spec: list[tuple[str, str, str, str]] = []
    for q in queries_en[:2]:
        tasks_spec.append((q, "en", "en-IN", "IN:en"))
    for q in queries_kn[:2]:
        tasks_spec.append((q, local_lang, local_hl, local_ceid))

    for query_text, lang_code, hl, ceid in tasks_spec:
        scoped_q = f"{query_text} after:{after_str} before:{before_str}"
        rss_url = (
            f"https://news.google.com/rss/search?q={quote_plus(scoped_q)}"
            f"&hl={hl}&gl=IN&ceid={ceid}"
        )
        try:
            resp = await client.get(rss_url, timeout=8.0, follow_redirects=True)
            if resp.status_code != 200:
                warnings.append(
                    ToolWarning(
                        tool_name="web_news_search",
                        channel=f"google_news_rss_{lang_code}",
                        message=f"Google News RSS ({lang_code}) returned HTTP {resp.status_code}",
                    )
                )
                continue
            feed = feedparser.parse(resp.text)
            for entry in (feed.entries or [])[:10]:
                title = (getattr(entry, "title", "") or "").strip()
                link = (getattr(entry, "link", "") or "").strip()
                if not title or not link:
                    continue
                pub_raw = (
                    getattr(entry, "published", None)
                    or getattr(entry, "updated", None)
                    or entry.get("pubDate")
                )
                raw_summary = getattr(entry, "summary", "") or ""
                clean_summary = re.sub(r"<[^>]+>", " ", raw_summary)
                clean_summary = re.sub(r"\s+", " ", clean_summary).strip()[:360]
                candidates.append(
                    {
                        "source_type": classify_citation_source_type(link, "news"),
                        "title": title,
                        "url": link,
                        "raw_published_at": pub_raw,
                        "language": detect_text_language(f"{title} {clean_summary}", lang_code),
                        "snippet": clean_summary or title,
                        "fetched_live_at": None,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                ToolWarning(
                    tool_name="web_news_search",
                    channel=f"google_news_rss_{lang_code}",
                    message=f"Google News RSS ({lang_code}) failed: {type(exc).__name__}",
                )
            )
    return candidates, warnings


async def _search_gdelt_doc_v2(
    queries: list[str],
    fence: TemporalFence,
    client: httpx.AsyncClient,
) -> tuple[list[dict[str, Any]], list[ToolWarning]]:
    """Query GDELT DOC 2.0 API using exact UTC ``STARTDATETIME`` and ``ENDDATETIME``."""
    candidates: list[dict[str, Any]] = []
    warnings: list[ToolWarning] = []

    start_str = fence.window_start_ts.strftime("%Y%m%d%H%M%S")
    end_str = fence.window_end_ts.strftime("%Y%m%d%H%M%S")

    for q in queries[:2]:
        try:
            resp = await client.get(
                "https://api.gdeltproject.org/api/v2/doc/doc",
                params={
                    "query": q,
                    "mode": "ArtList",
                    "format": "json",
                    "maxrecords": 15,
                    "STARTDATETIME": start_str,
                    "ENDDATETIME": end_str,
                },
                timeout=8.0,
            )
            if resp.status_code != 200:
                warnings.append(
                    ToolWarning(
                        tool_name="web_news_search",
                        channel="gdelt_doc_v2",
                        message=f"GDELT DOC 2.0 returned HTTP {resp.status_code}",
                    )
                )
                continue
            if not resp.text or not resp.text.strip().startswith("{"):
                continue
            data = resp.json()
            for art in data.get("articles") or []:
                title = (art.get("title") or "").strip()
                url = (art.get("url") or "").strip()
                if not title or not url:
                    continue
                gdelt_lang = (art.get("language") or "").lower()
                lang_fallback = "kn" if "kannada" in gdelt_lang else "en"
                candidates.append(
                    {
                        "source_type": classify_citation_source_type(url, "news"),
                        "title": title,
                        "url": url,
                        "raw_published_at": art.get("seendate"),
                        "language": detect_text_language(title, lang_fallback),
                        "snippet": f"{title} ({art.get('domain', 'GDELT archive')})"[:360],
                        "fetched_live_at": None,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                ToolWarning(
                    tool_name="web_news_search",
                    channel="gdelt_doc_v2",
                    message=f"GDELT DOC 2.0 lookup failed: {type(exc).__name__}",
                )
            )
    return candidates, warnings


async def _search_live_publisher_rss(
    regional_rss_feeds: list[Any],
    match_terms: list[str],
    fence: TemporalFence,
    client: httpx.AsyncClient,
) -> tuple[list[dict[str, Any]], list[ToolWarning]]:
    """Query live regional publisher RSS feeds ONLY when ``fence.allow_live_publisher_rss``."""
    if not fence.allow_live_publisher_rss or fence.operating_mode != "live":
        return [], []

    candidates: list[dict[str, Any]] = []
    warnings: list[ToolWarning] = []
    lowered_terms = [t.lower() for t in match_terms if t and len(t.strip()) >= 3]
    fetched_ts = min(now_utc(), fence.window_end_ts)

    for feed_cfg in regional_rss_feeds:
        kind = _station_attr(feed_cfg, "kind", "rss")
        if kind != "rss":
            continue
        feed_url = _station_attr(feed_cfg, "url", "")
        feed_id = _station_attr(feed_cfg, "feed_id", "rss")
        feed_lang = _station_attr(feed_cfg, "lang", "en")
        if not feed_url:
            continue
        try:
            resp = await client.get(feed_url, timeout=6.0, follow_redirects=True)
            if resp.status_code != 200:
                warnings.append(
                    ToolWarning(
                        tool_name="web_news_search",
                        channel=f"live_rss:{feed_id}",
                        message=f"Live RSS {feed_id} returned HTTP {resp.status_code}",
                    )
                )
                continue
            parsed_feed = feedparser.parse(resp.text)
            for entry in (parsed_feed.entries or [])[:20]:
                title = (getattr(entry, "title", "") or "").strip()
                link = (getattr(entry, "link", "") or "").strip()
                raw_summary = getattr(entry, "summary", "") or ""
                clean_summary = re.sub(r"<[^>]+>", " ", raw_summary)
                clean_summary = re.sub(r"\s+", " ", clean_summary).strip()
                haystack = f"{title} {clean_summary}".lower()
                if lowered_terms and not any(term in haystack for term in lowered_terms):
                    continue
                pub_raw = (
                    getattr(entry, "published", None)
                    or getattr(entry, "updated", None)
                    or entry.get("pubDate")
                )
                candidates.append(
                    {
                        "source_type": "rss",
                        "title": title,
                        "url": link,
                        "raw_published_at": pub_raw,
                        "language": detect_text_language(f"{title} {clean_summary}", feed_lang),
                        "snippet": (clean_summary or title)[:360],
                        "fetched_live_at": fetched_ts,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            warnings.append(
                ToolWarning(
                    tool_name="web_news_search",
                    channel=f"live_rss:{feed_id}",
                    message=f"Live RSS {feed_id} failed: {type(exc).__name__}",
                )
            )
    return candidates, warnings


def build_multilingual_search_queries(
    station: Any,
    focus_queries_en: list[str] | None = None,
    focus_queries_kn: list[str] | None = None,
    include_civic_notices: bool = True,
) -> tuple[list[str], list[str], list[tuple[str, str, str]], list[str]]:
    """Build English, regional local-language (Kannada or Hindi), CSE, and live-RSS keyword lists."""
    station_name = _station_attr(station, "name", "Karnataka")
    city = _station_attr(station, "city", "Bengaluru")
    aliases = _station_attr(station, "local_search_aliases", {}) or {}
    en_aliases = list(aliases.get("en") or [station_name, city])
    hi_aliases = list(aliases.get("hi") or [])
    kn_aliases = list(aliases.get("kn") or [])
    has_hindi = bool(hi_aliases)
    local_lang = "hi" if has_hindi else "kn"

    en_queries = [q.strip() for q in (focus_queries_en or []) if q and q.strip()]
    if not en_queries:
        primary_en = en_aliases[0] if en_aliases else station_name
        board_en = "DPCC OR CAQM" if has_hindi else "KSPCB"
        en_queries = [
            f'"{primary_en}" "{city}" air pollution OR smoke OR fire OR AQI',
            f'"{city}" {board_en} air quality OR industrial smoke OR waste burning',
        ]

    kn_queries = [q.strip() for q in (focus_queries_kn or []) if q and q.strip()]
    if not kn_queries:
        if has_hindi:
            primary_hi = hi_aliases[0] if hi_aliases else city
            city_hi = hi_aliases[-1] if len(hi_aliases) > 1 else primary_hi
            kn_queries = [
                f"{primary_hi} वायु प्रदूषण OR धुआं OR आग OR एक्यूआई",
                f"{city_hi} फैक्ट्री धुआं OR पराली OR डीपीसीसी",
            ]
        else:
            primary_kn = kn_aliases[0] if kn_aliases else city
            city_kn = kn_aliases[-1] if len(kn_aliases) > 1 else primary_kn
            kn_queries = [
                f"{primary_kn} ವಾಯು ಮಾಲಿನ್ಯ OR ಹೊಗೆ OR ಬೆಂಕಿ",
                f"{city_kn} ಕೈಗಾರಿಕೆ ಹೊಗೆ OR ವಾಯು ಗುಣಮಟ್ಟ",
            ]

    cse_queries: list[tuple[str, str, str]] = [
        (en_queries[0], "en", "news"),
        (kn_queries[0], local_lang, "news"),
    ]
    if include_civic_notices:
        primary_en = en_aliases[0] if en_aliases else station_name
        if has_hindi:
            civic_q = (
                f"({primary_en} OR {city}) (pollution OR smoke OR GRAP OR notice OR inspection) "
                "(site:dpcc.delhigovt.nic.in OR site:caqm.nic.in OR site:cpcb.nic.in OR site:mcdonline.nic.in)"
            )
        else:
            civic_q = (
                f"({primary_en} OR {city}) (pollution OR smoke OR notice OR inspection) "
                "(site:kspcb.karnataka.gov.in OR site:bbmp.gov.in OR site:cpcb.nic.in)"
            )
        cse_queries.append((civic_q, "en", "civic_notice"))

    rss_match_terms = (
        en_aliases
        + hi_aliases
        + kn_aliases
        + ["air", "aqi", "pollution", "smoke", "fire", "smog", "kspcb", "dpcc", "caqm", "grap"]
        + list(DEFAULT_KANNADA_AQ_TERMS)
        + list(DEFAULT_HINDI_AQ_TERMS)
    )
    return en_queries, kn_queries, cse_queries, rss_match_terms


async def search_multilingual_web_news(
    *,
    fence: TemporalFence,
    station: Any,
    focus_queries_en: list[str] | None = None,
    focus_queries_kn: list[str] | None = None,
    regional_rss_feeds: list[Any] | None = None,
    include_civic_notices: bool = True,
    sqlite_repo: Any | None = None,
    cse_api_key: str | None = None,
    cse_cx: str | None = None,
    http_client: httpx.AsyncClient | None = None,
    citation_prefix: str = "CW",
) -> dict[str, Any]:
    """Execute spatio-temporally fenced English + Kannada web/news/blog/notice search.

    Guarantees:
    - Every returned item has passed ``fence.evaluate_timestamp(...)`` in Python.
    - Live publisher RSS feeds are queried ONLY when ``fence.allow_live_publisher_rss`` is True.
    - Original English and Kannada script titles are preserved (``FR-CORR-03``).
    - Channel failures return ``ToolWarning`` entries without raising (``NFR-REL-01``).
    """
    if cse_api_key is None or cse_cx is None:
        try:
            from app.config import get_settings

            cfg = get_settings()
            cse_api_key = cfg.GOOGLE_CSE_API_KEY if cse_api_key is None else cse_api_key
            cse_cx = cfg.GOOGLE_CSE_CX if cse_cx is None else cse_cx
        except (ImportError, AttributeError, OSError, ValueError):
            cse_api_key = cse_api_key or ""
            cse_cx = cse_cx or ""

    en_queries, kn_queries, cse_queries, rss_terms = build_multilingual_search_queries(
        station=station,
        focus_queries_en=focus_queries_en,
        focus_queries_kn=focus_queries_kn,
        include_civic_notices=include_civic_notices,
    )

    station_id = _station_attr(station, "station_id", "unknown")
    station_name = _station_attr(station, "name", "Station")
    fingerprint = json.dumps(
        {
            "station_id": station_id,
            "en": en_queries,
            "kn": kn_queries,
            "civic": include_civic_notices,
            "live_rss": bool(fence.allow_live_publisher_rss and regional_rss_feeds),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    cache_key = compute_tool_cache_key("web_news_search", fingerprint, fence)

    cached = _read_cache(sqlite_repo, cache_key)
    if cached is not None and isinstance(cached.get("citations"), list):
        # Defense-in-depth: re-verify every cached citation against the active TemporalFence
        kept_cached, extra_dropped = fence.filter_records(
            cached["citations"],
            ts_field="published_at",
        )
        return {
            "citations": kept_cached,
            "temporal_dropped_count": int(cached.get("temporal_dropped_count", 0)) + extra_dropped,
            "warnings": list(cached.get("warnings", [])),
            "queries_executed": cached.get("queries_executed", {"en": en_queries, "kn": kn_queries}),
            "cache_hit": True,
        }

    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(
        headers={"User-Agent": "KarnatakaAQInvestigator/1.0 (+https://kspcb.karnataka.gov.in)"},
        timeout=8.0,
    )

    try:
        gdelt_queries = [en_queries[0]]
        if len(en_queries) > 1:
            gdelt_queries.append(en_queries[1])

        local_lang = "hi" if (_station_attr(station, "local_search_aliases", {}) or {}).get("hi") else "kn"
        cse_task = _search_google_cse(cse_queries, fence, cse_api_key or "", cse_cx or "", client)
        gnews_task = _search_google_news_rss(en_queries, kn_queries, fence, client, local_lang=local_lang)
        gdelt_task = _search_gdelt_doc_v2(gdelt_queries, fence, client)
        rss_task = _search_live_publisher_rss(
            regional_rss_feeds or [],
            rss_terms,
            fence,
            client,
        )

        results = await asyncio.gather(cse_task, gnews_task, gdelt_task, rss_task)

        raw_candidates: list[dict[str, Any]] = []
        warnings: list[ToolWarning] = []
        for chan_items, chan_warnings in results:
            raw_candidates.extend(chan_items)
            warnings.extend(chan_warnings)

        # Deduplicate by normalized URL before HTML verification & temporal gating
        deduped_candidates: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for cand in raw_candidates:
            norm = _normalize_url(cand.get("url", ""))
            if not norm or norm in seen_urls:
                continue
            seen_urls.add(norm)
            deduped_candidates.append(cand)

        # HTML publication-date refinement (capped concurrency) + hard Python TemporalFence
        sem = asyncio.Semaphore(5)

        async def _verify_candidate(cand: dict[str, Any]) -> tuple[dict[str, Any] | None, bool]:
            async with sem:
                refined = await _refine_timestamp_via_html_if_needed(
                    cand.get("raw_published_at"),
                    cand["url"],
                    fence,
                    client,
                )
            fetched_live: datetime | None = cand.get("fetched_live_at")
            allowed, norm_iso, _ = fence.evaluate_timestamp(refined, fetched_live_at=fetched_live)
            if not allowed or norm_iso is None:
                return None, True
            return (
                {
                    "source_type": cand["source_type"],
                    "title": cand["title"],
                    "url": cand["url"],
                    "published_at": norm_iso,
                    "language": cand["language"],
                    "snippet": cand["snippet"],
                    "spatial_relevance": f"Matched regional/local search around {station_name}",
                },
                False,
            )

        verified_pairs = await asyncio.gather(*(_verify_candidate(c) for c in deduped_candidates[:25]))

        verified_citations: list[dict[str, Any]] = []
        temporal_dropped_count = 0
        for item, was_dropped in verified_pairs:
            if was_dropped:
                temporal_dropped_count += 1
            elif item is not None:
                idx = len(verified_citations) + 1
                item["citation_id"] = f"{citation_prefix}{idx}"
                verified_citations.append(item)

        warning_strings = [w.to_display_str() for w in warnings]
        response_payload = {
            "citations": verified_citations,
            "temporal_dropped_count": temporal_dropped_count,
            "warnings": warning_strings,
            "queries_executed": {"en": en_queries, "kn": kn_queries},
            "cache_hit": False,
        }

        _write_cache(
            sqlite_repo,
            cache_key=cache_key,
            tool_name="web_news_search",
            query_fingerprint=fingerprint,
            fence=fence,
            payload=response_payload,
        )
        return response_payload
    finally:
        if owns_client:
            await client.aclose()
