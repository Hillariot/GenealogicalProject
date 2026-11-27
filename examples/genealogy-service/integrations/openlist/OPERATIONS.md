# Адаптер «Открытого списка»: настройка и интеграция

Актуальная инструкция B-04.6, 27.11.2026.
Пакет `genealogy-openlist`, Python 3.12+, src-layout.
Сведения возвращаются как внешние неподтверждённые записи.
Подтверждение, импорт и UI выполняются последующими компонентами проекта.

## Назначение и архитектура

`OpenListBackendAdapter.search` принимает PersonSearchRequest B-04.3:
поиск уникальных страниц → чтение точной ревизии → разбор Формуляра →
сопоставление структурированных полей → объяснимый порядок результатов.

```text
backend -> OpenListBackendAdapter
             -> OpenListPersonSearch -> MediaWikiClient -> GET api.php
             -> OpenListRecordExtractor
             -> refine -> BackendSearchResult
```

Низкоуровневый Protocol OpenListAdapter и прежний BackendOpenListProvider
сохранены. Общие модели C-01/C-03 и JSON-схемы Source/PersonMention/FactAssertion
переиспользованы; собственные DTO ограничены внешним источником и его ошибками.
Методы адаптера не получают соединение БД или writer. Данные живут в памяти.
Полная разметка, исходные формулировки, SHA-256, page_id/revision_id и URL
передаются для последующей проверки исследователем.

## Установка и проверки

Из корня репозитория, в Python-окружении проекта:

```powershell
python -m pip install -e ./examples/genealogy-service/services/genealogy -e ./examples/genealogy-service/services/search -e "./examples/genealogy-service/integrations/openlist[mediawiki,parsing,test]"
Set-Location ./examples/genealogy-service/integrations/openlist
python -m pytest -q
```

Установка может обращаться к индексу пакетов; автоматические тесты адаптера
сеть не используют. Extras mediawiki/parsing включают уже выбранные HTTPX
и библиотеки разбора; test добавляет pytest/jsonschema. Backend/FastAPI
не требуется для самого адаптера; тесты старой backend-проекции используют
DTO из apps/api/src через существующий pytest pythonpath.
Новая инфраструктура тестирования/CI не вводится.

Проверки всего репозитория из корня:
`python -m pytest`, `python -m ruff check .`,
`python -m ruff format --check .`.
Полные root/search/genealogy suites требуют прежних OCR/extraction-зависимостей,
включая Natasha. Их отсутствие не обходится заглушкой успешного теста.
Доверенная проектная проверка: `devbridge --project examples/genealogy-service test`.

## Зависимости и лицензии

Версии фактически проверенного окружения; допустимые диапазоны — в pyproject.toml.

| Компонент | Версия | Лицензия метаданных |
|---|---|---|
| HTTPX | 0.28.1 | BSD-3-Clause |
| mwparserfromhell | 0.7.2 | MIT |
| dateparser | 1.5.1 | BSD-3-Clause |
| Pydantic | 2.14.2 | MIT |
| RapidFuzz, через genealogy-matching | 3.14.6 | MIT |
| pymorphy3, через genealogy-matching | 2.0.6 | MIT |
| pymorphy3-dicts-ru, через pymorphy3 | 2.4.417150.4580142 | MIT |
| pytest, тесты | 9.2.0 | MIT |
| jsonschema, тесты | 4.26.0 | MIT |

Лицензии проверены через importlib.metadata установленных пакетов.
Готовый код не копируется в модуль; используются публичные API библиотек.
genealogy-search/genealogy-matching — существующие локальные пакеты проекта.
В B-04.6 новых зависимостей не добавлено.
Лицензии библиотек не определяют права на историческое содержимое OpenList.
Источник/URL/исходный текст сохраняются, недоступная attribution остаётся null.

## Конфигурация

Объекты конфигурации явные, проходят Pydantic-валидацию; модуль сам не читает
environment или секретные файлы. Значения передаёт конфигурация backend.

OpenListClientConfig:

| Параметр | По умолчанию | Назначение |
|---|---|---|
| api_url | https://ru.openlist.wiki/api.php | HTTPS endpoint без credentials/query/fragment |
| user_agent | обязательный | ASCII product/version; укажите действующий контакт команды |
| request_timeout_seconds | 10 | Тайм-аут HTTPX |
| operation_timeout_seconds | 45 | Полная операция клиента, включая ожидание lock/retries |
| max_results | 50 | Общий предел одной цепочки cursor, 1–1000 |
| requests_per_second | 1 | Локальная частота последовательных запросов, >0 и ≤10 |
| max_retries | 2 | Дополнительные попытки временных ошибок, 0–5 |
| retry_base_seconds | 1 | Начальная задержка повторов |
| max_retry_delay_seconds | 30 | Более долгую серверную задержку клиент не обходит |
| max_response_bytes | 4 000 000 | Предел распакованного JSON-ответа |
| maxlag | 5 | Посылается после проверки наличия параметра; можно задать null |

Это пределы клиента, не обещание квоты внешнего сервиса.
Retry-After может отложить следующую операцию даже после исчерпания retries.
HTTP-клиент не следует redirects, не использует environment proxy/auth
(trust_env=False), не выполняет запись, login, cookies для обхода или CAPTCHA.

PersonSearchConfig:

| Параметр | По умолчанию |
|---|---:|
| max_queries | 4 |
| max_page_calls | 6 |
| page_size | 10 |
| max_candidates | 20 |
| max_inspected_hits | 100 |
| approximate_years | 3 |
| operation_timeout_seconds | 60 |

Варианты имён не образуют декартово произведение, периоды не раскрываются
в запрос на каждый год. При нехватке бюджета возвращается truncated.
Один search-call может включать несколько HTTP-запросов discovery/info/retries.
Частота/cooldown действуют в рамках клиента; общую нагрузку нескольких
процессов согласует backend при подключении.

BackendAdapterConfig: max_record_calls=10 (1–50),
operation_timeout_seconds=120 (до 300 секунд). Чтение страниц последовательное.
Клиент/адаптер принадлежат одному async lifecycle; клиент закрывает его владелец.

ExtractionLimits: max_input_characters=200000, max_nodes=10000,
max_parameters=256, max_sections=128, quote_characters=10000.
Слишком длинная цитата не обрезается в утверждение: raw сохраняется с issue.
ExtractionProfile разрешает Формуляр и явные алиасы полей; новые шаблоны
подключаются после изучения, без автоматического исполнения разметки/Lua.

## Запрос и результат

```python
from genealogy_matching.models import HistoricalDate
from genealogy_openlist.adapter import OpenListBackendAdapter
from genealogy_openlist.config import OpenListClientConfig
from genealogy_openlist.client import MediaWikiClient
from genealogy_openlist.person_models import PersonPlaceCriterion, PersonSearchRequest
from genealogy_search.models import DateFilter, SearchQuery

request = PersonSearchRequest(
    criteria=SearchQuery(
        surname="Иванов",
        given_name="Иван",
        limit=10,
        dates=(
            DateFilter(
                semantic="birth",
                date=HistoricalDate(value="1900", precision="approximate"),
            ),
        ),
    ),
    places=(PersonPlaceCriterion(semantic="birth", value="Казань"),),
)
client_config = OpenListClientConfig(
    user_agent="Istoki/0.1 (mailto:team@example.org)",
    requests_per_second=0.5,
)
async with MediaWikiClient(client_config) as client:
    adapter = OpenListBackendAdapter(client)
    result = await adapter.search(request)
    payload = result.model_dump(mode="json")
```

Замените контакт примера действующим адресом команды. Этот вызов выполняется
явно внутри async backend, после авторизации и проверки входных данных.
Готовая функция — [backend_usage.py](examples/backend_usage.py).

Полный валидируемый пример ответа, полученный с MockTransport:
[search-result.synthetic.json](examples/search-result.synthetic.json).
Это **синтетический** результат запроса surname=Иванов, limit=1,
а не снимок живой базы. В нём status=complete, score=40, kind=external_record,
identity_status=unassessed, review_required=true. Источник расположен в
items[0].extraction.record.source; у него page_id/title/url.
Полный пример сохраняет plan, точную разметку/ревизию, assertions, цитаты,
relevance и счётчики. Он проверяется новым тестом документации.

BackendSearchResult имеет schema_version=b-04.5; версия ранжирования после
исправления двойного начисления веса — b-04.6-1.
Score — порядок совместимости признаков в прочитанном пуле, не вероятность
тождества. Положительное и косвенное свидетельство одного признака разделяют
один вес. Missing не равно противоречию; альтернативы остаются в evidence.

Передавайте весь ответ: items, errors, pending, excluded, status,
truncated и limitations. Complete относится к ограниченному плану, а не
ко всему корпусу. Failed отличается от успешного пустого списка.
Partial может содержать готовые карточки и ссылки на непрочитанные страницы.
Агрегированный cursor ранжированного пула не предоставляется.
get_record(OpenListRecordRequest) возвращает OpenListExtraction либо
OpenListAdapterError; доступны ID/название и конкретная ревизия.

## Подключение к backend

1. Установить локальные пакеты/выбранные extras в окружение backend.
2. Создать один MediaWikiClient и OpenListBackendAdapter в lifespan приложения.
   Закрыть клиент при shutdown, сохранив внешнюю отмену asyncio.
3. Авторизовать исследователя и преобразовать backend-запрос в PersonSearchRequest.
4. Для rich API согласовать маршрут/DTO и передавать полный envelope b-04.5.
   ValidationError/unsupported_query означают неподдержанный запрос;
   errors/partial/pending сохраняются в ответе. Retry-After не теряется.
5. Показывать исходную ссылку, формулировки, missing/contradictions и явную
   необходимость подтверждения; подтверждение/UI реализуются отдельно.
6. Хранить результаты как предложения. Запись в локальную базу допустима
   только будущему процессу подтверждения/импорта.
7. Перед ручным merge прогнать общие проверки в полном окружении,
   затем выполнить оставшуюся ограниченную проверку живого search/cursor.

Существующий name-only endpoint A уже принимает OpenListProvider со ссылками.
Для него можно отдельно внедрить прежний BackendOpenListProvider(client)
после `await client.inspect_api()`. Он не переносит новый rich-ответ.
Маршруты/схемы/авторизация backend и app.state автоматически не менялись.
Сырые wiki-текст/сниппеты передаются как данные; HTML-выполнение им не придаётся.

## Внешний API и известные ограничения

27.11.2026 после исправления discovery фактически получены HTTP 200 для
paraminfo, siteinfo и двух info|revisions запросов.
Подтверждены endpoint api.php, MediaWiki 1.30.0, legacy revisions[*],
тип namespace в paraminfo, стандартные модули query/search/info/revisions/siteinfo.
Объявленный анонимный max поиска — 500, но адаптер выдаёт до 50 на страницу.
Это не предел запросов/секунду. Точная квота сервиса не установлена.
Пользовательские OlSearchApi/OlFormular замечены в метаданных, но не используются.

Функциональный поиск и cursor на живом API в B-04.6 не запускались:
внешняя проверка ограничена discovery и двумя заранее выбранными страницами.
Все поисковые/error/retry сценарии автоматических тестов используют имитацию.
В B-04.4 сервис отвечал 429; повторов/обхода тогда не было.
В B-04.6 max_retries=0, 0.5 запроса/с, всего 6 GET с учётом диагностики.
При текущем 429/403/redirect/maxlag/outage чтение прекращается.

Источники правил: [MediaWiki Etiquette](https://www.mediawiki.org/wiki/API:Etiquette),
[Maxlag](https://www.mediawiki.org/wiki/Manual:Maxlag_parameter),
[Search](https://www.mediawiki.org/wiki/API:Search).
Современная документация не объявляется набором возможностей сервиса 1.30.

ФИО по ролям извлекается только из явных параметров, порядок заголовка
не угадывается. В двух проверенных карточках ФИО было в заголовке,
а не в отдельных параметрах: name-проверка таких карточек остаётся missing.
Биография/неизвестные поля сохраняются без приписывания субъекту фактов
о родственниках. Фотографии и ссылки не скачиваются. Нет OCR/NER/нейросетей.
Нет геокодинга, календарного пересчёта, раскрытия всех шаблонов или
автоматической проверки родства. Часть характеристик остаётся unknown/uncertain.
Полноценное подтверждение/импорт/UI и глобальная полнота поиска не заявляются.
