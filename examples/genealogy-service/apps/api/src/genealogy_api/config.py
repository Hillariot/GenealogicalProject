from pathlib import Path
from typing import Literal

from pydantic import Field, RedisDsn, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Genealogy API"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    cors_origins: list[str] = ["http://localhost:3000"]
    postgres_host: str = "localhost"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str = "genealogy"
    postgres_user: str = "genealogy"
    postgres_password: SecretStr
    redis_url: RedisDsn = Field(default="redis://localhost:6379/0", repr=False)
    dependency_timeout_seconds: float = Field(default=3.0, gt=0, le=30)

    file_storage_root: Path = Path("/data/files")
    max_upload_bytes: int = Field(default=33554432, ge=1, le=536870912)
    max_image_pixels: int = Field(default=25000000, ge=1, le=80000000)
    max_image_dimension: int = Field(default=20000, ge=1, le=100000)
    verify_file_integrity_on_read: bool = True
    max_concurrent_uploads: int = Field(default=2, ge=1, le=16)
    upload_timeout_seconds: float = Field(default=60, gt=0, le=3600)

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )
