import os

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    admin_api_token: str = ""
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    # Model used for LLM query routing when the matching key is set.
    anthropic_model: str = "claude-sonnet-5-5"
    openai_model: str = "gpt-4o-mini"
    app_env: str = "development"
    log_level: str = "INFO"
    max_workspaces: int = 25
    max_demo_workspaces: int = 25
    max_concurrent_generations: int = 1
    public_synthetic_access: bool = True
    min_data_volume_free_bytes: int = 64 * 1024 * 1024
    # Distinct wrong owner passcodes (and, separately, setup codes) accepted
    # per window before further unproven guesses are refused.
    owner_auth_max_guesses: int = 10
    owner_auth_window_seconds: int = 900
    # Public demo starts per hour across all visitors; 0 disables the cap.
    max_demo_starts_per_hour: int = 20
    # A demo this young is never reclaimed to make room for another.
    demo_min_age_minutes: int = 120
    # Largest CSV workspace import accepted, all files together.
    max_import_megabytes: float = 50

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()


def get_admin_api_token() -> str:
    """Return the configured admin token, accepting the legacy ADMIN_TOKEN alias."""
    return settings.admin_api_token or os.getenv("ADMIN_TOKEN", "")
