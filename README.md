# Истоки — генеалогический сервис

«Истоки» помогает исследовать исторические документы: сохранять оригиналы и архивные
реквизиты, импортировать сведения, искать упоминания людей, вести каталог персон и
проверять предполагаемые связи с указанием первоисточников. Решения об объединении
персон и подтверждении связей принимает исследователь. Неизвестные, приблизительные
и противоречивые сведения сохраняются.

Приложение находится в `examples/genealogy-service`. В этом же репозитории сохранён
DevBridge — отдельный инструмент локальной координации разработки; его руководство
приведено ниже. Вложенная архивная копия `GenealogicalProject/` не используется для запуска.

## Архитектура приложения

| Компонент | Реализация и назначение |
|---|---|
| Frontend | `apps/web`: React, TypeScript, Vite; Dockerfile собирает статические файлы, существующий Nginx отдаёт SPA и проксирует `/api/` в API |
| Backend | `apps/api`: единственное приложение FastAPI, маршруты `/api/v1`, Pydantic-схемы, SQLAlchemy, Alembic, аутентификация |
| PostgreSQL | Документы, страницы, пользователи, сессии, версии результатов, задания и outbox; источник состояния приложения |
| Redis / RQ | Очередь доставки фоновых заданий |
| Worker | Существующий `genealogy_api.worker`, выполняет задания при подключённом обработчике |
| Dispatcher | Существующий `genealogy_api.dispatcher`, доставляет outbox, восстанавливает задания, выполняет очистку |
| Библиотеки | `services/recognition`, `extraction`, `genealogy`, `search` и `integrations/openlist` подключаются к существующему backend |

Исходные файлы находятся в отдельном томе `/data/files`, результаты — в `/data/results`.
Между браузером и API при работе через frontend используется один origin и cookie-сессия
с CSRF-защитой. Для REST-клиентов доступен Bearer-токен.

## Локальный запуск одной командой

Нужны Docker Engine либо Docker Desktop с Linux-контейнерами и Docker Compose v2.
Из корня репозитория:

```sh
docker compose up --build
```

Копировать `.env` и придумывать production-секреты для первого запуска не требуется.
Первичная сборка загружает образы и зависимости из реестров; GPU, веса моделей и внешние
API не нужны. Чтобы освободить терминал, можно добавить `-d`.

| Адрес | Назначение |
|---|---|
| [http://localhost:3000](http://localhost:3000) | Интерфейс «Истоков» |
| [http://localhost:8000/docs](http://localhost:8000/docs) | Интерактивный Swagger UI |
| [http://localhost:8000/openapi.json](http://localhost:8000/openapi.json) | Автоматически сформированная схема OpenAPI |
| [http://localhost:8000/health/live](http://localhost:8000/health/live) | Состояние процесса API |
| [http://localhost:8000/health/ready](http://localhost:8000/health/ready) | Доступность PostgreSQL и Redis, актуальность ревизии Alembic. При неготовности API возвращает 503 |

Compose запускает PostgreSQL и Redis, ждёт их healthcheck и выполняет разовую задачу
`migrate` с `alembic upgrade head`. После успешных миграций запускаются API, worker и
dispatcher; frontend ждёт готовности API. Если миграции завершились с ошибкой,
посмотрите `docker compose logs migrate` и устраните причину перед повторным запуском.

Alembic применяет только недостающие миграции. Повторный `up` и пересборка используют
существующие данные. Тома `postgres_data`, `redis_data`, `files_data`, `results_data`
сохраняются при `docker compose down`. Команда `docker compose down --volumes`
удаляет данные и нужна только для намеренного полного сброса.

```sh
docker compose ps -a
docker compose logs -f api worker dispatcher
docker compose down
```

Необязательные настройки: скопируйте корневой `.env.example` в `.env` и задайте
`WEB_PORT`, `API_PORT`, `POSTGRES_PASSWORD` или `DOCS_ENABLED`. После изменения портов
используйте новые адреса. Смена `POSTGRES_PASSWORD` не меняет пароль в уже созданном
томе PostgreSQL: верните прежнее значение либо отдельно измените пароль в БД.
Локальный пароль по умолчанию `istoki-local-only` предназначен только для этой среды.
PostgreSQL и Redis не публикуют порты, frontend и API привязаны к `127.0.0.1`.

### Возможности без моделей

Корневой Compose по умолчанию отключает OCR/NLP-обработку, автоматическую обработку загрузок,
автоматическое построение связей и OpenList. Документы, пользователи, оригиналы,
импорт поддерживаемых форматов и просмотр уже сохранённых данных остаются доступны.
Поиск и результаты зависят от наличия импортированных или ранее обработанных сведений.

Явный запрос распознавания создаёт задание с `processing_enabled=false` и
`stage=awaiting_handler`; интерфейс сообщает «Обработчик выключен на сервере».
Задание не выдаётся за успешно распознанный документ. Worker и dispatcher работают,
но отключённая обработка не запускает модели. Для настоящего OCR используйте
существующие opt-in конфигурации в `examples/genealogy-service/infra` и
[руководство обработки](examples/genealogy-service/apps/api/docs/processing.md).

### Qwen3-8B на внешнем GPU-сервере

Существующий клиент llama.cpp подключается через `QWEN__URL` и остальные `QWEN__*`
из корневого `.env.example`. Извлечение и сопоставление независимо включаются флагами
`NLP_EXTRACTION_ENABLED` и `NLP_MATCHING_ENABLED`; по умолчанию оба выключены.
Для обработки сохранённого текста без OCR есть обработчик
`genealogy_api.pipeline:process_extraction`. Полная настройка, ограничения модели,
REST-запросы, безопасные ошибки и повторная обработка описаны в
[руководстве Qwen](examples/genealogy-service/apps/api/docs/qwen-integration.md).
Реальное подключение GPU и включение NLP в production выполняются отдельно.

### Роли и тестовые учётные записи

Публичной регистрации и автоматически созданных пользователей нет. После готовности API
создайте обе тестовые записи существующей операторской CLI:

```sh
docker compose exec api python -m genealogy_api.users create --login viewer-test --role viewer
docker compose exec api python -m genealogy_api.users create --login researcher-test --role researcher
```

CLI дважды запросит пароль (12–1024 символа), не выводя его на экран. Задайте собственные
локальные пароли, затем войдите в браузере. Повторное создание существующего логина
возвращает ошибку; для смены пароля используйте действие `set-password --login ИМЯ`.

| Роль | Права |
|---|---|
| `viewer` | Чтение общего каталога, оригиналов, результатов, персон и связей; поисковые POST-запросы `/matches/search` и `/archive-search` также доступны |
| `researcher` | Всё доступное viewer, загрузка и удаление документов, импорт, запуск обработки, исправления и подтверждение решений |

Общий каталог доступен авторизованным пользователям. При загрузке можно выбрать
приватный документ: его страницы, результаты и связанные сведения видны только
владельцу. Изменения по-прежнему требуют роли researcher. Старые документы остаются
общими. Недоступный документ возвращает 404; запрос без сессии — 401; запрещённое
изменение или ошибка CSRF — 403. Подробнее: [доступ к документам](examples/genealogy-service/apps/api/docs/document-access.md).

### Swagger UI, OpenAPI и production

Схема формируется FastAPI из текущих маршрутов, параметров и Pydantic-моделей;
вручную поддерживаемая копия не используется для HTTP-документации. В Swagger UI
видны методы, параметры, схемы запросов и ответов, включая multipart-загрузку.
Выполните `/api/v1/auth/login`, скопируйте `access_token` и вставьте его в **Authorize**.
Для Swagger UI браузеру нужен доступ к стандартному CDN ресурсов Swagger.

В `Settings` публичная документация по умолчанию отключена. Локальный Compose явно
включает её: `DOCS_ENABLED=true`. Задайте в корневом `.env` `DOCS_ENABLED=false`
и пересоздайте API (`docker compose up -d api`), чтобы `/docs` и `/openapi.json`
возвращали 404. В production оставляйте `DOCS_ENABLED=false`; HTTPS-конфигурация
и существующие процедуры развёртывания описаны в
[infra](examples/genealogy-service/infra/README.md).
Корневой Compose использует HTTP и `AUTH_COOKIE_SECURE=false` для разработки;
production должен использовать HTTPS и `AUTH_COOKIE_SECURE=true`.

### Примеры REST-запросов (PowerShell)

Вход и чтение каталога; пароль вводится через стандартный диалог учётных данных:

```powershell
$api = 'http://localhost:8000'
Invoke-RestMethod "$api/health/ready"
$credential = Get-Credential -UserName researcher-test
$login = @{
    login = $credential.UserName
    password = $credential.GetNetworkCredential().Password
} | ConvertTo-Json
$session = Invoke-RestMethod "$api/api/v1/auth/login" -Method Post -ContentType 'application/json' -Body $login
$headers = @{ Authorization = "Bearer $($session.access_token)" }
Invoke-RestMethod "$api/api/v1/auth/me" -Headers $headers
Invoke-RestMethod "$api/api/v1/documents?limit=20&offset=0" -Headers $headers
```

Загрузка существующего скана, чтение документа и постановка задания:

```powershell
$document = curl.exe --fail-with-body -sS "$api/api/v1/documents" -H "Authorization: Bearer $($session.access_token)" -F 'file=@scan.png' -F 'kind=metric_book' -F 'title=Test source' | ConvertFrom-Json
$documentId = $document.id
Invoke-RestMethod "$api/api/v1/documents/$documentId" -Headers $headers
$job = Invoke-RestMethod "$api/api/v1/documents/$documentId/process" -Method Post -Headers $headers -ContentType 'application/json' -Body (@{ kind = 'recognition' } | ConvertTo-Json)
Invoke-RestMethod "$api/api/v1/jobs/$($job.id)" -Headers $headers
Invoke-RestMethod "$api/api/v1/auth/logout" -Method Post -Headers $headers
```

Замените `scan.png` путём к своему PNG/JPEG/TIFF. В локальном режиме задание останется
в ожидании обработчика. Остальные маршруты и схемы доступны в Swagger UI.

## Автоматические проверки

После установки DevBridge и зависимостей backend по инструкции
[API](examples/genealogy-service/apps/api/README.md):

```sh
python -m pytest
python -m pytest examples/genealogy-service/apps/api/tests
python -m ruff check .
python -m ruff format --check .
docker compose config --quiet
```

Тесты проверяют включение и отключение HTTP-документации, схему OpenAPI, параметры,
аутентификацию и локальный Compose. Актуальность схемы Frontend отдельно проверяет
команда `python examples/genealogy-service/apps/web/scripts/export_openapi.py --check`.
После изменения API запустите экспорт без `--check`, затем `npm run api:types`
в каталоге `apps/web`.

Для интеграционных тестов задайте `GENEALOGY_TEST_POSTGRES_URL` с адресом loopback и
именем отдельной тестовой базы, оканчивающимся на `_test`. Тесты создают и удаляют
в ней собственные схемы. `GENEALOGY_TEST_REDIS_URL` указывает на отдельный локальный
Redis. CI запускает миграции с нуля и поверх тестовых данных, проверяет индексы,
права ролей и изоляцию пользователей на PostgreSQL.

Доступный локальный Docker-процесс можно проверить той же командой, что и в CI:

```sh
python scripts/verify_local_compose.py
```

Скрипт собирает образы, поднимает отдельный Compose-проект с пустыми томами и проверяет
API, Frontend, доступ к приватному документу и сохранение данных после повторного
запуска. Скрипт использует свободные loopback-порты и удаляет только тома созданного
им проекта. Если сборка или запуск завершаются ошибкой, скрипт печатает состояния
сервисов и последние строки журналов.
При медленной первой загрузке образов можно задать время на сборку и запуск
в секундах через `--build-timeout`.

---

## DevBridge 0.3.0

GitAdapter поддерживает ветки `devbridge/A/T-A`, отдельные worktrees, diff от точного commit, контроль путей и конфликтов. Завершённые циклы закрепляют Git SHA; смена коммита делает результаты тестов устаревшими. GitHubAdapter готовит draft PR офлайн, а сведения Issues/PR/checks/reviews получает только с явным `--network` и токеном из окружения. Автоматического merge нет. Локальный режим 0.2.0 сохранён.

Репозиторий содержит DevBridge и приложение «Истоки» в `examples/genealogy-service`. Команда `devbridge init` создаёт отдельный демонстрационный проект с контрактами и заглушками, без реализации OCR/родства. Git-режим требует `.git` в корне управляемого проекта; вложенный пример внутри репозитория инструмента автоматически остаётся локальным.

[Руководство трёх разработчиков, GitHub и защита main](docs/github-integration.md). CI для PR в main: Windows/Ubuntu, Python 3.12, pytest, Ruff, контракты, сквозные сценарии и совместимость модулей.

Добавлены последовательные циклы интеграции: отдельные baseline, snapshots/receipts, запечатанная история, межцикловые зависимости задач и восстановление по журналу. Существующие команды и локальные данные 0.1.0 сохраняются. Подробно: [циклы интеграции и восстановление](docs/integration-cycles.md).

```text
devbridge --project my-genealogy cycle migrate
devbridge --project my-genealogy cycle status
devbridge --project my-genealogy cycle close --run-tests
devbridge --project my-genealogy cycle start --name "Итерация 2"
devbridge --project my-genealogy task follow-up T-A T-A-2
devbridge --project my-genealogy cycle add-task T-A-2
devbridge --project my-genealogy cycle history
devbridge --project my-genealogy cycle verify
```

close завершает только явно включённые и проверенные задачи. В стартовом примере сначала нужно завершить T-A/T-B/T-C обычным рабочим процессом ниже. Новый проект включает циклы первым cycle start; существующий — идемпотентным cycle migrate. Перед импортом сохраняются исходные служебные файлы; старый baseline не удаляется.

Работающий локальный адаптер для координации разработчиков и независимых ИИ-агентов. Python 3.12+, Windows/Linux. Сеть, GitHub, сервер и ключи для работы не нужны. Это не генеалогический веб-сервис: его будущие модули представлены контрактами и тестовыми заглушками.

## Установка

Из корня репозитория (PowerShell):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
devbridge --help
```

Linux:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

Установка зависимостей в чистое окружение требует пакетов из индекса либо заранее подготовленного wheelhouse. После установки все команды работают без интернета. Полностью автономная установка описана в [docs/usage.md](docs/usage.md).

## Быстрый запуск

```text
devbridge init my-genealogy
devbridge --project my-genealogy doctor
devbridge --project my-genealogy members
devbridge --project my-genealogy tasks
devbridge --project my-genealogy contracts
devbridge --project my-genealogy test
devbridge --project my-genealogy task claim T-B --member B
devbridge --project my-genealogy context T-B
```

Параметр --project всегда ставится перед командой. Внутри папки проекта он не нужен.

Готовый пример находится в examples/genealogy-service. После копирования/checkout выполните один раз:

```text
devbridge --project examples/genealogy-service workspace prepare
devbridge --project examples/genealogy-service test
```

init создаёт такой же пример и сразу готовит локальное состояние. Повторная инициализация или перезапись файлов запрещены.

## Три разработчика

| Участник | Направление | Разрешённые директории |
|---|---|---|
| A | Platform | apps/api, apps/web, infra |
| B | Recognition | services/recognition, services/extraction, integrations/openlist |
| C | Genealogy | services/genealogy, services/search |

Для каждой пары T-A/A, T-B/B, T-C/C:

```text
devbridge task claim T-A --member A
devbridge task update T-A ready
devbridge context T-A --output .devbridge/contexts/T-A.md
devbridge task update T-A in_progress
devbridge workspace snapshot T-A
```

Теперь внесите изменения только в свои разрешённые пути. Затем:

```text
devbridge workspace check T-A
devbridge task update T-A review
devbridge task update T-A done
devbridge report --run-tests
```

Отчёт готовности появится в reports/integration.json и reports/integration.md. Пока хотя бы одна задача не done, report возвращает 1; это ожидаемая неготовность, а не ошибка инструмента. При переходах в review и done запускаются требуемые доверенные проверки.

Автоматическая воспроизводимая демонстрация трёх участников:

```text
python scripts/simulate_team.py --output .verification/team-demo
```

Скрипт активирует три независимые задачи, генерирует контексты, по согласованным контрольным точкам меняет по одному файлу в трёх модулях, проверяет контракты, завершает задачи и создаёт успешный отчёт. Реального OCR, анализа родства или HTTP-сервера он не запускает.

Демонстрация трёх последовательных циклов с сохранением первого архива и зависимостями от предыдущих задач:

```text
python scripts/simulate_cycles.py --output .verification/cycles-demo
```

Она также показывает отказ при несогласованной правке общего документа и возвращает точную демонстрационную правку, не выдавая согласований за участников.

**Общая папка:** снимки сравнивают все файлы; они не определяют автора. Если коллега пишет между вашим snapshot и check, его изменения тоже попадут в ваш diff и вызовут конфликт. Согласуйте короткие окна записи/проверки. Для независимой работы используйте отдельные Git-ветки/worktrees. Git переносит коммиты; .devbridge остаётся локальным состоянием каждого рабочего дерева.

## Проверка разработки

В объединённой ветке A/B перед полным pytest установите независимый OCR runtime и лёгкие
зависимости benchmark (без движков и весов моделей):

```text
python -m pip install ./examples/genealogy-service/services/recognition ./examples/genealogy-service/services/extraction
python -m pip install -r experiments/ocr_benchmark/requirements.txt
```

OCR-пакет: [установка и интерфейсы](examples/genealogy-service/services/recognition/README.md).
Сам DevBridge не зависит от OCR-пакета; эта установка нужна для OCR-тестов объединённого репозитория.

```text
python -m pytest
python -m ruff check .
python -m ruff format --check .
```

Тесты запрещают сетевые подключения внутри процесса; проверяют зависимости, блокировку конкурентной записи, атомарность, владение и удаление файлов, согласование и дрейф контрактов, недоверенные команды, тайм-ауты и сквозной сценарий трёх участников. Для файлового сканера инструкции владения являются организационными правилами, а не защитой ОС.

## Архитектура и возможности

- Project Manager: конфигурация, участники, модули, документация, граф зависимостей.
- Agent Context Manager: единый Markdown из актуальных задач, ТЗ, правил и полных схем.
- Task Manager: отдельный JSON на задачу, назначения, статусы, зависимости, закреплённые версии и результаты проверок.
- Contract Manager: JSON Schema 2020-12, вход/выход, примеры, валидация данных, версии, SHA-256, предложения и согласование всеми участниками.
- Workspace Manager: снимки, добавления/изменения/удаления, ограничения путей задачи и участника, подтверждения общих ресурсов, выявление пересечений.
- Integration Manager: структура, требуемые файлы, контракты, зависимости, подтверждённые изменения, доверенные тестовые команды, JSON/Markdown-отчёты.
- Storage Adapter: абстрактный интерфейс; локальная реализация с атомарной заменой файлов и блокировкой мутаций. Сетевой адаптер не реализован.

Схемы: Document, DocumentPage, Source, Person, PersonMention, FactAssertion, Relationship, MatchCandidate, ProcessingJob. Неизвестные/приблизительные значения, архивные ссылки, альтернативные факты, зависимости для будущего пересчёта, несколько браков и усыновление представлены данными.

## Ограничения

- Согласования — локальные заявления ID участников, без аутентификации и подписей. Семантические критерии завершения проверяет человек.
- Совместимость схем оценивается консервативно: любое изменение правил схемы считается потенциально несовместимым и требует major-версии. Это не математическое доказательство совместимости JSON Schema.
- Схемы проверяют структуру данных, но не существование связанных ID, историческую достоверность или целостность графа. Даты исторических событий допускают текстовые значения.
- Пересекающиеся результаты разных задач одного цикла блокируются даже при одном владельце; автоматического merge/rebase нет. Следующий цикл получает новый baseline из принятого final-state предыдущего.
- Многофайловые изменения не образуют полноценную БД-транзакцию. Публикация циклов, назначение задач и миграция используют журнал для идемпотентного восстановления; после аварии выполните cycle recover и cycle verify. Резервные копии исходников и защита от подмены всего корня доверия остаются задачей команды.
- Контрольная точка не является наблюдателем записи в реальном времени; неатомарное внешнее редактирование во время сканирования требует повторной проверки.
- GitHub-адаптер включается явно; автоматического merge, OpenAPI-генератора, sandbox для тестов, OCR/HTR, генеалогического анализа и веб-сервиса нет. Доверенные тесты выполняются с правами текущего пользователя.

Подробности: [архитектура](docs/architecture.md), [все команды](docs/commands.md), [сценарии работы](docs/usage.md), [Git и GitHub](docs/github-integration.md).

Результаты запуска: [проверки](docs/test-results.md), [успешный отчёт трёх участников](docs/examples/integration-success.md), [полное дерево файлов](docs/file-tree.md).

Версия 0.2.0: [итоговый отчёт с перечнем изменений](docs/release-0.2.0.md), [три последовательных цикла](docs/examples/three-cycles-0.2.0.json), [сохранность starter при миграции](docs/examples/starter-migration-0.2.0.json).
