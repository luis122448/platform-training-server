"""Runtime configuration, read once from environment variables (ConfigMap + Secret in Kubernetes)."""
import os
from dataclasses import dataclass
from pathlib import Path


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise RuntimeError(f"Missing required environment variable {name}")
    return value


@dataclass(frozen=True)
class Settings:
    # Database (same variables as the Spring Boot backend)
    postgres_host: str
    postgres_port: int
    postgres_database: str
    postgres_username: str
    postgres_password: str
    # Security
    jwt_secret: str
    media_signing_secret: str
    signed_url_ttl_seconds: int
    # HTTP
    api_prefix: str  # public prefix served by the app itself (no URL rewrite in the gateway)
    media_prefix: str  # public prefix served by media-nginx
    max_upload_bytes: int
    # Storage
    data_dir: Path
    keep_originals: bool
    # Worker
    worker_poll_seconds: int
    worker_stale_seconds: int
    worker_max_attempts: int
    ffmpeg_threads: int
    ffmpeg_preset: str

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def originals_dir(self) -> Path:
        return self.data_dir / "originals"

    @property
    def database_url(self) -> str:
        from sqlalchemy.engine import URL

        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_username,
            password=self.postgres_password,
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_database,
        ).render_as_string(hide_password=False)


def load_settings() -> Settings:
    return Settings(
        postgres_host=_env("POSTGRES_HOST", "localhost"),
        postgres_port=int(_env("POSTGRES_PORT", "5432")),
        postgres_database=_env("POSTGRES_DATABASE", "platform_training"),
        postgres_username=_env("POSTGRES_USERNAME", "platform_training"),
        postgres_password=_env("POSTGRES_PASSWORD", ""),
        jwt_secret=_env("JWT_SECRET", ""),
        media_signing_secret=_env("MEDIA_SIGNING_SECRET", ""),
        signed_url_ttl_seconds=int(_env("SIGNED_URL_TTL_SECONDS", str(6 * 3600))),
        api_prefix=_env("API_PREFIX", "/media-api").rstrip("/"),
        media_prefix=_env("MEDIA_PREFIX", "/media").rstrip("/"),
        max_upload_bytes=int(_env("MAX_UPLOAD_BYTES", str(4 * 1024**3))),
        data_dir=Path(_env("DATA_DIR", "/data")),
        keep_originals=_env("KEEP_ORIGINALS", "false").lower() in ("1", "true", "yes"),
        worker_poll_seconds=int(_env("WORKER_POLL_SECONDS", "5")),
        worker_stale_seconds=int(_env("WORKER_STALE_SECONDS", "300")),
        worker_max_attempts=int(_env("WORKER_MAX_ATTEMPTS", "3")),
        ffmpeg_threads=int(_env("FFMPEG_THREADS", "0")),
        ffmpeg_preset=_env("FFMPEG_PRESET", "veryfast"),
    )


settings = load_settings()
