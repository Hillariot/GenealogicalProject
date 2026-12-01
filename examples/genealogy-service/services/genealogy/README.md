# genealogy-matching — C-01, C-02, EXT-02 и EXT-05

Самостоятельная Python 3.12+ библиотека в существующем `services/genealogy`.
Зависимости ядра — Pydantic 2, pymorphy3 2.0.6 и RapidFuzz 3.14.6+.
PostgreSQL, FastAPI, OCR, сеть и нейросетевые модели для нормализации не нужны.
Заглушка `stub.py` сохранена для прежней демонстрации DevBridge.

Из корня репозитория в подготовленном окружении:

```powershell
python -m pip install ./examples/genealogy-service/services/genealogy
# Только для адаптеров B-03/API:
python -m pip install ./examples/genealogy-service/services/extraction
python -m pytest examples/genealogy-service/services/genealogy/tests -q
```

## Данные и происхождение

`MatchingDataset` (`schema_version="c-01.1"`) содержит:

| Модель | Значение |
|---|---|
| `TextVersion` | ID распознанной/исправленной версии, текст, SHA-256 UTF-8 текста, source/document/page |
| `Mention` | Самостоятельное упоминание, необязательный person_id, точные исходные строки, явно заданные части ФИО, варианты, источники и input_version_ids |
| `Fact` | Утверждение со значением/точностью, источниками, субъектом, fact_id, зависимостями, противоречиями, основанием, revision и proposed |
| `MentionFacts` | Представление одного упоминания и всех его утверждений, без выбора «победившего» значения |
| `EvidenceSpan` | Диапазон символов `[start,end)` в конкретной входной версии; индексы Python, не байты |
| `PersonHypothesis` | Предположение о единой персоне; всегда proposed |
| `ConfirmedIdentity` | Внешнее решение исследователя с person_id, mention_ids, автором, временем с часовым поясом и основанием |

Никакая функция библиотеки не создаёт `ConfirmedIdentity` или объединённую персону.
Локальный researcher_id — ссылка на внешнее решение, а не аутентификация или GitHub review.
Даже заполненный `Mention.person_id` сам по себе не подтверждает идентичность.

`UncertainValue` хранит `value`, `precision` (exact/approximate/range/unknown),
`earliest`, `latest`, `original`. Неизвестное значение — null; отсутствие утверждения —
пустая последовательность фактов. Это отличается от явно записанного неизвестного значения.
Пустые строки не подставляются вместо неизвестных ФИО или биографических сведений.

Открытый словарь `Fact.predicate` сохраняет неизвестные предикаты B-03. Предусмотрены:

| Предикаты | Сведения |
|---|---|
| `birth_date`, `death_date`, `document_date` | Даты, интервалы, приблизительность; `HistoricalDate.calendar` unknown/julian/gregorian |
| `sex`, `age` | Только явно заявленные пол и возраст; нет вывода пола из имени или года рождения из возраста |
| `birth_place`, `residence`, `death_place` | Места без геокодирования/слияния |
| `social_status`, `estate`, `occupation` | Социальное положение, сословие, занятие |
| `father`, `mother`, `parent`, `spouse`, `relative` | Сведения о родственнике; `related_mention_id` при известном упоминании, иначе исходное значение |
| `name` и другие | Альтернативные утверждения с собственным fact_id и источниками |

`record.assertions(predicate)` возвращает исходные `Fact`; `birth_dates`, `death_dates`,
`document_dates` дают типизированные даты, `ages` и `relatives` — соответствующие факты.
Даты не конвертируются между календарями. Проверяются числовые границы YYYY/ YYYY-MM/
YYYY-MM-DD; произвольные исторические записи сохраняются без языковой интерпретации.
Неизвестный календарь допускает возможное юлианское 29 февраля; Gregorian проверяется явно.

Валидация набора проверяет уникальные IDs, SHA текста, существование источников в
привязанных версиях, субъекты/зависимости/противоречия, ссылки родственников,
диапазоны/цитаты, циклы зависимостей и конфликтующие подтверждения.
Некоторые внешние person_id/researcher_id остаются непрозрачными ссылками: без каталога
персон и внешней авторизации библиотека не может проверить их существование/полномочия.
Модели запрещают лишние поля; основные коллекции — tuples, модели frozen.
`source_snapshot` — сохранённая внешняя JSON-метаинформация, а не отдельный источник истины.
Для сериализации: `model_dump(mode="json")`, `model_dump_json()`,
`MatchingDataset.model_validate_json(payload)`. При повторном использовании данных после
ручных изменений проверяйте их через `model_validate`; `model_copy(update=...)` Pydantic
не является операцией валидации.

## Адаптер B-03 и API A-01.6

```python
from genealogy_matching import from_extraction, prepare_record

dataset = from_extraction(extraction_result, extraction_version_id="extraction-123")
prepared = prepare_record(dataset, dataset.mentions[0].id)
assert prepared.record.mention.person_id is None
```

`from_extraction` принимает реальный `genealogy_extraction.ExtractionResult` либо его
JSON-словарь и повторно валидирует B-03. Сохраняются значения, исходные строки,
источники, fact_id, depends_on_ids, contradicts_ids, уверенность, revision и spans.
Входная версия/текстовый SHA берутся из request/text_sha256; IDs не вычисляются из ФИО.
Неподдерживаемая версия B-03 отклоняется. Лишние несогласованные ссылки отклоняются
локальным валидатором, даже если B-03 их не проверял.

B-03 не сообщает, в каком порядке расположены фамилия, имя и отчество, поэтому адаптер
не разбивает ФИО по позиции. `parts` задаются явно после проверки порядка источника.
B-03 также использует общий occupation для некоторых сословий: адаптер не может
восстановить утраченное различие estate/occupation и сохраняет предикат как получен.

`from_artifact(artifact_dto)` принимает JSON результата
`GET /api/v1/documents/{id}/results/{version_id}`. Проверяются совпадения metadata/payload/
request по extraction/input/document/page/source, текст и его SHA. `artifact_sha256`
описывает сохранённый envelope; он отдельно от `TextVersion.sha256`. API проверяет SHA
файла до публичной проекции. Библиотека не заявляет повторную проверку недоступных
исходных JSON-байтов по их публичной проекции.

```python
from genealogy_matching import from_structured

datasets = from_structured(
    structured_response,
    artifacts={artifact_dto["id"]: artifact_dto},
)
```

`GET /structured` не содержит text_sha256/spans. Поэтому требуется явное присоединение
соответствующего extraction DTO; адаптер сам ничего не запрашивает по сети. Проверяются
тождество mentions/facts, source/page и входная версия. `not_extracted` даёт ноль записей.
`stale` по умолчанию отклоняется; `allow_stale=True` сохраняет исходную версию и статус.
Backend `genealogy_status=not_implemented` и pipeline не изменяются: C пока библиотека,
не подключённый обработчик backend. Общие JSON-контракты 1.0.0 не расширялись.

## Нормализация и сравнение

```python
from genealogy_matching import NameParts, compare_names, normalize_name, search_variants

n = normalize_name("  Петровъ Алексѣй Ивановичъ ")
assert n.original == "  Петровъ Алексѣй Ивановичъ "
assert n.key == "петров алексей иванович"
assert normalize_name(n.key).key == n.key

c = compare_names("Петров", "Петр0в")
assert c.full.kind == "fuzzy"
assert c.identity_status == "unassessed"

c = compare_names(
    "Петровъ Іоаннъ",
    "Петров Иван",
    left_parts=NameParts(surname="Петровъ", given_name="Іоаннъ"),
    right_parts=NameParts(surname="Петров", given_name="Иван"),
)
assert c.surname.kind == "orthographic"
assert c.given_name.kind == "dictionary"
assert c.patronymic.kind == "insufficient"
variants = search_variants("Іоаннъ", component="given_name")
```

Правила детерминированы и объясняются последовательностью Transformation(before/after):

1. NFKC Unicode, casefold, пробелы и переносы, разделительная пунктуация.
2. ѣ→е, і→и, ѳ→ф. Ё→е только в поисковом ключе; оригинал неизменен.
3. Конечный ъ удаляется после согласной перед концом/пробелом/дефисом, не внутри слова.
4. Дефис в составной фамилии сохраняется. Дефис с переносом не склеивается произвольно.
5. ѵ сохраняется в ключе; чтения и/в допускаются только как tentative-варианты,
   если полученное слово имеет словарный разбор личного имени/фамилии/отчества.
6. Инициалы не раскрываются. Падежные формы сохраняются в ключе, а известные
   pymorphy3 формы именительного падежа добавляются в variants. Признаки повреждения
   `?`, `_`, `�` остаются в ключе; неизвестные слова не получают выдуманной леммы.

`RussianNameNormalizer(VariantDictionary(...))` принимает расширяемый проверяемый
словарь. Ключи должны быть нормализованы, прямые пары уникальны, причина обязательна.
Встроенный небольшой словарь ru-given-names-0.1 вручную задаёт Иоанн/Иван,
Феодор/Федор как известные варианты, Саша/Александр и Саша/Александра — tentative.
Он не является историческим справочником полноты или авторитетом об идентичности.
Словарь применяется к given_name; внутри полного ФИО роль имени может быть только
tentative-гипотезой. Явные NameParts имеют приоритет. Соответствия не переносятся
на фамилии, отчества и родственников; транзитивных классов нет.
Виды связи: known_variant, abbreviation, tentative. Для локальной ѵ-связи нужны
проверяемое основание и отдельная версия словаря, исходная строка не меняется.

OCR-гипотезы подставляют похожие латинские a/c/e/o/p/x/y/k/m/t/h/b и 0 только в
токене с кириллицей. Полностью латинские слова/числа не транслитерируются. Ключ записи
при этом не переписывается. Для неоднозначной 1 предлагаются отдельные чтения и/л.
Пропуски, вставки, замены и соседние перестановки оценивает RapidFuzz OSA — та же метрика,
которая использовалась раньше. `normalizer.suggest_variants(original, candidates)`
даёт fuzzy-предложения только из явно переданного словаря. Максимум 512 символов
на ФИО и 32 варианта; оценки не подтверждают правильность OCR или идентичность.

В EXT-02 `NormalizedName` сохраняет версию `ru-search-0.2`, объяснения и источники
вариантов. Прежние payload без новых полей читаются как ru-search-0.1.
Нормализация уже подключена через `from_extraction → prepare_records` к существующей
поисковой проекции API: исходный `PersonMention` не меняется. Подробности, примеры,
источники словаря и лицензии: [Исторические имена](docs/historical-names.md).

`NameComparison` возвращает `full`, `surname`, `given_name`, `patronymic` отдельно.
Типы: exact, orthographic, dictionary, abbreviation, tentative, fuzzy, different,
insufficient. `score` — некалиброванная строковая эвристика, не вероятность одного человека.
Для словарных связей score отсутствует. Порог fuzzy по умолчанию 0.75, задаётся явно.
Отсутствующие/состоящие только из инициалов данные — insufficient. Повреждённые одинаковые
строки не получают exact. `full` не агрегирует биографию/компоненты в итоговый рейтинг.

`prepare_record(dataset, mention_id)` сохраняет упоминание/факты, входные тексты/SHA,
spans, источники/архивное описание, extraction ID, artifact SHA, ограничения и stale;
добавляет поисковые ключи и версии словаря. Ничего не сохраняет на диск.

## Проверки и следующий этап

Тесты используют синтетические строки и настоящие классы B-03; историческая точность
не измерена. Проверяются идемпотентность ключа, сохранность источников/оригинала,
неизвестные/приблизительные/альтернативные значения, сериализация, неправильные ссылки,
OCR, компоненты ФИО, календарь и отсутствие автоматического подтверждения.

## Поиск и ранжирование C-01.3/C-01.4

Индекс использует существующий `PreparedRecord` и варианты `RussianNameNormalizer`.
Индекс строится один раз, затем используется для многих запросов:

```python
from genealogy_matching import (
    CollectionCandidateSource,
    MatchingEngine,
    ScoreConfig,
    SearchConfig,
    prepare_record,
)

records = [prepare_record(dataset, mention.id) for mention in dataset.mentions]
weights = ScoreConfig(location_aliases=(("Симбирск", "Ульяновск"),))
source = CollectionCandidateSource(records, score_config=weights)
engine = MatchingEngine(source, score_config=weights)
result = engine.search(
    records[0],
    SearchConfig(
        max_candidates=100,
        max_results=20,
        min_score=20,
    ),
)
for candidate in result.candidates:
    print(candidate.candidate_id, candidate.score, candidate.status)
    for reason in candidate.explanations:
        print(reason.code, reason.description, reason.impact)
json_payload = result.model_dump(mode="json")
```

`CandidateSource.candidates(query, config) -> CandidateBatch` позволяет заменить источник
без зависимости ядра от PostgreSQL/Backend. `compare_records(a, b, config=weights)`
выполняет самостоятельное подробное сравнение. При собственном словаре один экземпляр
`RussianNameNormalizer` передаётся в prepare_record, индекс и MatchingEngine.

Индекс объединяет блоки через OR: токены, словарные/OCR-варианты, триграммы, десятилетия,
точные ключи атрибутов, имена родственников, документ/источник. Пропущенный признак не
является фильтром исключения. Редкие ключи имеют больший вес при отборе. Лимит касается
подробных сравнений; общие posting lists могут потребовать O(N) работы и памяти запроса.
При лимите возможна потеря правильного кандидата; `pool_size`, `postings_visited` и
`truncated` показывают это явно. Полный перебор всех пар базы не производится.

`SearchConfig`: max_candidates=100, max_results=20, min_score=0; порядок по убыванию
score, затем ID по возрастанию (либо id_asc). Пустой/неинформативный запрос возвращает
пустую выдачу либо ошибку (`empty_query`). Переполнение пула: ограниченная выдача,
пустая выдача либо ошибка (`ambiguous_query`: bounded/empty/error). Само упоминание
исключается по ID. Однофамильцы и разные версии не схлопываются в персону.

Оценка — сумма баллов фиксированных слотов с отдельными штрафами, приведённая к 0–100.
Отсутствующие сведения дают 0 без отрицательного штрафа и без перераспределения веса.
Это эвристика сходства, не вероятность. Настройки, формула, веса и ограничения описаны
в корневом `C-01.3-C-01.4-report.md`. Все Fact в текущей модели proposed: объяснения
помечены `is_assumption=True`; точность записи даты не означает достоверность факта.
Исходные данные не изменяются. Никаких merge, person_id или подтверждений не создаётся.

`CandidateMatch` содержит исходные/нормализованные имена, отдельные сравнения компонентов,
объяснения, positives/contradictions/insufficient, версии алгоритма/словаря/конфигурации,
SHA конфигурации и нормализатора. Evidence каждого объяснения сохраняет mention/fact ID,
revision, source/document/page/quote, ID входных OCR/исправлений, extraction ID,
artifact SHA и stale. Для пустой выдачи SearchResult тоже содержит версию и SHA весов.

```powershell
python -m pytest examples/genealogy-service/services/genealogy/tests -q
python examples/genealogy-service/services/genealogy/benchmarks/matching.py --sizes 100 1000 5000 --repeats 3
```

Нужен установленный локальный C-пакет либо PYTHONPATH на его src; для совместимости B
также нужен локальный genealogy-extraction. Benchmark полностью синтетический; итог
запуска сохранён в `benchmarks/results.json`. Наличие правильного top-1 в этом сценарии
не является измерением исторической точности, полноты поиска или доказательством
масштабируемости. PostgreSQL, миграции, API и UI остаются для следующего этапа.

## C-02.1/C-02.2 — прямые родственные свидетельства

Публичный компонент `genealogy_matching.relationships` расширяет эту же библиотеку.
Новых обязательных зависимостей, БД, API и изменений общих JSON-контрактов нет.

```python
from genealogy_extraction import BaselineExtractor, ExtractionRequest
from genealogy_matching.relationships import (
    context_from_extraction,
    extract_direct_evidence,
    verify_provenance,
)

# Синтетический пример, не архивная контрольная запись.
text = "Венчались Иванов Иван Иванович и Орлова Анна Ивановна в 1891 году."
extraction = BaselineExtractor().extract(
    ExtractionRequest(
        document_id="doc",
        page_id="page",
        source_id="source",
        input_version_id="correction-1",
        text=text,
    )
)
context = context_from_extraction(extraction, extraction_version_id="extraction-1")
result = extract_direct_evidence(context)
proposal = result.proposals[0]  # только proposed
assert proposal.relationship.kind == "spouse"
assert proposal.relationship.date.value == "1891"
assert verify_provenance(result.evidence[0], context)
serialized = result.model_dump_json()  # RelationshipResult.model_validate_json(...)
```

Для готового C-01 `MatchingDataset` используйте `build_context(dataset)`, без зависимости
от B. Для проверенного DTO `ResultService.dto` — `context_from_artifact(dto)`.
Последний адаптер использует прежний `from_artifact`: проверяет привязки IDs/текст/SHA.
SHA сохранённой оболочки доверяется проверившему её Backend; публичная JSON-проекция
не равна исходным байтам. При отсутствии extraction ID/SHA эти поля остаются null.

`RelationshipSpec.kind` — parent / adoptive_parent / spouse / sibling.
Для parent направление хранения всегда родитель → ребёнок; `proposal.view(reverse=True)`
даёт child → parent. Усыновление имеет своё направление и обратный adoptive_child.
Spouse/sibling хранят каноническую пару mention IDs. Для sibling отображение brother/sister
допускается только по явному контексту или непротиворечащему sex-факту, без вывода из имени.

Обычный «сын/дочь/отец/мать» оставляет parentage=unknown. Biological допускается только
при явно заданном структурированном предикате biological_parent/biological_child.
«Приёмный сын/приёмная дочь» имеет adoption_basis=foster_term и предупреждение:
юридическое усыновление не доказано. Родительство, усыновление и крестное родство
не смешиваются. Восприятие/опека/домохозяйство не создают родство.

Каждая супружеская запись получает event_id и marital_status:
historical для обычного документального указания, former для вдовы/вдовца с названным
супругом и «бывший/бывшая», current только для «нынешний/нынешняя».
Отдельные события одной пары сохраняются. Текст и факт с разными цитатами одной
однозначно разобранной брачной записи поддерживают одно событие.

Поддержаны короткие конструкции:

- «А — сын / дочь [крестьянина] Б», «А — отец / мать Б»;
- «А: родители Б и В», «Родители А: Б и В», «У Б [и В] родился сын / родилась дочь А»;
- «А — муж / жена / супруг / супруга Б» и названный прежний супруг вдовы/вдовца;
- «А и Б венчались / вступили в брак [в YYYY году]», также глагол перед парой;
- «А — [родной] брат / [родная] сестра Б»;
- «А — усыновлённый / удочерённая / приёмный сын / приёмная дочь Б»;
- «А усыновил / удочерил Б», включая женские формы глаголов.

Имена берутся из существующих упоминаний. Проверенные spans предпочтительны; без них
допускается только единственное точное вхождение для единственного mention.
Склонённые имена работают, если уже представлены отдельными C-01 упоминаниями:
C не вводит второй NER и не исправляет имена B самостоятельно.
Вход делится по строкам, точкам и точкам с запятой; составные и повреждённые конструкции
могут остаться неразобранными. Локальный фрагмент ограничен 800 символами.
Для скана с неизвестной структурой передайте `text_structure="unknown"`:
тогда сохраняются только нерешённые указания.

`result.evidence` содержит все свидетельства, `result.proposals` — безопасно разобранные
предложения, `result.unresolved` — остальные. Отрицания, цитирование, местоимения,
неизвестный участник/имя, несколько семей без надёжной границы, неразборчивость и
распознаваемые OCR-искажения не создают полноценную связь.
Исторические ѣ/і/ѳ/ѵ/ъ и ё нормализуются только для разбора.
OCR cын/жепа/сыи сохраняются как неопределённые указания, без автоматического исправления.

Структурированные `Fact` используют явный `related_mention_id`:
father/mother/parent/adoptive_parent — названный родитель субъекта;
child/adoptive_child — ребёнок субъекта; spouse/sibling — симметричная связь;
husband/wife/brother/sister — названный родственник субъекта.
Без ID родственника строка `value` не сопоставляется с ФИО и не превращается в person_id.
B-03 сам пока не выдаёт такие предикаты: основной путь — C-owned правила над текстом.
Противоречия `Fact.contradicts_ids` сохраняются как отрицательные основания.

Свидетельство содержит исходную цитату, проверенные Python-границы [start,end),
source/document/page, mention/fact IDs, input/extraction версии, SHA текста/артефакта,
архивное описание при наличии, исходный термин, правило, неопределённость и противоречия.
Без цитаты сохраняется null, полноценное предложение не создаётся.
Контекстные mention IDs сохраняются даже при неразрешённых ролях.
`verify_provenance(evidence, context)` повторяет извлечение и проверяет точное совпадение,
включая fingerprint контекста. Это проверка воспроизводимости, не архивной подлинности.

Участники сохраняют mention_id. Только внешний `ConfirmedIdentity` позволяет добавить
person_id/identity_id; простой `Mention.person_id` и match-гипотеза не подтверждают личность.
Реестр Person предусмотрен типом endpoint, но не создаётся этим обработчиком.

Confidence 85/60 — эвристические баллы правила, без статистической калибровки.
Повторная цитата не повышает балл. `proposed/confirmed/rejected` и `automatic/manual` —
типизированные состояния; автоматического подтверждения и хранения решений нет.
`refresh_current(proposal, new_context)` сохраняет решение и прежнее происхождение,
но помечает основание устаревшим после изменения входов, фактов или метаданных.
Для повторной оценки явно вызовите `extract_direct_evidence(new_context)`;
решение на новую ревизию не переносится.

Синтетические unit-тесты: `tests/test_relationships.py`.
Ограничения, реальные команды и результаты: корневой `C-02.1-C-02.2-report.md`.


## C-02.3/C-02.4: косвенные гипотезы и семейные ограничения

```python
from genealogy_matching.relationships import (
    InferenceConfig,
    build_context,
    infer_relationships,
    refresh_current,
    verify_inference_provenance,
)

context = build_context(dataset)  # тот же MatchingDataset C-01
config = InferenceConfig(publication_threshold=35, max_hypotheses=5000)
result = infer_relationships(context, config)
for proposal in result.proposals:
    assert proposal.status == "proposed"
    print(proposal.confidence_percent, proposal.factors, proposal.missing_information)
    # Слабые результаты остаются в result.proposals; фильтрация — задача потребителя.
    print(proposal.is_low_confidence, proposal.is_publishable)
    assert refresh_current(proposal, context, config=config).current
for evidence in result.evidence:
    assert verify_inference_provenance(evidence, context, config)
print(result.truncated, result.truncation_reasons)
```

`extract_direct_evidence`, `verify_provenance` и прежние модели остаются доступны.
Новый `ScoredRelationship` расширяет `RelationshipProposal`. `refresh_current` сохраняет
расширенные поля и прежний статус, а необязательный `config=` проверяет актуальность
настроек оценки. При изменении входов, внешних решений или provenance-групп прежнее
основание становится stale. Пересчёт выполняется явным `infer_relationships`.

Внешние решения передаются `build_context(dataset, confirmed_links=...)`, где
`ConfirmedKinship` содержит `id`, `subject_id`, `object_id`, прежний `RelationshipSpec`,
проверяемые `ProvenanceRef` и `ResearcherConfirmation`. Это вход уже состоявшегося
решения исследователя: алгоритм таких решений не создаёт и не аутентифицирует их автора.
Обычные `Fact`, `PersonHypothesis` и заполненный `Mention.person_id` не заменяют это решение.
Из подтверждённого общего `parent` выводятся сиблинги; `full`/`half` требуют двух
подтверждённых биологических родителей каждого ребёнка. Совместное усыновление не
становится доказательством биологических сиблингов.

Косвенный `parent` ограничен явным фактом `relative` с `related_mention_id`, совместимым
отчеством и возрастными интервалами. Без источникового указания на родство сочетание
ФИО, отчества, возраста, места и домохозяйства не порождает связь. Морфология отчества
намеренно узкая: нормализованное имя + «ович/овна». Пол из имени не выводится.
Косвенные супруги и юридическое усыновление без явного источника не предполагаются.

Оценка `additive-heuristic` — ограниченная 0–100 сумма объяснимых факторов. Это балл,
не откалиброванная вероятность. Основные веса, штраф, пороги, возрастные границы,
приблизительная датировка и лимиты задаются `InferenceConfig`. Факторы одного кода
учитываются один раз, с объединением всех их цитат и зависимостей. Подтверждения,
сгенерированные предложения и confidence не передаются обратно в генератор.

`source_groups=(("source-copy", "archive-record"), ("source-original", "archive-record"))`
позволяет явно указать копии одного происхождения с разными IDs. Также объединяются
одинаковые SHA текста, документы, источники и fact IDs. Неизвестное происхождение
производного документа нельзя восстановить только по его тексту; группы должен
передать вызывающий код. `place_aliases` задаёт явные пары исторических названий;
разные места проживания сами по себе не считаются отрицанием родства.

`validate_family(proposals, confirmed_links=..., participants=...)` возвращает
диагностику самосвязей, циклов, обратного родительства, повторов событий, смешанных
видов связей и альтернативных биологических родителей. `participants` — словарь
mention ID → Participant для учёта подтверждённых идентичностей; inference передаёт
его сам. Разные брачные события сохраняются. Несколько супругов не образуют конфликт
сами по себе и не создают родителей для детей от другого брака. Проверка не изменяет
входы или решения исследователя.

Лимиты по участникам, гипотезам, свидетельствам, сериализованному контексту и времени
явно отражены в `truncated/truncation_reasons`. Превышение размера/числа участников
даёт пустой результат с причиной. Время контролируется кооперативно: отдельная
валидация, группировка, проверка графа и шаг прежнего прямого парсера не прерываются.
Для жёсткого wall-clock ограничения нужен внешний процесс. Время и пиковая память
результата не объявляются гарантированными верхними границами.

Синтетический benchmark (из каталога сервиса, установленный пакет или PYTHONPATH=src):

```text
python benchmarks/relationship_inference.py --families 10 50 100 --repeats 3
```

Измеряется throughput и Python allocations, а не точность на историческом корпусе.
Данные, API, БД, UI, объединение персон и автоматическое подтверждение не добавляются.

## Прямое родство EXT-05

Расширен существующий `extract_direct_evidence` / `infer_relationships`, версия прямых
правил `direct-relationships-0.2`. Падежные формы терминов родства обрабатывает уже
подключённый pymorphy3. Компактная грамматика поддерживает конструкции «являлся отцом»,
«Отец <имя> — <имя>», «с сыном», «доводился», дореформенные буквы/конечный ъ и явное
усыновление. Исходные имена, формулировки и текстовые позиции не изменяются.

Адаптер EXT-04 связывает родительские/супружеские факты с существующим
`Fact.related_mention_id` только по явной зависимости на одно упоминание в той же записи.
ФИО не ищутся по сходству. Членство/роли исходной записи используются для ограниченных
переносов строк, конструкций «брат главы двора» и явно обозначенного метрического брака.
Другие записи и страницы автоматически не становятся контекстом родственника.

Отрицания, пересказ, неоднозначные участники, местоимения и повреждённые формулировки
сохраняются неразрешёнными. Предположение источника и typed-факт без соответствующего
термина в цитате имеют `evidence_type=indirect` и не дают прямой связи. Не выводятся
родство из одинаковой фамилии/возраста и фамилия/отчество ребёнка из имени родителя.
«Приёмный» остаётся отдельным неопределённым основанием, без утверждения юридического
усыновления или биологического родства.

Используются прежние RelationshipEvidence/Proposal/Spec и механизм C-02; веса, дерево,
объединение и ручные решения не переписаны. API сохраняет привязку участника при
наложении неизменённых структурных фактов; изменение значения родительского факта
не переносит старую привязку автоматически. Повторная extraction создаёт новую ревизию
анализа, сохраняя confirmed/rejected и ревизию, которую проверил пользователь.

Подробности, лицензии и ограничения: [docs/direct-kinship.md](docs/direct-kinship.md).
Проверки и изменённые файлы: [EXT-05-report.md](EXT-05-report.md).

## Уточнение сопоставления и актуальности графа

[Изменения, совместимость и регрессионные проверки](docs/accuracy-improvements.md):
падежи и сокращения, консервативная оценка одноимёнцев, противоречия родства
и обновление графа после удаления источника.
