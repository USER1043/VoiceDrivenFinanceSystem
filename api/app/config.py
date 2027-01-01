from functools import lru_cache
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration. Nothing else in the app reads os.environ."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    database_url: str = "postgresql+psycopg://voxfin:voxfin@localhost:5432/voxfin"

    # The admin: created on startup if missing, and always kept an admin.
    owner_email: str = "me@example.com"
    timezone: str = "Asia/Kolkata"

    # "dev" trusts every request as the admin (local only).
    # "password" means real accounts: email + password and/or Google (required in production).
    auth_mode: Literal["dev", "password"] = "dev"
    # Optional argon2 hash (`python -m app.auth hash-password`) used to give the admin a
    # password on first start; after that passwords live in the database.
    owner_password_hash: str = ""
    session_days: int = 90
    # Anyone with the URL can create an account while this is on.
    signup_enabled: bool = True
    # The public address, e.g. https://voxfin.onrender.com. Needed for Google sign-in.
    public_url: str = ""
    # Google sign-in (optional): an OAuth "Web application" client from Google Cloud.
    google_client_id: str = ""
    google_client_secret: str = ""
    # Per-user cap on voice/typed commands, protecting the shared free AI quotas.
    commands_per_10_minutes: int = 30

    # ---------- Voice and language (M2) ----------
    # All optional. Without keys, the browser does speech-to-text and a built-in rule parser
    # understands the command. Model ids live here because free tiers change them.
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_stt_model: str = "whisper-large-v3-turbo"
    groq_llm_model: str = "openai/gpt-oss-20b"
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    gemini_llm_model: str = "gemini-flash-lite-latest"
    # Reads receipt photos; must accept images. Gemini's model above already does.
    groq_vision_model: str = "qwen/qwen3.8-27b"
    ai_timeout_seconds: float = 8.0
    receipt_timeout_seconds: float = 25.0
    pending_action_minutes: int = 10

    # ---------- Reminders (M4) ----------
    # Web Push keys from `uv run python -m app.push generate-keys`. Without them, bills still
    # work but no notifications are sent.
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    # Contact for push services, as mailto: or https:; defaults to the admin's email.
    vapid_subject: str = ""
    # Who may trigger the daily reminder run. Either the GitHub repository (owner/name) whose
    # reminders.yml workflow calls in with GitHub's signed OIDC token (no secret to share),
    # or a shared secret for another scheduler. With neither set, the trigger is off.
    reminders_github_repo: str = ""
    cron_secret: str = ""

    # Directory with the built PWA (web/dist). Served at "/" when present.
    web_dist_dir: str = "../web/dist"

    @field_validator("database_url")
    @classmethod
    def _use_psycopg_driver(cls, url: str) -> str:
        # Hosted Postgres (Neon, Render) hands out postgres:// URLs; SQLAlchemy needs the driver.
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url.removeprefix(prefix)
        return url

    @model_validator(mode="after")
    def _check_auth(self) -> "Settings":
        if self.environment == "production" and self.auth_mode != "password":
            raise ValueError("AUTH_MODE must be 'password' in production")
        if self.owner_password_hash and not self.owner_password_hash.startswith("$argon2"):
            raise ValueError("OWNER_PASSWORD_HASH must be an argon2 hash")
        if self.google_enabled and not self.public_url.startswith(("https://", "http://localhost")):
            raise ValueError("PUBLIC_URL (https://...) is required for Google sign-in")
        return self

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def push_enabled(self) -> bool:
        return bool(self.vapid_public_key and self.vapid_private_key)

    @property
    def admin_email(self) -> str:
        return self.owner_email.strip().lower()

    @property
    def secure_cookies(self) -> bool:
        return self.environment == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
