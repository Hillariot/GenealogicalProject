"""Version control boundary; Git remains optional for local projects."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class FileChange:
    path: str
    kind: str
    before: str | None
    after: str | None


class VersionControlAdapter(ABC):
    @abstractmethod
    def state(self) -> dict[str, Any]: ...

    @abstractmethod
    def changes(self, baseline: dict[str, str]) -> list[FileChange]: ...


from devbridge.version_control.git import GitAdapter as GitAdapter  # noqa: E402
