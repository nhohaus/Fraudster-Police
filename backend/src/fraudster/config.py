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
    clickhouse_database: str = "fraudster"

    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-pro"
    gradium_api_key: str = ""

    # Hard cap on metered units the client may spend per dataset (safety net).
    unit_budget_practice: int = 2000
    unit_budget_final: int = 400

    @property
    def data_dir(self) -> Path:
        return REPO_ROOT / "data"

    @property
    def cache_dir(self) -> Path:
        return REPO_ROOT / "cache"

    def unit_budget(self, dataset: str) -> int:
        return self.unit_budget_final if dataset == "final" else self.unit_budget_practice


@lru_cache
def settings() -> Settings:
    return Settings()
