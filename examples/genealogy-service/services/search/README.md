# C-03.1 — поиск: контракты и программная основа

Пакет `genealogy-search`, Python 3.12+, Pydantic 2. Исходники: `src/genealogy_search`.
Владелец C. Общие JSON-контракты и публичные интерфейсы C-01/C-02 не изменяются.
Модели и базовый API не импортируют PostgreSQL, SQLAlchemy, FastAPI, OCR runtime
или extraction. Optional-адаптеры подключают B только при вызове.

## Архитектура

```text
SearchQuery -> CandidateProvider -> CandidateBatch
                         |                |
                    SourceReader    CandidateAnalyzer -> Analysis | None
                                          |
                                    EvidenceAssembler -> SearchHit
                                          |
                                PipelineSearchEngine -> SearchResult

SearchIndexer.upsert/remove       (отдельный будущий интерфейс записи)
```

`PipelineSearchEngine` — работающий оркестратор с явно передаваемыми источником,
поставщиком кандидатов и анализатором. Он проверяет возможности пары
provider/analyzer, точную версию источника, цитату, ID упоминания, согласованность
сохранённых координат, фильтры document/source/type, исключение неактуальных
снимков, дедупликацию, сортировку и пагинацию. Индексация и review из `search()`
не вызываются. `EvidenceAssembler` можно использовать самостоятельно.

Полнотекстовый и fuzzy-провайдеры здесь не реализованы. Нет SQL-индексов,
миграций, новых HTTP endpoints, UI, OCR-модели или новых алгоритмов родства.
`CandidateProvider.capabilities` описывает возможности всей настроенной пары
provider/analyzer. Пара обязана применять все заявленные критерии, включая
семантику дат и родственников. Неподдерживаемое поле или режим приводит к
`NotImplementedError` до извлечения кандидатов. Подмена fuzzy обычным поиском
или молчаливое игнорирование фильтра недопустимы.

## Запросы

Все содержательные поля независимы: `text`, `surname`, `given_name`, `patronymic`,
`alternative_spellings`, `dates`, `place`, `relatives`, `document_type`,
`document_id`, `source_id`. Достаточно одного. Полностью пустой запрос запрещён;
пустые необязательные текстовые поля трактуются как отсутствующие. Пустое
альтернативное написание, неинформативный родственник и неверный ID запрещены.
`mode`: `normal`, `exact`, `fuzzy`. `limit`: 1–100; `offset` начинается с нуля.
`sort`: `score_desc` или `source_asc`; порядок при равном score детерминирован.
`include_stale=False` по умолчанию. Одна страница не описывает весь корпус:
`matched_in_pool` — число после анализа и дедупликации в предоставленном пуле;
`truncated=True` означает неполный пул. Общего total корпуса API не обещает.

```python
from genealogy_search import SearchQuery, DateFilter, RelativeFilter, normalize_query
from genealogy_matching import HistoricalDate

text_only = SearchQuery(text="ревизская сказка", limit=10)
by_surname = SearchQuery(surname="Петровъ")
combined = SearchQuery(
    surname="Петровъ",
    given_name="Іоаннъ",
    alternative_spellings=("Пѣтровъ",),
    dates=(
        DateFilter(
            semantic="birth",
            date=HistoricalDate(
                precision="approximate",
                value="1860",
                original="около 1860",
                calendar="julian",
            ),
        ),
    ),
    place="Казань",
    relatives=(RelativeFilter(relationship="father", given_name="Пётр"),),
)
assert normalize_query(by_surname).names["surname"].key == "петров"
```

`DateFilter.semantic` явно различает birth/death/document/event. Даты используют
C-01 `HistoricalDate`: исходная формулировка, precision, интервал и календарь
сохраняются. Approximate не превращается в exact; допуск и календарное сравнение
определяет будущий анализатор, не модель. Имя не требуется для текстового запроса.
`normalize_query` использует `RussianNameNormalizer` C-01 для имён, вариантов и
мест; в exact сохраняет буквальные ключи. Длинный свободный текст не подаётся
в ограниченный 512 символами нормализатор имён. Оригинал запроса не изменяется.

## Источники и версии

- `from_dataset`: проверенный C-01 `MatchingDataset` одной страницы/версии.
- `from_extraction_artifact`: существующий API `ArtifactRead` extraction;
  повторно использует C-01 `from_artifact` и проверки исходного текста/источника.
- `from_text_artifact`: API `ArtifactRead` recognition либо correction;
  текст доступен и без извлечённых упоминаний. Recognition валидируется реальным
  B `PageOutcome`; неуспешный OCR отклоняется. Correction не наследует bbox.
- `from_structured_result`: API `StructuredResult` плюс отображение точных
  extraction artifacts; повторно использует C-01 `from_structured`.
  Неизвлечённые страницы пропускаются; их OCR подключается отдельно через
  `from_text_artifact`. Stale extraction требует `allow_stale=True`.
- `with_confirmed_links`: внешне проверенные C-02 `ConfirmedKinship`;
  C-02 проверяет реальные endpoints, версии, SHA, цитаты и метаданные.
  Автоматические `RelationshipProposal` не принимаются как подтверждения.

Аргумент `current` обязателен: наличие DTO не доказывает актуальность. Вызывающий
адаптер должен проверить текущие указатели версий и решения исследователей через
существующие сервисы. Для подтверждённых связей также обязательна проверка
актуальности решения и всех его зависимостей; один локальный ID/статус этого
не доказывает. Фильтр родственников предусмотрен данными и интерфейсами;
автоматические предложения не считаются достоверными родственниками.

SHA артефакта относится к сохранённому envelope и принимается от проверенного
API; его нельзя пересчитать по публичной проекции. SHA точного текста
проверяется независимо. ID версии текста и extraction различаются.
`ReviewSnapshot` сохраняет revision, base SHA и IDs структурированных исправлений.
Как C-01, адаптер не подменяет исходную extraction исправленной проекцией:
страницы с исправлениями/потребностью пересчёта считаются noncurrent. Сами
исправленные значения доступны существующему structured review API. Их применение
в анализе C-03 — будущая отдельная операция, не побочный эффект чтения выдачи.

## Проверяемая сборка результата

```python
from genealogy_extraction import BaselineExtractor, ExtractionRequest
from genealogy_matching import from_extraction
from genealogy_search import (
    Analysis,
    EvidenceAssembler,
    SearchCandidate,
    from_dataset,
)

extraction = BaselineExtractor().extract(
    ExtractionRequest(
        document_id="doc",
        page_id="page",
        source_id="source",
        input_version_id="text-1",
        text="Петровъ Иванъ Ивановичъ",
    )
)
page = from_dataset(from_extraction(extraction), current=True)
mention = page.dataset.mentions[0]
hit = EvidenceAssembler().assemble(
    SearchCandidate(
        input_version_id="text-1", mention_id=mention.id, quote=mention.source_refs[0].quote
    ),
    page,
    Analysis(score=80, explanations=("Демонстрационная оценка вызывающего анализатора",)),
)
assert hit.mention_id == mention.id
assert hit.quote == page.text_version.text[hit.start : hit.end]
```

Оценка в примере передана явно для демонстрации сборки; это не результат алгоритма.
`SearchHit.kind` различает `ocr_text` и `extracted_mention`. Реальный `mention_id`
проверяется по dataset. Поля person_id нет. Оригинальное имя хранится отдельно от
поискового ключа. Противоречия фактов сохраняются, неоднозначность и noncurrent
отмечаются. Score 0–100 — оценка анализатора, не вероятность идентичности.

Цитата проверяется по конкретному `TextVersion`, при доступных offsets — строго
по `[start:end]` в индексах Unicode Python. Неподтверждённые offsets отсутствуют,
а не вычисляются по первому похожему вхождению. OCR bbox переносится из штатной
проекции только при единственном точном вхождении текста фрагмента; проверяются
границы исходного изображения, версия, SHA и цитата. Повторы, изменённые тексты
и неразрешимые соответствия не получают координаты. Геометрия относится ко всему
цитируемому фрагменту, не к предполагаемой позиции имени внутри него.

Ссылки `image_url` и `text_url` используют существующие маршруты API.
Архивное описание и внешний `source_url` сохраняются только при наличии.
`review_matches_url` ведёт на существующий workflow упоминания. Поиск не создаёт
MatchProposal/decision. Для текстового результата без упоминания требуется
существующая extraction/ручная проверка источника; подтвердить его как личность
одной операцией search нельзя.

## Доступ, установка и проверки

`SnapshotSource` хранит защитные копии уже разрешённых снимков. `AuthorizedSource`
повторно вызывает переданную политику доступа на каждом чтении и при отказе
выдаёт `PermissionError` без частичной выдачи или счётчиков. В фактическом API
используются `document_access` и `researcher`: общий аутентифицированный каталог,
чтение требует сессии, изменения — роли researcher. Собственных ACL и токенов
пакет не создаёт. Caller обязан авторизовать и получение исходных DTO, и выдачу;
source_id/document_id из запроса являются фильтрами, не разрешениями доступа.

Из корня репозитория, при наличии зависимостей:

```text
python -m pip install ./examples/genealogy-service/services/genealogy ./examples/genealogy-service/services/search
python -m pytest examples/genealogy-service/services/search/tests
python -m pytest examples/genealogy-service/services/genealogy/tests
python -m ruff check .
python -m ruff format --check .
```

Для тестов адаптеров нужны локальные пакеты extraction и recognition. На корневом
запуске тестов добавьте `services/search/src` в PYTHONPATH либо установите пакет.
Тесты из каталога search используют его pyproject pythonpath. Сетевые подключения
в unit-тестах запрещены. Проверка PostgreSQL для моделей не нужна.


## C-03.2: постоянная проекция Backend

Начиная с C-03.2 Backend A использует четыре additive таблицы от миграции
`0008_c032_search` (предыдущая head — `0007_ocr03_page_scope`):

- `search_pages`: одна текущая проекция на DocumentPage; ссылки на существующие
  text/extraction ArtifactVersion, correction IDs, source metadata, fingerprint,
  current/state/error и время индексирования.
- `search_text_chunks`: части оригинального OCR с Unicode start/finish и нормализованным
  текстом; PostgreSQL tsvector с GIN для каждой части. Они являются перестраиваемым
  поисковым кешем, исходный OCR остаётся в существующем immutable ArtifactVersion.
- `search_mentions`: отдельная строка на реальный mention ID внутри страницы;
  original/effective name, нормализованное имя и известные компоненты, effective facts
  в JSONB и tsvector/GIN имени. Непомеченная строка ФИО не разбирается предположительно
  на фамилию/имя/отчество. Нового Person registry нет.
- `search_backfills`: durable cursor/high-watermark и счётчики explicit backfill.

Применяется PostgreSQL `simple` FTS после нормализации C-01: без предположения о
качестве русского stemming для дореформенных имён. pg_trgm проверен отдельно;
миграция не устанавливает расширений и не требует права CREATE EXTENSION.
Fuzzy retrieval, поисковые endpoints и ранжирование корпуса — последующие этапы.
Факты сохранены структурированно; специализированные индексы дат/мест пока не добавлены.
Для будущего запроса обязательны фильтры `search_pages.current` и `state='current'`.

Существующая транзакция ResultService._record синхронно обновляет C-03 проекцию
после публикации OCR/extraction/correction/structured_correction, включая публикации
из Worker. Отдельного outbox/queue нет: выбран тот же механизм, которым уже обновляется
matching. Document lock сериализует publisher и indexer; указатели текста и extraction
читаются после блокировки. Extraction от старого текста не принимается за текущую.
Structured corrections применяются к копии базовой extraction; исходная цитата и
оригинальное имя сохраняются отдельно от effective values.

Изменения Document, ArchiveReference или DocumentPage помечают проекцию stale
PostgreSQL-триггерами в той же транзакции. Прямой INSERT ArtifactVersion также
инвалидирует соответствующую страницу. Операции индексации не удаляют original artifacts,
C-01 matching history или C-02 relations/decisions. Они заменяют только собственные
chunks/mentions этой страницы. Индекс не превращает proposed родственные факты в confirmed.

Ошибки проекции изолируются SAVEPOINT: артефакт может успешно опубликоваться,
но индекс получает `failed`, `current=False`, `INDEX_FAILED`. Это видимая ошибка,
а не частичная выдача, объявленная актуальной. Восстановление — явный bounded repair
или backfill; обычный GET ничего не перестраивает. Если сам PostgreSQL недоступен,
транзакция публикации подчиняется обычной rollback/retry политике Backend.

Запуск из каталога API с уже установленными локальными пакетами, после явной настройки
окружения оператором (миграцию необходимо применить до запуска новой версии):

```text
python -m alembic -c alembic.ini upgrade head
python -m genealogy_api.search_backfill --limit 50
python -m genealogy_api.search_backfill --run-id RETURNED_RUN_ID --limit 50
python -m genealogy_api.search_backfill --repair --limit 50
python -m genealogy_api.search_backfill --repair --after-page-id RETURNED_NEXT_CURSOR --limit 50
```

Каждый вызов обрабатывает максимум 100 страниц и печатает JSON progress.
Повторяйте один run_id до completed=true. Cursor и проекция каждой страницы
фиксируются атомарно. После crash повтор возобновляется от последнего commit;
PK и fingerprint исключают дубли. Счётчик failed в run накопительный; страницы
ошибок видны по search_pages.state/error_code. Repair выбирает только stale/failed
строки по keyset cursor; для нового прохода не передавайте after-page-id.
Команды возвращают ненулевой код при зафиксированных ошибках. Ни одна из них
не запускает повторный OCR. Полный backfill никогда не вызывается из GET.

High-watermark фиксирует множество существующих страниц. Новые опубликованные
результаты обновляются штатным publication hook, включая страницы с ID ниже cursor.
Изменения источников на уже пройденных страницах восстанавливаются отдельным repair
или новым bounded sweep. Сами backfill checkpoints не являются новой очередью работ.

Границы: максимум 2 млн символов OCR на страницу, части по 16384 символа с overlap 128,
10000 упоминаний и 10000 фактов, 8 MB structured projection, 1000 активных corrections,
1 MB source metadata. Превышение вызывает failed без молчаливого усечения.
Блокировки refresh ограничены 3 с, SQL statements — 10 с. Временная нагрузка ограничена
страницей, а не полным архивом. PostgreSQL FTS сохраняет собственные ограничения длины
лексем; индексы частей не обещают точный phrase search через произвольное число частей.
Размер и корректность векторных индексов проверены на PostgreSQL; SQLite используется
только существующими portability-тестами и не считается подтверждением PostgreSQL FTS.
Автоматического vacuum/retention backfill history и проверки производительности на
миллионном корпусе в этой задаче нет. Исторические артефакты не изменяются.
