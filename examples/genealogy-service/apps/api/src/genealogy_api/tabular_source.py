"""Bounded readers for CSV and standalone SQLite originals."""

import csv
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from genealogy_api.document_text import CSV, decode_txt
from genealogy_api.service_errors import ServiceError

MAX_COLUMNS = 64
MAX_TABLES = 16
MAX_CELL = 1024
PREVIEW_ROWS = 5
SQLITE_SIGNATURE = b"SQLite format 3\0"
CSV_TABLE = "CSV"


def _columns(names: list[str]) -> list[str]:
    if len(names) > MAX_COLUMNS:
        raise ServiceError(413, f"Поддерживается до {MAX_COLUMNS} столбцов в таблице")
    if (
        not names
        or len(set(names)) != len(names)
        or any(
            not name.strip() or len(name) > 128 or re.search(r"[\x00-\x1f\x7f]", name)
            for name in names
        )
    ):
        raise ServiceError(
            422, "Столбцам нужны непустые уникальные названия длиной до 128 символов"
        )
    return names


def _sample(value):
    if value is None:
        return None
    if isinstance(value, bytes):
        return "[BLOB]"
    text = str(value)
    return text if len(text) <= 160 else text[:160] + "…"


class CsvSource:
    def __init__(self, content: bytes):
        self.text = decode_txt(content)
        try:
            self.delimiter = csv.Sniffer().sniff(self.text[:8192], delimiters=",;\t|").delimiter
        except csv.Error as exc:
            # A quoted field may contain line breaks and throw off the sample.
            choices = []
            for separator in ",;\t|":
                try:
                    width = len(next(self.reader(separator), []))
                except ServiceError:
                    continue
                choices.append((width, separator))
            if not choices:
                raise ServiceError(422, "Не удалось прочитать заголовок CSV") from exc
            self.delimiter = max(choices, key=lambda item: item[0])[1]
        self.tables = {CSV_TABLE: _columns(next(self.reader(self.delimiter), []))}

    def reader(self, delimiter):
        stream = csv.reader(StringIO(self.text, newline=""), delimiter=delimiter, strict=True)
        try:
            yield from stream
        except csv.Error as exc:
            raise ServiceError(422, f"Некорректный CSV около строки {stream.line_num}") from exc

    def rows(self, table, columns, limit) -> Iterator[tuple]:
        header = self.tables[table]
        positions = [header.index(name) for name in columns]
        stream = self.reader(self.delimiter)
        next(stream)
        count = 0
        for number, row in enumerate(stream, 2):
            if not row:
                continue
            if len(row) != len(header):
                raise ServiceError(
                    422, f"Число полей CSV отличается от заголовка в записи {number}"
                )
            yield number, tuple(row[i] for i in positions)
            count += 1
            if count == limit:
                return


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class SqliteSource:
    delimiter = None

    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection
        self.tables = {}
        connection.set_authorizer(self._schema_access)
        table_list = list(connection.execute("PRAGMA main.table_list"))
        ordinary = [
            name
            for schema, name, category, _, _, _ in table_list
            if schema == "main" and category == "table" and not name.lower().startswith("sqlite_")
        ]
        if len(ordinary) > MAX_TABLES:
            raise ServiceError(413, f"Поддерживается до {MAX_TABLES} таблиц SQLite")
        for name in sorted(ordinary):
            if len(name) > 128 or not name.strip() or re.search(r"[\x00-\x1f\x7f]", name):
                raise ServiceError(422, "Недопустимое имя таблицы SQLite")
            fields = connection.execute(f"PRAGMA main.table_xinfo({_quoted(name)})")
            columns = [column for _, column, _, _, _, _, hidden in fields if hidden == 0]
            self.tables[name] = _columns(columns)
        if not self.tables:
            raise ServiceError(422, "В SQLite нет обычных таблиц для импорта")

    @staticmethod
    def _schema_access(action, name, argument, schema, context):
        if (
            action == sqlite3.SQLITE_PRAGMA
            and name in {"table_list", "table_xinfo"}
            and not context
        ):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    def rows(self, table, columns, limit) -> Iterator[tuple]:
        assert set(columns) <= set(self.tables[table])
        allowed = set(columns)

        def authorizer(action, name, column, schema, context):
            if not context and (
                action == sqlite3.SQLITE_SELECT
                or action == sqlite3.SQLITE_READ
                and schema == "main"
                and name == table
                and column in allowed
            ):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        self.connection.set_authorizer(authorizer)
        selection = ", ".join(_quoted(name) for name in columns)
        statement = f"SELECT {selection} FROM main.{_quoted(table)} NOT INDEXED LIMIT ?"
        with closing(self.connection.execute(statement, (limit,))) as cursor:
            yield from enumerate(cursor, 1)


@contextmanager
def open_source(content: bytes, mime: str):
    if mime == CSV:
        if content.startswith(SQLITE_SIGNATURE):
            raise ServiceError(
                415, "Файл SQLite нужно загрузить с расширением .sqlite, .sqlite3 или .db"
            )
        yield CsvSource(content)
        return

    if not content.startswith(SQLITE_SIGNATURE):
        raise ServiceError(415, "Файл не имеет формата SQLite")
    page_size = int.from_bytes(content[16:18], "big")
    if page_size == 1:
        page_size = 65536
    if (
        page_size < 512
        or page_size > 65536
        or page_size & (page_size - 1)
        or len(content) % page_size
    ):
        raise ServiceError(422, "Повреждённый или усечённый файл SQLite")

    try:
        with TemporaryDirectory(prefix="istoki-sqlite-") as directory:
            path = Path(directory) / "original.sqlite"
            path.write_bytes(content)
            uri = path.as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True, timeout=0, cached_statements=0)) as db:
                db.execute("PRAGMA query_only=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                if hasattr(db, "setconfig"):
                    db.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
                    db.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
                db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
                db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 128)
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1_000_000)
                db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 16_384)
                deadline, steps = monotonic() + 3, 0

                def progress():
                    nonlocal steps
                    steps += 1000
                    return steps > 1_000_000 or monotonic() > deadline

                db.set_progress_handler(progress, 1000)
                yield SqliteSource(db)
    except sqlite3.Error as exc:
        error = getattr(exc, "sqlite_errorcode", None)
        if error in {sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_TOOBIG, sqlite3.SQLITE_NOMEM}:
            raise ServiceError(413, "Чтение SQLite превысило допустимые ресурсы") from exc
        raise ServiceError(422, "SQLite повреждён или содержит неподдерживаемую схему") from exc


def inspect_tables(content: bytes, mime: str):
    with open_source(content, mime) as source:
        return {
            "format": "csv" if mime == CSV else "sqlite",
            "delimiter": source.delimiter,
            "tables": [
                {
                    "name": name,
                    "columns": columns,
                    "rows": [
                        [_sample(value) for value in row]
                        for _, row in source.rows(name, columns, PREVIEW_ROWS)
                    ],
                }
                for name, columns in source.tables.items()
            ],
        }
