"""Settings, read from NTESTS_* environment variables (or a .env file next to where the server starts)."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix='NTESTS_', env_file='.env', extra='ignore')

    database_url: str = 'postgresql+psycopg://ntests:ntests@localhost:5432/ntests'
    # The Ed25519 private key that signs access tokens, licences and config. In production it comes from the host's
    # secret store and is never committed; `python -m ntests_server.cli make-signing-key PATH` makes one.
    signing_key_path: Path = Path('signing-key.pem')
    # Only for local development and tests: make the key above when it is missing
    create_signing_key: bool = False
    # Where the built admin site lives (apps/admin/dist); served at / when present
    admin_dist: Path = Path(__file__).resolve().parents[2] / 'apps' / 'admin' / 'dist'
    # The address people open to approve a desktop sign-in; shown in the desktop app
    public_url: str = 'http://localhost:8080'
    access_token_minutes: int = 60
    admin_session_hours: int = 12
    refresh_token_days: int = 60
    device_code_minutes: int = 10
    licence_days: int = 30
    # How long the desktop keeps working on a licence it can't renew because it is offline
    offline_grace_days: int = 14
    # Cookies need https outside local development
    secure_cookies: bool = False


@lru_cache
def settings() -> Settings:
    return Settings()
