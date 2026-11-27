"""Explicit validated configuration; no environment, secrets or I/O at import."""

from typing import Annotated

from genealogy_search.models import Model
from pydantic import Field, HttpUrl, StringConstraints, field_validator, model_validator

PositiveSeconds = Annotated[float, Field(gt=0, le=300, allow_inf_nan=False)]


class OpenListClientConfig(Model):
    api_url: HttpUrl = HttpUrl("https://ru.openlist.wiki/api.php")
    user_agent: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=10, max_length=256)
    ]
    request_timeout_seconds: PositiveSeconds = 10
    operation_timeout_seconds: PositiveSeconds = 45
    max_results: int = Field(default=50, ge=1, le=1000, strict=True)
    requests_per_second: float = Field(default=1, gt=0, le=10, allow_inf_nan=False)
    max_retries: int = Field(default=2, ge=0, le=5, strict=True)
    retry_base_seconds: PositiveSeconds = 1
    max_retry_delay_seconds: PositiveSeconds = 30
    max_response_bytes: int = Field(default=4000000, ge=1024, le=16000000, strict=True)
    maxlag: int | None = Field(default=5, ge=0, le=60, strict=True)

    @field_validator("api_url")
    @classmethod
    def explicit_https_endpoint(cls, value):
        if (
            value.scheme != "https"
            or value.username is not None
            or value.password is not None
            or value.query is not None
            or value.fragment is not None
        ):
            raise ValueError("Use an explicit HTTPS API endpoint without credentials or query")
        return value

    @field_validator("user_agent")
    @classmethod
    def identifiable_header(cls, value):
        if not value.isascii() or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("User-Agent must be a printable ASCII HTTP header")
        if "/" not in value:
            raise ValueError("Provide an identifying product/version User-Agent")
        return value

    @model_validator(mode="after")
    def retry_bounds(self):
        if self.retry_base_seconds > self.max_retry_delay_seconds:
            raise ValueError("Retry base cannot exceed the maximum retry delay")
        return self


class MediaWikiAPIMetadata(Model):
    generator: str = Field(min_length=1, max_length=256)
    modules: tuple[str, ...]
    max_search_limit: int = Field(ge=1, strict=True)
