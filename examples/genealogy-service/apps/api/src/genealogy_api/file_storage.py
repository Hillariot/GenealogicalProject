"""Immutable local originals; caller filenames and paths are never used."""

import hashlib
import hmac
import json
import logging
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol
from uuid import uuid4

from PIL import Image

from genealogy_api.document_text import (
    DOCX,
    IMPORT_MIMES,
    MAX_TEXT_BYTES,
    SOURCE_EXTENSIONS,
    TXT,
    decode_txt,
    extract_docx,
    read_bounded,
)
from genealogy_api.service_errors import ServiceError

CHUNK_SIZE = 65536
KEY = re.compile(r"[0-9a-f]{32}", re.ASCII)
MIMES = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "TIFF": "image/tiff",
    "WEBP": "image/webp",
    "BMP": "image/bmp",
}
EXTENSIONS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".tif": "TIFF",
    ".tiff": "TIFF",
    ".webp": "WEBP",
    ".bmp": "BMP",
}
PDF = "application/pdf"


def filename_mime(filename: str) -> str:
    extension = Path(filename).suffix.lower()
    if extension == ".pdf":
        return PDF
    if extension in SOURCE_EXTENSIONS:
        return SOURCE_EXTENSIONS[extension]
    image_format = EXTENSIONS.get(extension)
    if image_format is None:
        raise ServiceError(415, "Неподдерживаемый формат файла")
    return MIMES[image_format]


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FileMetadata:
    key: str
    size: int
    mime_type: str
    sha256: str


@dataclass
class StagedFile:
    metadata: FileMetadata
    published: bool = False
    text: str | None = None


class FileStorage(Protocol):
    def is_finalized(self, metadata: FileMetadata) -> bool: ...
    def stage(self, source: BinaryIO, *, text_mime: str | None = None) -> StagedFile: ...
    def publish(self, staged: StagedFile) -> None: ...
    def discard(self, staged: StagedFile) -> None: ...
    def complete(self, staged: StagedFile) -> None: ...
    def remove(self, metadata: FileMetadata) -> None: ...
    def open(self, metadata: FileMetadata, *, verify: bool = True) -> BinaryIO: ...


def unavailable() -> ServiceError:
    return ServiceError(503, "Original image storage unavailable")


class LocalFileStorage:
    def __init__(self, root: Path, *, max_bytes: int, max_pixels: int, max_dimension: int):
        self.root = root.absolute()
        self.max_bytes, self.max_pixels, self.max_dimension = max_bytes, max_pixels, max_dimension

    def _directory(self, path: Path) -> None:
        if path.is_symlink() or path.is_junction() or path.resolve() != path.absolute():
            raise unavailable()
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.is_dir() or path.is_symlink() or path.is_junction():
            raise unavailable()

    def _path(self, key: str, area: str = "") -> Path:
        if not KEY.fullmatch(key):
            raise unavailable()
        parent = self.root / area
        suffix = ".part" if area == ".staging" else (".json" if area == ".pending" else "")
        candidate = parent / (key + suffix)
        if (
            parent.resolve() != parent.absolute()
            or candidate.is_symlink()
            or candidate.is_junction()
        ):
            raise unavailable()
        if candidate.resolve().parent != parent:
            raise unavailable()
        return candidate

    def _sync_directory(self, path: Path) -> None:
        if os.name != "nt":
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def _validate_image(self, path: Path) -> str:
        with path.open("rb") as source:
            signature = source.read(16)
        if not signature:
            raise ServiceError(415, "Файл пустой")
        if signature.startswith(b"\x89PNG\r\n\x1a\n"):
            expected = "PNG"
        elif signature.startswith(b"\xff\xd8\xff"):
            expected = "JPEG"
        elif signature[:4] in {b"II*\x00", b"MM\x00*"}:
            expected = "TIFF"
        elif signature.startswith(b"RIFF") and signature[8:12] == b"WEBP":
            expected = "WEBP"
        elif signature.startswith(b"BM"):
            expected = "BMP"
        else:
            raise ServiceError(415, "Файл повреждён или не является корректным изображением")
        try:
            with Image.open(path, formats=list(MIMES)) as image:
                if image.format != expected:
                    raise ServiceError(
                        422, "Файл повреждён или не является корректным изображением"
                    )
                width, height = image.size
                if (
                    min(width, height) < 1
                    or max(width, height) > self.max_dimension
                    or width * height > self.max_pixels
                ):
                    raise ServiceError(413, "Image dimensions exceed the configured limit")
                image.verify()
            with Image.open(path, formats=list(MIMES)) as image:
                try:
                    image.seek(1)
                except EOFError:
                    image.seek(0)
                else:
                    raise ServiceError(
                        415, "Загружайте по одному изображению на страницу документа"
                    )
                image.load()  # Reject truncated data, never save/re-encode the original.
        except (Image.DecompressionBombError, MemoryError) as exc:
            raise ServiceError(413, "Image dimensions exceed the configured limit") from exc
        except ServiceError:
            raise
        except Exception as exc:
            raise ServiceError(
                422, "Файл повреждён или не является корректным изображением"
            ) from exc
        return MIMES[expected]

    def stage(self, source: BinaryIO, *, text_mime: str | None = None) -> StagedFile:
        key, created = uuid4().hex, False
        limit = (
            min(self.max_bytes, MAX_TEXT_BYTES)
            if text_mime and text_mime != PDF
            else self.max_bytes
        )
        try:
            for directory in (self.root, self.root / ".staging", self.root / ".pending"):
                self._directory(directory)
            if self._path(key).exists() or self._path(key, ".pending").exists():
                raise unavailable()
            path = self._path(key, ".staging")
            with path.open("xb") as target:
                created = True
                path.chmod(0o600)
                size = 0
                incoming_digest = hashlib.sha256()
                while chunk := source.read(CHUNK_SIZE):
                    size += len(chunk)
                    if size > limit:
                        raise ServiceError(
                            413,
                            "Файл превышает допустимый размер"
                            if text_mime
                            else "Image exceeds the configured byte limit",
                        )
                    incoming_digest.update(chunk)
                    target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
            text = None
            if text_mime is None:
                mime = self._validate_image(path)
            else:
                mime = text_mime
                with path.open("rb") as stream:
                    if mime == DOCX:
                        text = extract_docx(stream)
                    elif mime == TXT:
                        text = decode_txt(read_bounded(stream))
                    elif mime == PDF:
                        if stream.read(5) != b"%PDF-":
                            raise ServiceError(422, "Файл повреждён или не является корректным PDF")
                    elif mime not in IMPORT_MIMES:
                        raise ServiceError(415, "Неподдерживаемый формат файла")
            digest, saved_size = hashlib.sha256(), 0
            with path.open("rb") as saved:
                while chunk := saved.read(CHUNK_SIZE):
                    digest.update(chunk)
                    saved_size += len(chunk)
            if saved_size != size or not hmac.compare_digest(
                digest.hexdigest(), incoming_digest.hexdigest()
            ):
                raise unavailable()
            metadata = FileMetadata(key, saved_size, mime, digest.hexdigest())
            journal = self._path(key, ".pending")
            intent = self._path(key, ".staging").with_suffix(".intent")
            with intent.open("x", encoding="utf-8") as handle:
                json.dump(
                    {
                        "file_id": "id_" + key,
                        "key": key,
                        "size": saved_size,
                        "sha256": metadata.sha256,
                        "mime_type": mime,
                    },
                    handle,
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.link(intent, journal)
            intent.unlink()
            self._sync_directory(journal.parent)
            return StagedFile(metadata, text=text)
        except BaseException as exc:
            if created:
                for area in (".staging", ".pending"):
                    try:
                        self._path(key, area).unlink(missing_ok=True)
                        if area == ".staging":
                            self._path(key, area).with_suffix(".intent").unlink(missing_ok=True)
                    except (OSError, ServiceError):
                        logger.error("Unfinished staging cleanup; reconciliation required")
            if isinstance(exc, OSError):
                raise unavailable() from exc
            raise

    def publish(self, staged: StagedFile) -> None:
        try:
            os.link(self._path(staged.metadata.key, ".staging"), self._path(staged.metadata.key))
            staged.published = True
            self._sync_directory(self.root)
            self._path(staged.metadata.key, ".staging").unlink()
            self._sync_directory(self.root / ".staging")
        except OSError as exc:
            raise unavailable() from exc

    def complete(self, staged: StagedFile) -> None:
        try:
            self._path(staged.metadata.key, ".pending").unlink(missing_ok=True)
            self._sync_directory(self.root / ".pending")
        except (OSError, ServiceError):
            logger.error("Committed upload intent retained; reconciliation required")

    def discard(self, staged: StagedFile) -> None:
        if staged.published:
            self._path(staged.metadata.key).unlink(missing_ok=True)
            self._sync_directory(self.root)
        self._path(staged.metadata.key, ".staging").unlink(missing_ok=True)
        self.complete(staged)

    def remove(self, metadata: FileMetadata) -> None:
        path = self._path(metadata.key)
        if not self.root.is_dir():
            raise unavailable()
        if path.exists():
            with self.open(metadata, verify=True):
                pass
        try:
            path.unlink(missing_ok=True)
            self._path(metadata.key, ".pending").unlink(missing_ok=True)
            self._sync_directory(self.root)
        except OSError as exc:
            raise unavailable() from exc

    def is_finalized(self, metadata: FileMetadata) -> bool:
        if (
            self._path(metadata.key, ".pending").exists()
            or self._path(metadata.key, ".staging").exists()
        ):
            return False
        with self.open(metadata, verify=True):
            return True

    def open(self, metadata: FileMetadata, *, verify: bool = True) -> BinaryIO:
        handle = None
        try:
            if (
                metadata.mime_type
                not in {*MIMES.values(), *SOURCE_EXTENSIONS.values(), *IMPORT_MIMES, PDF}
                or metadata.size < 0
                or not re.fullmatch(r"[0-9a-f]{64}", metadata.sha256)
            ):
                raise unavailable()
            path = self._path(metadata.key)
            flags = (
                os.O_RDONLY
                | getattr(os, "O_BINARY", 0)
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0)
            )
            handle = os.fdopen(os.open(path, flags), "rb")
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != metadata.size:
                raise ServiceError(503, "Original image integrity check failed")
            if verify:
                digest = hashlib.sha256()
                while chunk := handle.read(CHUNK_SIZE):
                    digest.update(chunk)
                if not hmac.compare_digest(digest.hexdigest(), metadata.sha256):
                    raise ServiceError(503, "Original image integrity check failed")
                handle.seek(0)
            return handle
        except BaseException as exc:
            if handle is not None:
                handle.close()
            if isinstance(exc, OSError):
                raise unavailable() from exc
            raise
