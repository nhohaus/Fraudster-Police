"""Settings loaded from the repo-root .env (mise also exports it)."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    audit_clue_token: str = ""
    audit_clue_base: str = "https://audit-clue.exe.xyz"
    dataset: str = "practice"

    clickhouse_url: str = "http://localhost:8123"
    clickhouse_user: str = "default"
    clickhouse_password: str = ""
    clickhouse_database: str = "fraudster"

    # Gemini runs on Vertex AI in the hackathon GCP project (no API key: uses gcloud ADC locally and the
    # Cloud Run service account in production). Set GEMINI_API_KEY + GEMINI_USE_VERTEX=false for AI Studio.
    gemini_use_vertex: bool = True
    gcp_project: str = "berlinhack26ber-4013"
    gemini_location: str = "global"
    gemini_model: str = "gemini-4-neon"          # strongest: reasoning, case narratives
    gemini_fast_model: str = "gemini-3.8-flash"  # cheap: bulk document extraction
    gemini_api_key: str = ""
    # Pro/contra trial before a case is suggested (trial.py). Prosecution and defense use trial_argue_model
    # (empty = gemini_fast_model: same outcomes in the practice replay, faster); the judge always uses gemini_model.
    trial_enabled: bool = True
    trial_argue_model: str = ""
    # Voice for the case chat (voice.py). Empty key = voice off.
    gradium_api_key: str = ""
    gradium_base: str = "https://api.gradium.ai/api"
    gradium_voice_id: str = "YTpq7expH9539ERJ"  # "Emma", English
    gradium_language: str = "en"

    # Basic-auth password for the hosted app (Cloud Run). Empty = no auth (local dev).
    app_password: str = ""
    app_user: str = "auditor"

    # Override storage locations (Cloud Run: ephemeral /tmp). Defaults: <repo>/data, <repo>/cache.
    data_dir_override: str = ""
    cache_dir_override: str = ""
    # Also store PBC responses in ClickHouse so the whole team (and the hosted app) share one cache.
    pbc_cache_clickhouse: bool = True

    # Hard cap on metered units the client may spend per dataset (safety net).
    unit_budget_practice: int = 2000
    unit_budget_final: int = 1000  # hard safety cap; set before the Final (raising it needs a redeploy)

    @property
    def data_dir(self) -> Path:
        return Path(self.data_dir_override) if self.data_dir_override else REPO_ROOT / "data"

    @property
    def cache_dir(self) -> Path:
        return Path(self.cache_dir_override) if self.cache_dir_override else REPO_ROOT / "cache"

    def unit_budget(self, dataset: str) -> int:
        return self.unit_budget_final if dataset == "final" else self.unit_budget_practice


@lru_cache
def settings() -> Settings:
    return Settings()
