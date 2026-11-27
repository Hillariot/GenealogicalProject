# OpenList — контракты и клиент B-04.1–B-04.2

Владелец B. Пакет `genealogy-openlist`, Python 3.12+, src-layout.
Сетевой клиент B-04.2 описан ниже. Парсера анкетных полей и алгоритмов сопоставления пока нет.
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

Структурированные даты, география, родственники, ФИО по отдельным полям и
exact/fuzzy на данном этапе явно отклоняются: полноценная стратегия поиска
относится к следующим задачам B-04. Свободная строка может содержать эти сведения,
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
