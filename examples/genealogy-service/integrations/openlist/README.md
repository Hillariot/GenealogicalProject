# OpenList — адаптер B-04.1–B-04.6

Владелец B. Пакет `genealogy-openlist`, Python 3.12+, src-layout.
Актуальная настройка, лицензии, rich API и ограничения: [OPERATIONS.md](OPERATIONS.md).
Итоговая проверка: [B-04-final-report.md](../../../../B-04-final-report.md).
Ниже сохранено описание компонентов B-04.1–B-04.5.
Автоматическое установление идентичности и импорт не реализованы.
Исследование API и ограничения среды: [B-04.1-report.md](../../../../B-04.1-report.md).

## Архитектура

```text
backend -> OpenListAdapter.search(OpenListSearchRequest) -> OpenListSearchResult
        -> OpenListAdapter.get_record(OpenListRecordRequest) -> OpenListRecord
                                      |
                        последующая проверка исследователем
```

`models.py` содержит локальные Pydantic-контракты `b-04.1`;
`contracts.py` — асинхронный Protocol и типизированную ошибку;
`backend.py` — необязательную проекцию на уже существующий
`genealogy_api.services.openlist.OpenListProvider`.
Импорт пакета не выполняет I/O и не требует backend, FastAPI или БД.
Ядро переиспользует Pydantic, `genealogy-search` и `genealogy-matching`.
HTTPX подключается отдельно через optional extra mediawiki.

## Вход и возможности

`OpenListSearchRequest.criteria` повторно использует C-03 `SearchQuery`:
ФИО по частям, свободный текст, варианты написаний, даты, место и родственники.
Семантика дат остаётся в `DateFilter` и C-01 `HistoricalDate`
(точность, интервал, исходная запись, календарь).

Это **формат намерения пользователя**, а не заявление о возможностях OpenList.
Реализация обязана объявить проверенные `SearchCapabilities`, вызвать
`require(criteria)` до I/O и вернуть `unsupported_query`, если не может применить
весь запрос. Нельзя молча превратить структурированный фильтр даты/места/родства
в необязательное поисковое слово либо обещать exact/fuzzy по возможностям MediaWiki.
В B-04.1 набор capabilities не устанавливался. В B-04.2 клиент проверяет
методы через paraminfo и объявляет normal/text только после успешного discovery.

Локальные document/source/mention IDs, document_type и include_stale отвергаются.
Внешняя пагинация использует непрозрачный cursor вместо локального offset;
порядок — релевантность внешнего поиска, без оценки идентичности.
Лимит страницы 1–50 — локальный бюджет, не установленный лимит внешнего сервиса.
Cursor будущая реализация должна связать с запросом и не интерпретировать как URL.
Запросы только по географии или датам допустимы как контракты; работающий
провайдер может явно отклонить их как неподдерживаемые.

## Выдача и происхождение

`OpenListReference`: site, положительный page_id, title, публичный HTTPS URL.
`source_id = openlist:ru:PAGE_ID` не зависит от ФИО и сохраняется при переименовании.
`OpenListHit`: ссылка, необязательный plain-text snippet, ограничения;
совпадение ФИО не означает совпадение персон.

`OpenListRecord`: ссылка, revision_id, время чтения с часовым поясом,
точный wikitext, SHA-256 его UTF-8 представления, атрибуция и ограничения.
`get_record` с revision_id обязан вернуть именно запрошенную версию той же страницы;
при недоступности — `revision_unavailable`, без подстановки последней версии.
При запросе без revision_id возвращается наблюдённая версия с её явным ID.
Скрытый, удалённый, перенаправленный и не-wikitext контент требуют явной обработки
в будущем клиенте; ссылки на промежуточные страницы нельзя терять.

`ExternalAssertion` сохраняет predicate, `UncertainValue | HistoricalDate`,
цитату точной ревизии, альтернативные и противоречивые значения.
Предикаты открытые: например birth_date, death_date, birth_place, residence,
arrest_date, occupation, source_reference. Это внутренний словарь, не проверенные
названия полей шаблона OpenList. Отсутствующие данные не домысливаются;
факты могут отсутствовать целиком. Исходный текст остаётся доступным.
Проверяются SHA, наличие цитат, уникальность IDs и ссылки противоречий.
Локальный бюджет — 2 000 000 символов wikitext и 1000 assertions.
Он не заменяет будущий лимит байтов HTTP-ответа.

У всех кандидатов `review_required=True`, у assertions только `status=proposed`.
Поля person_id, confirmed и методы записи/импорта отсутствуют.
Это метаданные для будущей интеграции, а не реализация контроля пользовательского
подтверждения. До отдельного решения исследователя импорт в локальные сущности запрещён.

## Ошибки и backend

`OpenListAdapterError.error` содержит код, безопасное сообщение, retryable,
retry_after_seconds, HTTP status и upstream_code. Ошибки отличаются от пустой
успешной выдачи. Коды: unsupported_query, unavailable, timeout, rate_limited,
maxlag, forbidden, not_found, revision_unavailable, invalid_response, api_error.
Повторяемость определяется обстоятельствами ошибки; 403 не обходится.
maxlag может сопровождаться HTTP 200. Бесконечные повторы недопустимы.

Существующий endpoint `POST /api/v1/openlist/search` принимает
`OpenListQuery(name, limit)` и возвращает `OpenListResults(items[OpenListSource])`.
`BackendOpenListProvider` структурно совместим с его `OpenListProvider`:
name -> SearchQuery.text; ссылка -> существующий OpenListSource;
ошибка адаптера -> существующий OpenListUnavailable -> backend 503.
Проверка capabilities выполняется перед вызовом адаптера.
Facade не регистрируется автоматически: существующий backend по-прежнему требует
явной настройки `openlist_provider`. Расширенные признаки, cursor, детали записи
и retry metadata этот старый endpoint не передаёт; расширение относится к
последующей согласованной интеграции. Публичные DTO и общие JSON-схемы не менялись.

## Проверки

Из этого каталога, с установленными существующими локальными пакетами:

```text
python -m pytest
```

Для тестов необязательной backend-проекции нужен существующий genealogy-api
(используются только его DTO). Сеть в тестах запрещена.
Общие проверки DevBridge выполняются из корня репозитория.

## Клиент MediaWiki B-04.2

Установка после установки существующих локальных genealogy-search/genealogy-matching:

```text
python -m pip install "./examples/genealogy-service/integrations/openlist[mediawiki]"
```

HTTPX подключён как optional dependency `httpx>=0.28,<0.29` (проверена 0.28.1,
BSD-3-Clause). Ядро моделей по-прежнему не импортирует HTTPX.
Клиент импортируется явно из `genealogy_openlist.client`.

```python
from genealogy_openlist import OpenListClientConfig, OpenListSearchRequest
from genealogy_openlist.client import MediaWikiClient
from genealogy_search.models import SearchQuery

# Замените пример контакта на действительный контакт проекта.
config = OpenListClientConfig(
    user_agent="Istoki/0.1 (+https://your-project.example/contact)",
    api_url="https://ru.openlist.wiki/api.php",
)


async def read_candidates():
    async with MediaWikiClient(config) as client:
        metadata = await client.inspect_api()
        first = await client.search(
            OpenListSearchRequest(criteria=SearchQuery(text="Иванов Иван", limit=10))
        )
        if first.next_cursor:
            following = await client.search(
                OpenListSearchRequest(
                    criteria=SearchQuery(text="Иванов Иван", limit=10),
                    cursor=first.next_cursor,
                )
            )
        if first.items:
            record = await client.get_page(page_id=first.items[0].source.page_id)
            same_revision = await client.get_page(
                page_id=record.source.page_id, revision_id=record.revision_id
            )
        by_title = await client.get_page(title="Название страницы")
```

Это пример библиотечного вызова, не команда массового поиска.
Создание клиента не делает сетевых запросов. `inspect_api()` и операции чтения —
явные сетевые действия; `aclose()`/async context manager освобождают HTTP-соединения.
Один экземпляр используется в одном event loop; все его операции сериализованы.

Перед работой запрашиваются `paraminfo` и `siteinfo`. Проверяются нужные модули,
параметры, значения и обычный лимит поиска; метаданные кешируются на срок жизни
экземпляра. Если они недоступны, поиск не продолжается «на предположениях».
После успешного discovery capabilities содержат только normal/text.
Для подключения существующего BackendOpenListProvider сначала выполните
`await client.inspect_api()`; регистрация в backend остаётся явной.

Реализованы `query list=search`, `query prop=info` с `inprop=url`,
`query prop=info|revisions` и точная ревизия через `revids`.
Идентификаторы и URL выдачи берутся из API, а не выводятся из ФИО.
Чтение по названию учитывает предоставленную API нормализацию.
Перенаправления HTTP и wiki не прослеживаются автоматически.
Используется legacy JSON с wikitext в `revision["*"]`:
`rvslots`, современные поисковые операторы и неизвестные расширения не требуются.
При скрытом/удалённом содержимом последняя ревизия не подставляется.

Низкоуровневый MediaWikiClient явно отклоняет структурированные даты,
географию, родственников, ФИО по отдельным полям и exact/fuzzy.
Для подготовки кандидатов по таким признакам в B-04.3 добавлен отдельный слой
OpenListPersonSearch, описанный ниже; он не объявляет эти признаки API-фильтрами. Свободная строка может содержать эти сведения,
но клиент не обещает семантику отдельных фильтров и качество совпадений.

| Параметр | По умолчанию | Назначение |
|---|---|---|
| api_url | https://ru.openlist.wiki/api.php | Явный HTTPS endpoint без query/секретов |
| user_agent | обязателен | Идентифицирующий product/version; укажите действительный контакт |
| request_timeout_seconds | 10 | Тайм-ауты HTTP connect/read/write/pool |
| operation_timeout_seconds | 45 | Общая операция, включая очередь, discovery, паузы и повторы |
| max_results | 50 | Максимум результатов одной цепочки пагинации, 1–1000 |
| requests_per_second | 1 | Частота начала последовательных запросов этого экземпляра |
| max_retries | 2 | Дополнительные попытки после первой, максимум 5 |
| retry_base_seconds | 1 | Основа экспоненциальной паузы |
| max_retry_delay_seconds | 30 | При большей требуемой паузе ошибка возвращается без раннего повтора |
| max_response_bytes | 4 000 000 | Максимум байтов декодированного тела ответа |
| maxlag | 5 | Необязательный maxlag; None отключает |

Лимит каждой страницы — минимум criteria.limit (1–50), оставшегося max_results
и обычного лимита из paraminfo. При исчерпании бюджета выдача помечается truncated
с объяснением. Cursor содержит проверенное продолжение API, связан с запросом,
endpoint и экземпляром клиента; изменение запроса, подделка или перезапуск клиента
требуют начать поиск заново. Поддержаны `continue` и legacy `query-continue`.
Переход к следующей странице выполняется вызывающей стороной; скрытого обхода
всей базы и автоматического импорта нет.

HTTP 429/500/502/503/504, временные transport errors, timeout и maxlag получают
ограниченные повторы. Retry-After обрабатывается как секунды либо HTTP-date.
Требуемая сервером пауза никогда не сокращается до локального максимума:
длинная пауза сохраняется между вызовами и возвращается вызывающему коду.
403, редиректы, неизвестные API-ошибки, warnings и повреждённые ответы
не запускают цикл повторов. Внешняя отмена задачи передаётся вызывающему коду.
Собственный logger пишет operation/attempt/code без содержимого запросов и страниц.

Эти настройки — локальные бюджеты, а не объявленные квоты OpenList.
При нескольких процессах/экземплярах общий лимит должен задавать интегратор.

Живой API из среды разработки не ответил: совместимость защищена runtime discovery
и проверена синтетическими ответами. Успешная интеграционная проверка OpenList
не заявляется. Детали и результаты: [B-04.2-report.md](../../../../B-04.2-report.md).

## Поиск потенциальных совпадений B-04.3

Поверх MediaWikiClient добавлен `OpenListPersonSearch`.
Он переиспользует запросы B-04.1, транспорт B-04.2 и нормализацию C-01/C-03,
не меняя capabilities низкоуровневого клиента. Явный вызов search выполняет
ограниченные запросы к переданному провайдеру; plan(request) работает офлайн.

```python
from genealogy_matching import HistoricalDate
from genealogy_openlist import (
    OpenListPersonSearch,
    PersonCharacteristic,
    PersonPlaceCriterion,
    PersonSearchConfig,
    PersonSearchRequest,
)
from genealogy_search.models import DateFilter, SearchQuery


async def person_candidates(client):
    request = PersonSearchRequest(
        criteria=SearchQuery(
            surname="Петровъ",
            given_name="Иоанн",
            dates=(
                DateFilter(
                    semantic="birth",
                    date=HistoricalDate(
                        precision="approximate",
                        value="1900",
                        original="около 1900",
                        calendar="unknown",
                    ),
                ),
            ),
            limit=20,
        ),
        places=(
            PersonPlaceCriterion(semantic="residence", value="Казань"),
            PersonPlaceCriterion(semantic="origin", value="Тверская губерния"),
        ),
        characteristics=(PersonCharacteristic(text="учитель"),),
    )
    search = OpenListPersonSearch(client, PersonSearchConfig(max_queries=4))
    return await search.search(request)
```

Фамилия, имя и отчество независимы: допустимы одна фамилия, одно имя/отчество
или любое их сочетание. Отсутствующие части не достраиваются.
criteria.text без частей ФИО служит непомеченной строкой имени;
при наличии частей ФИО — дополнительным текстовым признаком.
alternative_spellings содержит полные альтернативные поисковые строки.

Использованы RussianNameNormalizer/normalize_text C-01: исторические буквы,
конечный твёрдый знак, ё/е, словарные и OCR-гипотезы.
В плане сохраняются оригиналы, ключи, transformations и объяснения вариантов.
Для помеченных частей одна вариация изменяет одну явно заданную часть имени.
Для непомеченной строки text используются ограниченные варианты C-01 всей строки.
Собственного декартова перебора вариантов нескольких частей нет. Текст запросов состоит из словесных токенов:
не генерируются wildcard, полевые операторы или исключения с ведущим дефисом.
Это подготовка кандидатов; exact/fuzzy-поиск не заявляется.

Даты — существующие DateFilter/HistoricalDate. date_interval C-03 сохраняет
различие exact/approximate/range и календарь. Допуск приблизительной даты
по умолчанию ±3 года применяется к метаданным интервала, а не к отсеву страниц.
Дополнительные текстовые пробы используют центральный год приблизительной даты
либо крайние годы периода; годы внутри периода не перебираются.
Нечисловая историческая дата сохраняется с interval=None и явным ограничением.

Места используют PlaceCriterion C-03 с локально добавленной ролью origin;
birth, residence и unspecified различаются в плане. Нормализация топонима
не является геокодированием и не отождествляет автоматически старые/новые названия.
Характеристики используют TextCriterion C-03. У этих контекстных моделей
разрешено только requirement=preferred: строгий фильтр пока не выполнен.

Сначала выполняется широкая проба по нормализованному имени, затем чередуются
пробы с дополнительным контекстом и вариантами написания. Широкая проба
сохраняет кандидатов, у которых в индексе нет даты/места/профессии.
При отсутствии имени возможен ограниченный поиск по месту/текстовому признаку.
Одни даты или инициалы без информативного контекста отклоняются до I/O.

| Бюджет PersonSearchConfig | По умолчанию |
|---|---|
| max_queries | 4 различных текстовых запроса, максимум 8 |
| max_page_calls | 6 вызовов search провайдера, максимум 16 |
| page_size | 10 результатов на страницу |
| max_candidates | 20 уникальных страниц, максимум 50 |
| max_inspected_hits | 100 просмотренных элементов, включая дубли |
| approximate_years | 3, интервал для последующей проверки |
| operation_timeout_seconds | 60 на весь поиск |

Первая страница каждого варианта запрашивается раньше его продолжений;
число переходов ограничено max_page_calls. Размер страницы не меняется
внутри цепочки cursor B-04.2. Частота, HTTP retries и discovery остаются
ответственностью клиента B-04.2; число search-вызовов отличается от числа HTTP-запросов.
Внешняя отмена не подавляется; ошибки сервиса не выдаются за пустую успешную выдачу.

PersonSearchResult содержит plan, items, search_calls, inspected_hits,
duplicate_hits, truncated и ограничения. Страницы дедуплицируются по (site, page_id),
причины retrieval объединяются в retrieved_by. Первая ссылка/сниппет сохраняются.
Одинаковые ФИО на разных страницах не объединяются.
Пустой items означает отсутствие кандидатов в проверенной части плана,
а не доказательство отсутствия человека в базе.

У каждого результата content_check=pending, identity_status=unassessed,
review_required=true и pending_checks для входных признаков.
Даты, места и характеристики — подсказки для retrieval, а не применённые
семантические фильтры. Сниппет не доказывает соответствие.
Для B-04.4 доступны исходные критерии, интервалы, роли мест и page IDs;
после чтения точной ревизии можно уточнять сведения, сохраняя неизвестность
и противоречия. Само содержимое страниц B-04.3 не скачивает.

Общий список ограничен и не предоставляет отдельный агрегированный cursor.
truncated=True показывает ограничение плана, пула или бюджета. Даже False
не обещает полноту внешнего корпуса и всех возможных написаний.
Локальные карточки, решения исследователя и UI не изменяются.
Подробности: [B-04.3-report.md](../../../../B-04.3-report.md).

## Извлечение структурированных сведений B-04.4

Установка optional extra `parsing` добавляет mwparserfromhell и используемый
проектом dateparser. OCR, Natasha, NER и нейросетевые движки не подключаются.
Вход — уже полученный OpenListRecord с проверенным SHA-256.

```python
from genealogy_openlist.extraction import OpenListRecordExtractor
from genealogy_openlist.extraction_projection import (
    to_matching_dataset,
    to_shared_components,
)

extraction = OpenListRecordExtractor().extract(record)
if extraction.classification == "person":
    dataset = to_matching_dataset(extraction)
    components = to_shared_components(extraction)
```

Методы работают в памяти и не выполняют сетевые запросы или сохранение
в локальную базу. Исходный OpenListRecord не изменяется.
Результат содержит source_name, исходный record с assertions, fields, sections,
явные name_parts, classification, issues и review_required=true.

Подтверждён реальной API-ревизией шаблон Формуляр / Шаблон:Формуляр.
Профиль сопоставляет буквальные параметры с surname/given_name/patronymic,
full_name, sex, birth/death dates/places, residence, occupation,
social_status/social_origin, nationality, education, party_membership,
source_reference и дополнительными историческими полями.
Проверенный на живой карточке набор меньше этого профиля: полный перечень
алиасов и ограничения наблюдений приведены в отчёте B-04.4.
Для отдельных проверенных вариантов доступен ExtractionProfile;
неизвестные шаблоны автоматически не объявляются карточками.

ФИО по частям извлекается из явно названных параметров. Если его нет,
заголовок страницы сохраняется как заголовок источника; порядок фамилии,
имени и отчества не угадывается. Пол берётся только из поля пол.
Дата расстрела сохраняется как execution_date, без создания отсутствующего
поля death_date. Нумерованные поля репрессий сохраняются отдельными assertions.
Разделы Биография, Дополнительные данные, Примечания и Источники сохраняются
текстом; сведения об упомянутых в биографии родственниках не присваиваются
автоматически субъекту карточки.

mwparserfromhell разбирает структуру вложенных ссылок, комментариев и параметров.
Шаблоны, parser functions и Lua не исполняются и не раскрываются.
Если значение требует неизвестного раскрытия, остаются raw_value/original
и precision=unknown. Неизвестные поля сохраняются в fields с точной цитатой
и координатами. Ссылки и цитаты не загружаются отдельно.

HistoricalDate/UncertainValue сохраняют год, год-месяц, полную дату,
приблизительность, диапазон и исходную формулировку. Месяц без года остаётся
текстовым частичным значением. Скрытые цифры, двузначный год, односторонняя
граница и неоднозначные записи не получают придуманных компонентов.
Календарь остаётся unknown, пока он явно не указан; пересчёта календаря нет.

Одинаковые предикаты не перезаписывают предыдущие значения. Потенциально
несовместимые значения одиночных полей получают contradicts_ids для проверки;
пересекающиеся неполные даты и несколько дат ареста не считаются конфликтом
одной величины. Историческая достоверность автоматически не устанавливается.

classification различает person, not_person, unsupported, ambiguous и malformed.
Пространства имён, отличные от основного, redirect-страницы и несколько
субъектных шаблонов не превращаются в предложенную персону.
Namespace теперь сохраняется клиентом B-04.2 в необязательном поле record.

to_matching_dataset создаёт автономные внешние TextVersion/Mention/Fact/SourceRef
и точные spans C-01. Их namespaced IDs обозначают внешний документ/ревизию;
существование локальных строк БД из них не следует.
to_shared_components возвращает компоненты, соответствующие неизменённым
Source, PersonMention, FactAssertion JSON Schema.
Календарь хранится в C-01/DTO; общая JSON-схема отдельного calendar не имеет,
поэтому исходная формулировка также сохраняется.
Обязательные confidence остаются стандартными значениями моделей C-01;
это не вероятность исторической истинности или идентичности.

По умолчанию: 200 000 символов входа, 10 000 узлов AST, 256 параметров,
128 разделов; точная цитата assertion — до 10 000 символов по контракту B-04.1.
Превышение общего бюджета вызывает явную ошибку. Длинный параметр/раздел
сохраняется в fields/sections и исходном тексте, но не превращается в assertion
с обрезанной цитатой; ограничение указано в issues.

В B-04.4 успешно прочитана одна реальная API-ревизия, затем сервис вернул 429:
дальнейшие пробы остановлены. Тестовый observed excerpt явно помечен как фрагмент,
а не полная ревизия. Остальные тесты синтетические и не требуют сети.
Подробности: [B-04.4-report.md](../../../../B-04.4-report.md).


## Единый адаптер для backend B-04.5

`OpenListBackendAdapter` из `genealogy_openlist.adapter` объединяет HTTP-клиент,
поиск B-04.3, извлечение B-04.4 и уточнение по структурированным полям.
Контракт `BackendOpenListAdapter` и DTO находятся в `backend_models.py`.
Установите существующие optional extras `mediawiki,parsing`.
Новых библиотек на этом этапе нет.

```python
from genealogy_matching.models import HistoricalDate
from genealogy_openlist.adapter import OpenListBackendAdapter
from genealogy_openlist.backend_models import BackendAdapterConfig
from genealogy_openlist.client import MediaWikiClient
from genealogy_openlist.config import OpenListClientConfig
from genealogy_openlist.person_models import PersonPlaceCriterion, PersonSearchRequest
from genealogy_search.models import DateFilter, SearchQuery

# Выполняется явно в async-коде backend; config поступает из конфигурации приложения.
config = OpenListClientConfig(user_agent="Istoki/0.1 (mailto:team@example.org)")
request = PersonSearchRequest(
    criteria=SearchQuery(
        surname="Иванов",
        given_name="Иван",
        limit=10,
        dates=(
            DateFilter(
                semantic="birth", date=HistoricalDate(value="1900", precision="approximate")
            ),
        ),
    ),
    places=(PersonPlaceCriterion(semantic="birth", value="Казань"),),
)
async with MediaWikiClient(config) as client:
    adapter = OpenListBackendAdapter(
        client,
        config=BackendAdapterConfig(max_record_calls=10),
    )
    result = await adapter.search(request)
    payload = result.model_dump(mode="json")  # весь envelope, включая partial/errors
```

Полный пример функции: [examples/backend_usage.py](examples/backend_usage.py).
Импорт примера не выполняет запросы. В сервере один client/adapter следует
держать в application lifespan; закрывает HTTP-клиент его владелец.
Discovery, частота, тайм-ауты отдельных операций и ограниченные HTTP retries
переиспользуются из B-04.2; дополнительных HTTP-повторов фасад не добавляет.

Методы:

- `search(PersonSearchRequest) -> BackendSearchResult`: поиск уникальных страниц,
  последовательное чтение ограниченного пула, разбор и ранжирование.
- `get_record(OpenListRecordRequest) -> OpenListExtraction`: получение и разбор
  одной страницы по ID/названию, при необходимости конкретной ревизии.
  Для одной записи ошибки передаются как существующий OpenListAdapterError.

Результат `schema_version=b-04.5` содержит:

- `items`: `kind=external_record`, `identity_status=unassessed`,
  `review_required=true`, extraction с точной ревизией/источником, relevance
  и retrieved_by. Локальный person_id не создаётся.
- `relevance`: score 0–100, собственная версия b-04.6-1 и fingerprint,
  positives/negatives/missing/uncertain на основе общего RelevanceFactor.
  Доступны запрошенные значения, IDs утверждений и исходные значения.
- `pending`: найденные страницы, которые не удалось получить/обработать.
  Это ссылки на retrieval-кандидатов с content_check=pending, без выдуманных фактов.
- `excluded`: not_person/unsupported/ambiguous/malformed с источником и issues.
- `errors`: этап retrieval/content/extraction/refinement, прежний OpenListError
  и источник, если он известен. Retry-After сохраняется.
- `status`: complete для завершённого ограниченного плана; partial при
  ограничении/ошибке с сохранёнными данными; failed при ошибке без результатов,
  pending-ссылок и классифицированных страниц.
- `truncated`, limitations, search_calls и record_calls. Search-call может
  включать discovery, info, retries; это не счётчик HTTP-запросов.

Пустая успешная выдача отличается от отказа сервиса. Невалидный/неподдержанный
запрос отклоняется до I/O. Отмена вызывающей задачи не подавляется.
При частичной ошибке retrieval сохраняются уже найденные pending-ссылки,
чтение содержимого не начинается. При rate_limited, maxlag, forbidden,
unavailable или timeout во время чтения остальные страницы не запрашиваются.
Локальная ошибка отдельной карточки сохраняется, остальные страницы могут
быть обработаны. Самостоятельно повторять весь поиск по errors нельзя без
учёта retry_after_seconds и действующих ограничений сервиса.

Ранжирование использует нормализатор и сравнение имён C-01, date_interval,
place_match, verified_matches, группы весов/штрафов C-03.5.
Полный локальный combined_search не вызывается: его обработка страницы
допускает поиск ФИО в свободном тексте; здесь нужны явные поля субъекта карточки.
Поэтому версия алгоритма адаптера отличается от c-03.5-1.
Результаты отсортированы по score по убыванию, затем стабильному source_id.
Упорядочивание относится к прочитанной части пула, не ко всему внешнему корпусу.
Даже совпадение всех известных признаков не подтверждает идентичность.

Несовместимые значения сохраняются и влияют на порядок, но не удаляют
карточку автоматически. Неизвестное не считается противоречием.
Приблизительные даты и диапазоны сравниваются с approximate_years B-04.3.
Неуказанный календарь даёт только предварительную совместимость; разные
явные календари не пересчитываются. География сравнивается буквально после
нормализации; несовпадение строк не доказывает различие исторических мест.
Роль origin/event/document, не извлечённая из карточки, остаётся missing.
Родство не выводится из ФИО и биографии; этот критерий возвращается uncertain.
Контекстные характеристики проверяются в полях субъекта, без приписывания
ему сведений о других людях из свободной биографии.

Фасад по умолчанию ограничен 10 вызовами get_record и общим дедлайном 120 секунд;
BackendAdapterConfig задаёт эти параметры. PersonSearchConfig сохраняет лимиты
запросов/кандидатов/вариантов и допуск approximate_years.
Все чтения последовательны. Агрегированный cursor для ранжированного пула
не вводится: неполнота явно указана в ответе.

Существующий `BackendOpenListProvider` и name-only endpoint A сохранены.
Они возвращают только ссылки и не умеют передавать этот богатый ответ.
Подключение нового DTO/ошибок к маршрутам требует отдельной работы backend;
автоматической регистрации или преобразования partial в успешный пустой список нет.
Извлечённый результат уже преобразуется через to_matching_dataset /
to_shared_components B-04.4, без записи в БД.

Тесты используют HTTPX MockTransport и запрет сетевых соединений. Отдельный
сценарий проверяет неизменность файлов локальных карточек, SQLite-хранилища
персон/источников/связей и входного запроса, запрещая адаптеру открывать БД.
Этот sentinel не заменяет тесты схемы и транзакций backend.
Подробности: [B-04.5-report.md](../../../../B-04.5-report.md).
