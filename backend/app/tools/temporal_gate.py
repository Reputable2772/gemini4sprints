"""Deterministic Python temporal fencing and publication-date verification.

Implements ``TemporalFence`` (ARCHITECTURE.md Section 7.1 & 7.2) to enforce
programmatic publication-date cutoffs across all external research tools:
- ``live``: ``[anchor_ts - 72h, now_utc()]``, built-in search & live RSS enabled.
- ``past_date``: ``[anchor_ts - 48h, anchor_ts + 7d]`` default (user-overrideable),
  built-in search & live RSS disabled.
- ``strict_replay``: hard upper bound ``<= anchor_ts`` (``T``), built-in search &
  live RSS disabled, and missing/unparsed or same-day date-only timestamps on day
  ``T`` conservatively rejected so ``T + 12h`` items never leak (``AC-05``).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Literal

from bs4 import BeautifulSoup, FeatureNotFound
from dateutil import parser as dateutil_parser
from pydantic import BaseModel, model_validator

OperatingMode = Literal["live", "past_date", "strict_replay"]

_DATE_ONLY_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATE_ONLY_COMPACT_RE = re.compile(r"^\d{8}$")
_GDELT_TS_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})T?(\d{2})(\d{2})(\d{2})Z?$")
_TIME_COMPONENT_RE = re.compile(r"\d{1,2}:\d{2}")


def now_utc() -> datetime:
    """Return the current UTC timezone-aware timestamp."""
    return datetime.now(UTC)


def ensure_utc(value: datetime | str) -> datetime:
    """Normalize a ``datetime`` or ISO-8601 string into a UTC-aware ``datetime``."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("Empty timestamp string cannot be converted to UTC datetime.")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    raise TypeError(f"Unsupported timestamp type: {type(value)!r}")


def format_utc_iso(dt: datetime) -> str:
    """Format a ``datetime`` as canonical ISO-8601 UTC ending in ``Z``."""
    utc_dt = ensure_utc(dt)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ParsedTimestamp:
    """Parsed UTC timestamp along with precision metadata."""

    dt_utc: datetime
    is_date_only: bool = False


class ToolWarning(BaseModel):
    """Structured per-channel fault/warning record for ``NFR-REL-01`` / ``EX-04``."""

    tool_name: str
    channel: str
    message: str
    recoverable: bool = True

    def to_display_str(self) -> str:
        return f"[{self.tool_name}:{self.channel}] {self.message}"


def parse_publication_timestamp(raw: Any) -> ParsedTimestamp | None:
    """Parse diverse feed/API/HTML publication timestamps into UTC.

    Recognizes:
    - ``datetime`` instances
    - Unix epoch seconds (int/float, e.g. ``yt-dlp`` ``timestamp``)
    - 8-digit ``YYYYMMDD`` strings (e.g. ``yt-dlp`` ``upload_date``) -> ``is_date_only=True``
    - 14-digit GDELT ``YYYYMMDDTHHMMSSZ`` / ``YYYYMMDDHHMMSS`` strings
    - ISO-8601 date-only ``YYYY-MM-DD`` -> ``is_date_only=True``
    - RFC-2822 RSS ``pubDate`` & full ISO-8601 timestamps with offsets
    - Human-readable dates (marked ``is_date_only=True`` if no ``HH:MM`` component exists)
    """
    if raw is None or isinstance(raw, bool):
        return None

    if isinstance(raw, datetime):
        return ParsedTimestamp(dt_utc=ensure_utc(raw), is_date_only=False)

    if isinstance(raw, (int, float)):
        if raw <= 0:
            return None
        try:
            return ParsedTimestamp(
                dt_utc=datetime.fromtimestamp(float(raw), tz=UTC),
                is_date_only=False,
            )
        except (OverflowError, OSError, ValueError):
            return None

    if not isinstance(raw, str):
        return None

    text = raw.strip()
    if not text:
        return None

    # Pure numeric epoch string
    if text.isdigit() and len(text) in (10, 13):
        epoch = float(text) / (1000.0 if len(text) == 13 else 1.0)
        try:
            return ParsedTimestamp(
                dt_utc=datetime.fromtimestamp(epoch, tz=UTC),
                is_date_only=False,
            )
        except (OverflowError, OSError, ValueError):
            return None

    # 8-digit compact date YYYYMMDD (e.g. yt-dlp upload_date)
    if _DATE_ONLY_COMPACT_RE.match(text):
        try:
            dt = datetime(
                int(text[0:4]),
                int(text[4:6]),
                int(text[6:8]),
                tzinfo=UTC,
            )
            return ParsedTimestamp(dt_utc=dt, is_date_only=True)
        except ValueError:
            return None

    # ISO-8601 calendar date YYYY-MM-DD
    if _DATE_ONLY_ISO_RE.match(text):
        try:
            dt = datetime.fromisoformat(text).replace(tzinfo=UTC)
            return ParsedTimestamp(dt_utc=dt, is_date_only=True)
        except ValueError:
            return None

    # GDELT 14-digit UTC timestamp YYYYMMDD[T]HHMMSS[Z]
    gdelt_match = _GDELT_TS_RE.match(text)
    if gdelt_match:
        try:
            year, month, day, hour, minute, second = (int(g) for g in gdelt_match.groups())
            dt = datetime(year, month, day, hour, minute, second, tzinfo=UTC)
            return ParsedTimestamp(dt_utc=dt, is_date_only=False)
        except ValueError:
            return None

    has_time = bool(_TIME_COMPONENT_RE.search(text))

    # Try RFC-2822 (RSS <pubDate>)
    try:
        rfc_dt = parsedate_to_datetime(text)
        return ParsedTimestamp(dt_utc=ensure_utc(rfc_dt), is_date_only=not has_time)
    except (TypeError, ValueError, IndexError):
        pass

    # Try ISO-8601 / general dateutil parsing
    try:
        iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso_candidate)
        return ParsedTimestamp(dt_utc=ensure_utc(dt), is_date_only=not has_time)
    except ValueError:
        pass

    try:
        default_dt = datetime(1970, 1, 1, tzinfo=UTC)
        dt = dateutil_parser.parse(text, default=default_dt)
        return ParsedTimestamp(dt_utc=ensure_utc(dt), is_date_only=not has_time)
    except (ValueError, TypeError, OverflowError):
        return None


def _extract_ld_json_dates(payload: Any) -> list[str]:
    """Recursively collect ``datePublished`` / ``uploadDate`` strings from JSON-LD."""
    found: list[str] = []
    if isinstance(payload, dict):
        for key in ("datePublished", "uploadDate", "dateCreated"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                found.append(val.strip())
        for val in payload.values():
            if isinstance(val, (dict, list)):
                found.extend(_extract_ld_json_dates(val))
    elif isinstance(payload, list):
        for item in payload:
            found.extend(_extract_ld_json_dates(item))
    return found


def extract_html_published_at(html: str) -> ParsedTimestamp | None:
    """Extract publication timestamp from article HTML in architecture priority order.

    Priority order (ARCHITECTURE.md Section 7.2):
    1. ``<meta property="article:published_time">`` / ``<meta name="pubdate">`` / related meta tags
    2. ``<script type="application/ld+json">`` -> ``datePublished`` / ``uploadDate``
    3. ``<time datetime="...">``
    """
    if not html or not html.strip():
        return None

    try:
        soup = BeautifulSoup(html, "lxml")
    except FeatureNotFound:
        soup = BeautifulSoup(html, "html.parser")

    # 1. Meta tags
    meta_selectors = [
        ("property", "article:published_time"),
        ("property", "og:published_time"),
        ("name", "pubdate"),
        ("name", "publishdate"),
        ("name", "publish-date"),
        ("name", "article.published"),
        ("name", "date"),
        ("itemprop", "datePublished"),
        ("itemprop", "uploadDate"),
    ]
    for attr_name, attr_val in meta_selectors:
        for tag in soup.find_all("meta"):
            raw_attr = tag.get(attr_name)
            if isinstance(raw_attr, str) and raw_attr.strip().lower() == attr_val.lower():
                content = tag.get("content")
                parsed = parse_publication_timestamp(content)
                if parsed is not None:
                    return parsed

    # 2. JSON-LD <script type="application/ld+json">
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.IGNORECASE)}):
        raw_script = script.string or script.get_text()
        if not raw_script or not raw_script.strip():
            continue
        try:
            data = json.loads(raw_script.strip())
        except json.JSONDecodeError:
            continue
        for candidate in _extract_ld_json_dates(data):
            parsed = parse_publication_timestamp(candidate)
            if parsed is not None:
                return parsed

    # 3. <time datetime="...">
    for time_tag in soup.find_all("time"):
        dt_attr = time_tag.get("datetime") or time_tag.get("content")
        parsed = parse_publication_timestamp(dt_attr)
        if parsed is not None:
            return parsed

    return None


class TemporalFence(BaseModel):
    """Hard temporal scope and source eligibility gate (ARCHITECTURE.md Section 7.1)."""

    operating_mode: OperatingMode
    anchor_ts: datetime
    window_start_ts: datetime
    window_end_ts: datetime
    allow_builtin_google_search: bool
    allow_live_publisher_rss: bool

    @model_validator(mode="after")
    def _enforce_mode_invariants(self) -> TemporalFence:
        self.anchor_ts = ensure_utc(self.anchor_ts)
        self.window_start_ts = ensure_utc(self.window_start_ts)
        self.window_end_ts = ensure_utc(self.window_end_ts)

        if self.operating_mode == "strict_replay":
            # Hard lock <= T regardless of caller input (FR-MODE-03, AC-05)
            self.window_end_ts = self.anchor_ts
            if self.window_start_ts > self.anchor_ts:
                self.window_start_ts = self.anchor_ts - timedelta(hours=72)
            self.allow_builtin_google_search = False
            self.allow_live_publisher_rss = False
        elif self.operating_mode == "past_date":
            self.allow_builtin_google_search = False
            self.allow_live_publisher_rss = False
            if self.window_end_ts < self.window_start_ts:
                raise ValueError("window_end_ts must be >= window_start_ts in past_date mode.")
        elif self.operating_mode == "live":
            current = now_utc()
            if self.window_end_ts > current + timedelta(minutes=1):
                self.window_end_ts = current
            if self.window_start_ts > self.window_end_ts:
                self.window_start_ts = self.window_end_ts - timedelta(hours=72)

        return self

    @classmethod
    def build(
        cls,
        operating_mode: OperatingMode,
        anchor_ts: datetime | str,
        window_start_ts: datetime | str | None = None,
        window_end_ts: datetime | str | None = None,
        now_override: datetime | None = None,
    ) -> TemporalFence:
        """Construct a canonical ``TemporalFence`` for ``live``, ``past_date``, or ``strict_replay``."""
        anchor = ensure_utc(anchor_ts)
        current = ensure_utc(now_override) if now_override is not None else now_utc()

        if operating_mode == "live":
            start = (
                ensure_utc(window_start_ts)
                if window_start_ts is not None
                else anchor - timedelta(hours=72)
            )
            end = current
            return cls(
                operating_mode="live",
                anchor_ts=anchor,
                window_start_ts=min(start, end),
                window_end_ts=end,
                allow_builtin_google_search=True,
                allow_live_publisher_rss=True,
            )

        if operating_mode == "past_date":
            start = (
                ensure_utc(window_start_ts)
                if window_start_ts is not None
                else anchor - timedelta(hours=48)
            )
            end = (
                ensure_utc(window_end_ts)
                if window_end_ts is not None
                else anchor + timedelta(days=7)
            )
            return cls(
                operating_mode="past_date",
                anchor_ts=anchor,
                window_start_ts=start,
                window_end_ts=end,
                allow_builtin_google_search=False,
                allow_live_publisher_rss=False,
            )

        if operating_mode == "strict_replay":
            start = (
                min(ensure_utc(window_start_ts), anchor)
                if window_start_ts is not None
                else anchor - timedelta(hours=72)
            )
            # Forcibly lock upper bound to anchor_ts regardless of window_end_ts input
            return cls(
                operating_mode="strict_replay",
                anchor_ts=anchor,
                window_start_ts=start,
                window_end_ts=anchor,
                allow_builtin_google_search=False,
                allow_live_publisher_rss=False,
            )

        raise ValueError(f"Unsupported operating_mode: {operating_mode!r}")

    def evaluate_timestamp(
        self,
        published_raw: Any,
        *,
        fetched_live_at: datetime | None = None,
    ) -> tuple[bool, str | None, str]:
        """Evaluate whether an item's publication timestamp satisfies this fence.

        Returns ``(allowed, normalized_iso_utc, reason)``.
        """
        parsed = (
            published_raw
            if isinstance(published_raw, ParsedTimestamp)
            else parse_publication_timestamp(published_raw)
        )

        if parsed is None:
            if (
                self.operating_mode == "live"
                and fetched_live_at is not None
                and ensure_utc(fetched_live_at) <= self.window_end_ts
            ):
                return True, format_utc_iso(ensure_utc(fetched_live_at)), "live_fetched_fallback"
            return False, None, f"missing_or_unparsed_pub_date_in_{self.operating_mode}"

        if parsed.is_date_only:
            # Conservative day-end treatment (23:59:59.999999 UTC) so same-day items
            # without sub-day timestamps NEVER leak past anchor_ts in strict_replay (AC-05).
            day_start = parsed.dt_utc.replace(hour=0, minute=0, second=0, microsecond=0)
            day_end = parsed.dt_utc.replace(hour=23, minute=59, second=59, microsecond=999999)

            if self.operating_mode == "strict_replay":
                if parsed.dt_utc.date() >= self.anchor_ts.date() or day_end > self.window_end_ts:
                    return (
                        False,
                        None,
                        "date_only_same_or_after_anchor_day_rejected_in_strict_replay",
                    )
                if day_end < self.window_start_ts:
                    return False, None, "before_window_start"
                return True, format_utc_iso(day_end.replace(microsecond=0)), "ok_date_only_prior_day"

            if self.operating_mode == "past_date":
                if day_end < self.window_start_ts:
                    return False, None, "before_window_start"
                if day_start > self.window_end_ts or day_end > self.window_end_ts:
                    return False, None, "date_only_exceeds_window_end"
                noon_utc = parsed.dt_utc.replace(hour=12, minute=0, second=0, microsecond=0)
                clamped = min(max(noon_utc, self.window_start_ts), self.window_end_ts)
                return True, format_utc_iso(clamped), "ok_date_only"

            # live mode
            if day_end < self.window_start_ts:
                return False, None, "before_window_start"
            if day_start > self.window_end_ts:
                return False, None, "after_window_end"
            clamped_live = min(day_end.replace(microsecond=0), self.window_end_ts)
            return True, format_utc_iso(clamped_live), "ok_date_only_live"

        # Exact timestamp with time-of-day
        dt = parsed.dt_utc
        if dt < self.window_start_ts:
            return False, None, "before_window_start"
        if dt > self.window_end_ts:
            return False, None, "after_window_end"
        return True, format_utc_iso(dt), "ok"

    def allows(
        self,
        published_raw: Any,
        *,
        fetched_live_at: datetime | None = None,
    ) -> bool:
        """Boolean shorthand for ``evaluate_timestamp``."""
        allowed, _, _ = self.evaluate_timestamp(published_raw, fetched_live_at=fetched_live_at)
        return allowed

    def filter_records(
        self,
        records: list[dict[str, Any]],
        *,
        ts_field: str = "published_at",
        fetched_live_at: datetime | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Filter dictionaries in-place-safe by ``ts_field``, normalizing valid timestamps.

        Returns ``(kept_records, dropped_count)``.
        """
        kept: list[dict[str, Any]] = []
        dropped = 0
        for item in records:
            allowed, norm_iso, _ = self.evaluate_timestamp(
                item.get(ts_field),
                fetched_live_at=fetched_live_at,
            )
            if allowed and norm_iso is not None:
                updated = dict(item)
                updated[ts_field] = norm_iso
                kept.append(updated)
            else:
                dropped += 1
        return kept, dropped


def compute_tool_cache_key(
    tool_name: str,
    query_fingerprint: str,
    fence: TemporalFence,
) -> str:
    """Compute a mode-and-window-isolated SHA-256 key for SQLite ``tool_cache``."""
    start_str = format_utc_iso(fence.window_start_ts)
    if fence.operating_mode == "live":
        # Bucket live window end to 30-minute intervals matching +30m TTL
        end_epoch_bucket = int(fence.window_end_ts.timestamp() // 1800) * 1800
        end_str = format_utc_iso(datetime.fromtimestamp(end_epoch_bucket, tz=UTC))
    else:
        end_str = format_utc_iso(fence.window_end_ts)
    payload = f"{tool_name}|{fence.operating_mode}|{query_fingerprint}|{start_str}|{end_str}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
