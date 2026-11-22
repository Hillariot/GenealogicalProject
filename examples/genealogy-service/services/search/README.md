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

На исходном этапе C-03.1 retrieval-провайдеры и SQL-индексы отсутствовали.
Текущий индекс C-03.2 и самостоятельный полнотекстовый API C-03.3 описаны ниже.
Новых HTTP endpoints, UI, OCR-модели или алгоритмов родства пакет не добавляет.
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


## C-03.3: самостоятельный полнотекстовый Python API

```python
from genealogy_search import SearchQuery, backend_fulltext_search

# results — уже настроенный Backend ResultService; вызывающий код авторизовал
# чтение общего корпуса. Новые сессии создаёт существующий Database.transaction().
search = backend_fulltext_search(results, candidate_budget=100)
query = SearchQuery(text="объявление селе", limit=20)
page = await search.search(query)
while page.next_cursor is not None:
    page = await search.search(query, cursor=page.next_cursor)
```

`PostgresFullTextSearch(database, load_text)` работает и без импорта Backend.
`load_text(session, version_id, document_id)` возвращает `StoredText` с проверенным
`TextVersion` и SHA сохранённого артефакта, используя переданную сессию. Готовая
фабрика `backend_fulltext_search` использует существующие `ResultService._load`
(проверка blob SHA/размера/ArtifactPayload) и `text_of`. SQLAlchemy/psycopg — optional
extra `genealogy-search[postgres]`; импорт базовых моделей не требует их наличия.
Поиск не запускает индексацию, OCR, repair или HTTP-запросы.

Поддержаны `text`, `document_id`, `source_id`, `document_type` и режимы normal/exact.
Остальные критерии и fuzzy явно отклоняются через `NotImplementedError`.
Имена/даты/родственники остаются отдельными будущими возможностями. `text` обязателен.

| Ввод | Семантика |
|---|---|
| `SearchQuery(text="селе хлеб")` | Все нормализованные слова где угодно на одной странице, включая разные chunks |
| `SearchQuery(text='"селе Иоанн"')` | Последовательная нормализованная фраза; регистр/исторические буквы нормализуются, разделители определяются tokenizer C-03.2 |
| `SearchQuery(text="селѣ Іоаннъ", mode="exact")` | Буквальная фраза с учётом регистра, пробелов, пунктуации и границ слов |
| `search.search(SearchQuery(text="объяв"), prefix=True)` | Последний токен — явный префикс длиной от 3 символов; остальные слова полные |

Префикс не обозначает произвольную внутреннюю подстроку. В exact префикс запрещён.
`simple` не выполняет русское склонение: `селе` и `селом` различаются. Параллельная
проекция C-01/C-03.2 сводит ѣ→е, і→и, ѳ→ф, ё→е, регистр, NFKC и конечный ъ после
согласной. ѵ/юсы/лигатуры сверх NFKC и предположительные OCR-ошибки не объявляются
эквивалентными. Оригинал сохраняется. Проверка PostgreSQL `russian` на `селѣ/селе`
в regression подтверждает отсутствие автоматического дореформенного соответствия.

Каждый токен образует параметризованное FTS-условие EXISTS по search_text_chunks;
все условия относятся к одной search_pages. Поэтому слова могут находиться в
разных chunks, а повторения и overlap не размножают страницу. SQL возвращает не
более candidate_budget+1 строк, загрузка оригиналов ограничена candidate_budget
(1–100). После SQL полная сохранённая страница проверяется в Python; так проверяются
буквальная/нормализованная фразы через границы chunks без ограничения фразы overlap.
Обычный запрос тоже перепроверяется по оригинальным токенам: ложный индексный
кандидат не получает чужую или приблизительную цитату. Сам PostgreSQL может
просмотреть больше строк при сортировке/планировании; SQL имеет statement_timeout
10 секунд, это не SLA полной Python-операции или дискового чтения.

`FullTextResult` содержит items, next_cursor, examined_pages и candidate_budget.
Один `FullTextHit` соответствует одной странице и наследует поля `SearchHit`;
mention_id отсутствует. Фрагмент до 360 символов берётся из оригинала. start/end
и highlights — абсолютные Unicode-индексы Python конкретного input_version_id,
с text_sha256 и text_artifact_sha256. Каждый highlight также содержит точную quote.
При длинном совпадении подсвечивается его проверенная часть внутри фрагмента.
Совпадения, отдалённые от первого фрагмента, не подменяются соседними строками.
При несовпадении page/document/source/version/SHA возникает IndexEvidenceError.
Геометрия не выводится из нормализации, извлечённая персона не предполагается.

Пагинация использует keyset: page_id при равном Boolean score=100 либо
(source_id, document_id, page_id) при source_asc. Поле score не калибровано как
релевантность/вероятность. offset должен быть 0. cursor привязан к запросу (limit
можно менять) и SHA PostgreSQL visibility snapshot. Все SELECT и загрузка источника
в одном вызове используют REPEATABLE READ, READ ONLY. При изменении snapshot между
вызовами — StaleSearchCursor: нужно начать новый проход. Это консервативная проверка:
запись в другую таблицу/схему и продвижение snapshot тоже могут потребовать рестарта.
Долгоживущих транзакций между вызовами и скрытого хранения поисковой сессии нет.
Cursor не является ACL или подтверждением личности. Он не подписан; изменённый
пользователем ключ может пропустить результаты, но не расширяет исходный доступ.

Пустая промежуточная страница с next_cursor допустима: ограниченный пул может
содержать только кандидатов, не прошедших проверку фразы. Для обхода всего корпуса
нужно продолжать до next_cursor=None. Total и неограниченный пул не вычисляются.
Без include_stale выдаются только current/state=current; include_stale допускает
сохранённый stale-снимок с current=False. failed/no_text не выдаются. Поиск не
ремонтирует индекс и не выдаёт старую версию за новую.

Границы: SearchQuery — до 10000 символов; retrieval — до 64 токенов, каждый до 128
символов (overlap C-03.2) и 1000 UTF-8 байт. Это предотвращает недоказанную полноту
для гигантских токенов, разрезанных существующим индексатором. Превышение границы,
NUL, lone surrogate, плохой cursor или ненулевой offset дают ValueError; неверные
UTF-8 bytes и пустой запрос отклоняет Pydantic на Python-границе SearchQuery.
Запрос только из пунктуации даёт пустую выдачу без обращения к БД. C-03.2 допускает
страницы до 2 млн символов; более крупные требуют отдельной стратегии индексации.

Интеграция/измерения находятся в apps/api/tests/test_fulltext_postgres.py и
apps/api/tests/test_fulltext_performance.py; они используют существующие fixtures с
явным GENEALOGY_TEST_POSTGRES_URL (loopback, имя *_test, случайная удаляемая схема).
SQLite-параметр намеренно пропускается. Полные планы и measurements:
[benchmarks/c033-postgres.json](benchmarks/c033-postgres.json).
Результаты относятся к SQL-кандидатам на синтетическом наборе, без artifact IO,
HTTP и конкурентной нагрузки. Production SLA не установлен.

Расширенные FullTextHit/FullTextResult маркируются schema_version=c-03.3; прежние
SearchQuery/SearchHit C-03.1 не менялись. Это отличает новую выдачу с highlights
и cursor от прежнего контракта с matched_in_pool/offset. Кеш нормализации при
проверке ограничен 1024 токенами одной страницы и не переносится между вызовами.


## C-03.4 — поиск ФИО по упоминаниям и OCR

`backend_person_search(results, config=NameSearchConfig(...))` использует тот же
ResultService/Database и принятые индексы C-03.2. Это асинхронный Python API,
соседний с `backend_fulltext_search`; маршруты HTTP не добавляются.
`PostgresPersonSearch(database, load_page, config=...)` позволяет передать свой
проверяющий загрузчик SearchPage в той же read-only транзакции. Корпус должен быть
заранее авторизован вызывающим приложением. Schema/index rebuild не нужны.

```python
from genealogy_search import NameSearchConfig, SearchQuery, backend_person_search

search = backend_person_search(
    results,
    config=NameSearchConfig(
        fuzzy_threshold=0.8,
        min_fuzzy_length=5,
        candidate_budget=30,
    ),
)
query = SearchQuery(surname="Петров", given_name="Иван", mode="fuzzy", limit=20)
batch = await search.search(query)
while batch.next_cursor is not None:
    # Обработать batch.items, даже если промежуточная страница пуста.
    batch = await search.search(query, cursor=batch.next_cursor)
```

Компоненты независимы; отсутствие отчества не создаёт выдуманное значение.
В `text` этого специализированного API передаётся неразмеченное имя из 1–3 слов,
например `text="Иванович Петров Иван"`. Размеченные поля и text вместе запрещены.
Размеченные name.parts проверяются по ролям. При полностью отсутствующих parts
проверяются токены имени существующего PersonMention и явно возвращаются
`unparsed_name_components`/ambiguities; роли полей остаются непроверенными.
OCR всегда возвращает только текстовое свидетельство, без mention_id.

`alternative_spellings` — до 8 дополнительных полных поисковых шаблонов. Если
заданы поля, альтернативный шаблон содержит ровно столько же слов в порядке
surname/given_name/patronymic с пропуском незаданных полей. Например:
`SearchQuery(surname="Кузнецов", given_name="Иван", alternative_spellings=("Кузнецофф Иван",))`.
Нет неявного распространения варианта одного человека на другие записи.

C-01 нормализует ѣ/е, і/и, ѳ/ф, ё/е, регистр и конечный ъ. Оригинальные цитаты
и SHA не меняются. Из C-01 берутся только прямые known_variant имён; tentative
вроде Саша/Александр отключены. Для неразмеченного многословного имени это
гипотеза варианта имени без утверждения роли; для surname такие ссылки не применяются.
Другие исторические фамилии, отчества и допустимые случаи ѵ/и задаются явным
`NameAlias(component=..., left=..., right=..., reason=...)` в config.aliases.
Ключи должны быть нормализованы. Глобальной замены ѵ нет.

Normal не использует редакционные ошибки; exact проверяет буквальные компоненты
с учётом регистра. Fuzzy расширяет каждый исходный компонент максимум на одну
вставку/удаление/замену/соседнюю перестановку и проверяет результат C-01 OSA/OCR
с порогом. По умолчанию fuzzy запрещён для компонентов короче 5 букв. Варианты
не расширяются транзитивно. Составные имена с дефисом сейчас отклоняются явно.

OCR-контекст: максимум 5 токенов и 256 символов, без пересечения `. ; ! ?`.
Параметры `window_tokens` (3–8) и `window_characters` (16–1024) конфигурируемы.
Компоненты — по одному токену длиной 2–64, общий бюджет expansions 20000,
candidate_budget 1–100. Даты/места/родственники не поддержаны этим анализатором.
Полнотекстовый API C-03.3 продолжает обслуживать произвольные текстовые запросы.

NameSearchResult (`c-03.4`) содержит проверенные SearchHit, next_cursor,
examined_pages, candidate_budget, ordering, deduplication, review_pending_pages.
Курсор привязан к query/config и PostgreSQL snapshot; изменение видимости требует
рестарта. Пагинация поддерживает несколько результатов внутри одной страницы.
Порядок — page_id (либо source/document/page при source_asc), затем структурированные
упоминания по score и OCR по координатам. `score_desc` здесь НЕ означает глобальную
сортировку всего архива. Каждый batch — ограниченная часть keyset-прохода.

Score — эвристика сходства строк: exact 100, normalized 98, вариант 94,
fuzzy 100 × C-01 similarity (OCR-гипотеза C-01 может дать 95). Это не вероятность
идентичности. OCR подавляется как дубликат только внутри совпавшего проверенного
mention-span той же версии; различные mention IDs и страницы сохраняются.
Без span оба свидетельства остаются раздельными.

Если индекс содержит structured corrections, неподтверждённая подстановка в
неизменяемый extraction не выполняется. OCR остаётся доступен, а число таких
проверенных страниц возвращается в review_pending_pages; поиск только по новому
исправленному ФИО может быть пуст до нового extraction. Это ограничение адаптера.

Новые тесты БД находятся в `integration`, чтобы офлайн unit-fixture не открывала
сокеты. Из корня добавьте api/tests и локальные src в PYTHONPATH, установите явный
GENEALOGY_TEST_POSTGRES_URL на loopback *_test и запустите
`python -m pytest examples/genealogy-service/services/search/integration -q`.
C034_BENCHMARK_OUTPUT может указывать на абсолютный путь
`services/search/benchmarks/c034-postgres.json`. Подробные результаты и пределы —
в корневом `C-03.4-report.md`. PostgreSQL suites с курсорами запускайте последовательно:
параллельные записи даже в другой схеме делают snapshot cursor устаревшим.


## C-03.5: комбинированные условия и релевантность

Новый локальный контракт `CombinedQuery(schema_version="c-03.5")` не меняет
`SearchQuery` C-03.1 и специализированные API C-03.3/C-03.4.

```python
from genealogy_search import (
    CombinedQuery,
    NameCriterion,
    DateCriterion,
    PlaceCriterion,
    KinshipCriterion,
    TextCriterion,
    SourceCriterion,
    backend_combined_search,
)

query = CombinedQuery(
    name=NameCriterion(surname="Петров", given_name="Иван", matching_mode="fuzzy"),
    dates=(DateCriterion(semantic="birth", date={"value": "1860", "precision": "approximate"}),),
    places=(PlaceCriterion(semantic="residence", value="Самара"),),
    text=TextCriterion(text="объявление", requirement="preferred"),
    sources=(SourceCriterion(field="document_type", value="newspaper"),),
    limit=20,
)
search = backend_combined_search(existing_result_service)
batch = await search.search(query)
if batch.next_cursor:
    batch = await search.search(query, cursor=batch.next_cursor)
```

`requirement="required"` требует подтверждающего значения; отсутствие исключает
результат. `preferred` допускает отсутствующие и противоречащие значения, отражая
их отдельно. При alternatives достаточно одного совместимого значения, остальные
сохраняются с отрицательным фактором; `conflict_policy="reject"` дополнительно
отклоняет конфликтующие **обязательные** условия. Значения по умолчанию: имя,
текст и источник обязательны; даты, места и родственники предпочтительны.

Даты (`birth`, `death`, `document`, `event`) читаются только из одноимённых
`*_date` Fact C-01 данного mention. Числовые годы, месяцы, даты и диапазоны
сравниваются интервалами; approximate расширяет год на ±3 (как C-01 ScoreConfig,
конфигурируемо). Календари не переводятся: различные календари, включая
unknown/known, несопоставимы. Unknown/unknown сравниваются только номинально.
Unknown-дата в запросе выбирает неизвестное состояние без повышения score;
неизвестное в источнике не становится отрицательным свидетельством.

География: `birth`, `residence`, `death`, `event`, `document` читаются из
`*_place`; residence также понимает существующий predicate `residence`.
Нормализация C-01 сохраняет исходные строки. Пары `PlaceAlias(left, right, basis)`
задаются только явно в `CombinedConfig.place_aliases`, по умолчанию пусто.
Нет внешнего геокодера, автоматических переименований и транзитивного замыкания.
Документные дата/место не заимствуются из даты рождения и наоборот. Если
существующий источник не содержит соответствующего типизированного Fact,
сведение остаётся отсутствующим; OCR-цифры и архивный шифр не интерпретируются как даты.

`KinshipCriterion(role=..., mention_id=...)` задаёт роль известного родственника
по отношению к искомому упоминанию. Поддержаны parent/child, spouse, sibling,
adoptive_parent/adoptive_child; parentage="biological" требует явной квалификации.
Указание существующего mention_id позволяет не выполнять неограниченный поиск
имени родственника по графу. Backend читает C-02 batch-ом по ограниченным endpoints.
Confirmed использует точную decision revision, текущие свидетельства и действующее
решение confirm. Rejected/stale не дают положительного вклада. Для proposed нужен
явный `include_proposed_relationships=True`: вклад четверть подтверждённого,
отмечен uncertain и **никогда** не удовлетворяет required. Братья/сёстры читаются
из сохранённых связей: поиск не вычисляет их по общему родителю. Несколько браков,
биологические и приёмные дети сохраняются раздельно.

Score = clamp(Σ положительных и uncertain вкладов − Σ штрафов, 0, 100), округление
до 6 знаков. Максимумы групп: имя 40, текст 15, даты 20, места 10, родственники 12,
источник 3. Внутри группы вклад усредняется по уникальным критериям запроса;
число цитат, фактов и связей не накапливает вес. Имя использует C-03.4 score/100;
точная дата даёт 1, пересекающиеся интервалы 0.8; место 1, alias 0.8; confirmed
родственник 1, явный proposed 0.25. Текст страницы для mention косвенный (0.5),
для OCR-свидетельства 1; источник 1. Штрафы за несовместимые известные значения:
имя 20, текст 8, даты 12, места 6, источник 3, также усредняются по группе.
Отсутствие родственника в открытом графе не доказывает противоречия и не штрафуется.
Unknown и отсутствующие сведения имеют нулевой вес. Явные contradicts_ids остаются
в негативных объяснениях даже для незапрошенных predicates, без повторного штрафа.
Score имеет смысл относительно данного запроса: это не вероятность, не confidence
C-01 и не решение об идентичности. Полная формула и обоснования — в C-03.5-report.md.

`CombinedHit` содержит исходный SearchHit, `relevance` (score, positives, negatives,
missing, uncertain, algorithm_version, configuration_sha256), все факты данного
упоминания и прочитанные C-02 отношения. Объяснения на русском. Исходные confidence,
цитаты и SHA не изменяются; analysis.score в evidence отражает тот же новый score.
Разные mentions, страницы и источники остаются доступными отдельно; реестра персон нет.

Бюджеты по умолчанию: 30 страниц (1–100), 500 совпадений (1–2000), 1000 отношений
(1–2000), 16 MB входных данных, 1 MB ответа, 10 секунд всей операции с cooperative
CPU-проверками и отменой async IO, SQL statement_timeout 5 секунд. Дополнительно
ограничены зависимости freshness C-02. Превышение времени, входных данных или
отношений вызывает SearchBudgetExceeded без частичного успешного анализа.
Лимит страниц/совпадений даёт truncated с русскими причинами; byte-лимит ответа
уменьшает страницу с сохранением cursor или явно отклоняет одиночный слишком большой hit.

Required имя использует GIN C-03.4, required текст — C-03.3, их сочетание использует
оба условия; required IDs/вид документа применяются до LIMIT. Если обязательного
текстового/именного якоря нет, выполняется ограниченный обход search_pages по PK.
Даты/места/родство и нормализованный archive проверяются **после** этого ограничения.
Это не глобальный поиск всех дат/мест/графа: при truncated нужно сузить запрос либо
увеличить допустимый бюджет. Preferred признаки никогда не используются для
предварительного отсечения кандидатов. SQL-план может прочитать больше строк до LIMIT;
statement_timeout ограничивает отдельные statements, production SLA не заявляется.

Порядок внутри пула: score DESC, source/document/page/text/mention IDs, start/end.
Курсор ссылается на fingerprint запроса/конфига/состава пула и PostgreSQL snapshot.
При изменении данных нужен рестарт, limit можно менять. Каждая следующая страница
повторно проверяет тот же ограниченный пул; выдача не пропускает поздний высокий score
из-за сортировки ещё не обработанных страниц. Вне усечённого пула полнота не обещается,
corpus-wide total не вычисляется. Курсор не подписан и не является ACL.
Для готовых доверенных SearchPage есть offline `combined_search(pages, query, ...)`.
Внешние readers обязаны проверять доступ к корпусу; свежесть и reviewed provenance
локальных ReadRelationship обеспечиваются вызывающей стороной, не строковым ID.


## C-03.8: необязательные метрики сохранённой выдачи

`python -m genealogy_search.evaluation services/search/benchmarks/c038-evaluation-input.json --k 3`
(из корня управляемого проекта, с установленным genealogy-search). Утилита читает
JSON и печатает JSON. Запросы к Backend/БД и настройку алгоритма она не выполняет.
Вход: `synthetic`, непустой `judgment_scope`, `labels_exhaustive: true`,
необязательный `index_bytes`, непустой `queries`. Запрос содержит уникальный
`query_id`, полный список `relevant_ids`, упорядоченные `results` с `hit_id` и
`kind` (`ocr_text`/`extracted_mention`), необязательный конечный `search_ms >= 0`.
Используйте один стабильный ключ единицы оценки: occurrence/hit.
Эталонный список остаётся отдельным от поискового алгоритма.

Recall@K — доля эталонных IDs в первых K уникальных результатах; Precision@K
имеет знаменатель K даже для короткой выдачи; reciprocal rank — обратный ранг
первого релевантного результата по всей сохранённой выдаче; MRR — среднее по
запросам с непустым эталоном. Пустой эталон даёт null recall/RR и исключается
из их среднего. Повторные IDs сохраняют первый ранг и отдельно учитываются
в duplicate_count. false_positive_count — несоответствие объявленной разметке
retrieval, не установленная ошибка идентичности. OCR-only считается по
уникальным результатам. Неизмеренные время/размер остаются null.
Неполная разметка не допускается к расчёту.

`benchmarks/c038-evaluation*.json` — три маленьких синтетических примера,
не независимая проверка качества исторического корпуса. Полные ответы
и исходные строки сохранены отдельно; веса по ним не менялись.
Обязательного порога 75% для C-03 нет. Дополнительные PostgreSQL concurrency
и capacity tests находятся в `integration/` и используют прежние guarded
Backend fixtures. `C038_CAPACITY_OUTPUT` разрешает сохранить SQL ingestion/
index-size JSON только под `services/search/benchmarks`. SQL ingestion
исключает OCR, immutable artifact IO и очередь Worker.

Повторить расширенную браузерную проверку: установите `PLAYWRIGHT_MODULE`
(путь к установленному `playwright/index.mjs`) и при необходимости
`WEB_TEST_BROWSER`, затем выполните из корня репозитория
`python examples/genealogy-service/services/search/tools/browser_acceptance.py`.
Нужны существующие Web node_modules и `GENEALOGY_TEST_POSTGRES_URL` либо
`GENEALOGY_WEB_TEST_POSTGRES_URL`, уже ограниченные loopback `*_test`.
Runner использует текущие src API/B/C, существующие Web-сценарий и fixture.
Дополнение проверяет второй документ и реальные C-01 refresh/confirm/reject
через UI, сохраняя сценарий, ответы и скриншоты только в `.verification`.
Запускайте cursor E2E отдельно от пишущих тестов в этой БД: snapshot
консервативно может инвалидироваться посторонней транзакцией.
`C038_PROFILE_OUTPUT` сохраняет JSON actual CombinedSearch на десяти страницах
(дата/место/подтверждённое родство, число SQL при бюджетах 1/3/10); выход также
ограничен `services/search/benchmarks`. Это измерение не является большим
корпусом или production SLA.
