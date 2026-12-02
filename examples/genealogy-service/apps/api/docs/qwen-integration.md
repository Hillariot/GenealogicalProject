# Qwen3-8B: Backend и внешний llama.cpp (A-05.3)

Используются существующие клиент `genealogy_extraction.qwen.QwenClient`, извлечение
`QwenExtractor` (EXT-09/EXT-10), сопоставление `assess_pair`, очередь и хранилище
неизменяемых результатов. Новый HTTP-клиент, сервер модели и алгоритмы не добавлены.
Реальное подключение GPU и включение NLP в production выполняет оператор отдельно.

## Подключение

В корневом Compose и `infra/compose.yaml` API, worker и dispatcher получают одинаковые
настройки `QWEN__*` через Pydantic `Settings` с `env_nested_delimiter="__"`.
По умолчанию URL пуст, `NLP_EXTRACTION_ENABLED=false`, `NLP_MATCHING_ENABLED=false`,
`PROCESSING_ENABLED=false`: локальный запуск не требует GPU, внешних API или секретов.

Оператор задаёт адрес, доступный **из контейнеров**, в игнорируемом `.env`:

```dotenv
QWEN__URL=http://nlp.internal:8080
QWEN__MODEL=qwen3-8b
QWEN__CONTEXT_TOKENS=4096
QWEN__MAX_TOKENS=1536
QWEN__TEMPERATURE=0
QWEN__TIMEOUT_SECONDS=60
QWEN__CONNECT_TIMEOUT_SECONDS=3
QWEN__RETRIES=1
QWEN__PARALLEL_REQUESTS=1
QWEN__JSON_MODE=schema
```

`nlp.internal` — пример внутреннего DNS-имени; замените его своим адресом.
`localhost` внутри контейнера означает сам контейнер. Веса и llama.cpp в Compose
не запускаются. URL допускает HTTP/HTTPS и суффикс `/v1`, который нормализуется;
credentials, query, fragment и посторонние пути отклоняются. Секреты в URL не передаются.
Текущий клиент рассчитан на доверенный внутренний endpoint без Bearer-аутентификации.

Сервер должен поддерживать `/apply-template`, `/tokenize` и `/v1/chat/completions`.
OpenAI-совместимого chat endpoint без токенизации недостаточно. `MODEL` должен совпадать
с alias загруженной модели llama.cpp. JSON schema используется по умолчанию;
`object` и `off` меняют режим запроса, строгая проверка ответа остаётся включённой.

| Параметр | Допустимые значения и назначение |
|---|---|
| `CONTEXT_TOKENS` | 512–32768; бюджет prompt + ответа, согласовать с контекстом на один слот сервера |
| `MAX_TOKENS` | От 64, строго меньше контекста; резерв ответа, учитывается при предварительной токенизации |
| `TEMPERATURE` | 0–2; по умолчанию 0 |
| `TIMEOUT_SECONDS` | >0 и <=300; HTTP read/write/pool timeout, по умолчанию 60 |
| `CONNECT_TIMEOUT_SECONDS` | >0 и <=30; соединение, по умолчанию 3 |
| `RETRIES` | 0–3 дополнительных HTTP-повтора после временной ошибки, по умолчанию 1 |
| `PARALLEL_REQUESTS` | 1–8 запросов на экземпляр общего клиента в одном Python-процессе; по умолчанию 1 |
| `JSON_MODE` | `schema`, `object`, `off` |

Лимит параллельности не глобальный: API-процессы и RQ worker-процессы имеют собственные
клиенты. Число процессов и slots llama.cpp согласуйте отдельно. HTTP timeout не является
общим дедлайном всего документа: токенизация, записи, repair и повторы требуют времени.
Общий дедлайн worker задаёт `PROCESSING_TIMEOUT_SECONDS` (240 по умолчанию),
RQ — `WORKER_JOB_TIMEOUT_SECONDS` (300, должен быть больше первого).
В `infra/compose.yaml` они настраиваются через окружение; корневой Compose использует
значения Settings. Прокси также должен допускать длительность синхронного assessment
(`NGINX_PROXY_TIMEOUT`, 90s в корневой локальной конфигурации).

После изменения `.env` пересоздайте процессы: `docker compose up -d api worker dispatcher`.
Не включайте флаги до проверки доступности сервера и его совместимости оператором.

## Независимые этапы

`NLP_EXTRACTION_ENABLED` управляет извлечением после OCR, а `NLP_MATCHING_ENABLED` —
только оценкой существующих кандидатов через `/matches/assessment`. Один флаг не
включает другой. NLP возвращает предложения `proposed`; подтверждение, объединение
персон и построение связей не выполняются автоматически. Существующие роли,
аутентификация, CSRF и ограничения приватных документов сохраняются.

Для OCR → Qwen используется существующий полный обработчик:

```dotenv
PROCESSING_ENABLED=true
PROCESSING_HANDLER=genealogy_api.pipeline:process
NLP_EXTRACTION_ENABLED=true
NLP_MATCHING_ENABLED=false
AUTO_PROCESS_UPLOADS=false
```

Он требует отдельно настроенного OCR: в корневом Compose доступны `OCR_NODE_URL`,
`OCR_NODE_ENGINE`, а `OCR_NODE_TOKEN` получает только worker. Настройка OCR описана
в [руководстве GPU](../../../infra/gpu-ocr.md). Локальные веса и catalog подключаются
через существующую opt-in конфигурацию `infra`, не через корневой профиль без моделей.
Явно отправьте `kind=integration`: `kind=recognition` выполняет только OCR.

Для документов с уже сохранённым OCR/исходным текстом доступен тонкий вход в тот же pipeline:

```dotenv
PROCESSING_ENABLED=true
PROCESSING_HANDLER=genealogy_api.pipeline:process_extraction
NLP_EXTRACTION_ENABLED=true
```

Этот вариант не требует OCR gateway, token или весов. Он принимает только задания
`kind=extraction`; другие обычные виды заданий завершаются `HANDLER_PERMANENT`.
Автоматическую обработку загрузок оставьте выключенной. Если выбранные страницы ещё
не имеют сохранённого текста, запрос extraction отклоняется существующей валидацией.

## REST и сохранение

После входа исследователем используйте существующие маршруты (Bearer или cookie+CSRF):

```http
POST /api/v1/documents/{document_id}/process
Content-Type: application/json

{"kind":"integration"}
```

Для повторного извлечения без OCR тело — `{"kind":"extraction"}`. Ответ 202 содержит
`id` задания. Проверяйте `GET /api/v1/jobs/{id}`: состояние, попытки и безопасный
`failure_code`. Результаты доступны через:

- `GET /api/v1/documents/{id}/ocr` — сохранённый OCR;
- `GET /api/v1/documents/{id}/results` — неизменяемые версии с происхождением;
- `GET /api/v1/documents/{id}/structured` — факты и упоминания для проверки;
- `POST /api/v1/mentions/{mention_id}/matches/assessment?limit=1` — независимая NLP-оценка кандидатов.

Параметры и схемы всех запросов формируются существующим OpenAPI/Swagger UI.
Оценка сопоставления не записывает решения исследователя.

## Ошибки и повторы

OCR сохраняется до вызова NLP. Ошибка модели не удаляет OCR, исправления, успешные
страницы и ранее опубликованные версии. Для соединения, HTTP 408/429/5xx и
исчерпанного тайм-аута применяется существующий ограниченный HTTP retry.
После него worker получает `QWEN_UNAVAILABLE` и использует штатный retry очереди.
Контекст проверяется до chat; превышение бюджета даёт `QWEN_CONTEXT_EXCEEDED`.
Для газет при достижении лимита генерации Qwen повторяет извлечение из меньших
пакетов целых записей. Успешные фрагменты публикуются с проверенными цитатами,
а сведения об ошибках остальных фрагментов сохраняются в результате извлечения.
Если лимит исчерпан и результатов для публикации нет, задание возвращает
`QWEN_GENERATION_LIMIT`.
Невалидный JSON/схема/недоказуемые сведения проходят существующее локальное уточнение
записи (одна repair-попытка); непригодный результат даёт `QWEN_INVALID_OUTPUT`.
Допустимые части ответа проходят проверку по цитатам и могут сохраняться для review.
Ошибки upstream и тела ответов не выдаются клиенту.

Assessment возвращает 503 при отключении/недоступности, 422 при превышении контекста,
502 при некорректных сведениях модели; при изменившихся входах — 409 с явным повтором.

Повтор доставки завершённого задания не запускает модель повторно. Retry незавершённого
задания использует уже успешные OCR и извлечения того же job. Новый frozen-text extraction
может вызвать модель повторно, но идентичный проверенный результат с тем же входом и
метаданными переиспользует существующую версию, включая продолжения записей между
страницами. Изменённый текст/результат/метаданные создают новую версию. Новое OCR-задание
сохраняет историю нового запуска; его execution identity не объединяется с прежним.
Подтверждённые решения исследователя не переписываются результатами модели.

## Автоматическая проверка без модели

Из корня, после установки зависимостей API:

```sh
python -m pytest examples/genealogy-service/apps/api/tests/test_qwen_backend.py examples/genealogy-service/apps/api/tests/test_qwen_pipeline.py examples/genealogy-service/apps/api/tests/test_local_development.py
python -m pytest examples/genealogy-service/services/extraction/tests/test_qwen.py examples/genealogy-service/services/extraction/tests/test_qwen_identity.py examples/genealogy-service/services/extraction/tests/test_qwen_quality.py
```

`httpx.MockTransport` имитирует llama.cpp и OCR; используются реальный клиент, worker,
транзакции, файлы результатов и авторизованный ASGI API. Проверяются успех, HTTP retry,
недоступность, тайм-аут, контекст, JSON, все комбинации флагов, частичный retry,
повторы, исправления текста, продолжения страниц и сохранение подтверждённых решений.
Реальные GPU, сеть и production не используются. Эти тесты не подтверждают работу
реального сервера или сборку Docker-образов; Docker CLI проверяется отдельно при наличии.
