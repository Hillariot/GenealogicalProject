from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator


class OpenListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=2, max_length=256)
    limit: int = Field(default=20, ge=1, le=50)


class OpenListSource(BaseModel):
    """An external source reference in the local API, independent of the upstream format."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)

    id: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
    title: str = Field(min_length=1, max_length=512)
    url: HttpUrl

    @field_validator("url")
    @classmethod
    def public_source_url(cls, url: HttpUrl) -> HttpUrl:
        if url.username is not None or url.password is not None:
            raise ValueError("Source URL must not contain credentials")
        return url


class OpenListResults(BaseModel):
    items: list[OpenListSource] = Field(max_length=50)


class OpenListProvider(Protocol):
    """A configured adapter translates validated external records to local sources."""

    async def search(self, query: OpenListQuery) -> Sequence[OpenListSource]: ...


class OpenListUnavailable(Exception):
    """A provider cannot currently return source references."""
