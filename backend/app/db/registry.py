"""Regional station, language, media feed, and authority registry loader (Section 4)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from app.config import get_settings
from app.schemas import (
    AuthorityDefinition,
    RegionalFeedItem,
    RegionConfig,
    StationMetadata,
    StationTier,
)


class RegionRegistry:
    """Loads and caches regional station/media/authority configurations from `config/regions/*.json`."""

    def __init__(self, regions_dir: Path | str | None = None) -> None:
        self._regions_dir = (
            Path(regions_dir) if regions_dir is not None else get_settings().regions_dir_path
        )
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[int | None, RegionConfig]] = {}
        self._station_index: dict[str, dict[str, StationMetadata]] = {}

    @classmethod
    def from_region_config(cls, config: RegionConfig) -> RegionRegistry:
        """Construct an in-memory registry directly from a `RegionConfig` (useful for unit tests)."""
        reg = cls(regions_dir=Path("."))
        reg.register_region(config)
        return reg

    def register_region(self, config: RegionConfig) -> None:
        """Register or replace an in-memory `RegionConfig`."""
        with self._lock:
            self._cache[config.region_id] = (None, config)
            self._station_index[config.region_id] = {s.station_id: s for s in config.stations}

    def list_regions(self) -> list[str]:
        """List available region identifiers on disk and in memory."""
        found = set(self._cache.keys())
        if self._regions_dir.exists():
            for path in self._regions_dir.glob("*.json"):
                found.add(path.stem)
        return sorted(found)

    def get_region(self, region_id: str | None = None) -> RegionConfig:
        """Load and validate `{region_id}.json`, automatically refreshing if modified on disk."""
        effective_id = region_id or get_settings().DEFAULT_REGION_ID
        file_path = self._regions_dir / f"{effective_id}.json"

        with self._lock:
            cached = self._cache.get(effective_id)
            if cached is not None and cached[0] is None and not file_path.exists():
                return cached[1]

            if not file_path.exists():
                raise FileNotFoundError(
                    f"Region configuration not found for '{effective_id}' at {file_path}"
                )

            mtime_ns = file_path.stat().st_mtime_ns
            if cached is not None and cached[0] == mtime_ns:
                return cached[1]

            raw = json.loads(file_path.read_text(encoding="utf-8"))
            config = RegionConfig.model_validate(raw)
            self._cache[effective_id] = (mtime_ns, config)
            self._station_index[effective_id] = {s.station_id: s for s in config.stations}
            return config

    def get_stations(
        self,
        region_id: str | None = None,
        tier: StationTier | None = None,
    ) -> list[StationMetadata]:
        """Return stations for `region_id`, optionally filtered by `core` or `live_sparse` tier."""
        region = self.get_region(region_id)
        if tier is None:
            return list(region.stations)
        return [s for s in region.stations if s.tier == tier]

    def get_station(
        self,
        station_id: str,
        region_id: str | None = None,
    ) -> StationMetadata | None:
        """Return station metadata by `station_id` or `None` if absent."""
        effective_id = region_id or get_settings().DEFAULT_REGION_ID
        self.get_region(effective_id)
        with self._lock:
            st = self._station_index.get(effective_id, {}).get(station_id)
            if st is not None:
                return st
            # Fallback: search across all configured regions if station_id belongs to another region
            for candidate_rid in self.list_regions():
                if candidate_rid == effective_id:
                    continue
                try:
                    self.get_region(candidate_rid)
                except FileNotFoundError:
                    continue
                cand = self._station_index.get(candidate_rid, {}).get(station_id)
                if cand is not None:
                    return cand
            return None

    def resolve_station_region(
        self,
        station_id: str,
        preferred_region_id: str | None = None,
    ) -> tuple[RegionConfig, StationMetadata] | None:
        """Resolve both the owning `RegionConfig` and `StationMetadata` for `station_id`."""
        effective_id = preferred_region_id or get_settings().DEFAULT_REGION_ID
        try:
            reg = self.get_region(effective_id)
            with self._lock:
                st = self._station_index.get(effective_id, {}).get(station_id)
                if st is not None:
                    return reg, st
        except FileNotFoundError:
            pass

        for candidate_rid in self.list_regions():
            if candidate_rid == effective_id:
                continue
            try:
                reg = self.get_region(candidate_rid)
                with self._lock:
                    st = self._station_index.get(candidate_rid, {}).get(station_id)
                    if st is not None:
                        return reg, st
            except FileNotFoundError:
                continue
        return None

    def require_station(
        self,
        station_id: str,
        region_id: str | None = None,
    ) -> StationMetadata:
        """Return station metadata by `station_id`, raising `KeyError` if not registered."""
        station = self.get_station(station_id, region_id=region_id)
        if station is None:
            raise KeyError(f"Unknown station_id '{station_id}' in region '{region_id or 'karnataka'}'")
        return station

    def get_authority(
        self,
        authority_id: str,
        region_id: str | None = None,
    ) -> AuthorityDefinition | None:
        """Return regional reviewing authority definition by `authority_id`."""
        region = self.get_region(region_id)
        return region.authorities.get(authority_id)

    def get_feeds(
        self,
        region_id: str | None = None,
        kind: str | None = None,
        lang: str | None = None,
    ) -> list[RegionalFeedItem]:
        """Return configured regional RSS / YouTube Atom feeds filtered by kind and language."""
        region = self.get_region(region_id)
        feeds = list(region.regional_rss_feeds)
        if kind is not None:
            feeds = [f for f in feeds if f.kind == kind]
        if lang is not None:
            feeds = [f for f in feeds if f.lang == lang]
        return feeds
