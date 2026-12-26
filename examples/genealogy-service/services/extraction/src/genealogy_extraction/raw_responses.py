"""Optional service-account-only raw response capture on POSIX."""

import argparse
import logging
import os
import re
import stat
from pathlib import Path
from time import time
from uuid import uuid4

logger = logging.getLogger(__name__)
CAPTURE_NAME = re.compile(
    r"(?:review|batch|entities|facts|extract|semantic)-[0-9a-f]{32}\.response(?:\.tmp)?"
    r"|(?:semantic|review)-[0-9a-f]{32}\.request(?:\.tmp)?"
)
MAX_FILES = 128
MAX_BYTES = 4 * 1024 * 1024


class ResponseCapture:
    def __init__(self, path: Path, ttl: int):
        if os.name != "posix" or not path.is_absolute():
            raise ValueError("Raw capture requires a private absolute POSIX directory")
        if not 1 <= ttl <= 86400:
            raise ValueError("Raw capture retention must be 1–86400 seconds")
        self.path, self.ttl = path, ttl
        self.prune()

    def _check_directory(self):
        info = self.path.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o700
            or self.path.resolve(strict=True) != self.path
            or any((parent / ".git").exists() for parent in (self.path, *self.path.parents))
        ):
            raise ValueError("Raw capture requires an owned mode 0700 directory outside Git")

    def prune(self, *, keep=MAX_FILES):
        self._check_directory()
        cutoff = time() - self.ttl
        remaining = []
        for path in self.path.iterdir():
            if not CAPTURE_NAME.fullmatch(path.name):
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                continue
            if info.st_mtime <= cutoff:
                path.unlink(missing_ok=True)
            elif path.suffix != ".tmp":
                remaining.append((info.st_mtime, path))
        for _, path in sorted(remaining, reverse=True)[keep:]:
            path.unlink(missing_ok=True)

    def save(self, body, stage="extract", *, kind="response", capture_id=None):
        if (
            stage not in {"review", "batch", "entities", "facts", "extract", "semantic"}
            or not (kind == "response" or (stage in {"semantic", "review"} and kind == "request"))
            or (capture_id is not None and not re.fullmatch(r"[0-9a-f]{32}", capture_id))
            or len(body) > MAX_BYTES
        ):
            return
        temporary = None
        try:
            self.prune(keep=MAX_FILES - 1)
            target = self.path / f"{stage}-{capture_id or uuid4().hex}.{kind}"
            temporary = target.with_suffix(f".{kind}.tmp")
            fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(body)
            temporary.replace(target)
            self.prune()
        except (OSError, ValueError):
            # The payload, path and underlying exception can contain private information.
            logger.warning("Raw model response capture failed")
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Unable to remove temporary response capture")


def main():
    parser = argparse.ArgumentParser(description="Purge expired private NLP response captures")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--ttl", type=int, required=True)
    args = parser.parse_args()
    ResponseCapture(args.directory, args.ttl)


if __name__ == "__main__":
    main()
