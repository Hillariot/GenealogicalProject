from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from genealogy_extraction.qwen import QwenSettings
from pydantic import Field, RedisDsn, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

GPUOCREngine = Literal["manuscript", "crnn", "kansallis"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
        env_nested_delimiter="__",
    )

    auth_cookie_secure: bool = True
    auth_session_seconds: int = Field(default=3600, ge=60, le=86400)
    auth_login_max_requests: int = Field(default=20, ge=1, le=1000)
    auth_login_window_seconds: int = Field(default=300, ge=10, le=3600)
    max_concurrent_password_checks: int = Field(default=2, ge=1, le=8)

    openlist_enabled: bool = False
    openlist_source_mode: Literal["remote", "local", "hybrid"] = "remote"
    openlist_local_dsn: SecretStr | None = None
    openlist_local_schema: str = Field(
        default="openlist_index", pattern=r"^openlist_[a-z0-9_]{1,48}$"
    )
    openlist_api_url: str = "https://ru.openlist.wiki/api.php"
    openlist_user_agent: str | None = None
    openlist_request_timeout_seconds: float = Field(default=8, gt=0, le=300)
    openlist_operation_timeout_seconds: float = Field(default=45, gt=0, le=300)
    openlist_requests_per_second: float = Field(default=1, gt=0, le=10)
    openlist_max_retries: int = Field(default=1, ge=0, le=5)
    openlist_max_search_calls: int = Field(default=4, ge=1, le=16)
    openlist_max_record_calls: int = Field(default=5, ge=1, le=50)
    openlist_max_concurrent_operations: int = Field(default=2, ge=1, le=8)

    # Public documentation is opt-in; the root local Compose enables it.
    docs_enabled: bool = False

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
    alembic_config_path: Path = Path(__file__).resolve().parents[2] / "alembic.ini"

    file_storage_root: Path = Path("/data/files")
    max_upload_bytes: int = Field(default=33554432, ge=1, le=536870912)
    max_image_pixels: int = Field(default=25000000, ge=1, le=80000000)
    max_image_dimension: int = Field(default=20000, ge=1, le=100000)
    max_pdf_pages: int = Field(default=50, ge=1, le=200)
    max_pdf_total_pixels: int = Field(default=100000000, ge=1, le=500000000)
    pdf_render_dpi: int = Field(default=200, ge=72, le=300)
    pdf_render_timeout_seconds: float = Field(default=45, gt=0, le=120)
    verify_file_integrity_on_read: bool = True
    max_concurrent_uploads: int = Field(default=2, ge=1, le=16)
    upload_timeout_seconds: float = Field(default=60, gt=0, le=3600)

    result_storage_root: Path = Path("/data/results")
    enable_local_corrections: bool = Field(default=False, deprecated=True)
    max_result_bytes: int = Field(default=16777216, ge=1024, le=67108864)
    ocr_node_url: str | None = None
    ocr_node_token: SecretStr | None = Field(default=None, repr=False)
    ocr_node_engine: GPUOCREngine = "manuscript"
    ocr_node_compare_engines: list[GPUOCREngine] = Field(default_factory=list, max_length=2)
    ocr_node_compare_document_id: str | None = Field(default=None, min_length=1, max_length=128)
    ocr_python: str = "python"
    ocr_catalog_path: Path | None = None
    ocr_weights_root: Path | None = None
    ocr_profile: str | None = None
    ocr_page_timeout_seconds: int = Field(default=180, ge=1, le=3600)

    postgres_schema: str | None = Field(default=None, pattern=r"^[a-z_][a-z0-9_]{0,62}$")

    relationship_publication_threshold: float | None = Field(
        default=None, ge=0, le=100, allow_inf_nan=False
    )
    qwen: QwenSettings = Field(default_factory=QwenSettings)
    nlp_extraction_mode: Literal["standard", "hybrid", "semantic"] = "standard"
    nlp_page_timeout_seconds: float = Field(default=180, gt=0, le=86400, allow_inf_nan=False)
    hybrid_max_reviews: int = Field(default=4, ge=0, le=32)
    hybrid_min_batch_chars: int = Field(default=1000, ge=1, le=2000000)
    hybrid_min_batch_units: int = Field(default=8, ge=2, le=10000)
    nlp_hybrid_cache_enabled: bool = False
    nlp_hybrid_memory_enabled: bool = False
    nlp_model_revision: str | None = Field(default=None, max_length=256)
    hybrid_max_memory_items: int = Field(default=256, ge=1, le=5000)
    hybrid_max_memory_chars: int = Field(default=900, ge=64, le=4000)
    nlp_cache_max_entries: int = Field(default=128, ge=1, le=1024)
    nlp_cache_max_bytes: int = Field(default=1048576, ge=1024, le=16777216)
    nlp_cache_ttl_seconds: int = Field(default=900, ge=1, le=86400)
    nlp_extraction_enabled: bool = False
    nlp_matching_enabled: bool = False
    auto_relationship_inference: bool = False
    processing_enabled: bool = False
    auto_process_uploads: bool = False
    processing_handler: str | None = Field(
        default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$"
    )
    processing_max_attempts: int = Field(default=3, ge=1, le=10)
    processing_timeout_seconds: int = Field(default=240, ge=1, le=86400)
    worker_job_timeout_seconds: int = Field(default=300, ge=2, le=90000)
    job_lease_seconds: int = Field(default=60, ge=3, le=3600)
    job_heartbeat_seconds: float = Field(default=10, gt=0, le=600)
    retry_base_seconds: float = Field(default=5, ge=0, le=3600)
    retry_max_seconds: float = Field(default=300, ge=0, le=86400)
    outbox_poll_seconds: float = Field(default=2, gt=0, le=300)
    outbox_redelivery_seconds: float = Field(default=60, gt=0, le=3600)
    queue_name: str = Field(default="genealogy", pattern=r"^[A-Za-z0-9_-]{1,64}$")
    queue_message_ttl_seconds: int = Field(default=120, ge=1, le=86400)
    queue_socket_timeout_seconds: float = Field(default=2, gt=0, le=30)

    @field_validator(
        "processing_handler",
        "postgres_schema",
        "ocr_catalog_path",
        "ocr_weights_root",
        "ocr_profile",
        "ocr_node_url",
        "ocr_node_token",
        "ocr_node_compare_document_id",
        mode="before",
    )
    @classmethod
    def empty_configuration(cls, value):
        return value or None

    @field_validator("ocr_node_url")
    @classmethod
    def validate_ocr_node_url(cls, value):
        if value is None:
            return None
        try:
            url = urlsplit(value)
            if (
                url.scheme != "http"
                or not url.hostname
                or url.port == 0
                or url.username is not None
                or url.path not in {"", "/"}
                or any(char in value for char in "?#\\")
                or not value.isascii()
                or not value.isprintable()
                or any(char.isspace() for char in value)
            ):
                raise ValueError
        except ValueError:
            raise ValueError("OCR_NODE_URL must be an internal HTTP origin") from None
        return value.rstrip("/")

    @model_validator(mode="after")
    def validate_openlist_configuration(self):
        if (
            self.openlist_enabled
            and self.openlist_source_mode != "local"
            and not self.openlist_user_agent
        ):
            raise ValueError("OPENLIST_USER_AGENT is required when Open List is enabled")
        if (
            self.openlist_enabled
            and self.openlist_source_mode != "remote"
            and not self.openlist_local_dsn
        ):
            raise ValueError("OPENLIST_LOCAL_DSN is required for local or hybrid Open List")
        return self

    @model_validator(mode="after")
    def processing_configuration(self):
        if self.nlp_hybrid_cache_enabled or self.nlp_hybrid_memory_enabled:
            if self.nlp_extraction_mode != "hybrid" or not (
                self.nlp_model_revision and self.nlp_model_revision.strip()
            ):
                raise ValueError(
                    "Hybrid reuse requires hybrid mode and an immutable NLP_MODEL_REVISION"
                )
        if self.ocr_node_compare_engines:
            engines = [self.ocr_node_engine, *self.ocr_node_compare_engines]
            if len(engines) != len(set(engines)):
                raise ValueError("OCR primary and comparison engines must be distinct")
            if not self.ocr_node_url or not self.ocr_node_compare_document_id:
                raise ValueError(
                    "GPU comparison requires OCR_NODE_URL and OCR_NODE_COMPARE_DOCUMENT_ID"
                )
        if self.processing_enabled and not self.processing_handler:
            raise ValueError("PROCESSING_HANDLER is required when processing is enabled")
        if (
            self.processing_enabled
            and self.processing_handler == "genealogy_api.pipeline:process"
            and not self.ocr_node_url
        ):
            if not self.ocr_catalog_path or not self.ocr_weights_root or not self.ocr_profile:
                raise ValueError(
                    "Built-in pipeline requires OCR_CATALOG_PATH, OCR_WEIGHTS_ROOT, OCR_PROFILE"
                )
        if (
            self.result_storage_root.absolute() == self.file_storage_root.absolute()
            or self.result_storage_root.absolute().is_relative_to(self.file_storage_root.absolute())
            or self.file_storage_root.absolute().is_relative_to(self.result_storage_root.absolute())
        ):
            raise ValueError("Original and result roots must be separate")
        if self.job_lease_seconds < 3 * self.job_heartbeat_seconds:
            raise ValueError("Lease must cover at least three heartbeat intervals")
        if self.worker_job_timeout_seconds <= self.processing_timeout_seconds:
            raise ValueError("RQ timeout must exceed processing timeout")
        return self

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
            query={"options": "-csearch_path=" + self.postgres_schema}
            if self.postgres_schema
            else {},
        )
