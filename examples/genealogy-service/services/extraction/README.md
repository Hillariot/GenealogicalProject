# genealogy-extraction — EXT-04, EXT-03, EXT-01 and B-03

The API pipeline now uses `person_extractor().extract(ExtractionRequest(...))` (Natasha)
to extract Russian person occurrences from existing OCR output. Install both local packages:

```powershell
python -m pip install ./examples/genealogy-service/services/recognition ./examples/genealogy-service/services/extraction
```

Natasha 1.6.0 supplies `NewsNERTagger`, package-bundled news embeddings/NER weights and
`NamesExtractor`/Yargy; pymorphy3 2.0.6 supplies Russian morphology on Python 3.12.
No training, remote inference, startup downloads, credentials or paid API are required.
`setuptools<81` preserves `pkg_resources` needed by Natasha's transitive pymorphy2 import;
the actual analyzer passed to `NamesExtractor` is pymorphy3. Licenses and dictionary data
attribution are recorded in [THIRD_PARTY.md](THIRD_PARTY.md).

Full names, partial names and individual given names, surnames or patronymics are proposed
when supported by Natasha and/or explicit personal context. Cases remain as written.
Ambiguous common words such as `Вера` require personal context. Organizations and locations
recognized by Natasha are excluded. Small historical rules use a private lookup spelling
view (ѣ/і/ѳ/ѵ and word-final ъ) with a map back to original offsets. OCR text is untouched.
Recognition runs per line. EXT-04 permits a narrowly checked wrapped full name inside
one explicit record and native block; unrelated table rows are not joined.

The result reuses `ExtractionResult`, `PersonMention`, `Uncertain`, `SourceRef`, and `Span`.
Shared JSON contracts are unchanged. `name.original`, `name.value`, `original_text` and
`source_refs[].quote` retain the exact mention; `request.text` retains its full context.
Missing name components are not completed. Confidence is an uncalibrated heuristic:
0.65 for multiple tokens, 0.4 for a single token. `exact` describes source spelling,
not completeness of the name or correctness of the person identification.

IDs remain bound to input version, document, page and occurrence offsets. Repeated names,
including on different pages, remain separate; `person_id` stays null. EXT-03 extends
fact extraction for every recognized mention using the same `FactAssertion` contract.
No matching, merging or tree algorithm is added.

## Explicit facts EXT-03

The prose extractor is `natasha-facts-1.0`; older extraction artifacts and the
`BaselineExtractor` interface remain readable. Natasha `DatesExtractor` and LOC entities,
Razdel sentence boundaries, pymorphy3 and dateparser 1.5.1 are integrated with limited
historical event/label rules. No general-purpose NLP parser is implemented here.

The extractor proposes explicit sex, age, occupation/social status, birth, marriage,
death and residence information. Event predicates are `birth_event`, `marriage_event`,
`death_event`, `residence_event`; their dates and locations use `birth_date`, `birth_place`,
`marriage_date`, `marriage_place`, `death_date`, `death_place`, `residence_date`, `residence`.
Date/place facts depend on their event assertion in addition to the mention and input
version. The existing open predicate vocabulary needs no shared contract change.

Dates preserve their source granularity: year `1860`, month `1860-05`, full date
`1860-05-12`; a day/month without year remains source text. Approximation and closed
ranges use the existing `Uncertain` fields. Damaged, invalid, two-digit-year or unanchored
relative dates have a null unknown value. A one-sided range is retained as unknown with
its original qualifier, since the current range type requires both bounds. No birth
date is derived from age. dateparser uses strict absolute parsing, explicit Russian/DMY,
a fixed reference date, and no timestamp or relative parser; missing components are
never published from its defaults. Source calendar is recorded in `basis`; dates are
not converted. Explicit Julian leap dates receive a small calendar validation fallback.

Locations are attached only inside an explicit event scope using Natasha LOC plus a
location preposition, or an explicit location label. Historical names and inflected
spellings are retained; no geocoding or modern-name replacement occurs. Explicit unknown
labels retain null values and original wording. Differing supported exact birth/death
dates keep mutual `contradicts_ids`; compatible granularities, approximations and different
explicit calendars are not falsely collapsed. Alternatives are never replaced by a winner.

Each fact keeps a quote, exact original text offsets, document/page/source, input version,
original value, uncertainty, dependencies and an uncalibrated 0.55 confidence. The same API
artifact storage and structured projection consume these facts. Person mentions, OCR
geometry and genealogy algorithms remain unchanged.

Attribution is deliberately conservative: clear named subjects and their semicolon
continuations are supported; child-introducing birth wording is scoped to the child.
New or unresolved subjects, coordinated subjects, oblique kinship constructions, negation
and unrelated new lines block unsafe assignments. Explicit two-person marriage templates
can attach the same date/place to both named participants, without creating spouse edges.
A duration of residence is not age.
There is no arbitrary pronoun resolution, inference from names, or cross-page propagation.
Unsupported syntax can be missed. Complex marriage/narrative wording, historical
abbreviations and heavily damaged OCR need researcher review.
Full date/event/place accuracy has not been measured on an agreed historical control set.

`ExtractionRequest.fragments` accepts the existing `OCRFragment` objects. Optional
`ExtractionResult.locations` connects an entity ID to exact aligned fragments, their
text offsets and original image pixel boxes. A box describes the whole OCR fragment;
no per-character geometry is invented. Fragment kinds align independently, in reading
order; inconsistent or ambiguous alignments have no location. Result validation binds
each location to an input fragment, its exact text and an overlapping entity span.
The API passes fragments from the selected OCR attempt and omits old geometry after
manual text corrections. Existing immutable artifact storage preserves these metadata.

`NatashaExtractor.extract_document(OCRDocumentResult, source_id=...,
input_version_ids={page_id: version_id, ...})` processes successful and partial pages,
returning one existing `ExtractionResult` per page; failed pages yield no invented people.
The worker processes frozen page inputs as an ordered batch, then publishes each result
separately so explicit record continuations can cite the previous page.
Models are loaded once per worker, lazily in the worker thread; inference is synchronized.

Limits: news-domain models are imperfect for historical records, rare names, damaged OCR
and tabular context. Arbitrary names split across lines/pages are not reconstructed. Initials and complex
layouts may be incomplete. Ambiguous words may be missed or falsely proposed. Locations
remain unknown when geometry cannot be aligned safely. No 75% recall claim is made without
an agreed historical control set and researcher review.

## Historical records EXT-04

`ExtractionRequest.document_type=revision_list/metric_book` selects
`historical-records-1.0`; omitted types preserve prose extraction. Optional `page_number`
enables adjacent-page checks. The API passes both fields from document metadata.
`extract_pages(requests)` and `extract_document(...)` process explicit continuations.

The adapter reuses exact OCR fragment alignment, native block/line parent IDs, reading
order, coordinates, Natasha name grammar and EXT-03 facts/dates. It does not detect
columns or reconstruct a table grid from geometry. The OCR-06 table experiment remains
diagnostic. Records require explicit markers (`Двор №5`, `Запись №12. Рождение`) or
numbered entries under an explicit metric section. Native columns share records only
through semantic headers and matching source record labels.

The optional local `records` metadata contains source-record ID/type, participants,
roles, row keys, original evidence/fragments, source references, uncertainty/issues and
continuation proof. People/events/facts still use PersonMention, FactAssertion, Uncertain,
SourceRef and Span. Shared JSON schemas and person/relationship algorithms are unchanged.
`household_member`/`record_member` values are source-record IDs; `record_role` preserves
explicit roles. All specialized assertions are proposed, with uncalibrated confidence 0.5.

Revision numeric ages require a unique explicit row key, sex and current/previous age
heading, and a years unit. `1: 45` under `Возраст мужчин ныне (лет)` can bind to the
unique male row `1.`. Previous ages use `age_at_previous_revision`; no birth date is
calculated. Inline `Анна 35 лет` keeps its own subject scope. A bare age after one
woman's name needs an explicit combined female names/age-in-years heading. Neighboring
numbers, duplicate row keys/cells, conflicting sex and OCR-review cells never justify
numeric age assignment. Explicit sex conflicts retain both source assertions.

Household spouse/parent targets require a unique head plus a direct head reference or
one preceding participant. Nested possessives remain roles with uncertainty. Metric
child/parent/groom/bride/deceased roles scope event dates/places; child birth facts are
not assigned to parents. Baptism stays distinct; deceased age does not imply birth date.
Unknown event participants block shared field assignment. A full FIO split across
adjacent lines in one record/block is joined only in explicit single-person context
and with Natasha grammar confirmation; original newlines/offsets remain unchanged and
the record is marked `wrapped_name_reading`.

`Продолжение двора/записи №...` can link one matching record on the adjacent supplied
page of the same document/source/type. Record IDs are shared, mention IDs and facts
remain separate. Continuation cites the previous frozen input and marker quote/offsets;
the API validates it against the prior extraction of the authorized job attempt. A
metric continuation without a repeated type heading keeps its local type unknown;
fields are not assigned to a previous-page person. Repeated labels without a
continuation marker and page gaps never imply a link.

Unsupported headings, abbreviations, unmarked continuations, arbitrary table layouts
and missing row keys can yield omissions. Synthetic structure tests do not measure
historical-image accuracy. See [EXT-04-report.md](EXT-04-report.md) for checks and files.

Tests (from repository root after installing the project development dependencies):

```powershell
python -m pytest -q examples/genealogy-service/services/extraction/tests
python -m pytest -q examples/genealogy-service/apps/api/tests/test_results.py
```

## Приёмка Standard и Hybrid на семейных документах

[Разбор реальной приёмки и синтетического эксперимента](NLP-real-world-report.md)
и [инструкция для тестового сервера](NLP-acceptance.md) описывают двухэтапную
обработку прозы, профили моделей, диагностику и парный benchmark.
Новые опции `staged_prose`, `normalize_inflected_names` и
`review_repair_attempts` по умолчанию выключены. Незавершённая проверка
теперь помечается `EXTRACTION_PARTIAL` с сохранением проверенной части.
Следующие разделы описывают исходные режимы и лимиты.

## Qwen3-8B runtime

See [EXT-09-report.md](EXT-09-report.md) for the two analysis stages, configuration,
Docker profiles and verification. The production package includes the lightweight
HTTP client. Legacy experiments require the `genealogy-extraction[legacy]` extra
and explicit `ISTOKI_NLP_PROVIDER=natasha` or `ISTOKI_NLP_PROVIDER=gliner25` in
the isolated experiment. The GLiNER2.5 experiment also requires its own runtime.

## Preserved B-03 baseline

The explicit-rules baseline remains available for existing callers:

```python
from genealogy_extraction import BaselineExtractor, ExtractionRequest
```

`BaselineExtractor.extract(ExtractionRequest(...))` returns typed `ExtractionResult` v1.0:
request, UTF-8 text SHA-256, extractor version, PersonMention/FactAssertion-compatible objects,
exact source quotes, character offsets and declared limitations. `Extractor` is a Protocol for
later NLP/LLM implementations; no model, paid API, training or network is required.

Rules recognize three-token Cyrillic full names with a patronymic, preserving ѣ/і/ѳ/ѵ/ъ and
original case. Same name at another position is a separate mention; person_id stays null.
Only explicit same-line statements after a name produce proposed facts: birth/death date,
labeled birthplace/deathplace/residence, explicitly labeled sex, age, occupation/estate.
No sex is guessed from a name, no birth year is derived from age, no genealogy is inferred.
Unknown fields yield no invented assertion. Dates remain in the source calendar and spelling;
`около` is approximate, a year interval preserves bounds. No silent Gregorian conversion.
Exact contradictory values for one mention/predicate refer to each other; approximate/range
alternatives are retained without pretending they are proven contradictions. Other mentions
and prior artifact versions remain separate and are never merged or overwritten.

Confidence 0.5 is an explicitly uncalibrated rule score required by the shared schemas, not an
accuracy measurement. `exact` means the text says this value without an approximation marker,
not that the historical assertion or OCR is verified. Every fact remains `proposed`.

Limits: missing names/patronymics, initials, inflected names, OCR errors, tables, unlabeled places,
multiline biographies and complex negation/context will be missed or need review. Regex full-name
shape is not a linguistic proof of a person. The claimed name's following line segment is limited
to 600 characters; text request limit is 2 million characters. Source text is never normalized.
Recall and the 75% threshold have NOT been measured on an agreed real control sample.

## B-06.3: Qwen, несколько участников и структура OCR

Используются прежние `QwenExtractor`, `QwenClient`, DTO `mentions/facts`, record-local
repair, `PersonMention`, `FactAssertion`, `ExtractionResult`, SourceRef и Span.
HTTP endpoint, Qwen3-8B, ограничения токенов, retries, non-thinking режим и инфраструктура
не изменены. Новых моделей и зависимостей runtime нет.

`ExtractionRequest` принимает необязательное `structure` из B-06.2
`OCRPageResult.structure`/`Result.configuration.document_structure`. Без него применяется
прежняя сегментация EXT-10. В Backend структура передаётся вместе с текстом и фрагментами;
после ручной коррекции geometry/structure предыдущей версии не переиспользуются.
Старый двухэлементный результат `pipeline.extraction_input` сохранён;
внутренний `include_structure=True` добавляет третий элемент.

Для B-06.2 проверяются ready/assigned, существование fragment/area IDs, соответствие
строк/колонок, принадлежность записи и непересечение её состава с соседними записями.
Фрагменты сопоставляются с точным текстом существующим `aligned_fragments`.
Кандидатные строки/номерные записи становятся ограниченными областями запроса;
семейная принадлежность из их геометрии не выводится. `HistoricalRecord` остаётся
`uncertain` с `ocr_record_candidate`. Непокрытый текст сохраняется для проверки.
Неоднозначная/несогласованная структура не расширяет запрос до всей страницы:
текст и источники сохраняются без inference. Газетные области обрабатываются отдельно;
это не восстановление связей статей между колонками.

В промпт передаются только локальные segments и короткие row/column-подсказки,
а не полный массив геометрии. Один чистый ответ требует одного запроса генерации;
при ошибке остаётся максимум одно локальное уточнение. При увеличении числа реально
разделённых записей число запросов зависит от их количества, как в EXT-10.
Промпт увеличен с 1226 до 2120 символов; это размер строки, не измерение числа токенов
или производительности. Бюджет проверяется прежним `/apply-template` → `/tokenize`.

Участники с одинаковыми именами в разных source spans сохраняются раздельно,
`person_id=null`. Инициалы с пробелами и без, неполные имена, падежные и исторические
формы принимаются только при буквальном/прежнем historical-shadow сопоставлении.
Исходная форма хранится в original_text/name.original; name.value — отдельное
поисковое представление. Инициал не подтверждает полное имя или отсутствующее отчество.
Номинативные формы и отсутствующие сведения не восстанавливаются.

Существующие неполные/приблизительные даты и интервалы сохранены. Добавлены
`burial_date`, `burial_place`, отдельно от death_date/death_place. Подписанное место
события может относиться к единственному участнику соответствующей роли в ограниченной
записи; оно не переносится от ребёнка к отцу. Для пола, возраста и социального положения
такое расширение не применяется. «Неизвестно» остаётся unknown/null с исходной строкой.
Календарь не конвертируется, отсутствующие компоненты не дополняются, год рождения
по возрасту Qwen не вычисляет.

Направления совместимы с существующим relationship engine:

| Predicate | Subject → related |
|---|---|
| father/mother/parent | ребёнок → родитель |
| child | родитель → ребёнок |
| adoptive_parent | усыновлённый ребёнок → усыновитель |
| adoptive_child | усыновитель → усыновлённый ребёнок |
| spouse/sibling | симметричная явно засвидетельствованная связь |

Приёмное родство требует прямого текста; биологическое не подставляется вместо него.
Вдова/вдовец, сын/дочь, брат/сестра могут сохраняться как record_role без создания
неназванного родственника. Родственник свидетеля внутри списка не становится ещё одним
свидетелем; явная sibling/other_kinship связь стороннего участника допускается по своей цитате.
Поручители, восприемники, общая фамилия и проживание не доказывают родство.
Явные косвенные признаки (возраст, места, статус и роли) остаются для существующих
алгоритмов анализа; сама система родства не ограничена только прямыми фактами.

Точные несовместимые даты, возраст, пол и некоторые однозначные места сохраняются
альтернативами с contradicts_ids. Разные даты брака не считаются автоматически
противоречием: возможны несколько браков, а отдельной идентичности события в этом DTO нет.
Повторные одинаковые значения в разных исходных свидетельствах не теряют свои spans.
Между разными mentions/источниками противоречия и совпадения разрешает существующая
идентификация с участием исследователя. Все факты остаются proposed; высокая оценка модели
не заменяет проверку. Ранее опубликованные результаты и решения не перезаписываются.

Локальные проверки из корня:

```text
python -m pytest examples/genealogy-service/services/extraction/tests/test_qwen.py examples/genealogy-service/services/extraction/tests/test_qwen_quality.py examples/genealogy-service/services/extraction/tests/test_qwen_identity.py examples/genealogy-service/services/extraction/tests/test_qwen_b063.py
python -m pytest examples/genealogy-service/apps/api/tests/test_qwen_backend.py examples/genealogy-service/apps/api/tests/test_qwen_pipeline.py examples/genealogy-service/apps/api/tests/test_qwen_structure_b063.py
python -m pytest tests examples/genealogy-service/services/recognition/tests --basetemp=.verification/regression-tests
python -m ruff check .
python -m ruff format --check .
```

API-тестам нужны существующие зависимости API/test; они используют SQLite, FakeRedis и
MockTransport. Реальная Qwen, GPU и сервер не требуются. В Windows sandbox может
блокироваться внутренний socketpair asyncio; это не ошибка HTTP-протокола Qwen.

Последующая проверка оператором на отдельно доступной Qwen3-8B:

```text
python -m genealogy_extraction.benchmark --provider qwen --gold LOCAL_CONTROL.json --audit-only
python -m genealogy_extraction.benchmark --provider qwen --qwen-url http://QWEN_HOST:8080 --gold LOCAL_CONTROL.json --repeats 1 --context-tokens 4096 --max-tokens 1536
```

LOCAL_CONTROL.json — подготовленный оператором независимый набор, QWEN_HOST — уже
настроенный внутренний сервер. Команды не запускают развёртывание и не скачивают веса.
Для before/after нужны одинаковые source/эталоны, модель, параметры и версии входов;
сохраняйте отчёт существующего benchmark отдельно для каждой версии кода.
Его extraction-метрики не заменяют итоговую оценку уникальных персон и семейных связей.

В B-06.3 использованы фиксированные искусственные ответы, поэтому рост качества реальной
Qwen и достижение 38 уникальных персон из 50 либо более 75% верных связей не заявляются.
Нулевое число предложенных связей не означает успешную приёмку. Критерии проекта
проверяются до ручных правок на независимой выборке; её ответы не включаются в промпты.
Сложная анафора, пропущенные части имён, неподписанные ячейки и ненадёжная структура
могут приводить к отклонению и требуют проверки; синтаксически верный JSON не доказывает факт.

IDs bind the input artifact, page/document, rule and text span; reruns on another corrected
artifact get new IDs. ExtractionResult validates text hash, source identity, spans/quotes and
fact dependencies. Future C must consume proposed data and explicit dependencies; this package
contains no person identity resolution, relationship or tree algorithms.

## Packaged Hybrid NLP v3.2

`genealogy_extraction.hybrid.AdaptiveHybridExtractor` reuses checkpoint `03dbd27`.
Source provenance: [manifest](hybrid-provenance.json). No imports from experiments
or additional runtime dependencies. The Backend selects it explicitly; see
[Backend configuration and rollback](../../apps/api/docs/hybrid-nlp.md).
Reuse and memory are disabled by the Backend adapter.


## NLP-01: выборочный Reviewer

`QwenExtractor` использует прежний слот одного уточнения также для дополнительной
проверки выбранных записей. Сигналы: отклонённые доказательства, явная `confidence < 0.4`,
сомнительные/неполные ФИО, пропущенные участники/поля, противоречия и ошибки OCR.
Значение 0.5 по умолчанию не направляет все результаты на повторную обработку.
Опциональная `confidence` в `ModelMention`/`ModelFact` не меняет обязательных полей ответа.
Оценка модели и пороги не калиброваны на контрольной выборке.

Дополнительный проход независимо извлекает `mentions`/`facts` из той же ограниченной
записи с её заголовками, после чего применяется прежний `RecordProof`. В запрос не
добавляются соседние записи/страницы, полная геометрия OCR, база персон или предыдущий
ответ модели; короткий вход без разделения может целиком составлять одну запись.
Фрагменты без первичных персон проверяются по персональным/событийным признакам;
неразрешённые области допускают только отдельные безопасные строки до 1500 символов.
Неоднозначные колонки, продолжения без контекста и несколько смешанных записей остаются
для исследователя. Новая дополнительная проверка контекста свыше 10000 символов
отмечается `deferred`; окончательный токенный preflight остаётся в `QwenClient`.

Локальный DTO `ExtractionResult` расширен необязательным `reviews` (пустой список
не сериализуется). `RecordReview` содержит `input_version_id`, `status`, `reasons`,
`context`, `findings`, `mentions`, `facts`, `spans`, `issues`. В `findings`:

- `assessment`: `confirmed` — подтверждается источником в обоих проходах;
  `doubtful` — сомнение, не доказанная ошибка; `correction` — предлагаемая альтернатива
  того же поля/вхождения имени; `missing` — возможный пропуск.
- `entity_ids` указывают на исходный результат, `proposal_ids` — на предложения Reviewer.
- `citations` содержат исходные offsets и существующий `SourceRef` с дословной цитатой.

Предложения используют прежние `PersonMention`, `FactAssertion`, `Uncertain`, `Span`;
статус фактов остаётся `proposed`. Отдельные сигналы могут сохранять сомнения в хронологии
или OCR даже при повторном подтверждении цитаты. `completed` означает завершённый проход,
а не подтверждение исследователем; `partial` — часть ответа не прошла проверку,
`unavailable` — уточнение недоступно/не поместилось, `deferred` — контекст нужно сузить.

Предложения после корректного первичного извлечения не заменяют его и не входят в
автоматическую проекцию карточек. Существующее восстановление отклонённого ответа
сохранено, но новые предложения также фиксируются для последующего Resolver.
Reviewer не изменяет опубликованные версии, подтверждения и идентичность персон.
Старые JSON-артефакты читаются; общие контракты, API-маршруты и интерфейс не меняются.
Применяется модель, уже выбранная в `QwenSettings`; параметры GPU/сервера не изменяются.


## NLP-02: Resolver, приоритеты и бюджет

NLP-02 включает применение проверенных дополнительных сведений поверх NLP-01.
`resolve_review` сохраняет первичные данные, даже если Reviewer их не повторил, и
повторно использует `RecordProof` и общий `project_fact` для новых фактов. Новые факты
остаются `proposed`. Несовместимые даты, компоненты ФИО и явные родственные утверждения
сохраняются альтернативами с цитатами и `contradicts_ids`. Разные браки не считаются
автоматически противоречием. Решения исследователя хранятся существующими API/graph
механизмами и не перезаписываются Resolver.

Совпадение ФИО не объединяет людей. Дедупликация действует по исходным offsets одного
вхождения и семантике утверждения; одинаковые имена в разных местах остаются отдельными.
При пересечении частичного/полного имени сохраняются прежний ID и span; изменение
написания остаётся в `reviews` для исследователя. Новые сомнительные персоны без личного
контекста удерживаются для проверки. Источники и `depends_on_ids` сохраняются для
существующей повторной оценки зависимых связей. Этот этап не включает автоматическую
публикацию семейного графа для Qwen.

Сначала обрабатываются первичные записи страницы, затем дополнительный бюджет получают
записи с наибольшим риском: отклонённые доказательства, хронология/связи, противоречия и
ошибки ФИО, OCR, пропуски и низкая уверенность. Все связанные поля одной записи проверяются
одним запросом. Новое объединение независимых записей не добавлено; прежние безопасные
газетные batches сохранены. Физические повторные completion-запросы тоже расходуют лимит.
После недоступности провайдера оставшиеся дополнительные запросы запуска прекращаются.
Сбой/обрезанный/неполный ответ Reviewer не удаляет корректный первичный результат.

Настройки расширяют `QwenSettings` и существующий nested env API (`QWEN__...`):

| Поле | По умолчанию | Назначение |
| --- | --- | --- |
| `review_max_calls` | 8 | Максимум дополнительных физических completion-попыток на API-попытку задания; при прямом вызове — на `extract`. 0 отключает их; диапазон 0–100 |
| `review_retries` | 0 | Повторы транспортных ошибок дополнительного запроса, 0–1; `retries` основной обработки не меняется |
| `review_cache_entries` | 128 | Максимум записей кеша на клиент/процесс, 0 отключает хранение; диапазон 0–1024 |
| `review_cache_ttl_seconds` | 900 | Время жизни кеша, >0 и до 86400 секунд |

Для общего лимита нескольких прямых библиотечных вызовов можно передать один
`ReviewBudget` в `QwenExtractor(..., review_budget=budget)`. API использует один бюджет
на все страницы одной попытки задания; при новом worker attempt создаётся новый бюджет.
Повторные попытки задания ограничивает существующий `processing_max_attempts`, готовые
артефакты переиспользуются. Приоритеты выбираются среди записей текущей страницы,
страницы идут в исходном порядке. Кеш и бюджет не являются распределённым счётчиком
расходов между процессами/попытками. Лимит токенов отдельного запроса по-прежнему
проверяет существующий `QwenClient`.

Кеш хранит только успешно прошедшие структурную и исходную проверку ответы. Ключ
учитывает версию входа/документ/страницу/источник, текст, OCR-контекст, исходные результаты,
промпт/схему, версию алгоритма и настройки модели. Ошибочные/частичные ответы не кешируются.
Объём ограничен LRU и TTL; повторное извлечение перепроверяет первичный результат,
неизменившийся дополнительный результат берётся из кеша даже в новом extractor того же
клиента. Совпадающие одновременные проверки разделяют один запрос. Кеш не переносится
между процессами; публикация и повторное использование целых артефактов остаются прежними.

В `ExtractionResult.diagnostics` находятся `records_screened`, `selected_records`,
`sent_records` (реально отправленные единицы), `reviewed_records` (полученные результаты,
включая частичные и кеш), `review_calls`, `cache_hits`, принятые/отклонённые изменения,
дедупликации, причины отбора и остановки. Токены берутся из usage провайдера, когда оно
есть; `preflight_tokens` учитывается отдельно. Продолжительность относится к реальным
дополнительным HTTP completion-попыткам. Отбрасываются некорректные значения usage.
Счётчик отклонений включает отклонённые предложения и невалидные элементы ответа
(для полностью неразбираемого ответа — одно отклонение). Изменение имени, требующее
исследователя, тоже считается удержанным/отклонённым автоматическим исправлением.

`RecordReview` дополнен `priority`, `cache_hit`, `termination_reason`, `accepted_ids`,
`rejected_ids`, `resolution_reasons`. Причины остановки различают завершение, кеш,
отсутствие нужды в проверке, отключение, исчерпание бюджета, недоступность, прекращение
запросов после сбоя, превышение контекста и некорректный ответ. Технический INFO-лог
содержит только короткий digest входа и агрегаты, без текста и цитат документа.

Проверки на моках измеряют поведение кода и число запросов, не качество реальной модели.
