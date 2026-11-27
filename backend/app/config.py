"""Environment configuration for the Karnataka Air-Quality Anomaly Investigator."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Canonical application settings loaded from repository root `.env` or environment."""

    model_config = SettingsConfigDict(
        env_file=str(REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    GEMINI_API_KEY: str = ""
    GEMINI_LEAD_MODEL: str = "gemini-4-neon"
    GEMINI_FALLBACK_MODEL: str = "gemini-4-hydrogen"
    GEMINI_SUBAGENT_MODEL: str = "gemini-4-hydrogen"
    GEMINI_DECISION_MODEL: str = "gemini-decision-1"

    GOOGLE_MAPS_API_KEY: str = ""
    VITE_GOOGLE_MAPS_API_KEY: str = ""
    GOOGLE_CSE_API_KEY: str = ""
    GOOGLE_CSE_CX: str = ""
    YOUTUBE_API_KEY: str = ""
    OPENAQ_API_KEY: str = ""
    DATA_GOV_IN_API_KEY: str = ""
    GCP_PROJECT_ID: str = ""

    DATA_DIR: Path = Field(default_factory=lambda: REPO_ROOT / "data")
    REGIONS_DIR: Path = Field(default_factory=lambda: REPO_ROOT / "config" / "regions")
    DEFAULT_REGION_ID: str = "karnataka"

    @property
    def repo_root(self) -> Path:
        return REPO_ROOT

    @property
    def data_dir_path(self) -> Path:
        return Path(self.DATA_DIR)

    @property
    def regions_dir_path(self) -> Path:
        return Path(self.REGIONS_DIR)

    @property
    def telemetry_parquet_path(self) -> Path:
        return self.data_dir_path / "parquet" / "telemetry.parquet"

    @property
    def anomalies_parquet_path(self) -> Path:
        return self.data_dir_path / "parquet" / "anomalies.parquet"

    @property
    def sqlite_db_path(self) -> Path:
        return self.data_dir_path / "casebook.db"

    @property
    def frontend_dist_dir(self) -> Path:
        return REPO_ROOT / "frontend" / "dist"

    @property
    def gemini_configured(self) -> bool:
        return bool(self.GEMINI_API_KEY.strip())

    @property
    def effective_google_maps_api_key(self) -> str:
        """Return canonical runtime `GOOGLE_MAPS_API_KEY`, falling back to `VITE_GOOGLE_MAPS_API_KEY`."""
        return self.GOOGLE_MAPS_API_KEY.strip() or self.VITE_GOOGLE_MAPS_API_KEY.strip()

    @property
    def maps_configured(self) -> bool:
        return bool(self.effective_google_maps_api_key)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance (call `get_settings.cache_clear()` in tests if needed)."""
    return Settings()


settings = get_settings()
